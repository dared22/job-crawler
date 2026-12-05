"""Atomic chunk-level delivery store, partial-send recovery, and ledger promotion."""

from __future__ import annotations

import fcntl
import hashlib
import inspect
import json
import os
import tempfile
import threading
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from job_crawler.delivery.base import (
    DeliveryChannel,
    build_delivery_result,
    compute_record_status,
)
from job_crawler.delivery.splitter import DEFAULT_MAX_CHUNK_CHARS, build_delivery_record
from job_crawler.models.delivery import (
    DeliveryChannelType,
    DeliveryChunk,
    DeliveryRecord,
    DeliveryResult,
)
from job_crawler.models.job import LedgerRecord

DELIVERY_STORE_VERSION = 1

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.Lock] = {}


class DeliveryStoreError(ValueError):
    """Raised when deliveries.json or jobs.json cannot be read, validated, or reconciled."""


def _get_thread_lock(lock_path: Path) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(lock_path)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[lock_path] = lock
        return lock


@contextmanager
def _interprocess_lock(lock_path: Path) -> Iterator[None]:
    """Serialize access across threads and processes using a thread lock + flock."""
    parent = lock_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    resolved_lock = parent.resolve() / lock_path.name
    thread_lock = _get_thread_lock(resolved_lock)

    with ExitStack() as stack:
        stack.enter_context(thread_lock)
        fd = os.open(resolved_lock, os.O_CREAT | os.O_RDWR, 0o600)
        stack.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        stack.callback(fcntl.flock, fd, fcntl.LOCK_UN)
        yield


def _fsync_directory(directory: Path) -> None:
    """Sync the containing directory so os.replace directory entries survive crashes."""
    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _atomic_write_json(path: Path, data: Any) -> Path:
    """Atomically persist JSON using a unique temp file + fsync + replace + dir fsync."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    resolved_parent = parent.resolve()
    target_path = resolved_parent / path.name

    rendered = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=resolved_parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None
        _fsync_directory(resolved_parent)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return path


def _format_timestamp(now: datetime | str | None) -> str:
    if now is None:
        return datetime.now(timezone.utc).isoformat()
    if isinstance(now, datetime):
        dt = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    if isinstance(now, str) and now.strip():
        return now.strip()
    raise ValueError("now must be a datetime, non-empty ISO string, or None")


def is_record_fully_delivered(record: DeliveryRecord) -> bool:
    """Return True only when the record is delivered, every chunk is sent,
    and any selected URLs actually have at least one sent chunk."""
    if record.status != "delivered":
        return False
    if record.selected_urls and not record.chunks:
        return False
    return all(chunk.status == "sent" for chunk in record.chunks)


def _validate_record_compatible(existing: DeliveryRecord, incoming: DeliveryRecord) -> None:
    """Ensure a retry/reuse of an existing delivery_id does not conflict with saved identity."""
    if existing.channel != incoming.channel:
        raise DeliveryStoreError(
            f"conflicting channel for delivery_id {existing.delivery_id!r}: "
            f"existing {existing.channel!r} vs incoming {incoming.channel!r}"
        )
    if existing.digest_hash != incoming.digest_hash:
        raise DeliveryStoreError(
            f"conflicting digest_hash for delivery_id {existing.delivery_id!r}"
        )
    if existing.selected_urls != incoming.selected_urls:
        raise DeliveryStoreError(
            f"conflicting selected_urls for delivery_id {existing.delivery_id!r}"
        )
    if tuple(c.text for c in existing.chunks) != tuple(c.text for c in incoming.chunks):
        raise DeliveryStoreError(
            f"conflicting chunk content for delivery_id {existing.delivery_id!r}"
        )


def _merge_monotone_record(
    existing: DeliveryRecord,
    incoming: DeliveryRecord,
) -> DeliveryRecord:
    """Merge an incoming update onto an existing record without ever downgrading sent chunks."""
    _validate_record_compatible(existing, incoming)
    merged_chunks: list[DeliveryChunk] = []
    for old_chunk, new_chunk in zip(existing.chunks, incoming.chunks, strict=True):
        if old_chunk.status == "sent":
            merged_chunks.append(old_chunk)
        elif new_chunk.status == "sent":
            merged_chunks.append(new_chunk)
        elif new_chunk.attempts >= old_chunk.attempts:
            merged_chunks.append(new_chunk)
        else:
            merged_chunks.append(old_chunk)

    merged_tuple = tuple(merged_chunks)
    return incoming.model_copy(
        update={
            "chunks": merged_tuple,
            "status": compute_record_status(merged_tuple),
        }
    )


def promote_delivered_urls(
    ledger_path: Path,
    selected_urls: Sequence[str],
    now: datetime | str | None = None,
    *,
    record: DeliveryRecord | None = None,
    require_exists: bool = False,
) -> tuple[str, ...]:
    """Atomically promote matching jobs in jobs.json from pending_delivery to reported.

    When `record` is supplied, promotion happens ONLY if every chunk in `record`
    has reached status == "sent", `record.status == "delivered"`, and any
    selected URLs have at least one sent chunk.
    """
    if record is not None and not is_record_fully_delivered(record):
        return ()

    target_urls = {
        url.strip()
        for url in selected_urls
        if isinstance(url, str) and url.strip()
    }
    if not target_urls:
        return ()

    path = Path(ledger_path)
    if not path.exists():
        if require_exists:
            raise FileNotFoundError(f"ledger not found at {path}")
        return ()

    lock_path = path.parent / f".{path.name}.lock"
    with _interprocess_lock(lock_path):
        if not path.exists():
            if require_exists:
                raise FileNotFoundError(f"ledger not found at {path}")
            return ()
        try:
            raw_text = path.read_text(encoding="utf-8")
            data = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DeliveryStoreError(f"failed to load ledger at {path}: {exc}") from exc

        if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
            raise DeliveryStoreError(
                f"ledger at {path} must be a JSON object with a 'jobs' mapping"
            )

        timestamp = _format_timestamp(now)
        jobs = data["jobs"]
        for key, entry in jobs.items():
            if not isinstance(entry, dict):
                raise DeliveryStoreError(
                    f"ledger at {path} has non-object record for {key!r}"
                )
            try:
                LedgerRecord.model_validate(entry)
            except ValidationError as exc:
                raise DeliveryStoreError(
                    f"ledger at {path} has invalid record for {key!r}: {exc}"
                ) from exc

        promoted: list[str] = []

        for key, entry in jobs.items():
            if not isinstance(entry, dict):
                continue
            if entry.get("status") != "pending_delivery":
                continue

            candidate_urls = {str(key).strip()}
            entry_url = entry.get("url")
            if isinstance(entry_url, str) and entry_url.strip():
                candidate_urls.add(entry_url.strip())
            alt_urls = entry.get("alternate_urls")
            if isinstance(alt_urls, (list, tuple)):
                for alt in alt_urls:
                    if isinstance(alt, str) and alt.strip():
                        candidate_urls.add(alt.strip())

            if candidate_urls & target_urls:
                entry["status"] = "reported"
                entry["reported_at"] = timestamp
                promoted.append(str(key))

        if promoted:
            _atomic_write_json(path, data)
        else:
            # Ensure a prior replacement whose directory sync failed is durable before
            # callers clear pending promotion markers.
            _fsync_directory(path.parent.resolve())
        return tuple(promoted)


def promote_record_urls(
    ledger_path: Path,
    record: DeliveryRecord,
    now: datetime | str | None = None,
    *,
    require_exists: bool = False,
) -> tuple[str, ...]:
    """Promote record.selected_urls in jobs.json only if all chunks are sent."""
    return promote_delivered_urls(
        ledger_path,
        record.selected_urls,
        now=now,
        record=record,
        require_exists=require_exists,
    )


def _channel_accepts_record_callback(channel: DeliveryChannel) -> bool:
    try:
        sig = inspect.signature(channel.deliver)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.name == "on_record_update":
            return True
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


class DeliveryStore:
    """Atomic, flock-serialized JSON store for DeliveryRecord chunk state and recovery."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    @property
    def _store_lock_path(self) -> Path:
        return self.path.parent / f".{self.path.name}.lock"

    def _delivery_lock_path(self, delivery_id: str) -> Path:
        digest = hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()[:16]
        return self.path.parent / f".{self.path.name}.delivery-{digest}.lock"

    def _read_state_unlocked(self) -> tuple[list[DeliveryRecord], list[str], list[str]]:
        if not self.path.exists():
            return [], [], []
        try:
            raw_text = self.path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DeliveryStoreError(
                f"failed to load delivery store at {self.path}: {exc}"
            ) from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("deliveries"), list):
            raise DeliveryStoreError(
                f"delivery store at {self.path} must be a JSON object with a 'deliveries' list"
            )
        version = payload.get("version", DELIVERY_STORE_VERSION)
        if isinstance(version, bool) or version != DELIVERY_STORE_VERSION:
            raise DeliveryStoreError(
                f"unsupported delivery store version {version!r} in {self.path}"
            )

        records: list[DeliveryRecord] = []
        for idx, item in enumerate(payload["deliveries"]):
            try:
                records.append(DeliveryRecord.model_validate(item))
            except Exception as exc:
                raise DeliveryStoreError(
                    f"invalid delivery record at index {idx} in {self.path}: {exc}"
                ) from exc

        raw_pending_promos = payload.get("pending_promotions", [])
        if not isinstance(raw_pending_promos, list) or not all(
            isinstance(item, str) for item in raw_pending_promos
        ):
            raise DeliveryStoreError(
                f"invalid pending_promotions field in {self.path}"
            )
        raw_completed_promos = payload.get("completed_promotions", [])
        if not isinstance(raw_completed_promos, list) or not all(
            isinstance(item, str) for item in raw_completed_promos
        ):
            raise DeliveryStoreError(
                f"invalid completed_promotions field in {self.path}"
            )
        existing_ids = {rec.delivery_id for rec in records}
        pending_promotions = list(
            dict.fromkeys(pid for pid in raw_pending_promos if pid in existing_ids)
        )
        completed_promotions = list(
            dict.fromkeys(
                pid
                for pid in raw_completed_promos
                if pid in existing_ids and pid not in pending_promotions
            )
        )
        return records, pending_promotions, completed_promotions

    def _write_state_unlocked(
        self,
        records: Sequence[DeliveryRecord],
        pending_promotions: Sequence[str],
        completed_promotions: Sequence[str] = (),
    ) -> Path:
        existing_ids = {rec.delivery_id for rec in records}
        clean_promos = list(
            dict.fromkeys(pid for pid in pending_promotions if pid in existing_ids)
        )
        clean_completed = list(
            dict.fromkeys(
                pid
                for pid in completed_promotions
                if pid in existing_ids and pid not in clean_promos
            )
        )
        payload: dict[str, Any] = {
            "version": DELIVERY_STORE_VERSION,
            "deliveries": [record.model_dump(mode="json") for record in records],
        }
        if clean_promos:
            payload["pending_promotions"] = clean_promos
        if clean_completed:
            payload["completed_promotions"] = clean_completed
        return _atomic_write_json(self.path, payload)

    def load_all(self) -> tuple[DeliveryRecord, ...]:
        """Load all persisted DeliveryRecord entries from deliveries.json."""
        if not self.path.exists():
            return ()
        with _interprocess_lock(self._store_lock_path):
            records, _, _ = self._read_state_unlocked()
            return tuple(records)

    def save_all(self, records: Sequence[DeliveryRecord]) -> Path:
        """Atomically persist all DeliveryRecord entries to deliveries.json under lock."""
        with _interprocess_lock(self._store_lock_path):
            _, pending_promotions, completed_promotions = (
                self._read_state_unlocked() if self.path.exists() else ([], [], [])
            )
            return self._write_state_unlocked(records, pending_promotions, completed_promotions)

    def get(self, delivery_id: str) -> DeliveryRecord | None:
        """Return a DeliveryRecord by delivery_id, or None if not found."""
        for record in self.load_all():
            if record.delivery_id == delivery_id:
                return record
        return None

    def latest(
        self,
        *,
        channel: DeliveryChannelType | None = None,
    ) -> DeliveryRecord | None:
        """Return the most recently appended DeliveryRecord, optionally filtered by channel."""
        records = self.load_all()
        for record in reversed(records):
            if channel is None or record.channel == channel:
                return record
        return None

    def list_pending(
        self,
        *,
        channel: DeliveryChannelType | None = None,
    ) -> tuple[DeliveryRecord, ...]:
        """Return all unfinished records (unsent chunks OR pending ledger promotion)."""
        if not self.path.exists():
            return ()
        with _interprocess_lock(self._store_lock_path):
            records, pending_promotions, _ = self._read_state_unlocked()
            promo_set = set(pending_promotions)
            return tuple(
                record
                for record in records
                if (
                    not is_record_fully_delivered(record)
                    or record.delivery_id in promo_set
                )
                and (channel is None or record.channel == channel)
            )

    def _upsert_unlocked(
        self,
        record: DeliveryRecord,
        *,
        mark_pending_promotion: bool = False,
        clear_pending_promotion: bool = False,
    ) -> DeliveryRecord:
        records, pending_promotions, completed_promotions = self._read_state_unlocked()
        stored = record
        for idx, existing in enumerate(records):
            if existing.delivery_id == record.delivery_id:
                stored = _merge_monotone_record(existing, record)
                records[idx] = stored
                break
        else:
            records.append(stored)

        if mark_pending_promotion and stored.delivery_id not in pending_promotions:
            pending_promotions.append(stored.delivery_id)
            completed_promotions = [
                pid for pid in completed_promotions if pid != stored.delivery_id
            ]
        if clear_pending_promotion:
            pending_promotions = [
                pid for pid in pending_promotions if pid != stored.delivery_id
            ]
            if stored.delivery_id not in completed_promotions:
                completed_promotions.append(stored.delivery_id)
        self._write_state_unlocked(records, pending_promotions, completed_promotions)
        return stored

    def upsert(self, record: DeliveryRecord) -> DeliveryRecord:
        """Atomically insert or monotonically update a DeliveryRecord under lock.

        Never downgrades already-sent chunks and rejects conflicting identity data
        for an existing delivery_id.
        """
        with _interprocess_lock(self._delivery_lock_path(record.delivery_id)):
            with _interprocess_lock(self._store_lock_path):
                return self._upsert_unlocked(record)

    def _clear_pending_promotion(self, delivery_id: str) -> None:
        with _interprocess_lock(self._store_lock_path):
            records, pending_promotions, completed_promotions = self._read_state_unlocked()
            remaining = [pid for pid in pending_promotions if pid != delivery_id]
            if delivery_id not in completed_promotions:
                completed_promotions.append(delivery_id)
            self._write_state_unlocked(records, remaining, completed_promotions)

    def create_record(
        self,
        digest: str,
        *,
        channel: DeliveryChannelType,
        selected_urls: Sequence[str] | None = None,
        delivery_id: str | None = None,
        created_at: str | None = None,
        max_chars: int = DEFAULT_MAX_CHUNK_CHARS,
        hard_max_chars: int | None = None,
    ) -> DeliveryRecord:
        """Build a DeliveryRecord and insert-or-reconcile it atomically under lock.

        If a compatible record with the same delivery_id already exists, returns
        the persisted record intact (preserving sent chunk progress). Raises
        DeliveryStoreError if an existing delivery_id has conflicting content.
        """
        record = build_delivery_record(
            digest,
            channel=channel,
            selected_urls=selected_urls,
            delivery_id=delivery_id,
            created_at=created_at,
            max_chars=max_chars,
            hard_max_chars=hard_max_chars,
        )
        with _interprocess_lock(self._delivery_lock_path(record.delivery_id)):
            with _interprocess_lock(self._store_lock_path):
                records, pending_promotions, completed_promotions = self._read_state_unlocked()
                for existing in records:
                    if existing.delivery_id == record.delivery_id:
                        _validate_record_compatible(existing, record)
                        return existing
                records.append(record)
                self._write_state_unlocked(records, pending_promotions, completed_promotions)
                return record

    def _promote_and_clear_if_durable(
        self,
        ledger_path: Path,
        record: DeliveryRecord,
        now: datetime | str | None,
    ) -> None:
        """Promote ledger URLs and clear pending_promotions only after durable ledger update."""
        if not record.selected_urls:
            self._clear_pending_promotion(record.delivery_id)
            return
        try:
            promote_record_urls(
                ledger_path,
                record,
                now=now,
                require_exists=True,
            )
        except FileNotFoundError:
            # Requested ledger does not exist yet: retain pending_promotions so bulk retry
            # can promote once the ledger is restored (with zero Telegram re-sends).
            return
        self._clear_pending_promotion(record.delivery_id)

    def deliver_record(
        self,
        record: DeliveryRecord,
        channel: DeliveryChannel,
        *,
        ledger_path: Path | None = None,
        now: datetime | str | None = None,
        on_record_update: Any = None,
    ) -> DeliveryResult:
        """Deliver or resume a DeliveryRecord safely under per-delivery & store locks.

        - Never resets already-sent chunks if called with a stale snapshot of an existing ID.
        - Rejects conflicting channel, digest_hash, selected_urls, or chunks for an existing ID.
        - Persists chunk progress immediately after every chunk send attempt, then invokes
          any caller-supplied `on_record_update` callback.
        - Tracks pending ledger promotion durably so missing-ledger or failed-promotion
          cases recover cleanly on retry_pending with zero Telegram/terminal re-sends.
        """
        if record.channel != channel.channel_name:
            raise ValueError(
                f"channel mismatch: record targets {record.channel!r}, "
                f"got channel {channel.channel_name!r}"
            )
        if record.selected_urls and not record.chunks:
            raise DeliveryStoreError(
                f"cannot deliver zero-chunk record {record.delivery_id!r} with selected_urls"
            )

        with _interprocess_lock(self._delivery_lock_path(record.delivery_id)):
            with _interprocess_lock(self._store_lock_path):
                records, pending_promotions, completed_promotions = self._read_state_unlocked()
                existing = next(
                    (rec for rec in records if rec.delivery_id == record.delivery_id),
                    None,
                )
                if existing is not None:
                    _validate_record_compatible(existing, record)
                    current = existing
                    already_cleared_delivered = (
                        is_record_fully_delivered(existing)
                        and existing.delivery_id in completed_promotions
                    )
                else:
                    records.append(record)
                    self._write_state_unlocked(records, pending_promotions, completed_promotions)
                    current = record
                    already_cleared_delivered = False

            if current.selected_urls and not current.chunks:
                raise DeliveryStoreError(
                    f"cannot deliver zero-chunk record {current.delivery_id!r} with selected_urls"
                )

            if already_cleared_delivered:
                return build_delivery_result(current)

            needs_ledger_tracking = ledger_path is not None and bool(current.selected_urls)

            # If all chunks are already sent, NEVER re-send; just normalize & complete promotion.
            if all(chunk.status == "sent" for chunk in current.chunks):
                expected_status = compute_record_status(current.chunks)
                if current.status != expected_status:
                    current = current.model_copy(update={"status": expected_status})
                    with _interprocess_lock(self._store_lock_path):
                        current = self._upsert_unlocked(
                            current,
                            mark_pending_promotion=(
                                needs_ledger_tracking
                                and is_record_fully_delivered(current)
                            ),
                        )
                    if on_record_update is not None:
                        on_record_update(current)
                elif needs_ledger_tracking and is_record_fully_delivered(current):
                    with _interprocess_lock(self._store_lock_path):
                        current = self._upsert_unlocked(
                            current, mark_pending_promotion=True
                        )

                if ledger_path is not None and is_record_fully_delivered(current):
                    self._promote_and_clear_if_durable(ledger_path, current, now)
                return build_delivery_result(current)

            last_persisted: DeliveryRecord = current
            last_marked_promo = False

            def on_update(updated: DeliveryRecord) -> None:
                nonlocal last_persisted, last_marked_promo
                mark_promo = (
                    needs_ledger_tracking and is_record_fully_delivered(updated)
                )
                with _interprocess_lock(self._store_lock_path):
                    persisted = self._upsert_unlocked(
                        updated, mark_pending_promotion=mark_promo
                    )
                last_persisted = persisted
                last_marked_promo = mark_promo
                if on_record_update is not None:
                    on_record_update(persisted)

            direct_send = getattr(channel, "_deliver_direct", None)
            if callable(direct_send):
                result = direct_send(current, on_record_update=on_update)
            elif _channel_accepts_record_callback(channel):
                result = channel.deliver(current, on_record_update=on_update)  # type: ignore[call-arg]
            else:
                result = channel.deliver(current)

            final_record = result.record
            fully_delivered = result.delivered and is_record_fully_delivered(final_record)
            should_mark_promo = needs_ledger_tracking and fully_delivered
            if final_record != last_persisted or (
                should_mark_promo and not last_marked_promo
            ):
                with _interprocess_lock(self._store_lock_path):
                    final_record = self._upsert_unlocked(
                        final_record,
                        mark_pending_promotion=should_mark_promo,
                    )
                if on_record_update is not None and final_record != last_persisted:
                    on_record_update(final_record)

            if ledger_path is not None and fully_delivered:
                self._promote_and_clear_if_durable(ledger_path, final_record, now)

            if final_record != result.record:
                return build_delivery_result(final_record, error=result.error)
            return result

    def retry_pending(
        self,
        channel: DeliveryChannel,
        *,
        delivery_id: str | None = None,
        ledger_path: Path | None = None,
        now: datetime | str | None = None,
    ) -> tuple[DeliveryResult, ...]:
        """Retry one specific delivery or all unfinished deliveries for `channel`.

        Includes records with unsent chunks as well as delivered records whose
        ledger promotion previously failed or targeted a missing ledger.
        """
        if delivery_id is not None:
            target = self.get(delivery_id)
            if target is None:
                raise KeyError(f"delivery record not found: {delivery_id}")
            return (
                self.deliver_record(
                    target,
                    channel,
                    ledger_path=ledger_path,
                    now=now,
                ),
            )

        pending_records = self.list_pending(channel=channel.channel_name)
        return tuple(
            self.deliver_record(
                record,
                channel,
                ledger_path=ledger_path,
                now=now,
            )
            for record in pending_records
        )
