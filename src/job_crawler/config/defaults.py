"""Legacy OpenClaw defaults and starter source configurations."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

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
)
from job_crawler.models.source import (
    ATSBoardsConfig,
    BindeleddetSourceConfig,
    BoardTarget,
    BraveSearchConfig,
    FinnSourceConfig,
    LinkedInStagingConfig,
    SourcesConfig,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def load_default_employer_targets(path: Path | None = None) -> list[EmployerTarget]:
    """Load default priority employer targets from disk or bundled package data."""
    if path is not None:
        raw = json.loads(path.read_text(encoding="utf-8"))
    elif (REPO_ROOT / "employer_targets.json").exists():
        raw = json.loads((REPO_ROOT / "employer_targets.json").read_text(encoding="utf-8"))
    else:
        data_file = resources.files("job_crawler.config.data").joinpath(
            "employer_targets.json"
        )
        raw = json.loads(data_file.read_text(encoding="utf-8"))

    employers = raw.get("employers", []) if isinstance(raw, dict) else []
    return [EmployerTarget.model_validate(item) for item in employers]


def legacy_default_profile(
    employer_targets_path: Path | None = None,
) -> CandidateProfile:
    """Build the legacy OpenClaw persona profile for backward-compatible runs."""
    return CandidateProfile(
        version=1,
        candidate=CandidateInfo(
            name=None,
            summary="MSc AI & ML candidate targeting early-career research, engineering, quant ML, and selective data science roles in Europe.",
            graduation_year=2027,
            languages=["English", "Norwegian"],
            work_authorization=["EU/EEA"],
            relocation=True,
        ),
        tracks=[
            TrackConfig(
                id="ai_research",
                name="AI research",
                icon="🔬",
                description="ML/AI research engineering, applied science, and time-series / scientific ML",
                base_points=27,
                title_keywords=[
                    "research engineer",
                    "research scientist",
                    "research software",
                    "applied scientist",
                ],
                body_keywords=[
                    "research engineer",
                    "research scientist",
                    "research software",
                    "applied scientist",
                    "scientific machine learning",
                    "time series",
                    "time-series",
                    "forecasting",
                    "state space",
                    "state-space",
                    "sequential model",
                    "neural sde",
                    "stochastic",
                    "probabilistic forecasting",
                    "spatiotemporal",
                    "signal processing",
                ],
                search_queries=[
                    "research engineer intern",
                    "applied scientist graduate",
                    "time series forecasting machine learning",
                ],
                require_priority_employer=False,
            ),
            TrackConfig(
                id="ai_engineering",
                name="AI engineering",
                icon="🤖",
                description="Machine learning engineering, foundation models, and production AI systems",
                base_points=24,
                title_keywords=[
                    "ai engineer",
                    "machine learning engineer",
                    "ml engineer",
                    "llm engineer",
                ],
                body_keywords=[
                    "machine learning",
                    "deep learning",
                    "pytorch",
                    "transformer",
                    "llm",
                    "foundation model",
                    "artificial intelligence",
                ],
                search_queries=[
                    "machine learning engineer intern",
                    "AI engineer graduate",
                    "LLM engineer junior",
                ],
                require_priority_employer=False,
            ),
            TrackConfig(
                id="quant_ml",
                name="quant + ML",
                icon="📈",
                description="Quantitative research, systematic trading, and ML in finance",
                base_points=27,
                title_keywords=[
                    "quantitative researcher",
                    "quant developer",
                    "quantitative analyst",
                ],
                body_keywords=[
                    "quantitative",
                    "quant developer",
                    "systematic trading",
                    "trading research",
                    "market making",
                    "asset management",
                    "hedge fund",
                    "pricing model",
                ],
                search_queries=[
                    "quantitative researcher intern",
                    "quant developer graduate",
                    "machine learning trading junior",
                ],
                require_priority_employer=False,
            ),
            TrackConfig(
                id="data_science",
                name="data science",
                icon="📊",
                description="Selective statistical, experimentation, and ML data science roles at priority employers",
                base_points=24,
                title_keywords=[
                    "data scientist",
                    "data science",
                    "decision scientist",
                    "product scientist",
                ],
                body_keywords=[
                    "experimentation",
                    "causal inference",
                    "a/b test",
                    "statistical model",
                    "data science",
                ],
                search_queries=[
                    "data scientist intern",
                    "data science graduate",
                    "decision scientist junior",
                ],
                require_priority_employer=True,
            ),
        ],
        skill_signals=[
            SkillSignal(
                label="time series",
                terms=[
                    "time series",
                    "time-series",
                    "forecasting",
                    "state space",
                    "state-space",
                    "sequential model",
                    "neural sde",
                    "stochastic",
                    "probabilistic forecasting",
                    "spatiotemporal",
                    "anomaly detection",
                    "signal processing",
                ],
                points=10,
            ),
            SkillSignal(label="PyTorch", terms=["pytorch"], points=5),
            SkillSignal(
                label="foundation models",
                terms=["transformer", "hugging face", "foundation model", " llm"],
                points=5,
            ),
            SkillSignal(
                label="GPU/distributed",
                terms=["cuda", " gpu", "distributed training", "training infrastructure"],
                points=4,
            ),
            SkillSignal(label="Python", terms=["python"], points=3),
            SkillSignal(
                label="statistical/ML work",
                terms=[
                    "experimentation",
                    "causal inference",
                    "a/b test",
                    "statistical model",
                    "machine learning",
                    "optimization",
                    "forecasting",
                ],
                points=6,
                only_tracks=["data_science"],
            ),
        ],
        cross_bonuses=[
            CrossBonus(
                label="ML∩quant",
                group_a_terms=[
                    "quantitative",
                    "trading",
                    "finance",
                    "asset management",
                    "pricing",
                    "market making",
                ],
                group_b_terms=[
                    "machine learning",
                    "deep learning",
                    "pytorch",
                    "transformer",
                    " llm",
                    "artificial intelligence",
                ],
                points=10,
                flag_name="ml_quant",
            )
        ],
        geography=GeographyConfig(
            primary_countries=["NO", "IE", "NL", "CH"],
            secondary_countries=["UK"],
            preferred_cities=["oslo", "amsterdam", "zurich", "zürich", "dublin"],
            remote_ok=True,
        ),
        seniority_targets=["internship", "graduate", "junior"],
        hard_gates=HardGatesConfig(),
        priority_employers=load_default_employer_targets(employer_targets_path),
        limits=LimitsConfig(),
        coverage=CoverageConfig(
            mode="error",
            minimum_per_country={"NO": 2, "NL": 2, "CH": 2, "IE": 2, "UK": 1},
        ),
        delivery=DeliveryConfig(default_channel="telegram"),
    )


def default_sources_config() -> SourcesConfig:
    """Return a clean starter sources.yaml configuration for standalone runs."""
    return SourcesConfig(
        version=1,
        bindeleddet=BindeleddetSourceConfig(enabled=True, country="NO"),
        finn=FinnSourceConfig(enabled=True, country="NO"),
        greenhouse=ATSBoardsConfig(
            enabled=True,
            boards=[
                BoardTarget(slug="optiverus", company="Optiver", default_country="NL"),
                BoardTarget(slug="anthropic", company="Anthropic", default_country="UK"),
                BoardTarget(slug="stripe", company="Stripe", default_country="IE"),
            ],
        ),
        lever=ATSBoardsConfig(
            enabled=True,
            boards=[
                BoardTarget(slug="apolloresearch", company="Apollo Research", default_country="UK"),
            ],
        ),
        brave_search=BraveSearchConfig(
            enabled=True,
            max_queries_per_run=12,
            max_results_per_query=10,
        ),
        linkedin_staging=LinkedInStagingConfig(
            enabled=False,
            path="state/linkedin_candidates.json",
            max_age_hours=24,
        ),
    )
