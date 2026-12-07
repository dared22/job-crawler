"""Backend bridge connecting the PashasJobAgent TUI to existing services & config."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import webbrowser
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from job_crawler.cli.app import (
    CLIContext,
    CLIServices,
    DeliverOptions,
    InitOptions,
    RunOptions,
    RunResult,
    ScheduleFormat,
    ScheduleOptions,
    build_default_schedule_snippet,
    get_default_services,
    run_builtin_doctor_checks,
)
from job_crawler.cli.components import DoctorCheck
from job_crawler.cli.theme import build_console
from job_crawler.config.defaults import default_sources_config, legacy_default_profile
from job_crawler.config.loader import ConfigError, load_profile, load_sources, save_profile, save_sources
from job_crawler.config.paths import AppPaths, resolve_paths
from job_crawler.config.secrets import SecretsConfig, load_secrets
from job_crawler.delivery.store import DeliveryStore
from job_crawler.llm import OpenAICompatClient
from job_crawler.models.delivery import DeliveryChannelType, DeliveryRecord, DeliveryResult
from job_crawler.models.job import SelectedJob
from job_crawler.models.profile import CandidateProfile
from job_crawler.models.source import SourcesConfig
from job_crawler.onboarding.cv_extract import extract_cv_text
from job_crawler.onboarding.prompts import MAX_CV_PROMPT_CHARS
from job_crawler.onboarding.wizard import (
    PrivacyDisclosure,
    run_onboarding_wizard,
)
from job_crawler.pipeline.ledger import load_ledger

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SAFE_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


@dataclass(frozen=True)
class JobEntry:
    """Unified job item displayed in the TUI Discover table and Home search."""

    title: str
    company: str
    location: str
    country: str
    url: str
    source: str
    lane: str
    seniority: str
    score: int | None
    deadline: str | None
    why: str
    signals: tuple[str, ...]
    status: str  # "matched", "reported", "pending_delivery", etc.


@dataclass(frozen=True)
class TUIStateSnapshot:
    """Point-in-time snapshot of config, secrets, jobs, deliveries, and digest."""

    paths: AppPaths
    secrets: SecretsConfig
    profile: CandidateProfile | None
    profile_error: str | None
    sources: SourcesConfig | None
    sources_error: str | None
    ledger_jobs: tuple[JobEntry, ...]
    deliveries: tuple[DeliveryRecord, ...]
    last_digest: str
    enabled_source_names: tuple[str, ...]


def summarize_enabled_sources(sources: SourcesConfig | None) -> tuple[str, ...]:
    """Return short human-readable labels for enabled discovery sources."""
    if sources is None:
        return ()
    names: list[str] = []
    if sources.finn.enabled:
        names.append("FINN.no")
    if sources.bindeleddet.enabled:
        names.append("Bindeleddet")
    if sources.greenhouse.enabled:
        active = sum(1 for b in sources.greenhouse.boards if b.enabled)
        names.append(f"Greenhouse({active})")
    if sources.lever.enabled:
        active = sum(1 for b in sources.lever.boards if b.enabled)
        names.append(f"Lever({active})")
    if sources.brave_search.enabled:
        names.append("Brave")
    if sources.linkedin_staging.enabled:
        names.append("LinkedIn")
    return tuple(names)


def selected_job_to_entry(job: SelectedJob, *, status: str = "matched") -> JobEntry:
    """Convert a pipeline SelectedJob into a TUI JobEntry."""
    return JobEntry(
        title=job.title,
        company=job.company,
        location=job.location,
        country=job.country,
        url=job.url,
        source=job.source,
        lane=job.lane,
        seniority=job.seniority,
        score=job.score,
        deadline=job.deadline,
        why=job.why,
        signals=tuple(job.signals),
        status=status,
    )


def _ledger_record_to_entry(url_key: str, raw: Mapping[str, Any]) -> JobEntry:
    return JobEntry(
        title=str(raw.get("title") or url_key),
        company=str(raw.get("company") or ""),
        location=str(raw.get("location") or ""),
        country=str(raw.get("country") or ""),
        url=str(raw.get("url") or url_key),
        source=str(raw.get("source") or "ledger"),
        lane=str(raw.get("lane") or ""),
        seniority=str(raw.get("seniority") or ""),
        score=int(raw["score"]) if isinstance(raw.get("score"), (int, float)) else None,
        deadline=str(raw["deadline"]) if raw.get("deadline") else None,
        why=str(raw.get("why") or ""),
        signals=tuple(str(s) for s in (raw.get("signals") or ()) if s),
        status=str(raw.get("status") or "seen"),
    )


class TUIBackend:
    """Stateful helper facade used by PashasJobAgentApp to interact with services."""

    def __init__(
        self,
        *,
        paths: AppPaths | None = None,
        services: CLIServices | None = None,
        env: Mapping[str, str] | None = None,
        home: Path | None = None,
    ) -> None:
        self.env = env
        self.home = home
        self.paths = paths or resolve_paths(env=env, home=home)
        self.services = services if services is not None else get_default_services()

    def build_cli_context(self) -> CLIContext:
        """Create a plain-mode CLIContext for invoking existing service handlers cleanly."""
        secrets = load_secrets(paths=self.paths, env=self.env, home=self.home)
        return CLIContext(
            paths=self.paths,
            secrets=secrets,
            plain=True,
            no_color=True,
            console=build_console(plain=True, is_tty=False, env=self.env),
            err_console=build_console(plain=True, is_tty=False, env=self.env, stderr=True),
            services=self.services,
            env=self.env,
            home=self.home,
        )

    def load_snapshot(self) -> TUIStateSnapshot:
        """Load current profile, sources, secrets, ledger history, deliveries, and digest."""
        secrets = load_secrets(paths=self.paths, env=self.env, home=self.home)

        profile: CandidateProfile | None = None
        profile_error: str | None = None
        if self.paths.profile_path.exists():
            try:
                profile = load_profile(self.paths.profile_path)
            except ConfigError as exc:
                profile_error = str(exc)

        sources: SourcesConfig | None = None
        sources_error: str | None = None
        if self.paths.sources_path.exists():
            try:
                sources = load_sources(self.paths.sources_path)
            except ConfigError as exc:
                sources_error = str(exc)

        ledger_entries: list[JobEntry] = []
        try:
            ledger = load_ledger(self.paths.ledger_path, self.paths.legacy_seen_path)
            raw_jobs = ledger.get("jobs", {})
            if isinstance(raw_jobs, dict):
                for key, item in raw_jobs.items():
                    if isinstance(item, dict):
                        ledger_entries.append(_ledger_record_to_entry(str(key), item))
        except Exception:
            ledger_entries = []
        ledger_entries.sort(
            key=lambda e: (e.score if e.score is not None else -1, e.title.lower()),
            reverse=True,
        )

        deliveries: list[DeliveryRecord] = []
        try:
            store = DeliveryStore(self.paths.deliveries_path)
            deliveries = list(reversed(store.load_all()))
        except Exception:
            deliveries = []

        last_digest = ""
        try:
            if self.paths.last_digest_path.exists():
                last_digest = self.paths.last_digest_path.read_text(encoding="utf-8")
        except OSError:
            last_digest = ""

        return TUIStateSnapshot(
            paths=self.paths,
            secrets=secrets,
            profile=profile,
            profile_error=profile_error,
            sources=sources,
            sources_error=sources_error,
            ledger_jobs=tuple(ledger_entries),
            deliveries=tuple(deliveries),
            last_digest=last_digest,
            enabled_source_names=summarize_enabled_sources(sources),
        )

    def ensure_editable_profile(self, snapshot: TUIStateSnapshot) -> CandidateProfile:
        """Return existing profile or a clean starter profile for editing."""
        return snapshot.profile if snapshot.profile is not None else legacy_default_profile()

    def ensure_editable_sources(self, snapshot: TUIStateSnapshot) -> SourcesConfig:
        """Return existing sources config or default starter sources."""
        return snapshot.sources if snapshot.sources is not None else default_sources_config()

    def save_profile_config(self, profile: CandidateProfile) -> Path:
        return save_profile(profile, self.paths.profile_path)

    def save_sources_config(self, sources: SourcesConfig) -> Path:
        return save_sources(sources, self.paths.sources_path)

    def run_crawl(self, options: RunOptions) -> RunResult:
        if self.services.run_handler is None:
            raise RuntimeError("Discovery run service is not configured.")
        cli_ctx = self.build_cli_context()
        return self.services.run_handler(cli_ctx, options)

    def run_deliver(self, options: DeliverOptions) -> list[DeliveryResult]:
        if self.services.deliver_handler is None:
            raise RuntimeError("Delivery service is not configured.")
        cli_ctx = self.build_cli_context()
        return self.services.deliver_handler(cli_ctx, options)

    def run_doctor(self, *, check_network: bool = False) -> list[DoctorCheck]:
        cli_ctx = self.build_cli_context()
        return run_builtin_doctor_checks(cli_ctx, check_network=check_network)

    def generate_schedule(self, fmt: ScheduleFormat, cron_expr: str) -> str:
        options = ScheduleOptions(format=fmt, cron_expression=cron_expr)
        return build_default_schedule_snippet(self.paths, options)

    def prepare_cv_disclosure(self, cv_path: Path) -> tuple[str, PrivacyDisclosure]:
        """Extract text from a CV file and build its pre-LLM privacy disclosure."""
        secrets = load_secrets(paths=self.paths, env=self.env, home=self.home)
        cv_text = extract_cv_text(cv_path)
        original_len = len(cv_text)
        sent_len = min(original_len, MAX_CV_PROMPT_CHARS)
        endpoint = secrets.openai_base_url or "https://api.openai.com/v1"
        disclosure = PrivacyDisclosure(
            cv_filename=cv_path.name,
            char_count=sent_len,
            original_char_count=original_len,
            truncated=original_len > MAX_CV_PROMPT_CHARS,
            endpoint=endpoint,
            model=secrets.openai_model,
            data_summary=(
                "Extracted CV text (skills, education, experience) sent for "
                "one-shot career track & keyword extraction."
            ),
        )
        return cv_text, disclosure

    def run_cv_onboarding(
        self,
        *,
        cv_path: Path,
        countries: tuple[str, ...],
        seniority: tuple[str, ...],
        delivery: DeliveryChannelType,
    ) -> tuple[CandidateProfile, SourcesConfig]:
        """Run CV analysis and persist validated profile.yaml and sources.yaml."""
        cli_ctx = self.build_cli_context()
        if self.services.init_handler is not None:
            init_res = self.services.init_handler(
                cli_ctx,
                InitOptions(
                    cv_path=cv_path,
                    non_interactive=True,
                    yes=True,
                    accept_disclosure=True,
                    countries=countries,
                    seniority=seniority,
                    delivery=delivery,
                ),
            )
            return init_res.profile, init_res.sources

        secrets = cli_ctx.secrets
        if not secrets.has_openai:
            raise RuntimeError(
                "OPENAI_API_KEY is required for CV onboarding. Set it in Doctor & Settings first."
            )
        llm_client = OpenAICompatClient.from_secrets(secrets)
        try:
            result = run_onboarding_wizard(
                cv_path,
                llm_client=llm_client,
                paths=self.paths,
                non_interactive=True,
                yes=True,
                accept_disclosure=True,
                primary_countries=countries,
                seniority_targets=seniority,
                delivery_channel=delivery,
                plain=True,
                console=cli_ctx.console,
            )
        finally:
            close_fn = getattr(llm_client, "close", None)
            if callable(close_fn):
                close_fn()
        return result.profile, result.sources

    def save_env_values(self, updates: Mapping[str, str | None]) -> Path:
        """Atomically upsert/remove keys in `~/.config/job-crawler/.env` with 0o600 mode."""
        env_path = self.paths.config_env_path
        env_path.parent.mkdir(parents=True, exist_ok=True)

        existing_lines: list[str] = []
        if env_path.exists():
            existing_lines = env_path.read_text(encoding="utf-8").splitlines()

        clean_updates: dict[str, str | None] = {}
        for key, raw_val in updates.items():
            if not _ENV_KEY_RE.fullmatch(key):
                raise ValueError(f"Invalid environment variable name: {key!r}")
            if raw_val is None:
                continue
            val = raw_val.strip()
            if "\n" in val or "\r" in val:
                raise ValueError(f"Environment value for {key} cannot contain newlines.")
            clean_updates[key] = val

        updated_keys: set[str] = set()
        out_lines: list[str] = []
        for line in existing_lines:
            stripped = line.strip()
            matched_key: str | None = None
            if stripped and not stripped.startswith("#") and "=" in stripped:
                candidate_key = stripped.split("=", 1)[0].strip()
                if candidate_key.startswith("export "):
                    candidate_key = candidate_key[7:].strip()
                if candidate_key in clean_updates:
                    matched_key = candidate_key

            if matched_key is not None:
                val = clean_updates[matched_key]
                updated_keys.add(matched_key)
                if val:
                    out_lines.append(f"{matched_key}={_quote_env_value(val)}")
                # Empty string removes the key cleanly.
            else:
                out_lines.append(line)

        for key, val in clean_updates.items():
            if key not in updated_keys and val:
                out_lines.append(f"{key}={_quote_env_value(val)}")

        rendered = ("\n".join(out_lines) + "\n") if out_lines else ""
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=env_path.parent,
                prefix=".env.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                os.chmod(tmp_path, 0o600)
                fh.write(rendered)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, env_path)
            os.chmod(env_path, 0o600)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        return env_path


def _quote_env_value(val: str) -> str:
    if any(ch in val for ch in (' ', '\t', '#', '"', "'", '$')):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return val


def open_url_in_browser(url: str) -> bool:
    """Safely open an http(s) URL in the user's default browser."""
    cleaned = url.strip()
    if not _SAFE_URL_RE.match(cleaned):
        return False
    try:
        return bool(webbrowser.open(cleaned, new=2))
    except Exception:
        return False


def copy_text_to_system_clipboard(text: str) -> bool:
    """Best-effort native clipboard copy (pbcopy on macOS)."""
    if sys.platform == "darwin":
        try:
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=3)
            return True
        except Exception:
            return False
    return False
