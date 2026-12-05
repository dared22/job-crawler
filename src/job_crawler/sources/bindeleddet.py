"""Bindeleddet.no public JSON API discovery adapter."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from job_crawler.models.profile import CandidateProfile
from job_crawler.models.source import BindeleddetSourceConfig, RawLead, SourceAttempt
from job_crawler.sources._utils import (
    DEFAULT_HTTP_TIMEOUT,
    build_http_client,
    classify_http_status,
    clean_text,
    infer_country,
    parse_iso_datetime,
    strip_html,
)

BINDELEDDET_API_URL = "https://apiv2.bindeleddet.no/jobs/"
BINDELEDDET_FRONTEND_URL_TMPL = "https://bindeleddet.no/jobs/{id}/"


def canonical_bindeleddet_url(job_id: object) -> str | None:
    """Build the canonical Bindeleddet frontend job URL preserving trailing slash."""
    cleaned = str(job_id).strip() if job_id is not None else ""
    if not cleaned or any(ch.isspace() or ch in "/?#" for ch in cleaned):
        return None
    return BINDELEDDET_FRONTEND_URL_TMPL.format(id=cleaned)


def _format_description(job: dict[str, Any]) -> tuple[str, bool]:
    """Return (formatted_description, has_body_text).

    Metadata-only postings (e.g. job_type / year_levels without a body description)
    return has_body_text=False so downstream extraction knows a full fetch is required.
    """
    parts: list[str] = []
    job_type = clean_text(job.get("job_type"))
    year_levels = job.get("year_levels")
    meta_parts: list[str] = []
    if job_type:
        meta_parts.append(f"Job type: {job_type}")
    if isinstance(year_levels, list) and year_levels:
        levels = ", ".join(clean_text(lvl) for lvl in year_levels if clean_text(lvl))
        if levels:
            meta_parts.append(f"Year levels: {levels}")
    elif isinstance(year_levels, str) and year_levels.strip():
        meta_parts.append(f"Year levels: {year_levels.strip()}")

    raw_desc = job.get("description")
    body = strip_html(raw_desc) if isinstance(raw_desc, str) else ""
    has_body = bool(body)
    if body:
        parts.append(body)
    if meta_parts:
        parts.append(" | ".join(meta_parts))
    return "\n".join(parts).strip(), has_body


class BindeleddetAdapter:
    """Failure-isolated adapter for the Bindeleddet.no student job API."""

    source_id: str = "bindeleddet"

    def __init__(
        self,
        config: BindeleddetSourceConfig,
        *,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
        now: datetime | None = None,
    ) -> None:
        self.config = config
        self._client = client
        self._timeout = timeout
        self._now = now

    def fetch(
        self,
        profile: CandidateProfile,
    ) -> tuple[list[RawLead], list[SourceAttempt]]:
        """Fetch active postings from apiv2.bindeleddet.no with freshness filtering."""
        if not self.config.enabled:
            return [], []

        client_cm = (
            nullcontext(self._client)
            if self._client is not None
            else build_http_client(timeout=self._timeout)
        )

        with client_cm as client:
            try:
                response = client.get(BINDELEDDET_API_URL)
            except httpx.HTTPError as exc:
                return [], [
                    SourceAttempt(
                        id=self.source_id,
                        country=self.config.country,
                        status="error",
                        warning=f"Bindeleddet request failed: {exc}",
                    )
                ]

        if response.status_code != 200:
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=self.config.country,
                    status=classify_http_status(response.status_code),
                    warning=f"Bindeleddet returned HTTP {response.status_code}",
                )
            ]

        try:
            payload = response.json()
        except ValueError as exc:
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=self.config.country,
                    status="error",
                    warning=f"Invalid JSON from Bindeleddet API: {exc}",
                )
            ]

        if not isinstance(payload, list):
            return [], [
                SourceAttempt(
                    id=self.source_id,
                    country=self.config.country,
                    status="error",
                    warning="Unexpected Bindeleddet response shape (expected JSON list)",
                )
            ]

        now = self._now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        max_stale = timedelta(days=profile.hard_gates.max_stale_days)

        leads: list[RawLead] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            url = canonical_bindeleddet_url(item.get("id"))
            title = clean_text(item.get("title"))
            if not url or not title:
                continue

            deadline_dt = parse_iso_datetime(item.get("deadline"))
            created_dt = parse_iso_datetime(item.get("created_at"))
            if deadline_dt is not None and deadline_dt < now:
                continue
            if deadline_dt is None and created_dt is not None and (now - created_dt) > max_stale:
                continue

            location = clean_text(item.get("location"))
            country = (
                infer_country(
                    location,
                    default_country=self.config.country,
                    preferred_countries=profile.all_target_countries(),
                )
                or self.config.country
            )
            description, has_body = _format_description(item)

            leads.append(
                RawLead(
                    title=title,
                    company=clean_text(item.get("company_name")),
                    location=location,
                    country=country,
                    url=url,
                    source_id=self.source_id,
                    description=description or None,
                    posted_at=created_dt.isoformat() if created_dt is not None else None,
                    deadline=deadline_dt.isoformat() if deadline_dt is not None else None,
                    needs_page_fetch=not has_body,
                    evidence_verified=False,
                )
            )

        status = "ok" if leads else "nothing_new"
        return leads, [
            SourceAttempt(
                id=self.source_id,
                country=self.config.country,
                status=status,
                fetched_count=len(payload),
                new_count=len(leads),
            )
        ]
