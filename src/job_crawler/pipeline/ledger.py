"""Version-2 job ledger persistence, URL alias coalescing, and delivery promotion."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from job_crawler.models.job import VerifiedCandidate
from job_crawler.pipeline.normalize import (
    candidate_to_dict,
    canonicalize_url,
    clean_text,
    parse_datetime,
    record_urls,
)

LEDGER_VERSION = 2

SUPPRESSED_STATUSES: frozenset[str] = frozenset(
    {"reported", "legacy_seen", "pending_delivery"}
)

_STATUS_PRIORITY: dict[str, int] = {
    "pending_delivery": 0,
    "reported": 1,
    "legacy_seen": 2,
    "eligible_unreported": 3,
    "rejected": 4,
}

_LINKEDIN_URL_RE = re.compile(r"https?://(?:[^/]+\.)?linkedin\.com/")


def load_ledger(path: Path, legacy_path: Path | None = None) -> dict[str, Any]:
    """Load the v2 jobs.json ledger, migrating legacy seen_jobs.json if present."""
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
                data.setdefault("version", LEDGER_VERSION)
                return data
        except (json.JSONDecodeError, OSError):
            pass

    jobs: dict[str, dict[str, Any]] = {}
    if legacy_path is not None and legacy_path.exists():
        try:
            legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            legacy = []
        if isinstance(legacy, list):
            for raw_url in legacy:
                fingerprint = canonicalize_url(str(raw_url))
                if fingerprint:
                    jobs[fingerprint] = {
                        "url": str(raw_url),
                        "status": "legacy_seen",
                        "first_seen": None,
                        "last_seen": None,
                    }
    return {"version": LEDGER_VERSION, "jobs": jobs}


def save_ledger(path: Path, ledger: dict[str, Any]) -> Path:
    """Atomically persist the v2 ledger using a unique temp file in the target directory."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    resolved_parent = parent.resolve()
    target_path = resolved_parent / path.name

    rendered = json.dumps(ledger, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=resolved_parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return path


def coalesce_candidates(
    candidates: Sequence[VerifiedCandidate | Mapping[str, Any]],
    ledger: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Coalesce duplicate candidates sharing exact or ledger-known URL aliases."""
    ledger_jobs = ledger.get("jobs", {})
    if not isinstance(ledger_jobs, Mapping):
        ledger_jobs = {}

    groups: list[dict[str, Any]] = []
    for raw_item in candidates:
        if not isinstance(raw_item, (VerifiedCandidate, Mapping)):
            continue
        raw = candidate_to_dict(raw_item)
        urls = record_urls(raw)
        changed = True
        while changed:
            before = len(urls)
            for key, record in ledger_jobs.items():
                if not isinstance(record, Mapping):
                    continue
                known = record_urls({**record, "url": key})
                if urls & known:
                    urls |= known
            changed = len(urls) != before

        matching = [group for group in groups if urls & group["urls"]]
        rows = [raw]
        for group in matching:
            urls |= group["urls"]
            rows.extend(group["rows"])
            groups.remove(group)
        groups.append({"urls": urls, "rows": rows})

    result: list[dict[str, Any]] = []
    for group in groups:
        rows = sorted(
            group["rows"],
            key=lambda row: (
                not bool(canonicalize_url(clean_text(row.get("url")))),
                bool(_LINKEDIN_URL_RE.match(str(row.get("url", "")))),
                -len(clean_text(row.get("description"))),
                clean_text(row.get("url")),
            ),
        )
        job = dict(rows[0])
        job["url"] = canonicalize_url(clean_text(job.get("url")))
        job["alternate_urls"] = sorted(group["urls"] - {job["url"]})
        job["_previous_keys"] = [
            key
            for key, record in ledger_jobs.items()
            if isinstance(record, Mapping)
            and (record_urls({**record, "url": key}) & group["urls"])
        ]
        result.append(job)
    return result


def previous_record(job: Mapping[str, Any], ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Return the merged historical ledger record for a coalesced candidate."""
    ledger_jobs = ledger.get("jobs", {})
    if not isinstance(ledger_jobs, Mapping):
        return {}
    records = [
        ledger_jobs[key]
        for key in job.get("_previous_keys", ())
        if key in ledger_jobs and isinstance(ledger_jobs[key], Mapping)
    ]
    if not records:
        return {}

    primary = min(
        records,
        key=lambda rec: (
            _STATUS_PRIORITY.get(str(rec.get("status") or ""), 99),
            rec.get("content_hash") is None,
        ),
    )
    previous = dict(primary)
    first_seen_stamps = [rec["first_seen"] for rec in records if rec.get("first_seen")]
    if first_seen_stamps:
        previous["first_seen"] = min(
            first_seen_stamps,
            key=lambda s: parse_datetime(s) or datetime.max.replace(tzinfo=timezone.utc),
        )
    reported_stamps = [rec["reported_at"] for rec in records if rec.get("reported_at")]
    if reported_stamps:
        previous["reported_at"] = max(
            reported_stamps,
            key=lambda s: parse_datetime(s) or datetime.min.replace(tzinfo=timezone.utc),
        )
    return previous


def update_ledger(
    ledger: dict[str, Any],
    processed: Sequence[Mapping[str, Any]],
    selected: Sequence[Mapping[str, Any]],
    now: datetime,
    *,
    selected_status: Literal["reported", "pending_delivery"] = "reported",
) -> None:
    """Update the in-memory ledger with processed and selected candidate statuses."""
    ledger.setdefault("version", LEDGER_VERSION)
    jobs = ledger.setdefault("jobs", {})
    selected_urls = {job["url"] for job in selected if job.get("url")}
    now_utc = (
        now.replace(tzinfo=timezone.utc)
        if now.tzinfo is None
        else now.astimezone(timezone.utc)
    )
    timestamp = now_utc.isoformat()

    for job in processed:
        fingerprint = job.get("url")
        if not fingerprint:
            continue
        previous = previous_record(job, ledger)
        for key in job.get("_previous_keys", ()):
            jobs.pop(key, None)

        is_selected = fingerprint in selected_urls
        status = selected_status if is_selected else job["status"]
        if is_selected and selected_status == "reported":
            reported_at = timestamp
        else:
            reported_at = previous.get("reported_at")

        score = job.get("score")
        if score is None and status in SUPPRESSED_STATUSES:
            score = previous.get("score")

        entry = {
            "url": fingerprint,
            "alternate_urls": list(job.get("alternate_urls", ())),
            "title": clean_text(job.get("title")),
            "company": clean_text(job.get("company")),
            "country": job.get("country"),
            "lane": job.get("lane"),
            "score": score,
            "status": status,
            "rejection_reason": job.get("rejection_reason"),
            "content_hash": job.get("content_hash"),
            "first_seen": previous.get("first_seen") or timestamp,
            "last_seen": timestamp,
            "reported_at": reported_at,
        }
        if status == "pending_delivery" and previous.get("status") == "pending_delivery":
            source_hash = previous.get("source_content_hash") or job.get("source_content_hash")
        else:
            source_hash = job.get("source_content_hash") or previous.get("source_content_hash")
        if source_hash:
            entry["source_content_hash"] = source_hash
        jobs[fingerprint] = entry


def promote_pending_delivery(
    ledger: dict[str, Any],
    urls: Iterable[str],
    now: datetime | None = None,
) -> list[str]:
    """Promote matching `pending_delivery` ledger entries to `reported` after delivery succeeds."""
    jobs = ledger.get("jobs")
    if not isinstance(jobs, dict):
        return []

    target_urls = {canonical for raw in urls if (canonical := canonicalize_url(raw))}
    if not target_urls:
        return []

    run_now = now or datetime.now(timezone.utc)
    if run_now.tzinfo is None:
        run_now = run_now.replace(tzinfo=timezone.utc)
    else:
        run_now = run_now.astimezone(timezone.utc)
    timestamp = run_now.isoformat()
    promoted: list[str] = []

    for key, record in jobs.items():
        if not isinstance(record, dict) or record.get("status") != "pending_delivery":
            continue
        known_urls = record_urls({**record, "url": key})
        if key in target_urls or (known_urls & target_urls):
            record["status"] = "reported"
            record["reported_at"] = timestamp
            record["last_seen"] = timestamp
            promoted.append(key)

    return promoted
