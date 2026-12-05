"""Greenhouse Job Board API discovery adapter."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

import httpx

from job_crawler.models.profile import CandidateProfile
from job_crawler.models.source import ATSBoardsConfig, BoardTarget, RawLead, SourceAttempt
from job_crawler.sources._utils import (
    DEFAULT_HTTP_TIMEOUT,
    build_http_client,
    classify_http_status,
    clean_text,
    fallback_attempt_country,
    infer_country,
    is_safe_board_slug,
    is_safe_http_url,
    parse_iso_datetime,
    strip_html,
    strip_tracking_params,
)

GREENHOUSE_API_URL_TMPL = (
    "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
)


def _extract_location(job: dict[str, Any]) -> str:
    loc = job.get("location")
    if isinstance(loc, dict):
        name = clean_text(loc.get("name"))
        if name:
            return name
    elif isinstance(loc, str):
        name = clean_text(loc)
        if name:
            return name

    offices = job.get("offices")
    if isinstance(offices, list):
        office_parts: list[str] = []
        for office in offices:
            if not isinstance(office, dict):
                continue
            part = clean_text(office.get("location") or office.get("name"))
            if part and part not in office_parts:
                office_parts.append(part)
        if office_parts:
            return "; ".join(office_parts)
    return ""


def _parse_greenhouse_job(
    job: dict[str, Any],
    board: BoardTarget,
    profile: CandidateProfile,
) -> RawLead | None:
    title = clean_text(job.get("title"))
    raw_url = job.get("absolute_url")
    if not title or not isinstance(raw_url, str) or not is_safe_http_url(raw_url):
        return None

    url = strip_tracking_params(raw_url)
    company = clean_text(board.company or job.get("company_name") or board.slug)
    location = _extract_location(job)
    country = infer_country(
        location,
        default_country=board.default_country,
        preferred_countries=profile.all_target_countries(),
    )

    raw_content = job.get("content")
    description = (
        strip_html(raw_content, unescape_first=True)
        if isinstance(raw_content, str) and raw_content.strip()
        else ""
    )

    raw_posted = job.get("first_published") or job.get("updated_at")
    parsed_posted = parse_iso_datetime(raw_posted)
    posted_at = parsed_posted.isoformat() if parsed_posted is not None else None

    return RawLead(
        title=title,
        company=company,
        location=location,
        country=country,
        url=url,
        source_id=f"greenhouse:{board.slug}",
        description=description or None,
        posted_at=posted_at,
        needs_page_fetch=not bool(description),
        evidence_verified=False,
    )


class GreenhouseAdapter:
    """Failure-isolated adapter for Greenhouse public job board APIs."""

    source_id: str = "greenhouse"

    def __init__(
        self,
        config: ATSBoardsConfig,
        *,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        self.config = config
        self._client = client
        self._timeout = timeout

    def fetch(
        self,
        profile: CandidateProfile,
    ) -> tuple[list[RawLead], list[SourceAttempt]]:
        """Fetch postings from all enabled Greenhouse boards with per-board isolation."""
        if not self.config.enabled:
            return [], []

        leads: list[RawLead] = []
        attempts: list[SourceAttempt] = []
        client_cm = (
            nullcontext(self._client)
            if self._client is not None
            else build_http_client(timeout=self._timeout)
        )

        with client_cm as client:
            for board in self.config.boards:
                if not board.enabled:
                    continue
                board_leads, attempt = self._fetch_board(client, board, profile)
                leads.extend(board_leads)
                attempts.append(attempt)

        return leads, attempts

    def _fetch_board(
        self,
        client: httpx.Client,
        board: BoardTarget,
        profile: CandidateProfile,
    ) -> tuple[list[RawLead], SourceAttempt]:
        attempt_id = f"greenhouse:{board.slug}"
        attempt_country = fallback_attempt_country(profile, board.default_country)

        if not is_safe_board_slug(board.slug):
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Invalid Greenhouse board slug: {board.slug!r}",
            )

        url = GREENHOUSE_API_URL_TMPL.format(slug=board.slug)
        try:
            response = client.get(url)
        except httpx.HTTPError as exc:
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Greenhouse request failed for {board.slug}: {exc}",
            )

        if response.status_code != 200:
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status=classify_http_status(response.status_code),
                warning=f"Greenhouse returned HTTP {response.status_code} for {board.slug}",
            )

        try:
            payload = response.json()
        except ValueError as exc:
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Invalid JSON from Greenhouse board {board.slug}: {exc}",
            )

        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Unexpected Greenhouse response shape for {board.slug}",
            )

        raw_jobs = payload["jobs"]
        board_leads: list[RawLead] = []
        for item in raw_jobs:
            if not isinstance(item, dict):
                continue
            lead = _parse_greenhouse_job(item, board, profile)
            if lead is not None:
                board_leads.append(lead)

        status = "ok" if board_leads else "nothing_new"
        return board_leads, SourceAttempt(
            id=attempt_id,
            country=attempt_country,
            status=status,
            fetched_count=len(raw_jobs),
            new_count=len(board_leads),
        )
