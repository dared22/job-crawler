"""Card-boundary digest splitter enforcing Telegram's 4,096-character limit."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from uuid import uuid4

from job_crawler.models.delivery import DeliveryChannelType, DeliveryChunk, DeliveryRecord

TELEGRAM_MAX_MESSAGE_CHARS = 4096
DEFAULT_MAX_CHUNK_CHARS = 4000

_BLANK_LINE_SPLIT_RE = re.compile(r"\n[ \t]*\n+")
_JOB_URL_LINE_RE = re.compile(r"^\s*🔗\s+(https?://\S+)")


def _normalize_digest(digest: str) -> str:
    return digest.replace("\r\n", "\n").replace("\r", "\n").strip()


def extract_job_urls(text: str) -> tuple[str, ...]:
    """Extract ordered, deduplicated job URLs from '🔗 <url>' lines."""
    urls: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        match = _JOB_URL_LINE_RE.match(line)
        if not match:
            continue
        url = match.group(1).strip()
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return tuple(urls)


def compute_digest_hash(digest: str, *, preserve_exact: bool = False) -> str:
    """Compute a stable SHA-256 hex digest of the digest text."""
    payload = digest if preserve_exact else _normalize_digest(digest)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _split_long_line(line: str, max_chars: int) -> list[str]:
    """Split a single line longer than max_chars, preferring word boundaries."""
    parts: list[str] = []
    remaining = line
    while len(remaining) > max_chars:
        split_at = remaining.rfind(" ", 0, max_chars + 1)
        if split_at <= 0:
            parts.append(remaining[:max_chars])
            remaining = remaining[max_chars:]
        else:
            piece = remaining[:split_at].rstrip()
            if not piece:
                parts.append(remaining[:max_chars])
                remaining = remaining[max_chars:]
            else:
                parts.append(piece)
                remaining = remaining[split_at + 1 :].lstrip()
    if remaining:
        parts.append(remaining)
    return parts


def _split_oversized_block(block: str, max_chars: int) -> list[str]:
    """Safely split a non-card block exceeding hard_max_chars without dropping text."""
    pieces: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current_lines, current_len
        if current_lines:
            pieces.append("\n".join(current_lines))
            current_lines = []
            current_len = 0

    for raw_line in block.splitlines():
        segments = (
            [raw_line]
            if len(raw_line) <= max_chars
            else _split_long_line(raw_line, max_chars)
        )
        for segment in segments:
            added_len = len(segment) if not current_lines else len(segment) + 1
            if current_lines and current_len + added_len > max_chars:
                flush()
            current_lines.append(segment)
            current_len += len(segment) if len(current_lines) == 1 else len(segment) + 1

    flush()
    return pieces


def _has_job_url(block: str) -> bool:
    return bool(extract_job_urls(block))


def _compact_oversized_card(card: str, hard_max_chars: int) -> str:
    """Compact an oversized job card to <= hard_max_chars without cutting URL lines.

    Raises ValueError if the card's protected URL line(s) alone cannot fit
    within `hard_max_chars`.
    """
    lines = card.splitlines()
    if not lines:
        return card

    url_indices = {
        idx for idx, line in enumerate(lines) if _JOB_URL_LINE_RE.match(line)
    }
    protected_lines = [lines[idx] for idx in sorted(url_indices)]
    min_url_len = len("\n".join(protected_lines))
    if min_url_len > hard_max_chars:
        raise ValueError(
            f"job card URL lines ({min_url_len} chars) exceed hard limit "
            f"of {hard_max_chars} characters"
        )

    mutable = list(lines)

    def current_text() -> str:
        return "\n".join(mutable)

    # First trim the longest non-URL lines (prioritizing 💡 description lines).
    while len(current_text()) > hard_max_chars:
        overflow = len(current_text()) - hard_max_chars
        candidates = [
            idx
            for idx in range(len(mutable))
            if idx not in url_indices and len(mutable[idx]) > 1
        ]
        if not candidates:
            break

        # Prefer trimming '💡' rationale lines before title/company/metadata lines.
        why_candidates = [
            idx
            for idx in candidates
            if mutable[idx].lstrip().startswith("💡") and len(mutable[idx]) > 4
        ]
        pool = why_candidates if why_candidates else candidates
        target_idx = max(pool, key=lambda idx: len(mutable[idx]))
        line = mutable[target_idx]
        min_keep = 4 if line.lstrip().startswith("💡") else 1
        new_len = max(min_keep, len(line) - overflow)
        if new_len >= len(line):
            new_len = len(line) - 1
        if new_len <= 1:
            mutable[target_idx] = "…"
        else:
            trimmed = line[: new_len - 1].rstrip()
            mutable[target_idx] = (trimmed + "…") if trimmed else "…"

    # If still over the hard limit (e.g., too many tiny non-URL lines), drop non-title
    # non-URL lines from the bottom up while keeping URL lines intact.
    if len(current_text()) > hard_max_chars:
        kept_indices = sorted(url_indices)
        # Keep the title line (index 0) if it fits alongside URLs.
        if 0 not in url_indices:
            title_budget = hard_max_chars - min_url_len - 1
            if title_budget >= 2:
                title = lines[0]
                if len(title) > title_budget:
                    title = (title[: title_budget - 1].rstrip() or title[:1]) + "…"
                return title + "\n" + "\n".join(lines[idx] for idx in kept_indices)
        return "\n".join(lines[idx] for idx in kept_indices)

    return current_text()


def _append_block_to_chunks(
    chunks: list[str],
    block: str,
    *,
    target_chars: int,
    hard_max_chars: int,
) -> None:
    """Append a block to the last chunk if it fits target_chars, else start a new chunk.

    Whole job cards up to `hard_max_chars` (e.g., 4,096) are placed intact in their
    own chunk rather than being split at `target_chars` (e.g., 4,000). Job cards
    exceeding `hard_max_chars` are compacted in-place keeping their URLs intact.
    """
    if len(block) <= target_chars:
        if chunks and len(chunks[-1]) + 2 + len(block) <= target_chars:
            chunks[-1] = f"{chunks[-1]}\n\n{block}"
        else:
            chunks.append(block)
        return

    if len(block) <= hard_max_chars:
        chunks.append(block)
        return

    if _has_job_url(block):
        compacted = _compact_oversized_card(block, hard_max_chars)
        chunks.append(compacted)
        return

    for sub_block in _split_oversized_block(block, target_chars):
        chunks.append(sub_block)


def split_digest(
    digest: str,
    *,
    max_chars: int = DEFAULT_MAX_CHUNK_CHARS,
    hard_max_chars: int | None = None,
) -> tuple[DeliveryChunk, ...]:
    """Split a rendered digest into ordered DeliveryChunk objects for Telegram.

    `max_chars` (default 4,000) is the multi-card packing target. A single whole
    job card up to `hard_max_chars` (default 4,096 when using the default 4,000
    target, or `max_chars` when a custom smaller cap is explicitly requested) is
    kept intact in its own chunk rather than split in half. Cards exceeding
    `hard_max_chars` are compacted while preserving their `🔗 <url>` lines.
    """
    if isinstance(max_chars, bool) or not isinstance(max_chars, int):
        raise ValueError("max_chars must be an integer")
    if max_chars < 1 or max_chars > TELEGRAM_MAX_MESSAGE_CHARS:
        raise ValueError(
            f"max_chars must be between 1 and {TELEGRAM_MAX_MESSAGE_CHARS}, got {max_chars}"
        )

    if hard_max_chars is None:
        effective_hard_max = (
            TELEGRAM_MAX_MESSAGE_CHARS
            if max_chars == DEFAULT_MAX_CHUNK_CHARS
            else max_chars
        )
    else:
        if isinstance(hard_max_chars, bool) or not isinstance(hard_max_chars, int):
            raise ValueError("hard_max_chars must be an integer")
        if hard_max_chars < max_chars or hard_max_chars > TELEGRAM_MAX_MESSAGE_CHARS:
            raise ValueError(
                f"hard_max_chars must be between max_chars ({max_chars}) "
                f"and {TELEGRAM_MAX_MESSAGE_CHARS}, got {hard_max_chars}"
            )
        effective_hard_max = hard_max_chars

    normalized = _normalize_digest(digest)
    if not normalized:
        return ()

    if len(normalized) <= max_chars:
        return (
            DeliveryChunk(
                index=0,
                text=normalized,
                job_urls=extract_job_urls(normalized),
            ),
        )

    blocks = [
        block.strip()
        for block in _BLANK_LINE_SPLIT_RE.split(normalized)
        if block.strip()
    ]
    if not blocks:
        return ()

    if len(blocks) == 1:
        raw_chunks: list[str] = []
        _append_block_to_chunks(
            raw_chunks,
            blocks[0],
            target_chars=max_chars,
            hard_max_chars=effective_hard_max,
        )
    else:
        header: str | None = None
        footer: str | None = None
        body_blocks = list(blocks)

        if len(body_blocks) >= 2 and not _has_job_url(body_blocks[0]):
            header = body_blocks.pop(0)
        if len(body_blocks) >= 1 and not _has_job_url(body_blocks[-1]):
            footer = body_blocks.pop()

        raw_chunks = []
        if header is not None:
            _append_block_to_chunks(
                raw_chunks,
                header,
                target_chars=max_chars,
                hard_max_chars=effective_hard_max,
            )

        for card_block in body_blocks:
            _append_block_to_chunks(
                raw_chunks,
                card_block,
                target_chars=max_chars,
                hard_max_chars=effective_hard_max,
            )

        if footer is not None:
            _append_block_to_chunks(
                raw_chunks,
                footer,
                target_chars=max_chars,
                hard_max_chars=effective_hard_max,
            )

    return tuple(
        DeliveryChunk(
            index=idx,
            text=chunk_text,
            job_urls=extract_job_urls(chunk_text),
        )
        for idx, chunk_text in enumerate(raw_chunks)
    )


def build_delivery_record(
    digest: str,
    *,
    channel: DeliveryChannelType,
    selected_urls: Sequence[str] | None = None,
    delivery_id: str | None = None,
    created_at: str | None = None,
    max_chars: int = DEFAULT_MAX_CHUNK_CHARS,
    hard_max_chars: int | None = None,
) -> DeliveryRecord:
    """Create a fresh DeliveryRecord from a rendered digest string.

    Terminal records preserve the exact original digest as a single chunk
    without Telegram splitting or whitespace rewriting. Telegram records are
    split into bounded card-boundary chunks.
    """
    if channel == "terminal":
        if digest.strip():
            chunks: tuple[DeliveryChunk, ...] = (
                DeliveryChunk(
                    index=0,
                    text=digest,
                    job_urls=extract_job_urls(digest),
                ),
            )
        else:
            chunks = ()
        digest_hash = compute_digest_hash(digest, preserve_exact=True)
    elif channel == "telegram":
        chunks = split_digest(
            digest,
            max_chars=max_chars,
            hard_max_chars=hard_max_chars,
        )
        digest_hash = compute_digest_hash(digest, preserve_exact=False)
    else:
        raise ValueError(f"unsupported delivery channel: {channel!r}")

    if selected_urls is None:
        inferred_urls: list[str] = []
        seen: set[str] = set()
        for chunk in chunks:
            for url in chunk.job_urls:
                if url not in seen:
                    seen.add(url)
                    inferred_urls.append(url)
        resolved_urls = tuple(inferred_urls)
    else:
        resolved_urls = tuple(
            dict.fromkeys(url.strip() for url in selected_urls if url.strip())
        )

    if not chunks and resolved_urls:
        raise ValueError(
            "cannot build a zero-chunk delivery record with non-empty selected_urls"
        )

    timestamp = created_at or datetime.now(timezone.utc).isoformat()
    resolved_id = delivery_id or f"del-{uuid4().hex[:12]}"

    return DeliveryRecord(
        delivery_id=resolved_id,
        created_at=timestamp,
        channel=channel,
        digest_hash=digest_hash,
        selected_urls=resolved_urls,
        chunks=chunks,
        status="pending" if chunks else "delivered",
    )
