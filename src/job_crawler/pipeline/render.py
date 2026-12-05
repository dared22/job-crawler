"""Plain-Unicode digest rendering and validation with dynamic track metadata."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from job_crawler.models.job import SelectedJob
from job_crawler.models.profile import CandidateProfile
from job_crawler.models.source import SourceAttempt
from job_crawler.pipeline.normalize import (
    clean_text,
    country_flag,
    normalize_job_country,
    parse_datetime,
)

DEFAULT_MAX_DIGEST_CHARS = 12000

_BANNED_PREAMBLES: tuple[str, ...] = (
    "now let me",
    "here is",
    "i found",
    "based on",
)
_MATCH_COUNT_RE = re.compile(r"^(\d+) fresh matches", re.MULTILINE)


def compensation_label(
    job: Mapping[str, Any],
    profile: CandidateProfile | None = None,
) -> str:
    """Format a sourced pay line, or a pay-unverified note for priority-employer tracks."""
    summary = clean_text(job.get("compensation"), 160)
    source = clean_text(job.get("compensation_source_url"))
    basis = job.get("compensation_basis")
    if summary and source.startswith("https://") and basis in {"employer_disclosed", "estimate"}:
        label = "Published pay" if basis == "employer_disclosed" else "Estimated pay"
        return f"💰 {label}: {summary} · {source}"

    lane = job.get("lane")
    if profile is not None and isinstance(lane, str):
        track = profile.track_map().get(lane)
        if track is not None and track.require_priority_employer:
            return "💰 Pay not disclosed · priority employer; role-specific pay unverified"
    elif lane == "data_science":
        return "💰 Pay not disclosed · priority employer; role-specific pay unverified"
    return ""


def seniority_label(value: str) -> str:
    """Format a seniority level into a compact emoji badge."""
    lowered = clean_text(value).lower()
    if "intern" in lowered or "student" in lowered:
        return "🧪 Internship"
    if lowered in {"graduate", "new_grad", "new-grad", "trainee", "entry level", "entry-level"}:
        return "🎓 Graduate"
    if lowered in {"mid", "mid-level", "mid_level"}:
        return "🌿 Mid-level"
    if lowered in {"senior", "staff", "principal", "lead", "director", "head"}:
        return f"🚀 {lowered.title()}"
    return "🌱 Junior"


def deadline_label(job: Mapping[str, Any]) -> str:
    """Format application deadline or posting recency."""
    deadline = parse_datetime(job.get("deadline"))
    if deadline:
        return f"Apply by {deadline.day} {deadline.strftime('%b')}"
    if job.get("rolling"):
        return "Rolling — open"
    posted = parse_datetime(job.get("posted_at"))
    if posted:
        return f"Posted {posted.day} {posted.strftime('%b')} · deadline unknown"
    return "Deadline unknown"


def source_footer(
    sources_or_payload: Sequence[SourceAttempt | Mapping[str, Any]] | Mapping[str, Any],
) -> str:
    """Render the compact checked-sources footer with country flags and warning count."""
    if isinstance(sources_or_payload, Mapping):
        raw_sources = sources_or_payload.get("sources") or ()
    else:
        raw_sources = sources_or_payload
    if not isinstance(raw_sources, Sequence) or isinstance(raw_sources, (str, bytes)):
        raw_sources = ()

    source_items = [
        item for item in raw_sources if isinstance(item, (SourceAttempt, Mapping))
    ]
    countries: list[str] = []
    warnings = 0
    for source in source_items:
        if isinstance(source, SourceAttempt):
            country = normalize_job_country(source.country, default="")
            status = source.status
        else:
            country = normalize_job_country(source.get("country"), default="")
            status = clean_text(source.get("status")).lower()
        if country and country not in countries:
            countries.append(country)
        if status in {"error", "blocked", "stale"}:
            warnings += 1

    flags = " ".join(country_flag(country) for country in countries) or "🌍"
    if warnings == 1:
        suffix = " · ⚠️ 1 source warning"
    elif warnings:
        suffix = f" · ⚠️ {warnings} source warnings"
    else:
        suffix = ""
    return f"🌍 Checked: {flags} · {len(source_items)} sources{suffix}"


def _job_to_mapping(item: SelectedJob | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(item, SelectedJob):
        return item.model_dump()
    return item


def render_digest(
    selected: Sequence[SelectedJob | Mapping[str, Any]],
    sources_or_payload: Sequence[SourceAttempt | Mapping[str, Any]] | Mapping[str, Any],
    now: datetime,
    profile: CandidateProfile,
) -> str:
    """Render selected jobs as plain Unicode digest cards using each track's icon and name."""
    selected_jobs = [_job_to_mapping(item) for item in selected]
    if not selected_jobs:
        return "💼 No new job matches this week.\n" + source_footer(sources_or_payload)

    track_map = profile.track_map()
    lane_counts = Counter(job["lane"] for job in selected_jobs)

    summary_bits: list[str] = []
    seen_lanes: set[str] = set()
    for track in profile.tracks:
        count = lane_counts.get(track.id, 0)
        if count:
            icon = clean_text(track.icon) or "🎯"
            name = clean_text(track.name) or track.id.replace("_", " ")
            summary_bits.append(f"{icon} {name} {count}")
            seen_lanes.add(track.id)
    for lane, count in lane_counts.items():
        if lane not in seen_lanes and count:
            fallback_name = clean_text(str(lane).replace("_", " "))
            summary_bits.append(f"🎯 {fallback_name} {count}")

    lines = [
        f"💼 JOB RADAR · {now.day} {now.strftime('%b').upper()}",
        f"{len(selected_jobs)} fresh matches · " + " · ".join(summary_bits),
        "",
    ]
    medals = ("🥇", "🥈", "🥉")
    for index, job in enumerate(selected_jobs):
        lane = str(job["lane"])
        track = track_map.get(lane)
        lane_icon = clean_text(track.icon) if track is not None else "🎯"
        lane_icon = lane_icon or "🎯"
        lane_name = clean_text(track.name) if track is not None else clean_text(lane.replace("_", " "))

        prefix = medals[index] if index < len(medals) else f"{index + 1}."
        flag = country_flag(job.get("country"))
        tags = [clean_text(sig) for sig in list(job.get("signals", ()))[:3] if clean_text(sig)]
        tag_segment = f" · {' · '.join(tags)}" if tags else ""
        why = clean_text(
            job.get("why")
            or job.get("fit_reason")
            or f"Strong {lane_name} match for the target profile",
            180,
        )
        eligibility = clean_text(job.get("work_authorization"))
        language = clean_text(job.get("language_requirement"))
        caveats = ""
        if eligibility:
            caveats += f" · 🛂 {eligibility}"
        if language:
            caveats += f" · 🗣 {language}"

        comp = compensation_label(job, profile)
        lines.extend(
            [
                f"{prefix} {lane_icon} {clean_text(job.get('title'), 100)}",
                f"🏢 {clean_text(job.get('company'), 55)} · 📍 {clean_text(job.get('location'), 70)} {flag}",
                f"{seniority_label(str(job.get('seniority', 'junior')))} · {lane_icon} {lane_name} · 🎯 {job['score']}/100{tag_segment}{caveats}",
                f"💡 {why}",
                *([comp] if comp else []),
                f"⏳ {deadline_label(job)}",
                f"🔗 {job['url']}",
                "",
            ]
        )

    lines.append(source_footer(sources_or_payload))
    message = "\n".join(lines).strip()
    max_chars = profile.limits.max_digest_chars
    if len(message) > max_chars:
        raise ValueError(f"rendered digest is {len(message)} chars; limit is {max_chars}")
    return message


def validate_digest(message: str, max_chars: int = DEFAULT_MAX_DIGEST_CHARS) -> None:
    """Validate digest invariants (header, plain Unicode, length, link count, no preamble)."""
    errors: list[str] = []
    if not message.startswith("💼"):
        errors.append("message must start with 💼")
    if "*" in message or "```" in message:
        errors.append("message contains forbidden Markdown")
    if len(message) > max_chars:
        errors.append(f"message exceeds {max_chars} characters")
    lines = message.splitlines()
    cards = sum(1 for line in lines if line.startswith("🔗 "))
    match_count = _MATCH_COUNT_RE.search(message)
    if match_count and cards != int(match_count.group(1)):
        errors.append(
            f"digest declares {match_count.group(1)} matches but contains {cards} links"
        )

    header_line = lines[0].lower() if lines else ""
    has_preamble = any(banned in header_line for banned in _BANNED_PREAMBLES)
    if not has_preamble and len(lines) > 1:
        summary_idx = next(
            (i for i in range(1, len(lines)) if _MATCH_COUNT_RE.match(lines[i])),
            None,
        )
        if summary_idx is not None:
            intro_end = summary_idx
        else:
            footer_idx = next(
                (i for i in range(len(lines) - 1, 0, -1) if lines[i].startswith("🌍 Checked: ")),
                len(lines),
            )
            intro_end = footer_idx
        for line in lines[1:intro_end]:
            stripped = line.strip().lower()
            if stripped and any(banned in stripped for banned in _BANNED_PREAMBLES):
                has_preamble = True
                break
    if has_preamble:
        errors.append("message contains a reasoning preamble")
    if errors:
        raise ValueError("; ".join(errors))
