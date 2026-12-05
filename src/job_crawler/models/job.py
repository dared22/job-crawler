"""Verified job candidate, ledger record, and digest artifact models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from job_crawler.models.profile import normalize_country_code
from job_crawler.models.source import SourceAttempt

LedgerStatus = Literal[
    "reported",
    "pending_delivery",
    "eligible_unreported",
    "rejected",
    "legacy_seen",
]


class VerifiedCandidate(BaseModel):
    """Structured job candidate compatible with the deterministic pipeline."""

    model_config = ConfigDict(frozen=True)

    title: str
    company: str = ""
    location: str = ""
    country: str = "EU"
    url: str
    alternate_urls: tuple[str, ...] = ()
    source: str | None = None
    description: str = ""
    requirements: str = ""
    skills: tuple[str, ...] | None = None
    lane: str | None = None
    seniority: str | None = None
    posted_at: str | None = None
    deadline: str | None = None
    rolling: bool | None = None
    open: bool | None = True
    phd_required: bool | None = None
    security_clearance: bool | None = None
    years_required: float | None = None
    language_requirement: str | None = None
    work_authorization: str | None = None
    why: str | None = None
    fit_reason: str | None = None
    employer_tier: str | None = None
    employer_evidence: str | None = None
    employer_evidence_url: str | None = None
    compensation: str | None = None
    compensation_basis: Literal["employer_disclosed", "estimate"] | None = None
    compensation_source_url: str | None = None
    evidence_verified: bool = False
    manual_score_adjustment: int = 0
    pure_frontend: bool | None = None
    nontechnical_pm: bool | None = None
    ml_quant: bool | None = None
    score: int | None = None
    signals: tuple[str, ...] = ()
    status: LedgerStatus | None = None
    rejection_reason: str | None = None
    content_hash: str | None = None
    source_content_hash: str | None = None

    @field_validator("country")
    @classmethod
    def _validate_country(cls, value: str) -> str:
        return normalize_country_code(value, strict=True)


class SelectedJob(BaseModel):
    """Immutable snapshot of a selected job included in a rendered digest."""

    model_config = ConfigDict(frozen=True)

    title: str
    company: str = ""
    location: str = ""
    country: str = "EU"
    url: str
    alternate_urls: tuple[str, ...] = ()
    lane: str
    seniority: str = "junior"
    score: int
    signals: tuple[str, ...] = ()
    why: str | None = None
    posted_at: str | None = None
    deadline: str | None = None
    rolling: bool | None = None
    work_authorization: str | None = None
    language_requirement: str | None = None
    compensation: str | None = None
    compensation_basis: Literal["employer_disclosed", "estimate"] | None = None
    compensation_source_url: str | None = None
    source: str | None = None
    ml_quant: bool | None = None

    @field_validator("country")
    @classmethod
    def _validate_country(cls, value: str) -> str:
        return normalize_country_code(value, strict=True)


class LedgerRecord(BaseModel):
    """Single entry stored in the v2 jobs.json ledger."""

    model_config = ConfigDict(frozen=True)

    url: str
    alternate_urls: tuple[str, ...] = ()
    title: str = ""
    company: str = ""
    country: str | None = None
    lane: str | None = None
    score: int | None = None
    status: LedgerStatus
    rejection_reason: str | None = None
    content_hash: str | None = None
    source_content_hash: str | None = None
    first_seen: str | None = None
    last_seen: str | None = None
    reported_at: str | None = None

    @field_validator("country")
    @classmethod
    def _validate_country(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_country_code(value, strict=True)


class DigestArtifact(BaseModel):
    """Rendered digest along with selection metadata and coverage warnings."""

    model_config = ConfigDict(frozen=True)

    generated_at: str
    message: str
    selected_urls: tuple[str, ...] = ()
    selected_jobs: tuple[SelectedJob, ...] = ()
    sources: tuple[SourceAttempt, ...] = ()
    coverage_warnings: tuple[str, ...] = ()
    digest_hash: str = ""
