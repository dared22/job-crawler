"""LLM client protocol and structured LLM output schemas."""

from __future__ import annotations

from typing import Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from job_crawler.models.profile import SkillSignal

T = TypeVar("T", bound=BaseModel)


class SuggestedTrack(BaseModel):
    """Career track proposed by the LLM during CV onboarding."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    icon: str = "🎯"
    description: str = ""
    base_points: int = Field(default=24, ge=0, le=100)
    title_keywords: tuple[str, ...] = ()
    body_keywords: tuple[str, ...] = ()
    search_queries: tuple[str, ...] = ()
    require_priority_employer: bool = False


class CVAnalysisResult(BaseModel):
    """Structured CV analysis returned by the LLM during onboarding."""

    model_config = ConfigDict(frozen=True)

    candidate_name: str | None = None
    summary: str = ""
    graduation_year: int | None = None
    inferred_skills: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    suggested_seniority: tuple[str, ...] = ()
    suggested_tracks: tuple[SuggestedTrack, ...] = ()
    suggested_skill_signals: tuple[SkillSignal, ...] = ()


class PostingEvidence(BaseModel):
    """Structured factual evidence extracted from a single verified job posting."""

    model_config = ConfigDict(frozen=True)

    open: bool | None = None
    deadline: str | None = None
    rolling: bool | None = None
    phd_required: bool | None = None
    security_clearance: bool | None = None
    years_required: float | None = None
    seniority: str | None = None
    lane: str | None = None
    skills: tuple[str, ...] | None = None
    language_requirement: str | None = None
    work_authorization: str | None = None
    compensation: str | None = None
    compensation_basis: Literal["employer_disclosed", "estimate"] | None = None
    why: str | None = None


@runtime_checkable
class LLMClient(Protocol):
    """Provider-agnostic interface for structured JSON completions."""

    @property
    def model(self) -> str: ...

    @property
    def base_url(self) -> str | None: ...

    def complete_json(
        self,
        system: str,
        user: str,
        response_model: type[T],
    ) -> T: ...
