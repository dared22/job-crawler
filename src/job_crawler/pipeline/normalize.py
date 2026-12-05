"""Text, datetime, URL, employer, seniority, and track normalization helpers."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from job_crawler.models.job import VerifiedCandidate
from job_crawler.models.profile import VALID_COUNTRY_CODES, CandidateProfile, EmployerTarget

TRACKING_PARAMS: frozenset[str] = frozenset(
    {
        "fbclid",
        "gclid",
        "gh_src",
        "ref",
        "referrer",
        "source",
        "trk",
        "trackingid",
        "utm_campaign",
        "utm_content",
        "utm_medium",
        "utm_source",
        "utm_term",
    }
)

COUNTRY_FLAGS: dict[str, str] = {
    "NO": "🇳🇴",
    "NL": "🇳🇱",
    "CH": "🇨🇭",
    "IE": "🇮🇪",
    "UK": "🇬🇧",
    "GB": "🇬🇧",
    "EU": "🇪🇺",
}

_CORPORATE_SUFFIX_RE = re.compile(
    r"\s+(inc|ltd|limited|llc|plc|ag|asa|as|bv|b v|sa|s a)$"
)
_SENIOR_TITLE_RE = re.compile(r"\b(senior|staff|principal|lead|director|head)\b")
_INTERN_RE = re.compile(r"\bintern(?:ships?|s)?\b")


def country_flag(code: str | None) -> str:
    """Return a flag emoji for an ISO-2/regional country code, or 🌍 as fallback."""
    if not code:
        return "🌍"
    normalized = clean_text(code).upper()
    if normalized in COUNTRY_FLAGS:
        return COUNTRY_FLAGS[normalized]
    if (
        len(normalized) == 2
        and normalized.isascii()
        and normalized.isalpha()
        and normalized in VALID_COUNTRY_CODES
    ):
        return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in normalized)
    return "🌍"


def normalize_job_country(value: object, default: str = "EU") -> str:
    """Normalize a candidate or source country field to uppercase, mapping GB -> UK."""
    code = clean_text(value or default).upper()
    if not code:
        code = default
    if code == "GB":
        return "UK"
    return code


def parse_datetime(value: object) -> datetime | None:
    """Parse an ISO-8601 datetime or YYYY-MM-DD date string into timezone-aware UTC."""
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    else:
        text = str(value).strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text, "%Y-%m-%d")
            except ValueError:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def clean_text(value: object, limit: int | None = None) -> str:
    """Normalize whitespace, strip forbidden Markdown markers, and optionally truncate."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.replace("```", "").replace("*", "")
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def canonicalize_url(raw_url: str) -> str:
    """Canonicalize an HTTP(S) job URL by stripping tracking params and normalizing hosts."""
    raw_url = str(raw_url or "").strip()
    if not raw_url:
        return ""
    try:
        parts = urlsplit(raw_url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"}:
        return ""
    host = (parts.hostname or "").lower()
    if not host:
        return ""
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/") or "/"

    if host == "finn.no":
        match = re.search(r"/(?:job/ad|fulltime/ad\.html)/(\d+)", path)
        query = dict(parse_qsl(parts.query))
        job_id = match.group(1) if match else query.get("finnkode")
        if job_id:
            return f"https://finn.no/job/ad/{job_id}"

    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        match = re.fullmatch(r"/jobs/view/(?:[^/]+-)?(\d+)", path)
        if match:
            return f"https://linkedin.com/jobs/view/{match.group(1)}"

    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=False)
        if key.lower() not in TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    query_pairs.sort()
    return urlunsplit(("https", host, path, urlencode(query_pairs), ""))


def normalized_employer(value: object) -> str:
    """Normalize an employer name by stripping punctuation and common corporate suffixes."""
    name = re.sub(r"[^a-z0-9]+", " ", clean_text(value).lower()).strip()
    return _CORPORATE_SUFFIX_RE.sub("", name).strip()


@lru_cache(maxsize=32)
def _cached_employer_alias_map(employers: tuple[EmployerTarget, ...]) -> dict[str, str]:
    alias_map: dict[str, str] = {}
    for employer in employers:
        canonical = normalized_employer(employer.name)
        if not canonical:
            continue
        alias_map[canonical] = canonical
        for alias in employer.aliases:
            norm_alias = normalized_employer(alias)
            if norm_alias:
                alias_map[norm_alias] = canonical
    return alias_map


def build_employer_alias_map(employers: Iterable[EmployerTarget]) -> dict[str, str]:
    """Map every normalized employer name and alias to its canonical normalized name."""
    items = employers if isinstance(employers, tuple) else tuple(employers)
    return dict(_cached_employer_alias_map(items))


def employer_key(job: Mapping[str, Any], profile: CandidateProfile) -> str:
    """Return the canonical employer key for alias deduplication and caps."""
    name = normalized_employer(job.get("company"))
    if not name:
        return ""
    alias_map = _cached_employer_alias_map(profile.priority_employers)
    return alias_map.get(name, name)


def priority_employer(job: Mapping[str, Any], profile: CandidateProfile) -> bool:
    """Return True if the job belongs to a configured priority employer or verified elite tier."""
    name = normalized_employer(job.get("company"))
    if name:
        alias_map = _cached_employer_alias_map(profile.priority_employers)
        if name in alias_map:
            return True
    return (
        job.get("employer_tier") == "elite"
        and bool(clean_text(job.get("employer_evidence")))
        and clean_text(job.get("employer_evidence_url")).startswith("https://")
    )


def combined_text(job: Mapping[str, Any]) -> str:
    """Concatenate and lowercase searchable text fields from a candidate record."""
    skills = job.get("skills")
    skills_text = " ".join(str(s) for s in skills) if isinstance(skills, (list, tuple)) else ""
    values = (
        job.get("title"),
        job.get("description"),
        job.get("requirements"),
        skills_text,
    )
    return clean_text(" ".join(str(value or "") for value in values)).lower()


def term_matches(term: str, text: str) -> bool:
    """Match a keyword term against lowercased text, preserving leading/trailing word spaces."""
    needle = term.lower()
    if not needle:
        return False
    if needle[0].isspace() or needle[-1].isspace():
        return needle in f" {text} "
    return needle in text


_LEGACY_VALID_LANES: frozenset[str] = frozenset(
    {"ai_research", "ai_engineering", "quant_ml", "data_science"}
)
_LEGACY_DATA_SCIENCE_TITLES: tuple[str, ...] = (
    "data scientist",
    "data science",
    "decision scientist",
    "product scientist",
)
_LEGACY_RESEARCH_TERMS: tuple[str, ...] = (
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
)
_LEGACY_QUANT_TERMS: tuple[str, ...] = (
    "quantitative",
    "quant developer",
    "systematic trading",
    "trading research",
    "market making",
    "asset management",
    "hedge fund",
    "pricing model",
)
_LEGACY_ML_TERMS: tuple[str, ...] = (
    "machine learning",
    "deep learning",
    "pytorch",
    "transformer",
    "llm",
    "foundation model",
    "artificial intelligence",
    " ai ",
)
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _legacy_clean_text(value: object) -> str:
    """Exact original clean_text behavior (strips '*', preserves code fences)."""
    return re.sub(r"\s+", " ", str(value or "")).strip().replace("*", "")


def _legacy_combined_text(job: Mapping[str, Any]) -> str:
    """Exact original combined_text behavior preserving code fences."""
    skills = job.get("skills")
    skills_text = " ".join(str(s) for s in skills) if isinstance(skills, (list, tuple)) else ""
    values = (
        job.get("title"),
        job.get("description"),
        job.get("requirements"),
        skills_text,
    )
    return _legacy_clean_text(" ".join(str(value or "") for value in values)).lower()


def legacy_infer_lane(job: Mapping[str, Any]) -> str:
    """Exact original OpenClaw lane inference with unpadded substring semantics."""
    explicit = str(job.get("lane", "")).strip().lower()
    if explicit in _LEGACY_VALID_LANES:
        return explicit
    text = _legacy_combined_text(job)
    title = _legacy_clean_text(job.get("title")).lower()
    if any(term in title for term in _LEGACY_DATA_SCIENCE_TITLES):
        return "data_science"
    if any(term in text for term in _LEGACY_RESEARCH_TERMS):
        return "ai_research"
    if any(term in text for term in _LEGACY_QUANT_TERMS) and any(
        term in text for term in _LEGACY_ML_TERMS
    ):
        return "quant_ml"
    return "ai_engineering"


def infer_lane(
    job: Mapping[str, Any],
    profile: CandidateProfile,
    *,
    legacy_mode: bool = False,
) -> str:
    """Resolve the best matching configured track ID from explicit lane or keyword overlap."""
    if legacy_mode:
        return legacy_infer_lane(job)

    track_map = profile.track_map()
    explicit = clean_text(job.get("lane")).lower()
    if explicit in track_map:
        return explicit

    title = clean_text(job.get("title")).lower()
    text = combined_text(job)

    best_track_id: str | None = None
    best_score: tuple[int, int] = (0, 0)
    for track in profile.tracks:
        title_hits = sum(1 for kw in track.title_keywords if term_matches(kw, title))
        body_hits = sum(1 for kw in track.body_keywords if term_matches(kw, text))
        candidate_score = (title_hits, body_hits)
        if candidate_score > best_score:
            best_score = candidate_score
            best_track_id = track.id

    if best_track_id is not None:
        return best_track_id

    for track in profile.tracks:
        if not track.require_priority_employer:
            return track.id
    return profile.tracks[0].id


def infer_seniority(
    job: Mapping[str, Any],
    *,
    legacy_mode: bool = False,
) -> str:
    """Infer normalized seniority tier from explicit field or posting text."""
    cleaner = _legacy_clean_text if legacy_mode else clean_text
    explicit = cleaner(job.get("seniority")).lower()
    if explicit:
        return explicit
    text = _legacy_combined_text(job) if legacy_mode else combined_text(job)
    has_intern = "intern" in text if legacy_mode else bool(_INTERN_RE.search(text))
    if has_intern or "summer placement" in text or "working student" in text:
        return "internship"
    if any(
        term in text
        for term in ("graduate", "new grad", "new-grad", "trainee", "entry level")
    ):
        return "graduate"
    title = cleaner(job.get("title")).lower()
    if _SENIOR_TITLE_RE.search(title):
        return "senior"
    return "junior"


def canonicalize_date_value(value: object) -> str:
    """Canonicalize date/datetime/ISO strings consistently for hashing and serialization."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        dt = (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
        return dt.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = clean_text(value)
    if not text:
        return ""
    if _DATE_ONLY_RE.match(text):
        return text
    parsed = parse_datetime(text)
    if parsed is not None:
        return parsed.isoformat()
    return text


def _canonicalize_deadline_for_hash(value: object) -> str:
    """Canonicalize equivalent date-only and midnight-UTC deadlines identically for hashing."""
    if value is None:
        return ""
    parsed = parse_datetime(value)
    if parsed is not None:
        return parsed.isoformat()
    return clean_text(value)


def _legacy_deadline_spellings(value: object) -> set[str]:
    """Return equivalent legacy deadline string representations for migration matching."""
    raw = _legacy_clean_text(value)
    spellings = {raw}
    if value is None or raw == "":
        return spellings

    if isinstance(value, date) and not isinstance(value, datetime):
        spellings.add(value.isoformat())

    parsed = parse_datetime(value)
    if parsed is not None:
        iso_utc = parsed.isoformat()
        spellings.add(iso_utc)
        spellings.add(iso_utc.replace("+00:00", "Z"))
        spellings.add(str(parsed))
        spellings.add(str(parsed).replace("+00:00", "Z"))
        naive = parsed.replace(tzinfo=None)
        spellings.add(naive.isoformat())
        spellings.add(str(naive))
        no_seconds = parsed.second == 0 and parsed.microsecond == 0
        if no_seconds:
            spellings.add(parsed.strftime("%Y-%m-%dT%H:%M+00:00"))
            spellings.add(parsed.strftime("%Y-%m-%dT%H:%MZ"))
            spellings.add(parsed.strftime("%Y-%m-%d %H:%M+00:00"))
            spellings.add(parsed.strftime("%Y-%m-%d %H:%MZ"))
            spellings.add(parsed.strftime("%Y-%m-%dT%H:%M"))
            spellings.add(parsed.strftime("%Y-%m-%d %H:%M"))
        if parsed.hour == 0 and parsed.minute == 0 and no_seconds:
            spellings.add(parsed.date().isoformat())

        # Include standard UTC offset spellings (e.g. +02:00, -05:00) supported by parse_datetime.
        offset_minutes = [h * 60 for h in range(-12, 15) if h != 0] + [
            -210, 210, 270, 330, 345, 390, 570, 630, 765,
        ]
        for mins in offset_minutes:
            local_dt = parsed.astimezone(timezone(timedelta(minutes=mins)))
            spellings.add(local_dt.isoformat())
            spellings.add(str(local_dt))
            if no_seconds:
                sign = "+" if mins >= 0 else "-"
                abs_m = abs(mins)
                off_colon = f"{sign}{abs_m // 60:02d}:{abs_m % 60:02d}"
                spellings.add(local_dt.strftime("%Y-%m-%dT%H:%M") + off_colon)
                spellings.add(local_dt.strftime("%Y-%m-%d %H:%M") + off_colon)
    return spellings


def legacy_content_hash(job: Mapping[str, Any]) -> str:
    """Compute the exact pre-upgrade content hash for backward-compatible suppression."""
    stable = {
        "title": _legacy_clean_text(job.get("title")),
        "company": _legacy_clean_text(job.get("company")),
        "location": _legacy_clean_text(job.get("location")),
        "description": _legacy_clean_text(job.get("description")),
        "deadline": _legacy_clean_text(job.get("deadline")),
        "requirements": _legacy_clean_text(job.get("requirements")),
    }
    payload = json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:20]


def legacy_content_hashes(job: Mapping[str, Any]) -> set[str]:
    """Compute legacy content hashes across equivalent deadline spellings for migration."""
    base = {
        "title": _legacy_clean_text(job.get("title")),
        "company": _legacy_clean_text(job.get("company")),
        "location": _legacy_clean_text(job.get("location")),
        "description": _legacy_clean_text(job.get("description")),
        "requirements": _legacy_clean_text(job.get("requirements")),
    }
    hashes: set[str] = set()
    for spelling in _legacy_deadline_spellings(job.get("deadline")):
        stable = {**base, "deadline": spelling}
        payload = json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")
        hashes.add(hashlib.sha256(payload).hexdigest()[:20])
    return hashes


def content_hash(job: Mapping[str, Any]) -> str:
    """Compute a deterministic 20-char SHA-256 fingerprint of stable posting content."""
    stable = {
        "title": clean_text(job.get("title")),
        "company": clean_text(job.get("company")),
        "location": clean_text(job.get("location")),
        "description": clean_text(job.get("description")),
        "deadline": _canonicalize_deadline_for_hash(job.get("deadline")),
        "requirements": clean_text(job.get("requirements")),
    }
    payload = json.dumps(stable, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:20]


def record_urls(job: Mapping[str, Any]) -> set[str]:
    """Extract exact, verified canonical HTTP(S) URLs; never infer identity from a title."""
    aliases = job.get("alternate_urls", ())
    alias_items = aliases if isinstance(aliases, (list, tuple)) else ()
    values = [job.get("url"), *alias_items]
    urls: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        canonical = canonicalize_url(value)
        if canonical:
            urls.add(canonical)
    return urls


def candidate_to_dict(candidate: VerifiedCandidate | Mapping[str, Any]) -> dict[str, Any]:
    """Convert a VerifiedCandidate or mapping into a mutable pipeline dict."""
    if isinstance(candidate, VerifiedCandidate):
        data = candidate.model_dump()
        data["alternate_urls"] = list(candidate.alternate_urls)
        data["signals"] = list(candidate.signals)
        if candidate.skills is not None:
            data["skills"] = list(candidate.skills)
        return data
    return dict(candidate)
