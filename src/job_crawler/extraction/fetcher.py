"""Stage B HTTP posting fetcher with SSRF guards, absolute deadlines, and bounded streaming."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import threading
import time
import unicodedata
import zlib
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from contextvars import ContextVar
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx
from pydantic import BaseModel, ConfigDict

from job_crawler.sources._utils import DEFAULT_HTTP_TIMEOUT, DEFAULT_USER_AGENT, strip_html

DEFAULT_MAX_PAGE_CHARS = 20_000
DEFAULT_MAX_RESPONSE_BYTES = 512_000
MAX_REDIRECTS = 5

DNSResolver = Callable[[str, int], Sequence[str]]

_FETCH_DEADLINE: ContextVar[float | None] = ContextVar("_FETCH_DEADLINE", default=None)
_FETCH_CLOCK: ContextVar[Callable[[], float]] = ContextVar(
    "_FETCH_CLOCK", default=time.monotonic
)

CLOSED_POSTING_PHRASES: tuple[str, ...] = (
    "no longer accepting applications",
    "position has been filled",
    "this position is closed",
    "position is closed",
    "position closed",
    "this job is closed",
    "job is closed",
    "job closed",
    "vacancy has closed",
    "vacancy closed",
    "role has been filled",
    "this role has been filled",
    "this job is no longer available",
    "job is no longer available",
    "this posting is no longer available",
    "posting is no longer available",
    "this position is no longer available",
    "this position is no longer open",
    "application deadline has passed",
    "applications are now closed",
    "applications are closed",
    "we are no longer hiring for this role",
    "sorry, this job is closed",
    "posting has expired",
    "this job has expired",
    "job has expired",
)

# Norwegian closure banners are matched at clause boundaries so active ads that say
# "stillingen kan bli besatt før søknadsfristen er utløpt" are never falsely rejected.
_NORWEGIAN_CLOSED_POSTING_RE = re.compile(
    r"(?:^|[.!?:;\n]\s*)(?:beklager,\s*|obs:\s*)?(?:denne\s+)?"
    r"(annonsen er utløpt|stillingsannonsen er utløpt|søknadsfristen er utløpt|"
    r"fristen er utløpt|stillingen er besatt|denne annonsen er inaktiv)"
    r"(?=$|[.!?:;,\n]|\s+(?:og\s+kan\s+ikke|for\s+denne))",
    re.IGNORECASE,
)

AUTH_WALL_PHRASES: tuple[str, ...] = (
    "sign in to continue",
    "sign in to view",
    "sign in to apply",
    "log in to continue",
    "log in to view",
    "log in to your account",
    "please sign in",
    "please log in",
    "join linkedin",
    "create an account to view",
    "authentication required",
)

_AUTH_PATH_SEGMENTS: frozenset[str] = frozenset(
    {"login", "signin", "sign-in", "log-in", "auth", "sso", "oauth", "account"}
)

_GENERIC_INDEX_PATHS: frozenset[str] = frozenset(
    {
        "/",
        "/careers",
        "/career",
        "/jobs",
        "/open-positions",
        "/open-roles",
        "/positions",
        "/vacancies",
        "/search",
        "/404",
        "/not-found",
    }
)

_INDEX_LISTING_MARKERS: tuple[str, ...] = (
    "open positions",
    "open roles",
    "browse jobs",
    "filter by department",
    "filter by location",
    "view all jobs",
    "view all roles",
    "view all positions",
    "all open roles",
    "search jobs",
    "explore our culture",
)

_INDIVIDUAL_SECTION_HEADINGS: tuple[str, ...] = (
    "responsibilities",
    "what you'll do",
    "what you will do",
    "qualifications",
    "requirements",
    "about the role",
    "about this role",
    "who you are",
    "your profile",
    "we are looking for",
    "apply for this job",
    "apply for this role",
)

_INDIVIDUAL_DESCRIPTION_CUES: tuple[str, ...] = (
    *_INDIVIDUAL_SECTION_HEADINGS,
    "about you",
    "you will",
    "join our",
    "salary",
    "compensation",
    "experience with",
    "working with",
    "building ",
    "build ",
    "develop ",
    "research ",
    "location:",
)

_ALLOWED_CONTENT_TYPES: tuple[str, ...] = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/xml",
    "text/xml",
)

_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
)

_TITLE_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "your", "our",
        "job", "jobs", "role", "position", "opening", "opportunity", "apply",
        "remote", "hybrid", "full", "time", "part",
    }
)

_SHORT_DOMAIN_TOKENS: frozenset[str] = frozenset(
    {"ai", "ml", "dl", "cv", "rl", "qa", "go", "js", "ts", "c#", "r"}
)

_JSON_LD_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""",
    re.IGNORECASE | re.DOTALL,
)


class FetchedPage(BaseModel):
    """Result of fetching and cleaning a single job posting page."""

    model_config = ConfigDict(frozen=True)

    url: str
    final_url: str | None = None
    status_code: int | None = None
    ok: bool = False
    text: str = ""
    truncated: bool = False
    is_closed: bool = False
    closed_phrase: str | None = None
    is_auth_wall: bool = False
    auth_wall_reason: str | None = None
    has_job_posting_schema: bool = False
    job_posting_count: int = 0
    structured_title: str | None = None
    structured_location: str | None = None
    structured_country: str | None = None
    structured_url: str | None = None
    main_text: str = ""
    main_block_text: str = ""
    block_text: str = ""
    error: str | None = None


def is_public_ip(address: str) -> bool:
    """Return True only if address is a globally routable public IPv4/IPv6 address."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def _default_dns_resolver(hostname: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        if ip_str not in seen:
            seen.append(ip_str)
    return seen


def _resolve_with_deadline(
    resolve_fn: DNSResolver,
    hostname: str,
    port: int,
    *,
    timeout: float | None,
) -> list[str]:
    if timeout is None:
        return list(resolve_fn(hostname, port))
    if timeout <= 0:
        raise TimeoutError(f"Fetch time budget exceeded before resolving {hostname!r}")

    result_box: list[list[str]] = []
    error_box: list[BaseException] = []
    done = threading.Event()

    def _worker() -> None:
        try:
            result_box.append(list(resolve_fn(hostname, port)))
        except BaseException as exc:  # pragma: no cover - surfaced on caller thread
            error_box.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    if not done.wait(timeout=timeout):
        raise TimeoutError(f"DNS resolution timed out for {hostname!r}")
    if error_box:
        raise error_box[0]
    return result_box[0] if result_box else []


def verify_public_host(
    hostname: str,
    port: int,
    *,
    resolver: DNSResolver | None = None,
    timeout: float | None = None,
) -> list[str]:
    """Resolve hostname within timeout and confirm every IP is globally routable."""
    cleaned = hostname.rstrip(".").lower()
    if not cleaned:
        raise ValueError("Hostname must be non-empty")

    try:
        ipaddress.ip_address(cleaned)
    except ValueError:
        is_literal = False
    else:
        is_literal = True

    if is_literal:
        if not is_public_ip(cleaned):
            raise ValueError(f"Blocked non-public destination IP: {cleaned}")
        return [cleaned]

    resolve_fn = resolver or _default_dns_resolver
    try:
        raw_ips = _resolve_with_deadline(resolve_fn, cleaned, port, timeout=timeout)
    except TimeoutError as exc:
        raise ValueError(str(exc)) from exc
    except OSError as exc:
        raise ValueError(f"DNS resolution failed for {cleaned!r}: {exc}") from exc

    if not raw_ips:
        raise ValueError(f"DNS resolution returned no addresses for {cleaned!r}")

    validated: list[str] = []
    for raw_ip in raw_ips:
        ip_str = str(raw_ip).strip()
        if not is_public_ip(ip_str):
            raise ValueError(
                f"Blocked non-public resolved IP {ip_str!r} for host {cleaned!r}"
            )
        if ip_str not in validated:
            validated.append(ip_str)
    return validated


class _DeadlineNetworkStream(httpcore.NetworkStream):
    """NetworkStream wrapper enforcing the currently active fetch's absolute deadline.

    Reads _FETCH_DEADLINE and _FETCH_CLOCK dynamically on every operation so a pooled
    keep-alive connection reused by a later fetch gets that fetch's fresh budget.
    """

    def __init__(self, inner: httpcore.NetworkStream) -> None:
        self._inner = inner

    def _effective_timeout(
        self,
        timeout: float | None,
        error_cls: type[httpcore.TimeoutException],
    ) -> float | None:
        deadline = _FETCH_DEADLINE.get()
        if deadline is None:
            return timeout
        clock = _FETCH_CLOCK.get()
        remaining = deadline - clock()
        if remaining <= 0:
            raise error_cls("Fetch time budget exceeded")
        if timeout is None:
            return remaining
        return min(timeout, remaining)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        effective = self._effective_timeout(timeout, httpcore.ReadTimeout)
        return self._inner.read(max_bytes, timeout=effective)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        effective = self._effective_timeout(timeout, httpcore.WriteTimeout)
        self._inner.write(buffer, timeout=effective)

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self,
        ssl_context: Any,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        effective = self._effective_timeout(timeout, httpcore.ConnectTimeout)
        tls_stream = self._inner.start_tls(
            ssl_context,
            server_hostname=server_hostname,
            timeout=effective,
        )
        return _DeadlineNetworkStream(tls_stream)

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _PublicOnlyNetworkBackend(httpcore.SyncBackend):
    """SyncBackend that validates public IPs and pins TCP connects under one deadline."""

    def __init__(self, *, resolver: DNSResolver | None = None) -> None:
        super().__init__()
        self._resolver = resolver

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ) -> httpcore.NetworkStream:
        clock = _FETCH_CLOCK.get()
        deadline = _FETCH_DEADLINE.get()
        if deadline is None and timeout is not None:
            deadline = clock() + max(0.001, float(timeout))

        def _remaining() -> float | None:
            if deadline is None:
                return timeout
            rem = deadline - clock()
            if rem <= 0:
                raise httpcore.ConnectTimeout("Fetch time budget exceeded")
            return min(timeout, rem) if timeout is not None else rem

        try:
            dns_timeout = _remaining()
            public_ips = verify_public_host(
                host,
                port,
                resolver=self._resolver,
                timeout=dns_timeout,
            )
        except httpcore.ConnectTimeout:
            raise
        except ValueError as exc:
            if "timed out" in str(exc).lower() or "budget exceeded" in str(exc).lower():
                raise httpcore.ConnectTimeout(str(exc)) from exc
            raise httpcore.ConnectError(str(exc)) from exc

        last_exc: Exception | None = None
        for ip in public_ips:
            attempt_timeout = _remaining()
            try:
                stream = super().connect_tcp(
                    ip,
                    port,
                    timeout=attempt_timeout,
                    local_address=local_address,
                    socket_options=socket_options,  # type: ignore[arg-type]
                )
                return _DeadlineNetworkStream(stream)
            except Exception as exc:
                last_exc = exc
        assert last_exc is not None
        raise last_exc


class PublicOnlyHTTPTransport(httpx.HTTPTransport):
    """HTTPTransport enforcing public-only destinations and absolute deadlines at connect time."""

    def __init__(
        self,
        *,
        resolver: DNSResolver | None = None,
        verify: bool = True,
    ) -> None:
        super().__init__(verify=verify, trust_env=False)
        ssl_context = httpx.create_ssl_context(verify=verify, trust_env=False)
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            network_backend=_PublicOnlyNetworkBackend(resolver=resolver),
        )


def build_safe_fetch_client(
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    dns_resolver: DNSResolver | None = None,
) -> httpx.Client:
    """Create an httpx.Client locked to PublicOnlyHTTPTransport with trust_env=False."""
    return httpx.Client(
        timeout=timeout,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept-Encoding": "identity",
        },
        follow_redirects=False,
        trust_env=False,
        transport=PublicOnlyHTTPTransport(resolver=dns_resolver),
    )


def validate_fetch_url(url: str) -> str:
    """Validate scheme, httpx URL syntax, reject credentials, and block private/local hosts."""
    if not isinstance(url, str):
        raise ValueError("URL must be a string")
    stripped = url.strip()
    if not stripped or any(ch.isspace() or ord(ch) < 32 for ch in stripped):
        raise ValueError(f"Invalid URL: {url!r}")
    try:
        parts = urlsplit(stripped)
        _ = parts.port
        httpx.URL(stripped)
    except (ValueError, httpx.InvalidURL) as exc:
        raise ValueError(f"Malformed URL: {url!r}") from exc

    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(
            f"Unsupported URL scheme {parts.scheme!r}: only http and https are allowed"
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs with embedded credentials are not allowed")

    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise ValueError(f"URL is missing a hostname: {url!r}")

    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (
            host == "localhost"
            or any(host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES)
            or "." not in host
        ):
            raise ValueError(f"Blocked non-public or local hostname: {host!r}") from None
    else:
        if not is_public_ip(host):
            raise ValueError(f"Blocked non-public IP address: {host!r}")

    return stripped


_HTML_SKIP_TAGS: frozenset[str] = frozenset(
    {"script", "style", "noscript", "svg", "template"}
)
_HTML_SITE_CHROME_TAGS: frozenset[str] = frozenset({"nav", "header", "footer"})
_HTML_CONTENT_SCOPE_TAGS: frozenset[str] = frozenset({"main", "article"})
_HTML_BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl",
        "dt", "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5",
        "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
        "table", "td", "th", "tr", "ul",
    }
)


class _StructuredHTMLParser(HTMLParser):
    """Extract block-delimited text, optionally skipping site-level chrome only.

    When skip_chrome=True:
    - Always skips <nav> and non-text tags (<script>/<style>/etc.).
    - Skips <header> and <footer> ONLY when outside <main>/<article>, preserving
      posting-scoped headings like <main><header><h1>Role Title</h1></header></main>.
    """

    def __init__(
        self,
        *,
        skip_chrome: bool = False,
        collapse_inline_breaks: bool = False,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_chrome = skip_chrome
        self._collapse_inline_breaks = collapse_inline_breaks
        self._content_depth = 0
        self._pre_depth = 0
        self._skip_stack: list[str] = []
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _HTML_SKIP_TAGS:
            self._skip_stack.append(lower)
            return
        if self._skip_stack:
            if lower == self._skip_stack[-1]:
                self._skip_stack.append(lower)
            return
        if lower in _HTML_CONTENT_SCOPE_TAGS:
            self._content_depth += 1
        if self._skip_chrome:
            if lower in _HTML_SITE_CHROME_TAGS and self._content_depth == 0:
                self._skip_stack.append(lower)
                return
        if lower == "pre":
            self._pre_depth += 1
        if lower == "br" and self._collapse_inline_breaks:
            self._parts.append(" ")
        elif lower in _HTML_BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if self._skip_stack:
            if lower == self._skip_stack[-1]:
                self._skip_stack.pop()
            return
        if lower in _HTML_CONTENT_SCOPE_TAGS and self._content_depth > 0:
            self._content_depth -= 1
        if lower == "pre" and self._pre_depth > 0:
            self._pre_depth -= 1
        if lower == "br" and self._collapse_inline_breaks:
            self._parts.append(" ")
        elif lower in _HTML_BLOCK_TAGS:
            self._parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if not self._skip_stack:
            if lower == "br" and self._collapse_inline_breaks:
                self._parts.append(" ")
            elif lower in _HTML_BLOCK_TAGS:
                self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_stack and data:
            if self._collapse_inline_breaks and self._pre_depth == 0:
                # For closure matching, collapse source-formatting newlines inside ordinary
                # text nodes so only structural HTML blocks create clause boundaries.
                self._parts.append(re.sub(r"[\r\n]+", " ", data))
            else:
                self._parts.append(data)

    def get_block_text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _html_to_block_text(
    raw_html: str,
    *,
    skip_chrome: bool = False,
    collapse_inline_breaks: bool = False,
) -> str:
    if not raw_html:
        return ""
    parser = _StructuredHTMLParser(
        skip_chrome=skip_chrome,
        collapse_inline_breaks=collapse_inline_breaks,
    )
    parser.feed(raw_html)
    parser.close()
    return parser.get_block_text()


def html_to_text(raw_html: str) -> str:
    """Convert raw HTML into clean, readable plain text."""
    return strip_html(raw_html)


def detect_closed_posting(text: str) -> str | None:
    """Return the first closed-posting phrase found in text, or None."""
    if not text:
        return None
    lowered = re.sub(r"\s+", " ", text).lower()
    for phrase in CLOSED_POSTING_PHRASES:
        if phrase in lowered:
            return phrase
    normalized_lines = "\n".join(
        re.sub(r"\s+", " ", line).strip() for line in text.splitlines()
    ).strip()
    no_match = _NORWEGIAN_CLOSED_POSTING_RE.search(normalized_lines)
    if no_match is not None:
        return no_match.group(1).lower()
    return None


def detect_auth_wall(text: str, *, final_url: str | None = None) -> str | None:
    """Return a reason if the page appears to be a sign-in/auth wall, else None."""
    if final_url:
        try:
            path_segments = {
                seg.lower()
                for seg in urlsplit(final_url).path.split("/")
                if seg
            }
        except ValueError:
            path_segments = set()
        if path_segments & _AUTH_PATH_SEGMENTS:
            return f"redirected to authentication path: {final_url}"

    if not text:
        return None
    lowered = re.sub(r"\s+", " ", text).lower()
    for phrase in AUTH_WALL_PHRASES:
        if phrase in lowered:
            return f"authentication wall phrase: {phrase}"
    return None


def _extract_location_and_country_from_jsonld(
    raw_location: Any,
) -> tuple[str | None, str | None]:
    if isinstance(raw_location, str) and raw_location.strip():
        return raw_location.strip(), None
    if isinstance(raw_location, list):
        locs: list[str] = []
        countries: list[str] = []
        for item in raw_location:
            loc, ctry = _extract_location_and_country_from_jsonld(item)
            if loc:
                locs.append(loc)
            if ctry and ctry not in countries:
                countries.append(ctry)
        return ("; ".join(locs) if locs else None), (countries[0] if len(countries) == 1 else None)
    if isinstance(raw_location, dict):
        address = raw_location.get("address")
        if isinstance(address, dict):
            raw_country = address.get("addressCountry")
            country: str | None = None
            if isinstance(raw_country, str) and raw_country.strip():
                country = raw_country.strip()
            elif isinstance(raw_country, dict):
                cname = raw_country.get("name")
                if isinstance(cname, str) and cname.strip():
                    country = cname.strip()
            fields = [
                str(address.get(k)).strip()
                for k in ("addressLocality", "addressRegion")
                if isinstance(address.get(k), str) and str(address.get(k)).strip()
            ]
            if country:
                fields.append(country)
            return (", ".join(fields) if fields else None), country
        elif isinstance(address, str) and address.strip():
            return address.strip(), None
        name = raw_location.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip(), None
    return None, None


def _iter_jsonld_objects(node: Any, *, _depth: int = 0) -> list[dict[str, Any]]:
    """Recursively collect all JSON-LD dict objects (including nested ItemList items)."""
    if _depth > 16:
        return []
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            if isinstance(value, (dict, list)):
                found.extend(_iter_jsonld_objects(value, _depth=_depth + 1))
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                found.extend(_iter_jsonld_objects(item, _depth=_depth + 1))
    return found


def _is_job_posting_type(raw_type: str) -> bool:
    normalized = raw_type.strip().lower().rstrip("/")
    return normalized in {
        "jobposting",
        "schema:jobposting",
        "http://schema.org/jobposting",
        "https://schema.org/jobposting",
    }


def _extract_job_posting_schema(
    raw_html: str,
) -> tuple[int, str | None, str | None, str | None, str | None]:
    """Extract JSON-LD JobPosting (count, title, location, country, url).

    Returns the exact JobPosting count so callers can explicitly reject multi-posting
    listing pages (count > 1) rather than conflating them with schema-less pages.
    """
    job_postings: list[dict[str, Any]] = []
    for match in _JSON_LD_SCRIPT_RE.finditer(raw_html):
        block = match.group(1).strip()
        if not block:
            continue
        try:
            parsed = json.loads(block)
        except ValueError:
            continue
        for obj in _iter_jsonld_objects(parsed):
            raw_type = obj.get("@type")
            types = (
                [raw_type]
                if isinstance(raw_type, str)
                else [t for t in raw_type if isinstance(t, str)]
                if isinstance(raw_type, list)
                else []
            )
            if any(_is_job_posting_type(t) for t in types):
                job_postings.append(obj)

    count = len(job_postings)
    if count != 1:
        return count, None, None, None, None

    obj = job_postings[0]
    raw_title = obj.get("title") or obj.get("name")
    title = (
        str(raw_title).strip()
        if isinstance(raw_title, str) and raw_title.strip()
        else None
    )
    location, country = _extract_location_and_country_from_jsonld(obj.get("jobLocation"))
    raw_url = obj.get("url")
    schema_url = (
        str(raw_url).strip()
        if isinstance(raw_url, str) and raw_url.strip()
        else None
    )
    return 1, title, location, country, schema_url


def _meaningful_title_tokens(title: str) -> list[str]:
    normalized = unicodedata.normalize("NFC", title or "").lower()
    raw_tokens = re.findall(r"(?:[^\W_]|[+#-])+", normalized)
    result: list[str] = []
    for token in raw_tokens:
        if token in _TITLE_STOPWORDS or not any(ch.isalnum() for ch in token):
            continue
        if len(token) >= 3 or token in _SHORT_DOMAIN_TOKENS:
            if token not in result:
                result.append(token)
    return result


def _count_token_matches(tokens: list[str], lowered_text: str) -> int:
    normalized_text = unicodedata.normalize("NFC", lowered_text)
    matched = 0
    for token in tokens:
        prefix = r"(?<!\w)" if token[0].isalnum() else ""
        suffix = r"(?!\w)" if token[-1].isalnum() else ""
        if re.search(f"{prefix}{re.escape(token)}{suffix}", normalized_text) is not None:
            matched += 1
    return matched


def _normalized_host_path(raw_url: str | None) -> tuple[str, str] | None:
    if not raw_url:
        return None
    try:
        parts = urlsplit(raw_url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return None
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/") or "/"
    return host, path


_REQ_ID_RE = re.compile(
    r"(?:^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$|(?<!\d)\d{2,}(?!\d))",
    re.IGNORECASE,
)


def _extract_requisition_ids(raw_url: str) -> set[str]:
    """Extract numeric or UUID requisition IDs from a job URL's path and query."""
    try:
        parts = urlsplit(raw_url.strip())
    except ValueError:
        return set()
    ids: set[str] = set()
    for seg in parts.path.split("/"):
        cleaned = seg.strip()
        if not cleaned:
            continue
        for match in _REQ_ID_RE.finditer(cleaned):
            ids.add(match.group(0).lower())
    if parts.query:
        for pair in parts.query.split("&"):
            if "=" not in pair:
                continue
            key, val = pair.split("=", 1)
            if key.lower() in {"id", "jobid", "job_id", "gh_jid", "currentjobid", "req", "reqid", "finnkode"}:
                cleaned_val = val.strip()
                if cleaned_val:
                    ids.add(cleaned_val.lower())
    return ids


_CLOSURE_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "closed",
        "expired",
        "filled",
        "job-closed",
        "no-longer-available",
        "not-found",
        "unavailable",
        "error",
        "404",
    }
)

_GENERIC_SLUG_SEGMENTS: frozenset[str] = frozenset(
    {"", "job", "jobs", "career", "careers", "position", "positions", "role", "roles", "apply", "view", "detail", "details", "posting", "postings"}
)


def is_same_posting_redirect(
    initial_url: str,
    final_url: str | None,
    *,
    structured_url: str | None = None,
) -> bool:
    """Return True only when a redirect destination plausibly identifies the same posting.

    Rejects query-only requisition ID changes, redirects to generic closure/error pages,
    and redirects to a different requisition so unrelated postings can never be merged.
    """
    if not final_url:
        return True
    init_hp = _normalized_host_path(initial_url)
    final_hp = _normalized_host_path(final_url)
    if init_hp is None or final_hp is None:
        return False

    init_ids = _extract_requisition_ids(initial_url)
    final_ids = _extract_requisition_ids(final_url)

    # Always compare explicit requisition IDs BEFORE accepting host+path equivalence
    # so query-only ID changes (e.g. ?jobId=101 -> ?jobId=202) are rejected.
    if init_ids:
        if not (init_ids & final_ids):
            return False
        if final_ids and not init_ids.issuperset(final_ids) and not final_ids.issuperset(init_ids):
            return False
    elif final_ids and init_hp == final_hp:
        return False

    if init_hp == final_hp:
        return True

    # Reject redirects to generic index, auth, or closure paths.
    final_path_lower = final_hp[1].lower()
    if final_path_lower in _GENERIC_INDEX_PATHS:
        return False
    final_segments = [seg for seg in final_path_lower.split("/") if seg]
    if set(final_segments) & (_AUTH_PATH_SEGMENTS | _CLOSURE_PATH_SEGMENTS):
        return False

    if init_ids:
        return True

    # For slug-only initial URLs whose path changed, require either matching
    # structured_url or preservation of the original posting slug segment.
    if structured_url:
        schema_hp = _normalized_host_path(structured_url)
        if schema_hp is not None and schema_hp == final_hp:
            return True

    init_segments = [seg for seg in init_hp[1].lower().split("/") if seg]
    init_leaf = init_segments[-1] if init_segments else ""
    if (
        init_hp[0] == final_hp[0]
        and init_leaf
        and init_leaf not in _GENERIC_SLUG_SEGMENTS
        and init_leaf in final_segments
    ):
        return True
    return False


def is_index_or_listing_page(
    *,
    main_text: str,
    initial_url: str = "",
    final_url: str | None = None,
    job_posting_count: int = 0,
) -> bool:
    """Return True if the page looks like a careers index/listing rather than one posting."""
    if job_posting_count > 1:
        return True

    target_url = final_url or initial_url
    if target_url:
        try:
            target_path = re.sub(r"/{2,}", "/", urlsplit(target_url).path).rstrip("/") or "/"
        except ValueError:
            target_path = "/"
        if target_path.lower() in _GENERIC_INDEX_PATHS:
            return True

    lowered_main = re.sub(r"\s+", " ", main_text or "").lower()
    if any(marker in lowered_main for marker in _INDEX_LISTING_MARKERS):
        return True
    return False


def is_likely_posting_page(
    text: str,
    *,
    lead_title: str,
    lead_company: str = "",
    initial_url: str = "",
    final_url: str | None = None,
    has_job_posting_schema: bool = False,
    job_posting_count: int = 0,
    structured_title: str | None = None,
    structured_url: str | None = None,
    main_text: str | None = None,
) -> bool:
    """Verify positive evidence that a fetched page is an individual job posting."""
    cleaned = text.strip()
    if not cleaned:
        return False
    index_check_text = main_text if main_text is not None else cleaned
    if detect_auth_wall(index_check_text, final_url=final_url) is not None:
        return False

    if is_index_or_listing_page(
        main_text=index_check_text,
        initial_url=initial_url,
        final_url=final_url,
        job_posting_count=job_posting_count,
    ):
        return False

    title_tokens = _meaningful_title_tokens(lead_title)
    if not title_tokens:
        return False

    required_tokens = (
        len(title_tokens)
        if len(title_tokens) <= 2
        else max(2, (len(title_tokens) + 1) // 2)
    )

    if has_job_posting_schema and job_posting_count == 1:
        title_source = (structured_title or "").lower()
        if not title_source or _count_token_matches(title_tokens, title_source) < required_tokens:
            return False
        if structured_url:
            schema_id = _normalized_host_path(structured_url)
            page_ids = {
                pid
                for pid in (
                    _normalized_host_path(final_url),
                    _normalized_host_path(initial_url),
                )
                if pid is not None
            }
            if schema_id is not None and page_ids and schema_id not in page_ids:
                return False
        return True

    lowered = re.sub(r"\s+", " ", index_check_text).lower()
    matched_tokens = _count_token_matches(title_tokens, lowered)
    if matched_tokens < required_tokens:
        return False

    return any(cue in lowered for cue in _INDIVIDUAL_DESCRIPTION_CUES)


def _is_supported_content_type(content_type: str | None) -> bool:
    if not content_type:
        return True
    mime = content_type.split(";", 1)[0].strip().lower()
    if not mime:
        return True
    return any(mime == allowed for allowed in _ALLOWED_CONTENT_TYPES)


def _check_connected_peer_ip(response: httpx.Response) -> str | None:
    stream = response.extensions.get("network_stream")
    if stream is None or not hasattr(stream, "get_extra_info"):
        return None
    server_addr = stream.get_extra_info("server_addr")
    if isinstance(server_addr, tuple) and server_addr:
        peer_ip = str(server_addr[0])
        if not is_public_ip(peer_ip):
            return f"Blocked non-public connected peer IP: {peer_ip}"
    return None


def _stream_bounded_body(
    response: httpx.Response,
    *,
    byte_limit: int,
    deadline: float,
    clock: Callable[[], float],
) -> tuple[bytes, bool, str | None]:
    """Read response body with strict decoded-byte limit and shared deadline.

    Returns (decoded_bytes, truncated, error_message).
    """
    def _new_decompressor(enc: str) -> Any:
        if enc == "gzip":
            return zlib.decompressobj(16 + zlib.MAX_WBITS)
        return zlib.decompressobj(zlib.MAX_WBITS)

    raw_encoding = (response.headers.get("content-encoding") or "").strip().lower()
    decompressor: Any | None = None
    if raw_encoding and raw_encoding != "identity":
        if raw_encoding in {"gzip", "deflate"}:
            decompressor = _new_decompressor(raw_encoding)
        else:
            return b"", False, f"Unsupported compressed content-encoding: {raw_encoding}"

    # Pre-buffered httpx.Response(text=.../content=...) objects (e.g. from MockTransport)
    # already decoded their payload into response.content during construction.
    if response.is_stream_consumed:
        if clock() >= deadline:
            return b"", False, "Fetch time budget exceeded while streaming body"
        data = response.content
        if len(data) > byte_limit:
            return data[:byte_limit], True, None
        return data, False, None

    body_bytes = bytearray()
    truncated = False
    raw_iter = response.iter_raw()

    while True:
        if clock() >= deadline:
            return b"", False, "Fetch time budget exceeded while streaming body"
        try:
            raw_chunk = next(raw_iter)
        except StopIteration:
            break
        if clock() >= deadline:
            return b"", False, "Fetch time budget exceeded while streaming body"
        if not raw_chunk:
            continue

        if decompressor is None:
            room = byte_limit - len(body_bytes)
            if len(raw_chunk) > room:
                if room > 0:
                    body_bytes.extend(raw_chunk[:room])
                truncated = True
                break
            body_bytes.extend(raw_chunk)
        else:
            pending = raw_chunk
            try:
                while pending:
                    if clock() >= deadline:
                        return b"", False, "Fetch time budget exceeded while streaming body"
                    room = byte_limit - len(body_bytes)
                    if room <= 0:
                        probe = decompressor.decompress(pending, 1)
                        if probe or decompressor.unconsumed_tail:
                            truncated = True
                            break
                        if decompressor.eof and decompressor.unused_data:
                            pending = decompressor.unused_data
                            decompressor = _new_decompressor(raw_encoding)
                            continue
                        break
                    decoded = decompressor.decompress(pending, room)
                    body_bytes.extend(decoded)
                    if decompressor.unconsumed_tail:
                        truncated = True
                        break
                    if decompressor.eof and decompressor.unused_data:
                        pending = decompressor.unused_data
                        decompressor = _new_decompressor(raw_encoding)
                        continue
                    pending = b""
                if truncated:
                    break
            except zlib.error as exc:
                return b"", False, f"Invalid compressed response body: {exc}"

    if decompressor is not None and not truncated:
        if clock() >= deadline:
            return b"", False, "Fetch time budget exceeded while finishing body"
        if not decompressor.eof:
            return b"", False, "Incomplete compressed response stream (missing end marker)"
        try:
            room = byte_limit - len(body_bytes)
            if room <= 0:
                probe = decompressor.flush(1)
                if probe:
                    truncated = True
            else:
                flushed = decompressor.flush(room)
                body_bytes.extend(flushed)
                if len(body_bytes) >= byte_limit and decompressor.unconsumed_tail:
                    truncated = True
        except zlib.error as exc:
            return b"", False, f"Invalid compressed response tail: {exc}"

    return bytes(body_bytes), truncated, None


def _is_test_mock_client(client: httpx.Client | None) -> bool:
    if client is None:
        return False
    transport = getattr(client, "_transport", None)
    mounts = getattr(client, "_mounts", None)
    return isinstance(transport, httpx.MockTransport) and not mounts


def _uses_public_only_transport(client: httpx.Client | None) -> bool:
    if client is None:
        return False
    transport = getattr(client, "_transport", None)
    mounts = getattr(client, "_mounts", None)
    return isinstance(transport, PublicOnlyHTTPTransport) and not mounts


def fetch_posting_page(
    url: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    max_chars: int = DEFAULT_MAX_PAGE_CHARS,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    dns_resolver: DNSResolver | None = None,
    time_fn: Callable[[], float] | None = None,
) -> FetchedPage:
    """Fetch a job posting URL with SSRF protection, shared deadline, and bounded streaming."""
    try:
        current_url = validate_fetch_url(url)
    except ValueError as exc:
        return FetchedPage(url=str(url), ok=False, error=str(exc))

    clock = time_fn or time.monotonic
    deadline = clock() + max(0.001, float(timeout))
    byte_limit = max(1, int(max_bytes))

    # Enforce PublicOnlyHTTPTransport for EVERY live fetch, even if the caller passed
    # an ordinary httpx.Client. Only MockTransport (tests) or an explicit
    # PublicOnlyHTTPTransport client may be reused directly.
    use_supplied_client = _is_test_mock_client(client) or (
        _uses_public_only_transport(client) and dns_resolver is None
    )
    client_cm = (
        nullcontext(client)
        if use_supplied_client and client is not None
        else build_safe_fetch_client(timeout=timeout, dns_resolver=dns_resolver)
    )
    should_pre_resolve = _is_test_mock_client(client) and dns_resolver is not None

    body_bytes = b""
    body_truncated = False
    content_type = ""
    response_encoding: str | None = None

    deadline_token = _FETCH_DEADLINE.set(deadline)
    clock_token = _FETCH_CLOCK.set(clock)
    try:
        with client_cm as http_client:
            for hop in range(max_redirects + 1):
                remaining = deadline - clock()
                if remaining <= 0:
                    return FetchedPage(
                        url=url,
                        final_url=current_url,
                        ok=False,
                        error="Fetch time budget exceeded",
                    )

                if should_pre_resolve:
                    parsed = urlsplit(current_url)
                    host = parsed.hostname or ""
                    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
                    try:
                        verify_public_host(
                            host,
                            port,
                            resolver=dns_resolver,
                            timeout=remaining,
                        )
                    except ValueError as exc:
                        return FetchedPage(
                            url=url,
                            final_url=current_url,
                            ok=False,
                            error=str(exc),
                        )

                hop_timeout = httpx.Timeout(
                    remaining,
                    connect=remaining,
                    read=remaining,
                    write=remaining,
                    pool=remaining,
                )
                try:
                    with http_client.stream(
                        "GET",
                        current_url,
                        headers={"Accept-Encoding": "identity"},
                        follow_redirects=False,
                        timeout=hop_timeout,
                    ) as response:
                        if clock() >= deadline:
                            return FetchedPage(
                                url=url,
                                final_url=current_url,
                                ok=False,
                                error="Fetch time budget exceeded waiting for headers",
                            )

                        peer_err = _check_connected_peer_ip(response)
                        if peer_err is not None:
                            return FetchedPage(
                                url=url,
                                final_url=current_url,
                                status_code=response.status_code,
                                ok=False,
                                error=peer_err,
                            )

                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location:
                                return FetchedPage(
                                    url=url,
                                    final_url=current_url,
                                    status_code=response.status_code,
                                    ok=False,
                                    error=(
                                        f"Redirect HTTP {response.status_code} "
                                        "missing Location header"
                                    ),
                                )
                            if hop >= max_redirects:
                                return FetchedPage(
                                    url=url,
                                    final_url=current_url,
                                    status_code=response.status_code,
                                    ok=False,
                                    error=f"Too many redirects (>{max_redirects})",
                                )
                            try:
                                next_url = urljoin(current_url, location.strip())
                                current_url = validate_fetch_url(next_url)
                            except (ValueError, httpx.InvalidURL) as exc:
                                return FetchedPage(
                                    url=url,
                                    final_url=current_url,
                                    status_code=response.status_code,
                                    ok=False,
                                    error=f"Unsafe redirect target: {exc}",
                                )
                            continue

                        if response.status_code != 200:
                            return FetchedPage(
                                url=url,
                                final_url=current_url,
                                status_code=response.status_code,
                                ok=False,
                                is_closed=response.status_code in {404, 410},
                                error=f"Non-200 HTTP status: {response.status_code}",
                            )

                        content_type = response.headers.get("content-type", "")
                        if not _is_supported_content_type(content_type):
                            return FetchedPage(
                                url=url,
                                final_url=current_url,
                                status_code=200,
                                ok=False,
                                error=f"Unsupported content-type: {content_type}",
                            )

                        response_encoding = response.encoding
                        body_bytes, body_truncated, stream_err = _stream_bounded_body(
                            response,
                            byte_limit=byte_limit,
                            deadline=deadline,
                            clock=clock,
                        )
                        if stream_err is not None:
                            return FetchedPage(
                                url=url,
                                final_url=current_url,
                                status_code=200,
                                ok=False,
                                error=stream_err,
                            )
                        break
                except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
                    return FetchedPage(
                        url=url,
                        final_url=current_url,
                        ok=False,
                        error=f"HTTP fetch error: {exc}",
                    )
    finally:
        _FETCH_DEADLINE.reset(deadline_token)
        _FETCH_CLOCK.reset(clock_token)

    encoding = response_encoding or "utf-8"
    mime = content_type.split(";", 1)[0].strip().lower()
    job_posting_count = 0
    structured_title: str | None = None
    structured_location: str | None = None
    structured_country: str | None = None
    structured_url: str | None = None
    main_text = ""
    main_block_text = ""
    closure_block_text = ""
    block_text = ""

    try:
        try:
            raw_body = body_bytes.decode(encoding, errors="replace")
        except (LookupError, UnicodeError):
            raw_body = body_bytes.decode("utf-8", errors="replace")

        if mime == "text/plain":
            cleaned = re.sub(r"\s+", " ", raw_body).strip()
            block_text = "\n".join(
                re.sub(r"\s+", " ", line).strip()
                for line in raw_body.splitlines()
                if line.strip()
            )
            main_block_text = block_text
            closure_block_text = block_text
            main_text = cleaned
        else:
            (
                job_posting_count,
                structured_title,
                structured_location,
                structured_country,
                structured_url,
            ) = _extract_job_posting_schema(raw_body)
            cleaned = html_to_text(raw_body)
            block_text = _html_to_block_text(raw_body, skip_chrome=False)
            main_block_text = _html_to_block_text(raw_body, skip_chrome=True)
            closure_block_text = _html_to_block_text(
                raw_body,
                skip_chrome=True,
                collapse_inline_breaks=True,
            )
            main_text = re.sub(r"\s+", " ", main_block_text).strip()
    except Exception as exc:
        return FetchedPage(
            url=url,
            final_url=current_url,
            status_code=200,
            ok=False,
            error=f"HTML decode/parse failed: {exc}",
        )

    char_truncated = False
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip()
        char_truncated = True
    if max_chars > 0 and len(block_text) > max_chars:
        block_text = block_text[:max_chars].rstrip()
    if max_chars > 0 and len(main_block_text) > max_chars:
        main_block_text = main_block_text[:max_chars].rstrip()
    if max_chars > 0 and len(closure_block_text) > max_chars:
        closure_block_text = closure_block_text[:max_chars].rstrip()
    if max_chars > 0 and len(main_text) > max_chars:
        main_text = main_text[:max_chars].rstrip()

    truncated = body_truncated or char_truncated
    closed_phrase = detect_closed_posting(closure_block_text)
    auth_reason = detect_auth_wall(main_text, final_url=current_url)
    return FetchedPage(
        url=url,
        final_url=current_url,
        status_code=200,
        ok=True,
        text=cleaned,
        truncated=truncated,
        is_closed=closed_phrase is not None,
        closed_phrase=closed_phrase,
        is_auth_wall=auth_reason is not None,
        auth_wall_reason=auth_reason,
        has_job_posting_schema=(job_posting_count == 1),
        job_posting_count=job_posting_count,
        structured_title=structured_title,
        structured_location=structured_location,
        structured_country=structured_country,
        structured_url=structured_url,
        main_text=main_text,
        main_block_text=main_block_text,
        block_text=block_text,
    )
