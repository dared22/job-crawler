"""Lever Postings API discovery adapter."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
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
    strip_html,
    strip_tracking_params,
    try_normalize_country,
)

LEVER_API_URL_TMPL = "https://api.lever.co/v0/postings/{slug}?mode=json"


def _extract_lever_description(posting: dict[str, Any]) -> str:
    sections: list[str] = []

    desc_plain = posting.get("descriptionPlain")
    desc_html = posting.get("description")
    if isinstance(desc_plain, str) and desc_plain.strip():
        sections.append(clean_text(desc_plain))
    elif isinstance(desc_html, str) and desc_html.strip():
        stripped = strip_html(desc_html)
        if stripped:
            sections.append(stripped)

    lists = posting.get("lists")
    if isinstance(lists, list):
        for entry in lists:
            if not isinstance(entry, dict):
                continue
            heading = clean_text(entry.get("text"))
            body = strip_html(entry.get("content")) if isinstance(entry.get("content"), str) else ""
            if heading and body:
                sections.append(f"{heading}: {body}")
            elif body:
                sections.append(body)
            elif heading:
                sections.append(heading)

    add_plain = posting.get("additionalPlain")
    add_html = posting.get("additional")
    if isinstance(add_plain, str) and add_plain.strip():
        sections.append(clean_text(add_plain))
    elif isinstance(add_html, str) and add_html.strip():
        stripped = strip_html(add_html)
        if stripped:
            sections.append(stripped)

    return "\n\n".join(part for part in sections if part).strip()


def _extract_lever_location(posting: dict[str, Any]) -> tuple[str, str]:
    categories = posting.get("categories")
    if not isinstance(categories, dict):
        return "", ""
    primary = clean_text(categories.get("location"))
    all_locs = categories.get("allLocations")
    extra_parts: list[str] = []
    if primary:
        extra_parts.append(primary)
    if isinstance(all_locs, list):
        for item in all_locs:
            text = clean_text(item)
            if text and text not in extra_parts:
                extra_parts.append(text)
    display_location = primary or "; ".join(extra_parts)
    inference_text = "; ".join(extra_parts)
    return display_location, inference_text


def _parse_created_at(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    seconds = value / 1000.0 if value > 10_000_000_000 else float(value)
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _parse_lever_posting(
    posting: dict[str, Any],
    board: BoardTarget,
    profile: CandidateProfile,
) -> RawLead | None:
    title = clean_text(posting.get("text"))
    raw_url = posting.get("hostedUrl") or posting.get("applyUrl")
    if not title or not isinstance(raw_url, str) or not is_safe_http_url(raw_url):
        return None

    url = strip_tracking_params(raw_url)
    alternate_urls: list[str] = []
    apply_url = posting.get("applyUrl")
    if isinstance(apply_url, str) and is_safe_http_url(apply_url):
        cleaned_apply = strip_tracking_params(apply_url)
        if cleaned_apply != url:
            alternate_urls.append(cleaned_apply)

    company = clean_text(board.company or board.slug)
    location, inference_text = _extract_lever_location(posting)
    explicit_country = try_normalize_country(posting.get("country"))
    country = explicit_country or infer_country(
        inference_text,
        default_country=board.default_country,
        preferred_countries=profile.all_target_countries(),
    )

    description = _extract_lever_description(posting)
    posted_at = _parse_created_at(posting.get("createdAt"))

    return RawLead(
        title=title,
        company=company,
        location=location,
        country=country,
        url=url,
        alternate_urls=tuple(alternate_urls),
        source_id=f"lever:{board.slug}",
        description=description or None,
        posted_at=posted_at,
        needs_page_fetch=not bool(description),
        evidence_verified=False,
    )


class LeverAdapter:
    """Failure-isolated adapter for Lever public postings APIs."""

    source_id: str = "lever"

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
        """Fetch postings from all enabled Lever boards with per-board isolation."""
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
        attempt_id = f"lever:{board.slug}"
        attempt_country = fallback_attempt_country(profile, board.default_country)

        if not is_safe_board_slug(board.slug):
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Invalid Lever board slug: {board.slug!r}",
            )

        url = LEVER_API_URL_TMPL.format(slug=board.slug)
        try:
            response = client.get(url)
        except httpx.HTTPError as exc:
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Lever request failed for {board.slug}: {exc}",
            )

        if response.status_code != 200:
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status=classify_http_status(response.status_code),
                warning=f"Lever returned HTTP {response.status_code} for {board.slug}",
            )

        try:
            payload = response.json()
        except ValueError as exc:
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Invalid JSON from Lever board {board.slug}: {exc}",
            )

        if not isinstance(payload, list):
            return [], SourceAttempt(
                id=attempt_id,
                country=attempt_country,
                status="error",
                warning=f"Unexpected Lever response shape for {board.slug}",
            )

        board_leads: list[RawLead] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            lead = _parse_lever_posting(item, board, profile)
            if lead is not None:
                board_leads.append(lead)

        status = "ok" if board_leads else "nothing_new"
        return board_leads, SourceAttempt(
            id=attempt_id,
            country=attempt_country,
            status=status,
            fetched_count=len(payload),
            new_count=len(board_leads),
        )
