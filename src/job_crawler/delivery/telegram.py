"""Telegram Bot API delivery channel with bounded retries and token redaction."""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import SecretStr

from job_crawler.config.secrets import SecretsConfig
from job_crawler.delivery.base import (
    RecordUpdateCallback,
    build_delivery_result,
    compute_record_status,
)
from job_crawler.delivery.splitter import TELEGRAM_MAX_MESSAGE_CHARS
from job_crawler.models.delivery import (
    DeliveryChannelType,
    DeliveryChunk,
    DeliveryRecord,
    DeliveryResult,
)

if TYPE_CHECKING:
    from job_crawler.delivery.store import DeliveryStore

DEFAULT_TELEGRAM_API_BASE_URL = "https://api.telegram.org"

_BOT_PATH_RE = re.compile(r"(/bot)[^/\s\?\"']+(?=/|$|\s|\?|\"|')")
_MAX_ERROR_LENGTH = 500

_HTTP_LOGGER_NAMES = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)


class TelegramConfigurationError(ValueError):
    """Raised when Telegram credentials or channel configuration are invalid."""


class TelegramDeliveryError(RuntimeError):
    """Raised when sending a Telegram message fails after bounded retries."""


_ACTIVE_TOKENS_LOCK = threading.Lock()
_ACTIVE_TOKEN_PATTERNS: dict[str, tuple[re.Pattern[str], int]] = {}


def _hex_nibble_pattern(nibble: int) -> str:
    char = f"{nibble:X}"
    return f"[{char}{char.lower()}]" if char.isalpha() else char


def _percent_hex_pattern(ch: str) -> str:
    return "".join(
        f"%{_hex_nibble_pattern(byte >> 4)}{_hex_nibble_pattern(byte & 0xF)}"
        for byte in ch.encode("utf-8")
    )


def _build_token_pattern(token: str) -> re.Pattern[str]:
    """Match a bot token in raw or percent-encoded form (case-insensitive hex, case-sensitive literals)."""
    parts: list[str] = []
    for ch in token:
        options = [re.escape(ch), _percent_hex_pattern(ch)]
        if ch == " ":
            options.append(r"\+")
        parts.append(f"(?:{'|'.join(options)})")
    return re.compile("".join(parts))


@contextmanager
def _register_active_token(token: str) -> Iterator[None]:
    pattern = _build_token_pattern(token)
    with _ACTIVE_TOKENS_LOCK:
        existing = _ACTIVE_TOKEN_PATTERNS.get(token)
        if existing is None:
            _ACTIVE_TOKEN_PATTERNS[token] = (pattern, 1)
        else:
            _ACTIVE_TOKEN_PATTERNS[token] = (existing[0], existing[1] + 1)
    try:
        yield
    finally:
        with _ACTIVE_TOKENS_LOCK:
            existing = _ACTIVE_TOKEN_PATTERNS.get(token)
            if existing is not None:
                remaining = existing[1] - 1
                if remaining <= 0:
                    _ACTIVE_TOKEN_PATTERNS.pop(token, None)
                else:
                    _ACTIVE_TOKEN_PATTERNS[token] = (existing[0], remaining)


def _snapshot_active_token_patterns() -> tuple[re.Pattern[str], ...]:
    with _ACTIVE_TOKENS_LOCK:
        ordered = sorted(
            _ACTIVE_TOKEN_PATTERNS.items(),
            key=lambda item: len(item[0]),
            reverse=True,
        )
        return tuple(pattern for _, (pattern, _) in ordered)


def _redact_bot_paths_str(text: str) -> str:
    return _BOT_PATH_RE.sub(r"\1[REDACTED]", text)


def _redact_text_with_patterns(
    text: str,
    patterns: tuple[re.Pattern[str], ...],
) -> str:
    cleaned = text
    for pattern in patterns:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return _redact_bot_paths_str(cleaned)


class _TelegramTokenRedactionFilter(logging.Filter):
    """Logging filter redacting bot tokens (raw, upper/lowercase percent-encoded, and /bot paths)."""

    def filter(self, record: logging.LogRecord) -> bool:
        active_patterns = _snapshot_active_token_patterns()
        try:
            formatted = record.getMessage()
        except Exception:
            formatted = str(record.msg)

        redacted = _redact_text_with_patterns(formatted, active_patterns)
        if redacted != formatted:
            record.msg = redacted
            record.args = ()
        if isinstance(record.exc_text, str):
            redacted_exc = _redact_text_with_patterns(record.exc_text, active_patterns)
            if redacted_exc != record.exc_text:
                record.exc_text = redacted_exc
        return True


_REDACTION_FILTER = _TelegramTokenRedactionFilter()


def install_httpx_token_redaction() -> None:
    """Idempotently attach bot-token redaction filters to httpx and httpcore loggers."""
    for logger_name in _HTTP_LOGGER_NAMES:
        logger = logging.getLogger(logger_name)
        if not any(isinstance(f, _TelegramTokenRedactionFilter) for f in logger.filters):
            logger.addFilter(_REDACTION_FILTER)


# Install at import time so even pre-configured INFO/DEBUG httpx logging never leaks tokens.
install_httpx_token_redaction()


def _strip_url_userinfo(url: str) -> str:
    parsed = urlsplit(url)
    if not parsed.username and not parsed.password:
        return url
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _sanitize_error(message: str, token: str | None = None) -> str:
    """Ensure Telegram bot tokens never appear in error strings or persisted state."""
    patterns = (_build_token_pattern(token),) if token else ()
    cleaned = _redact_text_with_patterns(message, patterns)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > _MAX_ERROR_LENGTH:
        cleaned = cleaned[: _MAX_ERROR_LENGTH - 1].rstrip() + "…"
    return cleaned


def _parse_positive_seconds(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


class TelegramDeliveryChannel:
    """DeliveryChannel sending plain Unicode chunks via Telegram Bot API."""

    channel_name: DeliveryChannelType = "telegram"

    def __init__(
        self,
        *,
        secrets: SecretsConfig | None = None,
        bot_token: SecretStr | str | None = None,
        chat_id: str | None = None,
        client: httpx.Client | None = None,
        api_base_url: str = DEFAULT_TELEGRAM_API_BASE_URL,
        timeout: float = 30.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        max_retry_after_seconds: float = 60.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] | None = None,
        store: DeliveryStore | None = None,
    ) -> None:
        install_httpx_token_redaction()

        self._secrets: SecretsConfig | None = None
        self._bot_token: SecretStr | None = None

        if bot_token is not None:
            if isinstance(bot_token, SecretStr):
                self._bot_token = bot_token
            else:
                cleaned_raw = bot_token.strip()
                if not cleaned_raw or any(ch.isspace() for ch in cleaned_raw):
                    raise TelegramConfigurationError(
                        "TELEGRAM_BOT_TOKEN is required and must not contain whitespace"
                    )
                self._bot_token = SecretStr(cleaned_raw)
        elif secrets is not None:
            if secrets.telegram_bot_token is None:
                raise TelegramConfigurationError(
                    "TELEGRAM_BOT_TOKEN is required and must not contain whitespace"
                )
            self._secrets = secrets
        else:
            raise TelegramConfigurationError(
                "TELEGRAM_BOT_TOKEN is required and must not contain whitespace"
            )

        resolved_chat_id = (
            chat_id
            if chat_id is not None
            else (secrets.telegram_chat_id if secrets is not None else None)
        )
        cleaned_chat_id = (resolved_chat_id or "").strip()
        if not cleaned_chat_id:
            raise TelegramConfigurationError(
                "TELEGRAM_CHAT_ID is required for Telegram delivery"
            )

        cleaned_base = api_base_url.strip().rstrip("/")
        parsed_base = urlsplit(cleaned_base)
        if parsed_base.scheme not in {"http", "https"} or not parsed_base.hostname:
            raise TelegramConfigurationError(
                "api_base_url must be a valid http:// or https:// URL with a hostname"
            )

        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise TelegramConfigurationError("max_retries must be a non-negative integer")
        if timeout <= 0 or not math.isfinite(timeout):
            raise TelegramConfigurationError("timeout must be a positive finite number")
        if base_backoff_seconds < 0 or not math.isfinite(base_backoff_seconds):
            raise TelegramConfigurationError("base_backoff_seconds must be non-negative")
        if max_backoff_seconds < 0 or not math.isfinite(max_backoff_seconds):
            raise TelegramConfigurationError("max_backoff_seconds must be non-negative")
        if max_retry_after_seconds < 0 or not math.isfinite(max_retry_after_seconds):
            raise TelegramConfigurationError("max_retry_after_seconds must be non-negative")

        self._chat_id = cleaned_chat_id
        self._client = client
        self._api_base_url = cleaned_base
        self._display_base_url = _strip_url_userinfo(cleaned_base)
        self._timeout = float(timeout)
        self._max_retries = max_retries
        self._base_backoff_seconds = float(base_backoff_seconds)
        self._max_backoff_seconds = float(max_backoff_seconds)
        self._max_retry_after_seconds = float(max_retry_after_seconds)
        self._sleep_fn = sleep_fn
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._store = store

    @classmethod
    def from_secrets(
        cls,
        secrets: SecretsConfig,
        **kwargs: Any,
    ) -> TelegramDeliveryChannel:
        """Create a TelegramDeliveryChannel directly from a SecretsConfig instance."""
        return cls(secrets=secrets, **kwargs)

    def __repr__(self) -> str:
        return (
            f"TelegramDeliveryChannel(chat_id={self._chat_id!r}, "
            f"api_base_url={self._display_base_url!r})"
        )

    def _unwrap_bot_token(self) -> str:
        raw: str | None = None
        if self._bot_token is not None:
            raw = self._bot_token.get_secret_value()
        elif self._secrets is not None:
            raw = self._secrets.get_telegram_bot_token()
        cleaned = (raw or "").strip()
        if not cleaned or any(ch.isspace() for ch in cleaned):
            raise TelegramConfigurationError(
                "TELEGRAM_BOT_TOKEN is required and must not contain whitespace"
            )
        return cleaned

    def _now_iso(self) -> str:
        dt = self._now_fn()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()

    def _backoff_delay(self, attempt: int) -> float:
        raw = self._base_backoff_seconds * (2**attempt)
        return min(raw, self._max_backoff_seconds)

    def _extract_retry_after(
        self,
        response: httpx.Response,
        payload: dict[str, Any] | None,
    ) -> float | None:
        raw_value: Any = None
        if isinstance(payload, dict):
            params = payload.get("parameters")
            if isinstance(params, dict):
                raw_value = params.get("retry_after")
        if raw_value is None:
            raw_value = response.headers.get("Retry-After")
        seconds = _parse_positive_seconds(raw_value)
        if seconds is None:
            return None
        return min(seconds, self._max_retry_after_seconds)

    def send_chunk(
        self,
        chunk: DeliveryChunk,
        *,
        client: httpx.Client | None = None,
    ) -> int:
        """Send a single DeliveryChunk via Telegram sendMessage and return message_id."""
        if not chunk.text or not chunk.text.strip():
            raise TelegramDeliveryError("cannot send empty Telegram message chunk")
        if len(chunk.text) > TELEGRAM_MAX_MESSAGE_CHARS:
            raise TelegramDeliveryError(
                f"chunk {chunk.index} exceeds Telegram's {TELEGRAM_MAX_MESSAGE_CHARS}-character limit "
                f"({len(chunk.text)} chars)"
            )

        install_httpx_token_redaction()
        token = self._unwrap_bot_token()
        endpoint = f"{self._api_base_url}/bot{token}/sendMessage"
        # Intentionally omit parse_mode so plain Unicode text and URLs never break sending.
        request_body = {
            "chat_id": self._chat_id,
            "text": chunk.text,
            "disable_web_page_preview": True,
        }

        managed_client = (
            nullcontext(client)
            if client is not None
            else (
                nullcontext(self._client)
                if self._client is not None
                else httpx.Client(timeout=self._timeout, follow_redirects=False)
            )
        )

        with _register_active_token(token), managed_client as http_client:
            for attempt in range(self._max_retries + 1):
                try:
                    response = http_client.post(endpoint, json=request_body)
                except httpx.HTTPError as exc:
                    sanitized = _sanitize_error(str(exc), token) or exc.__class__.__name__
                    if attempt < self._max_retries:
                        self._sleep_fn(self._backoff_delay(attempt))
                        continue
                    raise TelegramDeliveryError(
                        f"Telegram network error: {sanitized}"
                    ) from None

                payload: dict[str, Any] | None = None
                try:
                    decoded = response.json()
                    if isinstance(decoded, dict):
                        payload = decoded
                except ValueError:
                    payload = None

                error_code = payload.get("error_code") if payload else None
                raw_description = (
                    str(payload.get("description"))
                    if payload and payload.get("description")
                    else response.reason_phrase or f"HTTP {response.status_code}"
                )
                description = _sanitize_error(raw_description, token)

                if response.status_code == 429 or error_code == 429:
                    if attempt < self._max_retries:
                        retry_after = self._extract_retry_after(response, payload)
                        delay = (
                            retry_after
                            if retry_after is not None
                            else self._backoff_delay(attempt)
                        )
                        self._sleep_fn(delay)
                        continue
                    raise TelegramDeliveryError(
                        f"Telegram rate limit (429): {description}"
                    )

                if (500 <= response.status_code < 600) or (
                    isinstance(error_code, int)
                    and not isinstance(error_code, bool)
                    and 500 <= error_code < 600
                ):
                    if attempt < self._max_retries:
                        self._sleep_fn(self._backoff_delay(attempt))
                        continue
                    raise TelegramDeliveryError(
                        f"Telegram server error ({response.status_code}): {description}"
                    )

                if response.status_code != 200:
                    raise TelegramDeliveryError(
                        f"Telegram API error ({response.status_code}): {description}"
                    )

                if payload is None:
                    raise TelegramDeliveryError(
                        "Telegram API returned a non-JSON response"
                    )

                if payload.get("ok") is not True:
                    raise TelegramDeliveryError(
                        f"Telegram API rejected message: {description}"
                    )

                result = payload.get("result")
                message_id = result.get("message_id") if isinstance(result, dict) else None
                if not isinstance(message_id, int) or isinstance(message_id, bool):
                    raise TelegramDeliveryError(
                        "Telegram API response missing integer result.message_id"
                    )
                return message_id

        raise TelegramDeliveryError("Telegram send exhausted retries")

    def deliver(
        self,
        record: DeliveryRecord,
        *,
        on_record_update: RecordUpdateCallback | None = None,
    ) -> DeliveryResult:
        """Deliver unsent chunks in order, routing through self._store whenever configured."""
        if record.channel != self.channel_name:
            raise ValueError(
                f"channel mismatch: expected {self.channel_name!r}, got {record.channel!r}"
            )

        if self._store is not None:
            return self._store.deliver_record(
                record,
                self,
                on_record_update=on_record_update,
            )

        return self._deliver_direct(record, on_record_update=on_record_update)

    def _deliver_direct(
        self,
        record: DeliveryRecord,
        *,
        on_record_update: RecordUpdateCallback | None = None,
    ) -> DeliveryResult:
        """Inner chunk-sending loop invoked directly or by DeliveryStore under lock."""
        def persist(updated: DeliveryRecord) -> None:
            if on_record_update is not None:
                on_record_update(updated)

        chunks_list = list(record.chunks)
        current_record = record

        if all(chunk.status == "sent" for chunk in chunks_list):
            if current_record.status != "delivered":
                current_record = current_record.model_copy(update={"status": "delivered"})
                persist(current_record)
            return build_delivery_result(current_record)

        client_ctx = (
            nullcontext(self._client)
            if self._client is not None
            else httpx.Client(timeout=self._timeout, follow_redirects=False)
        )

        with client_ctx as active_client:
            for idx, chunk in enumerate(chunks_list):
                if chunk.status == "sent":
                    continue

                try:
                    message_id = self.send_chunk(chunk, client=active_client)
                except TelegramDeliveryError as exc:
                    safe_error = _sanitize_error(str(exc))
                    failed_chunk = chunk.model_copy(
                        update={
                            "status": "failed",
                            "attempts": chunk.attempts + 1,
                            "last_error": safe_error,
                        }
                    )
                    chunks_list[idx] = failed_chunk
                    current_record = current_record.model_copy(
                        update={
                            "chunks": tuple(chunks_list),
                            "status": compute_record_status(chunks_list),
                        }
                    )
                    persist(current_record)
                    return build_delivery_result(current_record, error=safe_error)

                sent_chunk = chunk.model_copy(
                    update={
                        "status": "sent",
                        "attempts": chunk.attempts + 1,
                        "sent_at": self._now_iso(),
                        "telegram_message_id": message_id,
                        "last_error": None,
                    }
                )
                chunks_list[idx] = sent_chunk
                current_record = current_record.model_copy(
                    update={
                        "chunks": tuple(chunks_list),
                        "status": compute_record_status(chunks_list),
                    }
                )
                persist(current_record)

        return build_delivery_result(current_record)
