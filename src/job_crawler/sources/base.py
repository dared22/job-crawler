"""Protocols for discovery source adapters and search providers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from job_crawler.models.profile import CandidateProfile
from job_crawler.models.source import RawLead, SourceAttempt


class SearchHit(BaseModel):
    """Single web search result returned by a SearchProvider."""

    model_config = ConfigDict(frozen=True)

    title: str
    url: str
    snippet: str = ""
    published_at: str | None = None


@runtime_checkable
class SearchProvider(Protocol):
    """Protocol for bounded web search discovery backends (e.g. Brave Search)."""

    def search(self, query: str, count: int = 10) -> list[SearchHit]: ...


@runtime_checkable
class SourceAdapter(Protocol):
    """Protocol for failure-isolated job discovery source adapters."""

    source_id: str

    def fetch(
        self,
        profile: CandidateProfile,
    ) -> tuple[list[RawLead], list[SourceAttempt]]: ...
