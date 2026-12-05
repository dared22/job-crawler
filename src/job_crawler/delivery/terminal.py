"""Terminal delivery channel writing plain Unicode digests or via render callback."""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, TextIO

from job_crawler.delivery.base import (
    RecordUpdateCallback,
    build_delivery_result,
    compute_record_status,
)
from job_crawler.models.delivery import (
    DeliveryChannelType,
    DeliveryRecord,
    DeliveryResult,
)

if TYPE_CHECKING:
    from job_crawler.delivery.store import DeliveryStore

RenderCallback = Callable[[str], None]


class TerminalDeliveryChannel:
    """DeliveryChannel rendering digests cleanly to stdout/stream or a custom callback."""

    channel_name: DeliveryChannelType = "terminal"

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        render_fn: RenderCallback | None = None,
        now_fn: Callable[[], datetime] | None = None,
        store: DeliveryStore | None = None,
    ) -> None:
        self._stream = stream
        self._render_fn = render_fn
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._store = store

    def _now_iso(self) -> str:
        dt = self._now_fn()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()

    def deliver(
        self,
        record: DeliveryRecord,
        *,
        on_record_update: RecordUpdateCallback | None = None,
    ) -> DeliveryResult:
        """Write unsent chunks to the terminal stream or callback, routing through self._store if set."""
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
        """Inner terminal delivery loop invoked directly or by DeliveryStore under lock."""
        def persist(updated: DeliveryRecord) -> None:
            if on_record_update is not None:
                on_record_update(updated)

        chunks_list = list(record.chunks)
        current_record = record

        unsent_indices = [
            idx for idx, chunk in enumerate(chunks_list) if chunk.status != "sent"
        ]
        if not unsent_indices:
            if current_record.status != "delivered":
                current_record = current_record.model_copy(update={"status": "delivered"})
                persist(current_record)
            return build_delivery_result(current_record)

        if self._render_fn is not None:
            combined_text = (
                chunks_list[unsent_indices[0]].text
                if len(unsent_indices) == 1
                else "\n\n".join(chunks_list[idx].text for idx in unsent_indices)
            )
            try:
                self._render_fn(combined_text)
            except Exception as exc:
                error_text = str(exc) or exc.__class__.__name__
                first_idx = unsent_indices[0]
                chunks_list[first_idx] = chunks_list[first_idx].model_copy(
                    update={
                        "status": "failed",
                        "attempts": chunks_list[first_idx].attempts + 1,
                        "last_error": error_text,
                    }
                )
                current_record = current_record.model_copy(
                    update={
                        "chunks": tuple(chunks_list),
                        "status": compute_record_status(chunks_list),
                    }
                )
                persist(current_record)
                return build_delivery_result(current_record, error=error_text)

            timestamp = self._now_iso()
            for idx in unsent_indices:
                chunks_list[idx] = chunks_list[idx].model_copy(
                    update={
                        "status": "sent",
                        "attempts": chunks_list[idx].attempts + 1,
                        "sent_at": timestamp,
                        "last_error": None,
                    }
                )
            current_record = current_record.model_copy(
                update={
                    "chunks": tuple(chunks_list),
                    "status": compute_record_status(chunks_list),
                }
            )
            persist(current_record)
            return build_delivery_result(current_record)

        output_stream = self._stream if self._stream is not None else sys.stdout
        last_unsent_idx = unsent_indices[-1]
        for idx in unsent_indices:
            chunk = chunks_list[idx]
            payload_text = (
                chunk.text if idx == last_unsent_idx else (chunk.text + "\n\n")
            )
            try:
                output_stream.write(payload_text)
                if hasattr(output_stream, "flush"):
                    output_stream.flush()
            except Exception as exc:
                error_text = str(exc) or exc.__class__.__name__
                chunks_list[idx] = chunk.model_copy(
                    update={
                        "status": "failed",
                        "attempts": chunk.attempts + 1,
                        "last_error": error_text,
                    }
                )
                current_record = current_record.model_copy(
                    update={
                        "chunks": tuple(chunks_list),
                        "status": compute_record_status(chunks_list),
                    }
                )
                persist(current_record)
                return build_delivery_result(current_record, error=error_text)

            chunks_list[idx] = chunk.model_copy(
                update={
                    "status": "sent",
                    "attempts": chunk.attempts + 1,
                    "sent_at": self._now_iso(),
                    "last_error": None,
                }
            )
            current_record = current_record.model_copy(
                update={
                    "chunks": tuple(chunks_list),
                    "status": compute_record_status(chunks_list),
                }
            )
            persist(current_record)

        return build_delivery_result(current_record)
