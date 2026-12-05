"""Delivery chunk, persistent delivery record, and delivery result models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DeliveryChannelType = Literal["terminal", "telegram"]
ChunkStatus = Literal["pending", "sent", "failed"]
DeliveryStatus = Literal["pending", "partially_sent", "delivered", "failed"]


class DeliveryChunk(BaseModel):
    """Single bounded message chunk belonging to a digest delivery."""

    model_config = ConfigDict(frozen=True)

    index: int = Field(ge=0)
    text: str
    job_urls: tuple[str, ...] = ()
    status: ChunkStatus = "pending"
    attempts: int = Field(default=0, ge=0)
    sent_at: str | None = None
    telegram_message_id: int | None = None
    last_error: str | None = None


class DeliveryRecord(BaseModel):
    """Persistent chunk-level state for one digest delivery."""

    model_config = ConfigDict(frozen=True)

    delivery_id: str
    created_at: str
    channel: DeliveryChannelType
    digest_hash: str
    selected_urls: tuple[str, ...] = ()
    chunks: tuple[DeliveryChunk, ...] = ()
    status: DeliveryStatus = "pending"


class DeliveryResult(BaseModel):
    """Outcome summary returned by a delivery channel."""

    model_config = ConfigDict(frozen=True)

    record: DeliveryRecord
    delivered: bool
    sent_chunks: int = Field(default=0, ge=0)
    failed_chunks: int = Field(default=0, ge=0)
    total_chunks: int = Field(default=0, ge=0)
    error: str | None = None
