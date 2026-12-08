"""OpenAI-compatible LLM client with JSON parsing, validation, and bounded retries."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import time
from collections.abc import Callable, Iterator
from typing import Any, TypeVar
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx
import openai
from pydantic import BaseModel, SecretStr, ValidationError

from job_crawler.config.secrets import DEFAULT_OPENAI_MODEL, SecretsConfig

T = TypeVar("T", bound=BaseModel)

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

_FENCE_OPEN_LINE_RE = re.compile(r"^[ \t]*```[ \t]*(?:json)?[ \t]*$", re.IGNORECASE)
_FENCE_CLOSE_LINE_RE = re.compile(r"^[ \t]*```[ \t]*$")
_MARKDOWN_LINE_BREAK_RE = re.compile(r"\r\n|\n|\r")
_INVALID_PERCENT_ESCAPE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")

_RECOGNIZED_PROVIDER_CODES: dict[str, str] = {
    "invalid_api_key": "invalid_api_key",
    "authentication_error": "authentication_error",
    "permission_error": "permission_error",
    "insufficient_quota": "insufficient_quota",
    "rate_limit_exceeded": "rate_limit_exceeded",
    "model_not_found": "model_not_found",
    "context_length_exceeded": "context_length_exceeded",
    "invalid_request_error": "invalid_request_error",
    "server_error": "server_error",
    "timeout": "timeout",
}


class LLMError(RuntimeError):
    """Base error raised for LLM configuration, API, or output failures."""


class LLMAuthenticationError(LLMError):
    """Raised when the LLM API key is missing, invalid, or lacks permission."""


class LLMResponseError(LLMError):
    """Raised when the LLM returns empty, non-JSON, or schema-invalid output."""


def _reject_json_constant(token: str) -> Any:
    """Reject non-standard JSON constants such as NaN, Infinity, and -Infinity."""
    raise ValueError("non-standard JSON constant is not allowed")


def _parse_strict_float(raw: str) -> float:
    """Parse a JSON float and reject exponent overflow to non-finite values like 1e400."""
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float is not allowed")
    return value


_STRICT_JSON_DECODER = json.JSONDecoder(
    parse_float=_parse_strict_float,
    parse_constant=_reject_json_constant,
)


def strip_url_userinfo(url: str) -> str:
    """Return a credential-free display URL with userinfo, query, and fragment stripped."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "[REDACTED_URL]" if "@" in url else url
    if "@" in url and (not parts.netloc or not parts.hostname):
        return "[REDACTED_URL]"
    if (
        parts.username is None
        and parts.password is None
        and "@" not in parts.netloc
        and not parts.query
        and not parts.fragment
    ):
        return url
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        return "[REDACTED_URL]"
    port_suffix = f":{port}" if port is not None else ""
    clean_netloc = f"{host}{port_suffix}"
    return urlunsplit((parts.scheme, clean_netloc, parts.path, "", ""))


def _validate_and_split_base_url(url: str) -> tuple[str, tuple[str, str] | None]:
    """Validate an HTTP(S) API root URL and separate Basic-auth userinfo from the display URL."""
    invalid_msg = (
        "Invalid OPENAI_BASE_URL: expected an http(s) URL with a valid host, "
        "optional port, and no query string or fragment."
    )
    if (
        not url
        or _CONTROL_OR_SPACE_RE.search(url)
        or "?" in url
        or "#" in url
        or "\\" in url
    ):
        raise LLMError(invalid_msg)

    try:
        parts = urlsplit(url)
    except ValueError:
        raise LLMError(invalid_msg) from None

    if (
        parts.scheme.lower() not in ("http", "https")
        or not parts.netloc
        or not parts.hostname
        or parts.query
        or parts.fragment
    ):
        raise LLMError(invalid_msg)

    # Validate raw authority syntax before normalization (rejects repeated @, invalid %XX,
    # empty port, bad IPv6 brackets).
    authority = parts.netloc
    if authority.count("@") > 1:
        raise LLMError(invalid_msg)
    has_userinfo = "@" in authority
    if has_userinfo:
        raw_userinfo, hostport = authority.split("@", 1)
        if _INVALID_PERCENT_ESCAPE_RE.search(raw_userinfo):
            raise LLMError(invalid_msg)
    else:
        hostport = authority

    if not hostport or hostport.endswith(":"):
        raise LLMError(invalid_msg)
    if hostport.startswith("["):
        close_idx = hostport.find("]")
        if close_idx == -1:
            raise LLMError(invalid_msg)
        trailing = hostport[close_idx + 1 :]
        if trailing and (not trailing.startswith(":") or not trailing[1:].isdigit()):
            raise LLMError(invalid_msg)
    elif "[" in hostport or "]" in hostport:
        raise LLMError(invalid_msg)
    elif ":" in hostport:
        _, port_str = hostport.rsplit(":", 1)
        if not port_str.isdigit():
            raise LLMError(invalid_msg)

    try:
        port = parts.port
    except ValueError:
        raise LLMError(invalid_msg) from None
    if port is not None and not (1 <= port <= 65535):
        raise LLMError(invalid_msg)

    raw_without_userinfo = urlunsplit((parts.scheme.lower(), hostport, parts.path, "", ""))
    try:
        parsed_httpx = httpx.URL(raw_without_userinfo)
    except (httpx.InvalidURL, ValueError):
        raise LLMError(invalid_msg) from None
    if parsed_httpx.query or parsed_httpx.fragment or not parsed_httpx.host:
        raise LLMError(invalid_msg)

    host = parts.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port_suffix = f":{port}" if port is not None else ""
    clean_url = urlunsplit((parts.scheme.lower(), f"{host}{port_suffix}", parts.path, "", ""))

    if has_userinfo or parts.username is not None or parts.password is not None:
        username = unquote(parts.username or "")
        password = unquote(parts.password or "")
        return clean_url, (username, password)
    return clean_url, None


def _extract_safe_provider_code(exc: Exception) -> str | None:
    """Map recognized provider error codes to fixed local labels; omit unknown values."""
    candidates: list[Any] = [getattr(exc, "code", None), getattr(exc, "type", None)]
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        candidates.append(body.get("code"))
        candidates.append(body.get("type"))
        nested = body.get("error")
        if isinstance(nested, dict):
            candidates.append(nested.get("code"))
            candidates.append(nested.get("type"))
    for raw in candidates:
        if isinstance(raw, str):
            mapped = _RECOGNIZED_PROVIDER_CODES.get(raw)
            if mapped is not None:
                return mapped
    return None


def _code_suffix(exc: Exception) -> str:
    code = _extract_safe_provider_code(exc)
    return f" (code: {code})" if code else ""


def _unwrap_api_key(api_key: str | SecretStr | None) -> str | None:
    if api_key is None:
        return None
    raw = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
    stripped = raw.strip()
    return stripped or None


def _resolve_effective_base_url(base_url: str | None) -> str:
    """Resolve the single effective API base URL used for SDK construction."""
    if base_url is not None:
        cleaned = base_url.strip()
        if cleaned:
            return cleaned
    env_url = (os.environ.get("OPENAI_BASE_URL") or "").strip()
    return env_url or DEFAULT_OPENAI_BASE_URL


class _PrefixMaxLevelFilter(logging.Filter):
    def __init__(self, prefix: str, max_level: int) -> None:
        super().__init__()
        self._prefix = prefix
        self._dot_prefix = f"{prefix}."
        self._max_level = max_level

    def filter(self, record: logging.LogRecord) -> bool:
        if (
            record.name == self._prefix or record.name.startswith(self._dot_prefix)
        ) and record.levelno <= self._max_level:
            return False
        return True


@contextlib.contextmanager
def _suppress_openai_debug_logs() -> Iterator[None]:
    """Suppress OpenAI SDK DEBUG logs so request payloads (e.g. CV text) never enter logs."""
    drop_filter = _PrefixMaxLevelFilter("openai", logging.DEBUG)
    touched_loggers: list[tuple[logging.Logger, int]] = []
    touched_handlers: list[logging.Handler] = []

    logger_names = {"openai", "openai._base_client"}
    for name in list(logging.Logger.manager.loggerDict):
        if name == "openai" or name.startswith("openai."):
            logger_names.add(name)

    for name in logger_names:
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET or logger.level <= logging.DEBUG:
            touched_loggers.append((logger, logger.level))
            logger.setLevel(logging.INFO)
        for handler in list(logger.handlers):
            handler.addFilter(drop_filter)
            touched_handlers.append(handler)

    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        if handler not in touched_handlers:
            handler.addFilter(drop_filter)
            touched_handlers.append(handler)

    try:
        yield
    finally:
        for handler in touched_handlers:
            handler.removeFilter(drop_filter)
        for logger, prev_level in touched_loggers:
            logger.setLevel(prev_level)


def _extract_message_text(response: Any) -> str:
    """Extract text content from an OpenAI-compatible chat completion response."""
    choices = getattr(response, "choices", None)
    if not isinstance(choices, (list, tuple)) or not choices:
        raise LLMResponseError("LLM returned no completion choices.")

    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None)
    if content is None:
        raise LLMResponseError("LLM returned an empty completion message.")

    if isinstance(content, str):
        text = content.strip()
        if not text:
            raise LLMResponseError("LLM returned blank completion text.")
        return text

    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                text_attr = getattr(item, "text", None)
                if isinstance(text_attr, str):
                    parts.append(text_attr)
        joined = "\n".join(part for part in parts if part).strip()
        if joined:
            return joined

    raise LLMResponseError("LLM returned unsupported or empty message content.")


def _parse_complete_json_object(candidate: str) -> dict[str, Any]:
    """Parse a complete strict JSON document and require a JSON object at the root."""
    try:
        parsed = _STRICT_JSON_DECODER.decode(candidate)
    except json.JSONDecodeError as exc:
        raise LLMResponseError("LLM returned invalid JSON syntax.") from exc
    except (ValueError, RecursionError) as exc:
        raise LLMResponseError("LLM returned an unparseable or non-standard JSON value.") from exc

    if not isinstance(parsed, dict):
        raise LLMResponseError(
            f"LLM returned a JSON {type(parsed).__name__} at the root; expected a JSON object."
        )
    return parsed


def _try_parse_complete_json_value(candidate: str) -> tuple[bool, Any]:
    """Attempt to parse ``candidate`` as a complete strict JSON value."""
    try:
        return True, _STRICT_JSON_DECODER.decode(candidate)
    except json.JSONDecodeError:
        return False, None
    except (ValueError, RecursionError) as exc:
        raise LLMResponseError("LLM returned an unparseable or non-standard JSON value.") from exc


def _advance_container_depth(line: str, depth: int) -> int:
    """Update bracket/brace depth across a non-fence line, skipping quoted strings."""
    idx = 0
    length = len(line)
    while idx < length:
        ch = line[idx]
        if ch == '"':
            try:
                _, end_idx = _STRICT_JSON_DECODER.raw_decode(line, idx)
            except (json.JSONDecodeError, ValueError, RecursionError):
                idx += 1
                continue
            if depth > 0 or end_idx == length or not line[end_idx].isalnum():
                idx = end_idx
                continue
            idx += 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]" and depth > 0:
            depth -= 1
        idx += 1
    return depth


def _extract_top_level_fenced_blocks(text: str) -> list[str]:
    """Extract only top-level Markdown fenced code blocks (never inline in strings/arrays).

    Splits strictly on Markdown line endings (CRLF, LF, CR) so Unicode line separators such as
    U+2028 inside JSON strings cannot create synthetic fence lines.
    """
    blocks: list[str] = []
    lines = _MARKDOWN_LINE_BREAK_RE.split(text)
    in_fence = False
    current_lines: list[str] = []
    depth = 0

    for line in lines:
        if not in_fence:
            if depth == 0 and _FENCE_OPEN_LINE_RE.fullmatch(line):
                in_fence = True
                current_lines = []
            else:
                depth = _advance_container_depth(line, depth)
        else:
            if _FENCE_CLOSE_LINE_RE.fullmatch(line):
                block = "\n".join(current_lines).strip()
                if block:
                    blocks.append(block)
                in_fence = False
                current_lines = []
            else:
                current_lines.append(line)

    return blocks


def _scan_standalone_json_object(text: str) -> dict[str, Any] | None:
    """Extract a complete standalone strict JSON object from surrounding prose.

    Never extracts objects nested inside a top-level array, an incomplete outer object,
    or a double-quoted JSON string literal.
    """
    depth = 0
    idx = 0
    length = len(text)

    while idx < length:
        ch = text[idx]
        if ch == '"':
            try:
                _, end_idx = _STRICT_JSON_DECODER.raw_decode(text, idx)
            except (json.JSONDecodeError, ValueError, RecursionError):
                if depth > 0:
                    idx += 1
                    while idx < length:
                        if text[idx] == "\\":
                            idx += 2
                            continue
                        if text[idx] == '"':
                            idx += 1
                            break
                        idx += 1
                    continue
                idx += 1
                continue
            if depth > 0 or end_idx == length or not text[end_idx].isalnum():
                idx = end_idx
                continue
            idx += 1
            continue

        if ch == "{":
            if depth == 0:
                try:
                    parsed, _ = _STRICT_JSON_DECODER.raw_decode(text, idx)
                except json.JSONDecodeError:
                    depth += 1
                    idx += 1
                    continue
                except (ValueError, RecursionError) as exc:
                    raise LLMResponseError(
                        "LLM returned an unparseable or non-standard JSON value."
                    ) from exc
                if isinstance(parsed, dict):
                    return parsed
            depth += 1
            idx += 1
            continue

        if ch == "[":
            depth += 1
            idx += 1
            continue

        if ch in "}]":
            if depth > 0:
                depth -= 1
            idx += 1
            continue

        idx += 1

    return None


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a strict root JSON object from raw model output, handling markdown code fences."""
    text = raw_text.strip()
    if not text:
        raise LLMResponseError("LLM returned empty text where a JSON object was expected.")

    # Reject any complete JSON document whose root is not an object (including JSON strings
    # such as '"{}"', arrays, numbers, booleans, and null) before trying prose recovery.
    parsed_ok, parsed_value = _try_parse_complete_json_value(text)
    if parsed_ok:
        if isinstance(parsed_value, dict):
            return parsed_value
        raise LLMResponseError(
            f"LLM returned a JSON {type(parsed_value).__name__} at the root; "
            "expected a JSON object."
        )

    # When the response begins like a JSON container, require it to parse as a complete object.
    if text[0] in "{[":
        return _parse_complete_json_object(text)

    # Check only top-level Markdown fenced code blocks; require a complete strict root object.
    fenced_blocks = _extract_top_level_fenced_blocks(text)
    if fenced_blocks:
        last_error: LLMResponseError | None = None
        for block in fenced_blocks:
            try:
                return _parse_complete_json_object(block)
            except LLMResponseError as exc:
                last_error = exc
        if last_error is not None:
            raise last_error

    # Fall back to prose recovery only for a complete standalone top-level strict object.
    standalone = _scan_standalone_json_object(text)
    if standalone is not None:
        return standalone

    raise LLMResponseError(
        f"LLM output did not contain a valid JSON object ({len(text)} chars)."
    )


def _is_response_format_error(exc: openai.BadRequestError) -> bool:
    detail = str(exc).lower()
    return "response_format" in detail or "json_object" in detail


def _extract_retry_after(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _format_validation_error_safely(
    exc: ValidationError,
    response_model: type[BaseModel],
) -> str:
    """Format Pydantic validation errors using only schema-owned field names and error types."""
    schema_fields = frozenset(response_model.model_fields.keys())
    parts: list[str] = []
    for err in exc.errors(include_url=False, include_context=False, include_input=False):
        loc = err.get("loc", ())
        if loc and isinstance(loc[0], str) and loc[0] in schema_fields:
            label = loc[0]
        else:
            label = "schema"
        err_type = str(err.get("type", "validation_error"))
        parts.append(f"{label}: {err_type}")
    return "; ".join(parts[:8]) or "schema validation failed"


class OpenAICompatClient:
    """OpenAI-compatible structured JSON client implementing ``LLMClient``."""

    def __init__(
        self,
        *,
        api_key: str | SecretStr | None = None,
        base_url: str | None = None,
        model: str = DEFAULT_OPENAI_MODEL,
        timeout: float = 60.0,
        max_retries: int = 3,
        backoff_base: float = 0.5,
        backoff_cap: float = 8.0,
        temperature: float | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        cleaned_model = model.strip()
        if not cleaned_model:
            raise LLMError("OpenAI model name must be a non-empty string.")
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise ValueError("max_retries must be a non-negative integer")
        if (
            isinstance(backoff_base, bool)
            or isinstance(backoff_cap, bool)
            or not math.isfinite(backoff_base)
            or not math.isfinite(backoff_cap)
            or backoff_base < 0
            or backoff_cap < 0
        ):
            raise ValueError("backoff parameters must be finite non-negative numbers")

        effective_base_url = _resolve_effective_base_url(base_url)
        clean_base_url, basic_auth_creds = _validate_and_split_base_url(effective_base_url)

        raw_key = _unwrap_api_key(api_key)
        if raw_key is None:
            raise LLMAuthenticationError(
                "OPENAI_API_KEY is missing. Set OPENAI_API_KEY in your environment "
                "or in ~/.config/job-crawler/.env before running LLM-powered commands."
            )

        self._api_key: SecretStr = SecretStr(raw_key)
        self._display_base_url: str = clean_base_url
        self._model: str = cleaned_model
        self._timeout: float = timeout
        self._max_retries: int = max_retries
        self._backoff_base: float = backoff_base
        self._backoff_cap: float = backoff_cap
        self._temperature: float | None = temperature
        self._sleep_fn: Callable[[float], None] = sleep_fn

        http_client_kwargs: dict[str, Any] = {
            "timeout": timeout,
            "follow_redirects": False,
        }
        if basic_auth_creds is not None:
            http_client_kwargs["auth"] = httpx.BasicAuth(
                basic_auth_creds[0],
                basic_auth_creds[1],
            )
        if transport is not None:
            http_client_kwargs["transport"] = transport
        self._owned_http_client: httpx.Client = httpx.Client(**http_client_kwargs)
        self._client: Any = openai.OpenAI(
            api_key=raw_key,
            base_url=clean_base_url,
            timeout=timeout,
            max_retries=0,
            http_client=self._owned_http_client,
        )

    @classmethod
    def from_secrets(
        cls,
        secrets: SecretsConfig,
        *,
        timeout: float = 60.0,
        max_retries: int = 3,
        backoff_base: float = 0.5,
        backoff_cap: float = 8.0,
        temperature: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> OpenAICompatClient:
        """Construct a client from ``SecretsConfig``, unwrapping the key at creation time."""
        return cls(
            api_key=secrets.effective_llm_api_key(),
            base_url=secrets.effective_llm_base_url() or DEFAULT_OPENAI_BASE_URL,
            model=secrets.openai_model,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_cap=backoff_cap,
            temperature=temperature,
            transport=transport,
        )

    def close(self) -> None:
        """Close the underlying owned HTTP client."""
        self._owned_http_client.close()

    def __enter__(self) -> OpenAICompatClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @property
    def model(self) -> str:
        return self._model

    @property
    def base_url(self) -> str | None:
        """Credential-free display base URL suitable for disclosure and logging."""
        return self._display_base_url

    @property
    def endpoint(self) -> str:
        """Credential-free resolved API base URL suitable for user-facing display."""
        return self._display_base_url

    def __repr__(self) -> str:
        return (
            f"OpenAICompatClient(model={self._model!r}, "
            f"base_url={self._display_base_url!r}, timeout={self._timeout!r}, "
            f"max_retries={self._max_retries!r})"
        )

    def _compute_backoff(self, attempt: int, retry_after: float | None = None) -> float:
        exponential = min(self._backoff_cap, self._backoff_base * (2**attempt))
        if retry_after is not None:
            return min(self._backoff_cap, max(exponential, retry_after))
        return exponential

    def _request_completion(
        self,
        messages: list[dict[str, str]],
        *,
        use_json_mode: bool,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
        }
        if use_json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self._temperature is not None:
            kwargs["temperature"] = self._temperature
        with _suppress_openai_debug_logs():
            return self._client.chat.completions.create(**kwargs)

    def complete_json(
        self,
        system: str,
        user: str,
        response_model: type[T],
    ) -> T:
        """Request a structured JSON completion and validate it against ``response_model``."""
        if not (isinstance(response_model, type) and issubclass(response_model, BaseModel)):
            raise TypeError("response_model must be a Pydantic BaseModel subclass.")

        base_messages: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        messages: list[dict[str, str]] = list(base_messages)
        use_json_mode = True
        last_error: LLMError | None = None

        total_attempts = self._max_retries + 1
        attempt = 0
        while attempt < total_attempts:
            try:
                response = self._request_completion(messages, use_json_mode=use_json_mode)
            except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
                raise LLMAuthenticationError(
                    "LLM API rejected the configured credentials. Verify OPENAI_API_KEY "
                    f"and OPENAI_BASE_URL={self.endpoint!r} are valid{_code_suffix(exc)}."
                ) from None
            except openai.BadRequestError as exc:
                if use_json_mode and _is_response_format_error(exc):
                    use_json_mode = False
                    continue
                raise LLMError(
                    f"LLM rejected the request for model {self._model!r} "
                    f"(HTTP 400){_code_suffix(exc)}."
                ) from None
            except openai.NotFoundError as exc:
                raise LLMError(
                    f"LLM model {self._model!r} or endpoint {self.endpoint!r} was not found. "
                    f"Check OPENAI_MODEL and OPENAI_BASE_URL{_code_suffix(exc)}."
                ) from None
            except (
                openai.RateLimitError,
                openai.APITimeoutError,
                openai.APIConnectionError,
                openai.InternalServerError,
                httpx.TimeoutException,
                httpx.NetworkError,
                TimeoutError,
                ConnectionError,
            ) as exc:
                err_name = type(exc).__name__
                last_error = LLMError(
                    f"Transient LLM API error ({err_name}{_code_suffix(exc)}) on attempt "
                    f"{attempt + 1}/{total_attempts}."
                )
                if attempt < self._max_retries:
                    delay = self._compute_backoff(attempt, _extract_retry_after(exc))
                    if delay > 0:
                        self._sleep_fn(delay)
                    attempt += 1
                    continue
                raise LLMError(
                    f"LLM request failed after {total_attempts} attempt(s) "
                    f"({err_name}{_code_suffix(exc)})."
                ) from None
            except openai.APIStatusError as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code in (401, 403):
                    raise LLMAuthenticationError(
                        "LLM API rejected the configured credentials. Verify OPENAI_API_KEY "
                        f"and OPENAI_BASE_URL={self.endpoint!r} are valid{_code_suffix(exc)}."
                    ) from None
                if isinstance(status_code, int) and 300 <= status_code < 400:
                    raise LLMError(
                        f"LLM endpoint {self.endpoint!r} returned an HTTP {status_code} redirect, "
                        "which is blocked so request data is not forwarded to an undisclosed origin."
                    ) from None
                if status_code in (408, 409, 429) or (
                    isinstance(status_code, int) and status_code >= 500
                ):
                    last_error = LLMError(
                        f"Transient LLM HTTP {status_code} error{_code_suffix(exc)} on attempt "
                        f"{attempt + 1}/{total_attempts}."
                    )
                    if attempt < self._max_retries:
                        delay = self._compute_backoff(attempt, _extract_retry_after(exc))
                        if delay > 0:
                            self._sleep_fn(delay)
                        attempt += 1
                        continue
                    raise LLMError(
                        f"LLM request failed after {total_attempts} attempt(s) "
                        f"(HTTP {status_code}{_code_suffix(exc)})."
                    ) from None
                raise LLMError(
                    f"LLM API returned HTTP {status_code}{_code_suffix(exc)}."
                ) from None
            except (json.JSONDecodeError, ValueError, RecursionError):
                safe_detail = "LLM API returned a malformed JSON HTTP response."
                last_error = LLMResponseError(
                    f"LLM returned invalid structured JSON for {response_model.__name__} "
                    f"on attempt {attempt + 1}/{total_attempts}: {safe_detail}"
                )
                if attempt < self._max_retries:
                    delay = self._compute_backoff(attempt)
                    if delay > 0:
                        self._sleep_fn(delay)
                    attempt += 1
                    continue
                raise LLMResponseError(
                    f"LLM failed to return valid {response_model.__name__} JSON after "
                    f"{total_attempts} attempt(s): {safe_detail}"
                ) from None
            except openai.OpenAIError as exc:
                raise LLMError(
                    f"LLM API error ({type(exc).__name__}{_code_suffix(exc)})."
                ) from None

            try:
                raw_text = _extract_message_text(response)
                payload = extract_json_object(raw_text)
                return response_model.model_validate(payload)
            except (LLMResponseError, ValidationError) as exc:
                safe_detail = (
                    _format_validation_error_safely(exc, response_model)
                    if isinstance(exc, ValidationError)
                    else str(exc)
                )
                last_error = LLMResponseError(
                    f"LLM returned invalid structured JSON for {response_model.__name__} "
                    f"on attempt {attempt + 1}/{total_attempts}: {safe_detail}"
                )
                if attempt < self._max_retries:
                    messages = [
                        *base_messages,
                        {
                            "role": "user",
                            "content": (
                                "Your previous response could not be parsed or failed schema "
                                f"validation ({safe_detail[:400]}). Return ONLY a single valid JSON "
                                "object matching the requested schema with no surrounding prose."
                            ),
                        },
                    ]
                    delay = self._compute_backoff(attempt)
                    if delay > 0:
                        self._sleep_fn(delay)
                    attempt += 1
                    continue
                raise LLMResponseError(
                    f"LLM failed to return valid {response_model.__name__} JSON after "
                    f"{total_attempts} attempt(s): {safe_detail}"
                ) from None

        if last_error is not None:
            raise last_error
        raise LLMError("LLM completion failed unexpectedly.")
