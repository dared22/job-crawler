"""Shared internal helpers for discovery source adapters."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from job_crawler.models.profile import CandidateProfile, VALID_COUNTRY_CODES, normalize_country_code
from job_crawler.models.source import SourceStatus

DEFAULT_HTTP_TIMEOUT = 20.0
DEFAULT_USER_AGENT = "job-crawler/0.1 (+https://github.com/job-crawler)"

BLOCKED_HTTP_STATUSES: frozenset[int] = frozenset({401, 403, 429})

TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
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

_SKIP_CONTENT_TAGS: frozenset[str] = frozenset(
    {"script", "style", "noscript", "svg", "template"}
)
_BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)

_BOARD_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+$")

# Explicit country/region names (take precedence over ambiguous city names like "Cambridge").
_COUNTRY_NAME_PHRASES: tuple[tuple[str, str], ...] = (
    ("northern ireland", "UK"),
    ("united kingdom", "UK"),
    ("great britain", "UK"),
    ("the netherlands", "NL"),
    ("united states", "US"),
    ("remote - europe", "EU"),
    ("remote (europe)", "EU"),
    ("europe remote", "EU"),
    ("eu remote", "EU"),
    ("norway", "NO"),
    ("norge", "NO"),
    ("netherlands", "NL"),
    ("holland", "NL"),
    ("nederland", "NL"),
    ("switzerland", "CH"),
    ("schweiz", "CH"),
    ("suisse", "CH"),
    ("svizzera", "CH"),
    ("ireland", "IE"),
    ("éire", "IE"),
    ("eire", "IE"),
    ("england", "UK"),
    ("scotland", "UK"),
    ("wales", "UK"),
    ("u.k.", "UK"),
    ("germany", "DE"),
    ("deutschland", "DE"),
    ("france", "FR"),
    ("sweden", "SE"),
    ("sverige", "SE"),
    ("denmark", "DK"),
    ("danmark", "DK"),
    ("finland", "FI"),
    ("suomi", "FI"),
    ("belgium", "BE"),
    ("austria", "AT"),
    ("österreich", "AT"),
    ("spain", "ES"),
    ("españa", "ES"),
    ("italy", "IT"),
    ("italia", "IT"),
    ("poland", "PL"),
    ("polska", "PL"),
    ("portugal", "PT"),
    ("luxembourg", "LU"),
    ("u.s.a.", "US"),
    ("u.s.", "US"),
    ("usa", "US"),
    ("canada", "CA"),
    ("singapore", "SG"),
    ("australia", "AU"),
    ("europe", "EU"),
    ("emea", "EU"),
)

# City/state/region names used when no explicit country name or ISO-2 code is present.
_CITY_PHRASES: tuple[tuple[str, str], ...] = (
    ("the hague", "NL"),
    ("den haag", "NL"),
    ("new york", "US"),
    ("san francisco", "US"),
    ("los angeles", "US"),
    ("mountain view", "US"),
    ("menlo park", "US"),
    ("palo alto", "US"),
    ("washington, dc", "US"),
    ("washington dc", "US"),
    ("st. gallen", "CH"),
    ("st gallen", "CH"),
    ("sophia antipolis", "FR"),
    ("oslo", "NO"),
    ("bergen", "NO"),
    ("trondheim", "NO"),
    ("stavanger", "NO"),
    ("tromsø", "NO"),
    ("tromso", "NO"),
    ("lysaker", "NO"),
    ("fornebu", "NO"),
    ("drammen", "NO"),
    ("sandvika", "NO"),
    ("kristiansand", "NO"),
    ("ålesund", "NO"),
    ("alesund", "NO"),
    ("amsterdam", "NL"),
    ("rotterdam", "NL"),
    ("utrecht", "NL"),
    ("eindhoven", "NL"),
    ("delft", "NL"),
    ("groningen", "NL"),
    ("leiden", "NL"),
    ("haarlem", "NL"),
    ("zurich", "CH"),
    ("zürich", "CH"),
    ("geneva", "CH"),
    ("genève", "CH"),
    ("genf", "CH"),
    ("basel", "CH"),
    ("bern", "CH"),
    ("lausanne", "CH"),
    ("zug", "CH"),
    ("winterthur", "CH"),
    ("dublin", "IE"),
    ("cork", "IE"),
    ("galway", "IE"),
    ("limerick", "IE"),
    ("london", "UK"),
    ("edinburgh", "UK"),
    ("manchester", "UK"),
    ("cambridge", "UK"),
    ("oxford", "UK"),
    ("bristol", "UK"),
    ("belfast", "UK"),
    ("glasgow", "UK"),
    ("birmingham", "UK"),
    ("leeds", "UK"),
    ("berlin", "DE"),
    ("munich", "DE"),
    ("münchen", "DE"),
    ("frankfurt", "DE"),
    ("hamburg", "DE"),
    ("stuttgart", "DE"),
    ("cologne", "DE"),
    ("köln", "DE"),
    ("düsseldorf", "DE"),
    ("dusseldorf", "DE"),
    ("paris", "FR"),
    ("lyon", "FR"),
    ("toulouse", "FR"),
    ("marseille", "FR"),
    ("grenoble", "FR"),
    ("stockholm", "SE"),
    ("gothenburg", "SE"),
    ("göteborg", "SE"),
    ("malmö", "SE"),
    ("malmo", "SE"),
    ("uppsala", "SE"),
    ("lund", "SE"),
    ("copenhagen", "DK"),
    ("københavn", "DK"),
    ("aarhus", "DK"),
    ("odense", "DK"),
    ("helsinki", "FI"),
    ("espoo", "FI"),
    ("tampere", "FI"),
    ("turku", "FI"),
    ("brussels", "BE"),
    ("bruxelles", "BE"),
    ("antwerp", "BE"),
    ("ghent", "BE"),
    ("leuven", "BE"),
    ("vienna", "AT"),
    ("wien", "AT"),
    ("graz", "AT"),
    ("linz", "AT"),
    ("madrid", "ES"),
    ("barcelona", "ES"),
    ("valencia", "ES"),
    ("seville", "ES"),
    ("milan", "IT"),
    ("milano", "IT"),
    ("rome", "IT"),
    ("roma", "IT"),
    ("turin", "IT"),
    ("torino", "IT"),
    ("bologna", "IT"),
    ("warsaw", "PL"),
    ("warszawa", "PL"),
    ("krakow", "PL"),
    ("kraków", "PL"),
    ("wroclaw", "PL"),
    ("wrocław", "PL"),
    ("gdansk", "PL"),
    ("lisbon", "PT"),
    ("lisboa", "PT"),
    ("porto", "PT"),
    ("seattle", "US"),
    ("boston", "US"),
    ("austin", "US"),
    ("chicago", "US"),
    ("california", "US"),
    ("nyc", "US"),
    ("toronto", "CA"),
    ("vancouver", "CA"),
    ("montreal", "CA"),
    ("montréal", "CA"),
    ("ottawa", "CA"),
    ("waterloo", "CA"),
    ("sydney", "AU"),
    ("melbourne", "AU"),
    ("brisbane", "AU"),
)

_COUNTRY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)", re.IGNORECASE), code)
    for phrase, code in _COUNTRY_NAME_PHRASES
)

_CITY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)", re.IGNORECASE), code)
    for phrase, code in _CITY_PHRASES
)

# US state abbreviations that do not collide with common European/target ISO-2 codes.
_US_ONLY_STATE_CODES: frozenset[str] = frozenset(
    {
        "AK", "AZ", "CT", "DC", "FL", "HI", "IA", "KS", "KY", "MI", "MN", "MS",
        "NC", "ND", "NH", "NJ", "NM", "NV", "NY", "OH", "OK", "OR", "RI", "SD",
        "TN", "TX", "UT", "VT", "WA", "WI", "WV", "WY",
    }
)

# ISO-2 country codes that also collide with US state abbreviations (e.g. CA=California/Canada,
# DE=Delaware/Germany, MA=Massachusetts/Morocco). Evaluated after explicit city matches so
# "San Francisco, CA" resolves to US while "Bonn, DE" still resolves to DE.
_AMBIGUOUS_STATE_COUNTRY_CODES: frozenset[str] = frozenset(
    {
        "AL", "AR", "CA", "CO", "DE", "GA", "ID", "IL", "IN", "LA",
        "MA", "MD", "ME", "MO", "MT", "NE", "PA", "SC", "SD", "VA",
    }
)

# Split location strings into comma/semicolon/slash/pipe/paren segments for ISO-2 code detection.
_SEGMENT_SPLIT_RE = re.compile(r"[,;/|()]+")

COUNTRY_NAMES: dict[str, str] = {
    "NO": "Norway",
    "NL": "Netherlands",
    "CH": "Switzerland",
    "IE": "Ireland",
    "UK": "United Kingdom",
    "GB": "United Kingdom",
    "DE": "Germany",
    "FR": "France",
    "SE": "Sweden",
    "DK": "Denmark",
    "FI": "Finland",
    "BE": "Belgium",
    "AT": "Austria",
    "ES": "Spain",
    "IT": "Italy",
    "PL": "Poland",
    "PT": "Portugal",
    "LU": "Luxembourg",
    "US": "United States",
    "CA": "Canada",
    "SG": "Singapore",
    "AU": "Australia",
    "EU": "Europe",
}


class _TextHTMLParser(HTMLParser):
    """HTMLParser that removes script/style blocks and preserves readable spacing."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _SKIP_CONTENT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth == 0 and lower in _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_CONTENT_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth == 0 and lower in _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._skip_depth == 0 and lower in _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def get_text(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._parts)).strip()


def strip_html(raw: str | None, *, unescape_first: bool = False) -> str:
    """Strip HTML tags and script/style blocks into clean single-spaced plain text."""
    if not raw:
        return ""
    text = html.unescape(raw) if unescape_first else raw
    parser = _TextHTMLParser()
    parser.feed(text)
    parser.close()
    return parser.get_text()


def clean_text(value: object) -> str:
    """Normalize arbitrary scalar values into trimmed single-spaced text."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def is_safe_http_url(url: str | None) -> bool:
    """Return True only for well-formed http/https URLs with a non-empty host."""
    if not isinstance(url, str):
        return False
    stripped = url.strip()
    if not stripped or any(ch.isspace() or ord(ch) < 32 for ch in stripped):
        return False
    try:
        parts = urlsplit(stripped)
    except ValueError:
        return False
    return parts.scheme.lower() in {"http", "https"} and bool(parts.hostname)


def strip_tracking_params(url: str) -> str:
    """Remove tracking query parameters while keeping the URL's scheme and path."""
    stripped = url.strip()
    parts = urlsplit(stripped)
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=False)
        if key.lower() not in TRACKING_QUERY_PARAMS and not key.lower().startswith("utm_")
    ]
    query_pairs.sort()
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, urlencode(query_pairs), ""))


def is_safe_board_slug(slug: str) -> bool:
    """Ensure ATS board slugs cannot inject path segments or traversal."""
    return bool(slug) and ".." not in slug and bool(_BOARD_SLUG_RE.fullmatch(slug))


def build_http_client(timeout: float = DEFAULT_HTTP_TIMEOUT) -> httpx.Client:
    """Create a configured httpx.Client with explicit timeout and clean User-Agent."""
    return httpx.Client(
        timeout=timeout,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        follow_redirects=True,
    )


def classify_http_status(status_code: int) -> SourceStatus:
    """Classify a non-2xx HTTP status into a SourceAttempt status."""
    return "blocked" if status_code in BLOCKED_HTTP_STATUSES else "error"


def parse_iso_datetime(value: object) -> datetime | None:
    """Parse an ISO-8601 timestamp or YYYY-MM-DD date string into UTC datetime."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def try_normalize_country(value: object) -> str | None:
    """Return a normalized ISO-2 country code if valid, otherwise None."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        return normalize_country_code(cleaned, strict=True)
    except ValueError:
        return None


def infer_country(
    location: str | None,
    *,
    default_country: str | None = None,
    preferred_countries: Sequence[str] = (),
) -> str | None:
    """Infer and normalize an ISO-2 country code from a free-text location string."""
    default_code = try_normalize_country(default_country)
    if not location or not location.strip():
        return default_code

    text = location.strip()
    exact = try_normalize_country(text)
    if exact is not None:
        return exact

    country_matches: list[tuple[int, str]] = []
    for pattern, code in _COUNTRY_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            country_matches.append((match.start(), code))

    city_matches: list[tuple[int, str]] = []
    for pattern, code in _CITY_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            city_matches.append((match.start(), code))

    unambiguous_code_matches: list[tuple[int, str]] = []
    ambiguous_code_matches: list[tuple[int, str]] = []
    pos = 0
    for segment in _SEGMENT_SPLIT_RE.split(text):
        token = segment.strip()
        if len(token) == 2 and token.isascii() and token.isupper() and token.isalpha():
            if token in _US_ONLY_STATE_CODES:
                unambiguous_code_matches.append((pos, "US"))
            elif token == "GB":
                unambiguous_code_matches.append((pos, "UK"))
            elif token in _AMBIGUOUS_STATE_COUNTRY_CODES:
                ambiguous_code_matches.append((pos, token))
            elif token in VALID_COUNTRY_CODES:
                unambiguous_code_matches.append((pos, token))
        pos += len(segment) + 1

    # Precedence: explicit country names > unambiguous ISO-2/US-state codes >
    # city names ("San Francisco, CA" -> US, "Cambridge, MA, US" -> US) >
    # state-colliding ISO-2 codes ("Bonn, DE" -> DE).
    multi_office = any(sep in text for sep in (";", "/", "|"))
    ordered_codes: list[str] = []
    for bucket in (
        country_matches,
        unambiguous_code_matches,
        city_matches,
        ambiguous_code_matches,
    ):
        if bucket and (not ordered_codes or multi_office):
            bucket.sort(key=lambda item: item[0])
            for _, code in bucket:
                if code not in ordered_codes:
                    ordered_codes.append(code)

    if ordered_codes:
        preferred_set = {
            norm for raw in preferred_countries if (norm := try_normalize_country(raw)) is not None
        }
        for code in ordered_codes:
            if code in preferred_set:
                return code
        return ordered_codes[0]

    return default_code


def fallback_attempt_country(profile: CandidateProfile, explicit: str | None = None) -> str:
    """Resolve a valid ISO-2 country code for SourceAttempt reporting."""
    if explicit:
        normalized = try_normalize_country(explicit)
        if normalized:
            return normalized
    if profile.geography.primary_countries:
        return profile.geography.primary_countries[0]
    if profile.geography.secondary_countries:
        return profile.geography.secondary_countries[0]
    return "EU"


def country_display_name(code: str) -> str:
    """Return a human-readable country name for search query generation."""
    normalized = try_normalize_country(code) or code.upper()
    return COUNTRY_NAMES.get(normalized, normalized)
