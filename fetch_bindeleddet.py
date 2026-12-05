#!/usr/bin/env python3
"""
Deterministic pre-fetch for bindeleddet.no, run by system cron BEFORE the
weekly job-crawler agent turn (see sources.md section 2 for why this exists:
apiv2.bindeleddet.no is a public unauthenticated JSON API backing the site's
SPA frontend).

Does the parts that don't need LLM judgment - fetch, dedup against
seen_jobs.json / jobs.json, and the deadline/staleness freshness gate - and
writes the survivors to state/bindeleddet_candidates.json for the agent to
`read`. Never writes to seen_jobs.json itself.

Works both inside the `job-crawler` virtual environment (reusing
`job_crawler.sources.bindeleddet` invariants) and under bare system Python 3
with stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from job_crawler.sources._utils import strip_html as _pkg_strip_html
    from job_crawler.sources.bindeleddet import (
        BINDELEDDET_API_URL as API_URL,
        BINDELEDDET_FRONTEND_URL_TMPL as FRONTEND_URL_TMPL,
    )
except ImportError:
    _pkg_strip_html = None
    API_URL = "https://apiv2.bindeleddet.no/jobs/"
    FRONTEND_URL_TMPL = "https://bindeleddet.no/jobs/{id}/"

BASE_DIR = Path(__file__).resolve().parent
SEEN_PATH = BASE_DIR / "state" / "seen_jobs.json"
LEDGER_PATH = BASE_DIR / "state" / "jobs.json"
OUT_PATH = BASE_DIR / "state" / "bindeleddet_candidates.json"
STALE_UNDATED_AFTER = timedelta(weeks=6)

TAG_RE = re.compile(r"<[^>]+>")


def strip_html(text: str) -> str:
    if _pkg_strip_html is not None:
        return _pkg_strip_html(text)
    return re.sub(r"\s+", " ", TAG_RE.sub(" ", text or "")).strip()


def _pipeline_clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().replace("*", "")


def _job_content_hash(job: dict, description: str) -> str:
    stable = {
        "title": _pipeline_clean(job.get("title")),
        "company": _pipeline_clean(job.get("company_name")),
        "location": _pipeline_clean(job.get("location")),
        "description": _pipeline_clean(description),
        "deadline": _pipeline_clean(job.get("deadline")),
        "requirements": "",
    }
    payload = json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:20]


def _normalize_url_key(url: str) -> str:
    return url.strip().rstrip("/")


def load_ledger_entries() -> dict[str, tuple[str, str | None, str | None]]:
    """Return normalized URL -> (status, content_hash, source_content_hash)."""
    try:
        ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
        entries: dict[str, tuple[str, str | None, str | None]] = {}
        priority = {"pending_delivery": 3, "reported": 2, "legacy_seen": 1}
        for fingerprint, record in ledger.get("jobs", {}).items():
            if not isinstance(record, dict):
                continue
            status = record.get("status")
            if status not in priority:
                continue
            raw_content = record.get("content_hash")
            content_hash = (
                raw_content.strip()
                if isinstance(raw_content, str) and raw_content.strip()
                else None
            )
            raw_source = record.get("source_content_hash")
            source_hash = (
                raw_source.strip()
                if isinstance(raw_source, str) and raw_source.strip()
                else None
            )
            urls = [fingerprint]
            raw_url = record.get("url")
            if isinstance(raw_url, str) and raw_url:
                urls.append(raw_url)
            for alias in record.get("alternate_urls", ()) or ():
                if isinstance(alias, str) and alias:
                    urls.append(alias)
            for candidate in urls:
                key = _normalize_url_key(candidate)
                if not key:
                    continue
                existing = entries.get(key)
                if existing is None or priority[status] > priority[existing[0]]:
                    entries[key] = (status, content_hash, source_hash)
        return entries
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        pass
    try:
        return {
            _normalize_url_key(url): ("legacy_seen", None, None)
            for url in json.loads(SEEN_PATH.read_text(encoding="utf-8"))
            if isinstance(url, str) and url.strip()
        }
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def load_seen() -> set[str]:
    """Return URLs unconditionally suppressed (pending_delivery or hashless reported/legacy)."""
    entries = load_ledger_entries()
    return {
        url
        for url, (status, content_hash, source_hash) in entries.items()
        if status == "pending_delivery" or (content_hash is None and source_hash is None)
    }


def _adapter_formatted_description(job: dict, body: str) -> str:
    """Match BindeleddetAdapter's description formatting for source_content_hash parity."""
    parts: list[str] = []
    if body:
        parts.append(body)
    meta_parts: list[str] = []
    job_type = re.sub(r"\s+", " ", str(job.get("job_type") or "")).strip()
    if job_type:
        meta_parts.append(f"Job type: {job_type}")
    year_levels = job.get("year_levels")
    if isinstance(year_levels, list) and year_levels:
        levels = ", ".join(
            re.sub(r"\s+", " ", str(lvl)).strip()
            for lvl in year_levels
            if re.sub(r"\s+", " ", str(lvl)).strip()
        )
        if levels:
            meta_parts.append(f"Year levels: {levels}")
    elif isinstance(year_levels, str) and year_levels.strip():
        meta_parts.append(f"Year levels: {year_levels.strip()}")
    if meta_parts:
        parts.append(" | ".join(meta_parts))
    return "\n".join(parts).strip()


def _adapter_source_hash(job: dict, body: str) -> str:
    """Compute source_content_hash from the same normalized fields as BindeleddetAdapter."""
    deadline_dt = parse_dt(job.get("deadline"))
    normalized_deadline = deadline_dt.isoformat() if deadline_dt is not None else ""
    stable = {
        "title": _pipeline_clean(job.get("title")),
        "company": _pipeline_clean(job.get("company_name")),
        "location": _pipeline_clean(job.get("location")),
        "description": _pipeline_clean(_adapter_formatted_description(job, body)),
        "deadline": _pipeline_clean(normalized_deadline),
        "requirements": "",
    }
    payload = json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:20]


def _should_suppress(
    url: str,
    job: dict,
    description: str,
    entries: dict[str, tuple[str, str | None, str | None]],
) -> bool:
    entry = entries.get(_normalize_url_key(url))
    if entry is None:
        return False
    status, content_hash, source_hash = entry
    if status == "pending_delivery":
        return True
    if content_hash is None and source_hash is None:
        return True
    if not description:
        return False
    if source_hash is not None and _adapter_source_hash(job, description) == source_hash:
        return True
    if content_hash is not None and _job_content_hash(job, description) == content_hash:
        return True
    return False


def fetch_jobs() -> list:
    req = urllib.request.Request(API_URL, headers={"User-Agent": "job-crawler/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_dt(value):
    if not value:
        return None
    normalized = str(value).strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def main() -> int:
    try:
        jobs = fetch_jobs()
    except Exception as exc:
        print(f"FETCH FAILED: {exc}", file=sys.stderr)
        return 1

    entries = load_ledger_entries()
    now = datetime.now(timezone.utc)

    candidates = []
    for job in jobs:
        url = FRONTEND_URL_TMPL.format(id=job["id"])
        description = strip_html(job.get("description", ""))
        if _should_suppress(url, job, description, entries):
            continue

        deadline = parse_dt(job.get("deadline"))
        created_at = parse_dt(job.get("created_at"))

        if deadline is not None and deadline < now:
            continue
        if deadline is None and created_at is not None and (now - created_at) > STALE_UNDATED_AFTER:
            continue

        candidates.append(
            {
                "id": job["id"],
                "url": url,
                "title": job.get("title"),
                "company_name": job.get("company_name"),
                "location": job.get("location"),
                "job_type": job.get("job_type"),
                "year_levels": job.get("year_levels"),
                "deadline": job.get("deadline"),
                "created_at": job.get("created_at"),
                "description": description,
            }
        )

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(
            {
                "fetched_at": now.isoformat(),
                "source": API_URL,
                "total_open_postings": len(jobs),
                "new_candidates": len(candidates),
                "candidates": candidates,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(f"bindeleddet: {len(jobs)} open postings, {len(candidates)} new candidates -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
