"""Protocol and shared helpers for digest delivery channels (terminal, Telegram)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable

from job_crawler.models.delivery import (
    DeliveryChannelType,
    DeliveryChunk,
    DeliveryRecord,
    DeliveryResult,
    DeliveryStatus,
)

RecordUpdateCallback = Callable[[DeliveryRecord], None]


def compute_record_status(chunks: Sequence[DeliveryChunk]) -> DeliveryStatus:
    """Derive the overall DeliveryRecord status from its chunk states."""
    if not chunks:
        return "delivered"
    sent_count = sum(1 for chunk in chunks if chunk.status == "sent")
    if sent_count == len(chunks):
        return "delivered"
    if sent_count > 0:
        return "partially_sent"
    if any(chunk.status == "failed" for chunk in chunks):
        return "failed"
    return "pending"


def build_delivery_result(
    record: DeliveryRecord,
    *,
    error: str | None = None,
) -> DeliveryResult:
    """Construct a DeliveryResult summarizing chunk counts for a DeliveryRecord."""
    total_chunks = len(record.chunks)
    sent_chunks = sum(1 for chunk in record.chunks if chunk.status == "sent")
    failed_chunks = sum(1 for chunk in record.chunks if chunk.status == "failed")
    delivered = record.status == "delivered" and sent_chunks == total_chunks
    return DeliveryResult(
        record=record,
        delivered=delivered,
        sent_chunks=sent_chunks,
        failed_chunks=failed_chunks,
        total_chunks=total_chunks,
        error=error,
    )


@runtime_checkable
class DeliveryChannel(Protocol):
    """Protocol implemented by concrete digest delivery channels."""

    channel_name: DeliveryChannelType

    def deliver(self, record: DeliveryRecord) -> DeliveryResult: ...
