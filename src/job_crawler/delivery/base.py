"""Protocol for digest delivery channels (terminal, Telegram)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from job_crawler.models.delivery import DeliveryChannelType, DeliveryRecord, DeliveryResult


@runtime_checkable
class DeliveryChannel(Protocol):
    """Protocol implemented by concrete digest delivery channels."""

    channel_name: DeliveryChannelType

    def deliver(self, record: DeliveryRecord) -> DeliveryResult: ...
