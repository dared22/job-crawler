"""Optional Agent-Reach LinkedIn staging reader adapter."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from job_crawler.models.profile import CandidateProfile
from job_crawler.models.source import (
    LinkedInStagingConfig,
    RawLead,
    SourceAttempt,
    SourceStatus,
)
from job_crawler.sources._utils import (
    clean_text,
    fallback_attempt_country,
    infer_country,
    is_safe_http_url,
    parse_iso_datetime,
    strip_tracking_params,
    try_normalize_country,
)

BLOCKED_REACH_CODES: frozenset[str] = frozenset(
    {"NEED_LOGIN", "PLATFORM_BLOCKED", "RATE_LIMITED"}
)
VALID_ATTEMPT_STATUSES: frozenset[str] = frozenset(
    {"ok", "nothing_new", "blocked", "stale", "error", "skipped"}
)


class LinkedInStagingAdapter:
    """Read fresh Agent-Reach linkedin_candidates.json without blocking runs on failure."""

    source_id: str = "linkedin_staging"

    def __init__(
        self,
        config: LinkedInStagingConfig,
        *,
        base_dir: Path | None = None,
        now: datetime | None = None,
    ) -> None:
        self.config = config
        self._base_dir = base_dir
        self._now = now

    def resolved_path(self) -> Path:
        """Resolve configured staging file path relative to base_dir when relative."""
        raw = Path(self.config.path).expanduser()
        if not raw.is_absolute() and self._base_dir is not None:
            return self._base_dir / raw
        return raw

    def fetch(
        self,
        profile: CandidateProfile,
    ) -> tuple[list[RawLead], list[SourceAttempt]]:
        """Load fresh schema-v1 LinkedIn staging candidates or emit warning SourceAttempt."""
        if not self.config.enabled:
            return [], []

        fallback_country = fallback_attempt_country(profile)
        staging_path = self.resolved_path()

        if not staging_path.exists():
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="skipped",
                    warning=f"LinkedIn staging file not found: {staging_path}",
                )
            ]

        try:
            raw_text = staging_path.read_text(encoding="utf-8")
            data = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="error",
                    warning=f"Failed to read LinkedIn staging file {staging_path}: {exc}",
                )
            ]

        if not isinstance(data, dict):
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="error",
                    warning="LinkedIn staging JSON root must be an object.",
                )
            ]

        schema_version = data.get("schema_version")
        if schema_version != 1:
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="error",
                    warning=f"Unsupported LinkedIn staging schema_version: {schema_version!r}",
                )
            ]

        run_status = data.get("status")
        if run_status == "running":
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="stale",
                    warning="LinkedIn staging collector is still running (status='running').",
                )
            ]
        if run_status not in {"complete", "partial"}:
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="error",
                    warning=f"LinkedIn staging run has unexpected status: {run_status!r}",
                )
            ]

        fetched_at = parse_iso_datetime(data.get("fetched_at"))
        if fetched_at is None:
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="error",
                    warning="LinkedIn staging is missing a valid fetched_at timestamp.",
                )
            ]

        now = self._now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age_seconds = (now - fetched_at).total_seconds()
        if age_seconds < 0:
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="stale",
                    warning="LinkedIn staging fetched_at timestamp is in the future.",
                )
            ]
        max_age_seconds = self.config.max_age_hours * 3600
        if age_seconds > max_age_seconds:
            age_hours = age_seconds / 3600.0
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="stale",
                    warning=(
                        f"LinkedIn staging is stale ({age_hours:.1f}h old, "
                        f"max {self.config.max_age_hours}h)."
                    ),
                )
            ]

        raw_candidates = data.get("candidates", [])
        if not isinstance(raw_candidates, list):
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=fallback_country,
                    status="error",
                    warning="LinkedIn staging 'candidates' field must be a list.",
                )
            ]

        leads: list[RawLead] = []
        leads_by_country: dict[str, int] = {}
        for item in raw_candidates:
            if not isinstance(item, dict):
                continue
            lead, discovery_country = self._parse_candidate(item, profile)
            if lead is not None:
                leads.append(lead)
                bucket_country = discovery_country or lead.country
                if bucket_country:
                    leads_by_country[bucket_country] = (
                        leads_by_country.get(bucket_country, 0) + 1
                    )

        errors = data.get("errors") if isinstance(data.get("errors"), list) else []
        error_codes = [
            str(err.get("code"))
            for err in errors
            if isinstance(err, dict) and err.get("code")
        ]
        partial_warning: str | None = None
        if run_status == "partial" or error_codes:
            code_note = f" (errors: {', '.join(error_codes)})" if error_codes else ""
            partial_warning = f"LinkedIn staging run was partial{code_note}."

        attempts = self._build_attempts(
            data=data,
            leads_count=len(leads),
            leads_by_country=leads_by_country,
            error_codes=error_codes,
            partial_warning=partial_warning,
            fallback_country=fallback_country,
        )
        return leads, attempts

    def _parse_candidate(
        self,
        item: dict[str, Any],
        profile: CandidateProfile,
    ) -> tuple[RawLead | None, str | None]:
        raw_url = item.get("url")
        title = clean_text(item.get("title"))
        if not title or not isinstance(raw_url, str) or not is_safe_http_url(raw_url):
            return None, None

        url = strip_tracking_params(raw_url)
        alternate_urls: list[str] = []
        apply_url = item.get("apply_url")
        if isinstance(apply_url, str) and is_safe_http_url(apply_url):
            cleaned_apply = strip_tracking_params(apply_url)
            if cleaned_apply != url:
                alternate_urls.append(cleaned_apply)

        location = clean_text(item.get("location"))
        # Prefer explicit posting country/location; keep query_country strictly as
        # discovery metadata so an out-of-market posting cannot inherit query_country.
        explicit_country = try_normalize_country(item.get("country"))
        inferred_location_country = infer_country(
            location,
            default_country=None,
            preferred_countries=profile.all_target_countries(),
        )
        country = explicit_country or inferred_location_country
        discovery_country = try_normalize_country(item.get("query_country")) or country

        description = clean_text(item.get("description"))
        detail_status = clean_text(item.get("detail_status")).lower()
        # Require an explicit completeness signal from the collector so generic fallback
        # text or records with unknown completeness still undergo full page verification.
        description_complete = item.get("description_complete") is True
        has_full_detail = bool(description) and detail_status == "fetched" and description_complete

        raw_posted = item.get("posted_at")
        parsed_posted = parse_iso_datetime(raw_posted)
        posted_at = parsed_posted.isoformat() if parsed_posted is not None else None

        source_id = f"linkedin_{discovery_country.lower()}" if discovery_country else self.source_id
        return (
            RawLead(
                title=title,
                company=clean_text(item.get("company")),
                location=location,
                country=country,
                url=url,
                alternate_urls=tuple(alternate_urls),
                source_id=source_id,
                description=description or None,
                posted_at=posted_at,
                needs_page_fetch=not has_full_detail,
                evidence_verified=False,
            ),
            discovery_country,
        )

    def _build_attempts(
        self,
        *,
        data: dict[str, Any],
        leads_count: int,
        leads_by_country: dict[str, int],
        error_codes: list[str],
        partial_warning: str | None,
        fallback_country: str,
    ) -> list[SourceAttempt]:
        raw_sources = data.get("sources")
        attempts: list[SourceAttempt] = []
        if isinstance(raw_sources, list):
            for entry in raw_sources:
                if not isinstance(entry, dict):
                    continue
                country = try_normalize_country(entry.get("country")) or fallback_country
                source_id = clean_text(entry.get("id")) or f"linkedin_{country.lower()}"
                raw_status = clean_text(entry.get("status")).lower()
                status: SourceStatus = (
                    raw_status  # type: ignore[assignment]
                    if raw_status in VALID_ATTEMPT_STATUSES
                    else ("ok" if leads_by_country.get(country, 0) > 0 else "nothing_new")
                )
                count = leads_by_country.get(country, 0)
                if status in {"blocked", "error"} and count > 0:
                    warning = (
                        f"LinkedIn staging reported {status} for {country}; "
                        f"loaded {count} partial lead(s)."
                    )
                else:
                    warning = partial_warning
                attempts.append(
                    SourceAttempt(
                        id=source_id,
                        country=country,
                        status=status,
                        fetched_count=count,
                        new_count=count,
                        warning=warning,
                    )
                )

        if attempts:
            return attempts

        if leads_count > 0:
            summary_status: SourceStatus = "ok"
        elif any(code in BLOCKED_REACH_CODES for code in error_codes):
            summary_status = "blocked"
        elif error_codes:
            summary_status = "error"
        else:
            summary_status = "nothing_new"

        return [
            SourceAttempt(
                id=self.source_id,
                country=fallback_country,
                status=summary_status,
                fetched_count=leads_count,
                new_count=leads_count,
                warning=partial_warning,
            )
        ]
