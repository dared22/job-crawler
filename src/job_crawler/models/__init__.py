"""Shared frozen Pydantic data contracts for job-crawler v1."""

from __future__ import annotations

from job_crawler.models.delivery import (
    ChunkStatus,
    DeliveryChannelType,
    DeliveryChunk,
    DeliveryRecord,
    DeliveryResult,
    DeliveryStatus,
)
from job_crawler.models.job import (
    DigestArtifact,
    LedgerRecord,
    LedgerStatus,
    SelectedJob,
    VerifiedCandidate,
)
from job_crawler.models.llm import (
    CVAnalysisResult,
    LLMClient,
    PostingEvidence,
    SuggestedTrack,
)
from job_crawler.models.profile import (
    CandidateInfo,
    CandidateProfile,
    CoverageConfig,
    CrossBonus,
    DeliveryConfig,
    EmployerTarget,
    GeographyConfig,
    HardGatesConfig,
    LimitsConfig,
    SkillSignal,
    TrackConfig,
    normalize_country_code,
)
from job_crawler.models.source import (
    ATSBoardsConfig,
    BindeleddetSourceConfig,
    BoardTarget,
    BraveSearchConfig,
    LinkedInStagingConfig,
    RawLead,
    SourceAttempt,
    SourcesConfig,
    SourceStatus,
)

__all__ = [
    "ATSBoardsConfig",
    "BindeleddetSourceConfig",
    "BoardTarget",
    "BraveSearchConfig",
    "CVAnalysisResult",
    "CandidateInfo",
    "CandidateProfile",
    "ChunkStatus",
    "CoverageConfig",
    "CrossBonus",
    "DeliveryChannelType",
    "DeliveryChunk",
    "DeliveryConfig",
    "DeliveryRecord",
    "DeliveryResult",
    "DeliveryStatus",
    "DigestArtifact",
    "EmployerTarget",
    "GeographyConfig",
    "HardGatesConfig",
    "LLMClient",
    "LedgerRecord",
    "LedgerStatus",
    "LimitsConfig",
    "LinkedInStagingConfig",
    "PostingEvidence",
    "RawLead",
    "SelectedJob",
    "SkillSignal",
    "SourceAttempt",
    "SourceStatus",
    "SourcesConfig",
    "SuggestedTrack",
    "TrackConfig",
    "VerifiedCandidate",
    "normalize_country_code",
]
