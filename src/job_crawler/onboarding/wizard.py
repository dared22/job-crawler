"""Pre-LLM privacy disclosure and interactive / non-interactive CV onboarding wizard."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import re
import secrets as stdlib_secrets
import signal
import stat
import sys
import tempfile
import threading
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import questionary
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from job_crawler.config.defaults import default_sources_config, load_default_employer_targets
from job_crawler.config.loader import save_profile, save_sources
from job_crawler.config.paths import AppPaths
from job_crawler.llm.openai_client import DEFAULT_OPENAI_BASE_URL, strip_url_userinfo
from job_crawler.models.llm import CVAnalysisResult, LLMClient, SuggestedTrack
from job_crawler.models.profile import (
    CandidateInfo,
    CandidateProfile,
    CoverageConfig,
    DeliveryConfig,
    GeographyConfig,
    HardGatesConfig,
    SkillSignal,
    TrackConfig,
    normalize_country_code,
)
from job_crawler.models.source import (
    ATSBoardsConfig,
    BindeleddetSourceConfig,
    BoardTarget,
    BraveSearchConfig,
    FinnSourceConfig,
    LinkedInStagingConfig,
    SourcesConfig,
)
from job_crawler.onboarding.cv_extract import ExtractedCV, extract_cv
from job_crawler.onboarding.prompts import (
    CV_ANALYSIS_SYSTEM_PROMPT,
    MAX_CV_PROMPT_CHARS,
    build_cv_analysis_user_prompt,
    prepare_cv_text_for_llm,
)

DEFAULT_PRIMARY_COUNTRIES: tuple[str, ...] = ("NO", "IE", "NL", "CH")
DEFAULT_SECONDARY_COUNTRIES: tuple[str, ...] = ("UK",)
DEFAULT_SENIORITY_TARGETS: tuple[str, ...] = ("internship", "graduate", "junior")
STANDARD_SENIORITY_CHOICES: tuple[str, ...] = (
    "internship",
    "graduate",
    "junior",
    "mid",
    "senior",
)
VALID_DELIVERY_CHANNELS: frozenset[str] = frozenset({"terminal", "telegram"})

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")
_WHITESPACE_RE = re.compile(r"\s+")

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.Lock] = {}


class OnboardingError(RuntimeError):
    """Base error for onboarding validation, confirmation, or flow failures."""


class DisclosureDeclinedError(OnboardingError):
    """Raised when the user declines or omits pre-LLM privacy disclosure consent."""


class OnboardingCancelledError(OnboardingError):
    """Raised when interactive onboarding is cancelled by the user."""


def _normalize_for_evidence_match(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFC", text)).strip().lower()


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_" or unicodedata.category(ch).startswith("M")


def _evidence_matches_cv(snippet: str, normalized_cv: str) -> bool:
    """Return True iff ``snippet`` matches a whole Unicode term or phrase in ``normalized_cv``."""
    normalized_snippet = _normalize_for_evidence_match(snippet)
    if len(normalized_snippet) < 2:
        return False

    ends_with_word = _is_word_char(normalized_snippet[-1])
    cv_len = len(normalized_cv)
    for match in re.finditer(re.escape(normalized_snippet), normalized_cv):
        start, end = match.span()
        if start > 0 and _is_word_char(normalized_cv[start - 1]):
            continue
        if end < cv_len:
            next_ch = normalized_cv[end]
            if ends_with_word:
                if _is_word_char(next_ch):
                    continue
            else:
                if _is_word_char(next_ch) or next_ch in "+#":
                    continue
                if next_ch == "." and end + 1 < cv_len and _is_word_char(normalized_cv[end + 1]):
                    continue
        return True
    return False


class OnboardingSuggestedTrack(BaseModel):
    """Validated career track returned by the LLM during CV onboarding."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    icon: str = "🎯"
    description: str
    cv_evidence: tuple[str, ...] = Field(..., min_length=1)
    base_points: int = Field(default=24, ge=0, le=100)
    title_keywords: tuple[str, ...] = ()
    body_keywords: tuple[str, ...] = ()
    search_queries: tuple[str, ...] = Field(..., min_length=1)
    require_priority_employer: bool = False

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        slug = _SLUG_CLEAN_RE.sub("_", value.strip().lower()).strip("_")
        if not slug:
            raise ValueError("track id must contain at least one ASCII letter or digit")
        return slug

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("track name must be non-empty")
        return cleaned

    @field_validator("icon")
    @classmethod
    def _validate_icon(cls, value: str) -> str:
        cleaned = value.strip()
        return cleaned or "🎯"

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("track description must be non-empty")
        return cleaned

    @field_validator("cv_evidence")
    @classmethod
    def _validate_cv_evidence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = _dedupe_strings(value)
        if not cleaned:
            raise ValueError("track must cite at least one supporting CV snippet in cv_evidence")
        for item in cleaned:
            if len(_normalize_for_evidence_match(item)) < 2:
                raise ValueError(
                    f"cv_evidence snippet {item!r} must be at least 2 non-whitespace characters"
                )
        return cleaned

    @field_validator("search_queries")
    @classmethod
    def _validate_search_queries(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = _dedupe_strings(value)
        if not cleaned:
            raise ValueError("track must include at least one non-empty search query")
        return cleaned


class OnboardingCVAnalysis(BaseModel):
    """Strict onboarding LLM response contract requiring 3 to 6 grounded tracks."""

    model_config = ConfigDict(frozen=True)

    candidate_name: str | None = None
    summary: str = ""
    graduation_year: int | None = None
    inferred_skills: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    suggested_seniority: tuple[str, ...] = ()
    suggested_tracks: tuple[OnboardingSuggestedTrack, ...] = Field(
        ...,
        min_length=3,
        max_length=6,
    )
    suggested_skill_signals: tuple[SkillSignal, ...] = ()

    @model_validator(mode="after")
    def _validate_unique_track_ids(self) -> OnboardingCVAnalysis:
        seen: set[str] = set()
        for track in self.suggested_tracks:
            if track.id in seen:
                raise ValueError(f"duplicate suggested track id: {track.id}")
            seen.add(track.id)
        return self

    def to_cv_analysis_result(self) -> CVAnalysisResult:
        """Convert validated onboarding response into the shared Stage 1 ``CVAnalysisResult``."""
        return CVAnalysisResult(
            candidate_name=self.candidate_name,
            summary=self.summary,
            graduation_year=self.graduation_year,
            inferred_skills=self.inferred_skills,
            languages=self.languages,
            suggested_seniority=self.suggested_seniority,
            suggested_tracks=tuple(
                SuggestedTrack(
                    id=track.id,
                    name=track.name,
                    icon=track.icon,
                    description=track.description,
                    base_points=track.base_points,
                    title_keywords=track.title_keywords,
                    body_keywords=track.body_keywords,
                    search_queries=track.search_queries,
                    require_priority_employer=track.require_priority_employer,
                )
                for track in self.suggested_tracks
            ),
            suggested_skill_signals=self.suggested_skill_signals,
        )


def _build_cv_grounded_analysis_model(
    bounded_cv_text: str,
) -> type[OnboardingCVAnalysis]:
    """Create a response model verifying every track's ``cv_evidence`` matches whole CV terms."""
    normalized_cv = _normalize_for_evidence_match(bounded_cv_text)

    class _GroundedOnboardingCVAnalysis(OnboardingCVAnalysis):
        @model_validator(mode="after")
        def _verify_cv_evidence(self) -> _GroundedOnboardingCVAnalysis:
            for track in self.suggested_tracks:
                for snippet in track.cv_evidence:
                    if not _evidence_matches_cv(snippet, normalized_cv):
                        raise ValueError(
                            f"track '{track.id}' cited cv_evidence {snippet!r} "
                            "which does not match a whole term or phrase in the provided CV text"
                        )
            return self

    _GroundedOnboardingCVAnalysis.__name__ = "OnboardingCVAnalysis"
    return _GroundedOnboardingCVAnalysis


@dataclass(frozen=True)
class PrivacyDisclosure:
    """Structured pre-LLM privacy disclosure shown before sending CV text."""

    cv_filename: str
    char_count: int
    original_char_count: int
    truncated: bool
    endpoint: str
    model: str
    data_summary: str


@dataclass(frozen=True)
class OnboardingResult:
    """Validated outputs persisted by the CV onboarding wizard."""

    profile: CandidateProfile
    sources: SourcesConfig
    profile_path: Path
    sources_path: Path
    analysis: CVAnalysisResult
    disclosure: PrivacyDisclosure


@dataclass(frozen=True)
class _BackupEntry:
    kind: Literal["absent", "file", "symlink"]
    data: bytes | None = None
    mode: int | None = None
    link_target: str | None = None


def build_privacy_disclosure(
    extracted: ExtractedCV,
    llm_client: LLMClient,
    *,
    sent_char_count: int | None = None,
    truncated: bool = False,
) -> PrivacyDisclosure:
    """Build the pre-LLM disclosure describing what CV data will be sent and where."""
    actual_sent = extracted.char_count if sent_char_count is None else sent_char_count
    endpoint = strip_url_userinfo(llm_client.base_url or DEFAULT_OPENAI_BASE_URL)
    truncation_clause = (
        f" (truncated from {extracted.char_count:,} characters)" if truncated else ""
    )
    summary = (
        f"Plain text extracted from '{extracted.filename}' ({actual_sent:,} characters"
        f"{truncation_clause}) will be sent to analyze career tracks, technical skills, "
        "languages, and seniority targets. API keys are never written to YAML config files."
    )
    return PrivacyDisclosure(
        cv_filename=extracted.filename,
        char_count=actual_sent,
        original_char_count=extracted.char_count,
        truncated=truncated,
        endpoint=endpoint,
        model=llm_client.model,
        data_summary=summary,
    )


def format_privacy_disclosure(disclosure: PrivacyDisclosure) -> str:
    """Format a ``PrivacyDisclosure`` as clear plain text."""
    lines = [
        "Pre-LLM Privacy Disclosure",
        f"  CV file:    {disclosure.cv_filename}",
        f"  Characters: {disclosure.char_count:,}"
        + (
            f" (truncated from {disclosure.original_char_count:,})"
            if disclosure.truncated
            else ""
        ),
        f"  Endpoint:   {disclosure.endpoint}",
        f"  Model:      {disclosure.model}",
        f"  Data sent:  {disclosure.data_summary}",
    ]
    return "\n".join(lines)


def display_privacy_disclosure(
    disclosure: PrivacyDisclosure,
    *,
    console: Console | None = None,
    plain: bool = False,
) -> None:
    """Render the pre-LLM privacy disclosure to the terminal."""
    active_console = console or Console()
    if plain:
        active_console.print(format_privacy_disclosure(disclosure), markup=False)
        return

    body = (
        f"[bold]CV file:[/bold] {escape(disclosure.cv_filename)}\n"
        f"[bold]Characters:[/bold] {disclosure.char_count:,}"
        + (
            f" (truncated from {disclosure.original_char_count:,})"
            if disclosure.truncated
            else ""
        )
        + "\n"
        f"[bold]Endpoint:[/bold] {escape(disclosure.endpoint)}\n"
        f"[bold]Model:[/bold] {escape(disclosure.model)}\n"
        f"[bold]Data sent:[/bold] {escape(disclosure.data_summary)}"
    )
    active_console.print(
        Panel(
            body,
            title="Pre-LLM Privacy Disclosure",
            border_style="bright_magenta",
            expand=False,
        )
    )


def _slugify(raw: str, fallback: str) -> str:
    slug = _SLUG_CLEAN_RE.sub("_", raw.strip().lower()).strip("_")
    return slug or fallback


def _dedupe_strings(values: Sequence[str], *, lower_key: bool = True) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        cleaned = item.strip()
        if not cleaned:
            continue
        key = cleaned.lower() if lower_key else cleaned
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return tuple(result)


def _split_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def _normalize_countries(
    values: Sequence[str],
    *,
    exclude: Sequence[str] = (),
) -> tuple[str, ...]:
    excluded = {normalize_country_code(code, strict=True) for code in exclude}
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        code = normalize_country_code(raw, strict=True)
        if code in excluded or code in seen:
            continue
        seen.add(code)
        result.append(code)
    return tuple(result)


def _tracks_from_validated_analysis(
    suggested: Sequence[OnboardingSuggestedTrack],
) -> list[TrackConfig]:
    return [
        TrackConfig(
            id=item.id,
            name=item.name,
            icon=item.icon,
            description=item.description,
            base_points=item.base_points,
            title_keywords=_dedupe_strings(item.title_keywords),
            body_keywords=_dedupe_strings(item.body_keywords),
            search_queries=_dedupe_strings(item.search_queries),
            require_priority_employer=item.require_priority_employer,
        )
        for item in suggested
    ]


def _normalize_skill_signals(
    analysis: CVAnalysisResult,
    valid_track_ids: set[str],
) -> tuple[SkillSignal, ...]:
    signals: list[SkillSignal] = []
    seen_labels: set[str] = set()

    for signal in analysis.suggested_skill_signals:
        label = signal.label.strip()
        terms = _dedupe_strings(signal.terms)
        if not label or not terms:
            continue
        key = label.lower()
        if key in seen_labels:
            continue
        filtered_only_tracks: tuple[str, ...] = ()
        if signal.only_tracks:
            matched = tuple(
                _slugify(track_id, "")
                for track_id in signal.only_tracks
                if _slugify(track_id, "") in valid_track_ids
            )
            if not matched:
                continue
            filtered_only_tracks = matched
        seen_labels.add(key)
        signals.append(
            SkillSignal(
                label=label,
                terms=terms,
                points=signal.points,
                only_tracks=filtered_only_tracks,
            )
        )

    if not signals and analysis.inferred_skills:
        for skill in _dedupe_strings(analysis.inferred_skills)[:8]:
            signals.append(
                SkillSignal(
                    label=skill,
                    terms=(skill.lower(),),
                    points=4,
                )
            )

    return tuple(signals)


def _normalize_graduation_year(year: int | None) -> int | None:
    if year is None:
        return None
    if 1950 <= year <= 2045:
        return year
    return None


def _path_lexists(path: Path) -> bool:
    return os.path.lexists(path)


def _is_real_directory(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode)


def _existing_config_paths(paths: AppPaths) -> list[Path]:
    return [
        candidate
        for candidate in (paths.profile_path, paths.sources_path)
        if _path_lexists(candidate)
    ]


def _confirm_overwrite_interactive(
    existing_paths: Sequence[Path],
    *,
    style: Any | None,
) -> None:
    names = ", ".join(path.name for path in existing_paths)
    prompt = f"Existing configuration found ({names}). Overwrite existing files?"
    try:
        approved = questionary.confirm(prompt, default=False, style=style).ask()
    except KeyboardInterrupt as exc:
        raise OnboardingCancelledError("Existing configuration was not overwritten.") from exc
    if not approved:
        raise OnboardingCancelledError("Existing configuration was not overwritten.")


def _get_thread_lock(lock_path: Path) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(lock_path)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[lock_path] = lock
        return lock


@contextlib.contextmanager
def _single_dir_lock(lock_path: Path) -> Iterator[None]:
    """Acquire both process-local thread lock and POSIX flock via nested context managers."""
    tlock = _get_thread_lock(lock_path)
    with tlock:
        with lock_path.open("a+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _config_dir_locks(directories: Sequence[Path]) -> Iterator[None]:
    """Serialize config commit/rollback across threads and processes via nested lock managers."""
    unique_dirs = sorted({directory.resolve() for directory in directories})
    lock_paths = [directory / ".job-crawler-config.lock" for directory in unique_dirs]
    if len(lock_paths) == 1:
        with _single_dir_lock(lock_paths[0]):
            yield
    elif len(lock_paths) == 2:
        with _single_dir_lock(lock_paths[0]):
            with _single_dir_lock(lock_paths[1]):
                yield
    else:
        with contextlib.ExitStack() as stack:
            for lock_path in lock_paths:
                stack.enter_context(_single_dir_lock(lock_path))
            yield


class _DeferredSigintState:
    """Tracks deferred SIGINT arrival inside an atomic critical section."""

    def __init__(self) -> None:
        self.interrupted: bool = False
        self.consumed: bool = False

    def raise_if_interrupted(self) -> None:
        if self.interrupted and not self.consumed:
            self.consumed = True
            raise KeyboardInterrupt

    def consume(self) -> None:
        self.consumed = True


@contextlib.contextmanager
def _defer_sigint() -> Iterator[_DeferredSigintState]:
    """Defer SIGINT during an atomic critical section on the main thread."""
    state = _DeferredSigintState()
    if threading.current_thread() is not threading.main_thread():
        yield state
        return

    previous_handler = signal.getsignal(signal.SIGINT)

    def _deferred_handler(signum: int, frame: Any) -> None:
        state.interrupted = True

    signal.signal(signal.SIGINT, _deferred_handler)
    active_exception = False
    try:
        yield state
    except BaseException:
        active_exception = True
        raise
    finally:
        signal.signal(signal.SIGINT, previous_handler)
        if (
            state.interrupted
            and not state.consumed
            and not active_exception
            and sys.exc_info()[0] is None
        ):
            raise KeyboardInterrupt


def _capture_backup_entry(target: Path) -> _BackupEntry:
    """Capture original destination state using O_NOFOLLOW|O_NONBLOCK + fstat verification."""
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return _BackupEntry(kind="absent")
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        return _BackupEntry(kind="symlink", link_target=os.readlink(target))
    if stat.S_ISDIR(mode):
        raise OnboardingError(
            f"Cannot write configuration: destination '{target}' is a directory."
        )
    if not stat.S_ISREG(mode):
        raise OnboardingError(
            f"Cannot write configuration: destination '{target}' is not a regular file or symlink."
        )

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise OnboardingError(
            f"Destination '{target.name}' changed or could not be opened safely before replacing: {exc}"
        ) from exc

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino):
            raise OnboardingError(
                f"Destination '{target.name}' changed concurrently while capturing backup."
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read()
    finally:
        if fd >= 0:
            os.close(fd)
    return _BackupEntry(kind="file", data=data, mode=fst.st_mode & 0o777)


def _matches_published_identity(
    target: Path,
    expected: tuple[int, int, bytes],
) -> bool:
    """Return True iff ``target`` still matches the published inode AND content digest."""
    expected_dev, expected_ino, expected_digest = expected
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError:
        return False
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return False
        if (fst.st_dev, fst.st_ino) != (expected_dev, expected_ino):
            return False
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read()
        if hashlib.sha256(data).digest() != expected_digest:
            return False
        # Recheck no-follow destination stat after hashing so a replacement during the read
        # cannot slip past the fingerprint check.
        current_st = os.lstat(target)
        if not stat.S_ISREG(current_st.st_mode):
            return False
        if (current_st.st_dev, current_st.st_ino) != (fst.st_dev, fst.st_ino):
            return False
        if current_st.st_size != len(data) or current_st.st_mtime_ns != fst.st_mtime_ns:
            return False
    except OSError:
        return False
    finally:
        if fd >= 0:
            os.close(fd)
    return True


class _RollbackConflictError(OnboardingError):
    """Internal signal that a destination changed externally before rollback finalized."""


def _validate_destination_file_type(target: Path) -> None:
    """Reject directories and special files (FIFOs, sockets, devices) before publishing."""
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return
    mode = st.st_mode
    if stat.S_ISDIR(mode):
        raise OnboardingError(
            f"Cannot write configuration: destination '{target}' is a directory."
        )
    if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
        raise OnboardingError(
            f"Cannot write configuration: destination '{target}' is not a regular file or symlink."
        )


def _restore_backup_entry(
    target: Path,
    backup: _BackupEntry,
    *,
    expected_identity: tuple[int, int, bytes],
) -> None:
    """Restore a backed-up file, symlink, or absent state after rechecking inode identity."""
    if backup.kind == "absent":
        if not _matches_published_identity(target, expected_identity):
            raise _RollbackConflictError(
                f"Concurrent external modification detected on '{target.name}'; "
                "preserved the external file."
            )
        target.unlink(missing_ok=True)
        return

    if backup.kind == "symlink":
        assert backup.link_target is not None
        token = stdlib_secrets.token_hex(8)
        tmp_link = target.parent / f".{target.name}.restore.{token}.lnk"
        try:
            os.symlink(backup.link_target, tmp_link)
            if not _matches_published_identity(target, expected_identity):
                raise _RollbackConflictError(
                    f"Concurrent external modification detected on '{target.name}'; "
                    "preserved the external file."
                )
            os.replace(tmp_link, target)
        except BaseException:
            try:
                tmp_link.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return

    assert backup.data is not None
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.restore.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(backup.data)
            handle.flush()
            os.fsync(handle.fileno())
        if backup.mode is not None:
            os.chmod(tmp_path, backup.mode)
        if not _matches_published_identity(target, expected_identity):
            raise _RollbackConflictError(
                f"Concurrent external modification detected on '{target.name}'; "
                "preserved the external file."
            )
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _publish_staged_file(
    staged_path: Path,
    dest_path: Path,
    *,
    allow_overwrite: bool,
) -> None:
    """Publish ``staged_path`` to ``dest_path`` atomically, using no-clobber link when unapproved."""
    if allow_overwrite:
        os.replace(staged_path, dest_path)
        return

    try:
        os.link(staged_path, dest_path)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EXDEV, errno.EOPNOTSUPP):
            raise OnboardingError(
                f"Cannot atomically publish '{dest_path.name}' without overwriting because "
                f"the filesystem does not support hard links: {exc}"
            ) from exc
        raise


def _cleanup_staged_files(staged_files: Sequence[Path]) -> None:
    """Best-effort SIGINT-protected cleanup of staged files and any orphaned writer temps."""
    with _defer_sigint():
        for staged_file in staged_files:
            try:
                staged_file.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                for orphan in staged_file.parent.glob(f".{staged_file.name}.*.tmp"):
                    try:
                        orphan.unlink(missing_ok=True)
                    except OSError:
                        pass
            except OSError:
                pass


def _save_onboarding_configs(
    profile: CandidateProfile,
    sources: SourcesConfig,
    paths: AppPaths,
    *,
    require_overwrite_approval: bool = False,
    approved_overwrites: set[Path] | None = None,
    confirm_overwrite_fn: Callable[[Sequence[Path]], None] | None = None,
) -> tuple[Path, Path]:
    """Commit both YAML configs under a directory lock with no-clobber and rollback safety."""
    for target in (paths.profile_path, paths.sources_path):
        if _is_real_directory(target):
            raise OnboardingError(
                f"Cannot write configuration: destination '{target}' is a directory."
            )

    profile_parent = paths.profile_path.parent
    sources_parent = paths.sources_path.parent
    try:
        profile_parent.mkdir(parents=True, exist_ok=True)
        sources_parent.mkdir(parents=True, exist_ok=True)
        resolved_profile_parent = profile_parent.resolve()
        resolved_sources_parent = sources_parent.resolve()
    except OSError as exc:
        raise OnboardingError(f"Failed to prepare config directories: {exc}") from exc

    resolved_profile = resolved_profile_parent / paths.profile_path.name
    resolved_sources = resolved_sources_parent / paths.sources_path.name
    approved = approved_overwrites if approved_overwrites is not None else set()

    with _config_dir_locks((resolved_profile_parent, resolved_sources_parent)):
        while True:
            for target in (resolved_profile, resolved_sources):
                if _is_real_directory(target):
                    raise OnboardingError(
                        f"Cannot write configuration: destination '{target}' is a directory."
                    )

            if require_overwrite_approval and confirm_overwrite_fn is not None:
                unapproved = [
                    target
                    for target in (resolved_profile, resolved_sources)
                    if _path_lexists(target) and target not in approved
                ]
                if unapproved:
                    confirm_overwrite_fn(unapproved)
                    approved.update(unapproved)

            token = stdlib_secrets.token_hex(8)
            staged_profile = (
                resolved_profile_parent / f".{paths.profile_path.name}.{token}.stage"
            )
            staged_sources = (
                resolved_sources_parent / f".{paths.sources_path.name}.{token}.stage"
            )
            profile_allow_overwrite = (not require_overwrite_approval) or (
                resolved_profile in approved
            )
            sources_allow_overwrite = (not require_overwrite_approval) or (
                resolved_sources in approved
            )

            retry_for_collision: Path | None = None
            try:
                try:
                    save_profile(profile, staged_profile)
                    save_sources(sources, staged_sources)
                except Exception as exc:
                    raise OnboardingError(
                        f"Failed to stage onboarding configuration: {exc}"
                    ) from exc

                try:
                    staged_profile_stat = os.lstat(staged_profile)
                    staged_profile_digest = hashlib.sha256(staged_profile.read_bytes()).digest()
                except OSError as exc:
                    raise OnboardingError(
                        f"Failed to inspect staged '{paths.profile_path.name}': {exc}"
                    ) from exc
                published_profile_identity = (
                    staged_profile_stat.st_dev,
                    staged_profile_stat.st_ino,
                    staged_profile_digest,
                )

                # Validate destination file types when overwrite is authorized (preventing
                # overwriting special files like FIFOs on either profile.yaml or sources.yaml).
                if sources_allow_overwrite:
                    _validate_destination_file_type(resolved_sources)

                # Capture a backup only when overwrite is authorized; unapproved destinations use
                # an absent baseline and rely on atomic no-clobber os.link to detect collisions.
                if profile_allow_overwrite:
                    try:
                        profile_backup = _capture_backup_entry(resolved_profile)
                    except OnboardingError:
                        raise
                    except OSError as exc:
                        raise OnboardingError(
                            f"Failed to inspect existing '{resolved_profile.name}' before "
                            f"replacing: {exc}"
                        ) from exc
                else:
                    profile_backup = _BackupEntry(kind="absent")

                profile_committed = False
                with _defer_sigint() as sigint_guard:
                    try:
                        try:
                            _publish_staged_file(
                                staged_profile,
                                resolved_profile,
                                allow_overwrite=profile_allow_overwrite,
                            )
                        except FileExistsError:
                            retry_for_collision = resolved_profile
                        else:
                            profile_committed = True
                            # If SIGINT arrived during the first publish, abort BEFORE touching
                            # sources.yaml so rollback cleanly restores profile.yaml.
                            sigint_guard.raise_if_interrupted()
                            try:
                                if sources_allow_overwrite:
                                    _validate_destination_file_type(resolved_sources)
                                _publish_staged_file(
                                    staged_sources,
                                    resolved_sources,
                                    allow_overwrite=sources_allow_overwrite,
                                )
                            except FileExistsError:
                                profile_committed = False
                                _restore_backup_entry(
                                    resolved_profile,
                                    profile_backup,
                                    expected_identity=published_profile_identity,
                                )
                                retry_for_collision = resolved_sources
                            else:
                                # Both files are now atomically committed; consume any late SIGINT
                                # so we report the completed save instead of false cancellation.
                                sigint_guard.consume()
                    except BaseException as exc:
                        # Restore profile.yaml FIRST (rechecking inode immediately before replace).
                        if profile_committed:
                            try:
                                _restore_backup_entry(
                                    resolved_profile,
                                    profile_backup,
                                    expected_identity=published_profile_identity,
                                )
                            except _RollbackConflictError as conflict_exc:
                                if isinstance(exc, Exception):
                                    raise OnboardingError(
                                        f"Failed to save '{paths.sources_path.name}' ({exc}) and "
                                        f"{conflict_exc}"
                                    ) from exc
                                raise
                            except BaseException as restore_exc:
                                if isinstance(exc, Exception):
                                    raise OnboardingError(
                                        f"Failed to save '{paths.sources_path.name}' ({exc}) and "
                                        f"failed to restore '{paths.profile_path.name}' "
                                        f"({restore_exc})."
                                    ) from exc
                                raise
                        if isinstance(exc, OnboardingError):
                            raise
                        if isinstance(exc, Exception):
                            raise OnboardingError(
                                f"Failed to save onboarding configuration atomically: {exc}"
                            ) from exc
                        raise
            finally:
                _cleanup_staged_files((staged_profile, staged_sources))

            if retry_for_collision is not None:
                if require_overwrite_approval and confirm_overwrite_fn is not None:
                    continue
                raise OnboardingError(
                    f"Destination '{retry_for_collision}' appeared concurrently during save."
                )
            break

    return paths.profile_path, paths.sources_path


def _ask_or_cancel(prompt_obj: Any) -> Any:
    try:
        answer = prompt_obj.ask()
    except KeyboardInterrupt as exc:
        raise OnboardingCancelledError("Onboarding cancelled by user.") from exc
    if answer is None:
        raise OnboardingCancelledError("Onboarding cancelled by user.")
    return answer


def _prompt_int(
    message: str,
    *,
    default: int,
    min_value: int,
    max_value: int | None = None,
    style: Any | None = None,
    console: Console,
) -> int:
    while True:
        raw = str(
            _ask_or_cancel(
                questionary.text(message, default=str(default), style=style)
            )
        ).strip()
        try:
            value = int(raw)
        except ValueError:
            console.print("Please enter a valid whole number.", markup=False)
            continue
        if value < min_value:
            console.print(f"Value must be at least {min_value}.", markup=False)
            continue
        if max_value is not None and value > max_value:
            console.print(f"Value must be at most {max_value}.", markup=False)
            continue
        return value


def _prompt_countries(
    message: str,
    *,
    default: Sequence[str],
    allow_empty: bool,
    exclude: Sequence[str] = (),
    style: Any | None = None,
    console: Console,
) -> tuple[str, ...]:
    default_text = ", ".join(default)
    while True:
        raw = str(
            _ask_or_cancel(
                questionary.text(message, default=default_text, style=style)
            )
        ).strip()
        if not raw:
            if allow_empty:
                return ()
            console.print(
                "Please enter at least one ISO-2 country code (e.g. NO, NL, CH).",
                markup=False,
            )
            continue
        try:
            codes = _normalize_countries(_split_csv(raw), exclude=exclude)
        except ValueError as exc:
            console.print(
                f"Invalid country code: {exc}. Use 2-letter ISO codes (e.g. NO, UK, DE).",
                markup=False,
            )
            continue
        if not codes and not allow_empty:
            console.print("Please enter at least one valid ISO-2 country code.", markup=False)
            continue
        return codes


def _edit_track_interactive(
    track: TrackConfig,
    *,
    style: Any | None,
    console: Console,
) -> TrackConfig:
    name = (
        str(
            _ask_or_cancel(
                questionary.text("Track display name:", default=track.name, style=style)
            )
        ).strip()
        or track.name
    )
    icon = (
        str(
            _ask_or_cancel(
                questionary.text("Track emoji icon:", default=track.icon, style=style)
            )
        ).strip()
        or track.icon
    )
    description = str(
        _ask_or_cancel(
            questionary.text("Track description:", default=track.description, style=style)
        )
    ).strip()
    title_kw_raw = str(
        _ask_or_cancel(
            questionary.text(
                "Title keywords (comma-separated):",
                default=", ".join(track.title_keywords),
                style=style,
            )
        )
    )
    body_kw_raw = str(
        _ask_or_cancel(
            questionary.text(
                "Body keywords (comma-separated):",
                default=", ".join(track.body_keywords),
                style=style,
            )
        )
    )
    queries_raw = str(
        _ask_or_cancel(
            questionary.text(
                "Search queries (comma-separated):",
                default=", ".join(track.search_queries),
                style=style,
            )
        )
    )
    base_points = _prompt_int(
        "Base track weight (0-100):",
        default=track.base_points,
        min_value=0,
        max_value=100,
        style=style,
        console=console,
    )
    require_priority = bool(
        _ask_or_cancel(
            questionary.confirm(
                "Require a priority employer for this track?",
                default=track.require_priority_employer,
                style=style,
            )
        )
    )
    return TrackConfig(
        id=track.id,
        name=name,
        icon=icon,
        description=description,
        base_points=base_points,
        title_keywords=_dedupe_strings(_split_csv(title_kw_raw)),
        body_keywords=_dedupe_strings(_split_csv(body_kw_raw)),
        search_queries=_dedupe_strings(_split_csv(queries_raw)),
        require_priority_employer=require_priority,
    )


def _add_custom_track_interactive(
    existing_ids: set[str],
    *,
    style: Any | None,
    console: Console,
) -> TrackConfig:
    while True:
        name = str(
            _ask_or_cancel(
                questionary.text("Custom track name (e.g. Climate ML):", style=style)
            )
        ).strip()
        if name:
            break
        console.print("Track name cannot be empty.", markup=False)

    default_slug = _slugify(name, "custom_track")
    while True:
        raw_slug = str(
            _ask_or_cancel(
                questionary.text("Track ID slug:", default=default_slug, style=style)
            )
        ).strip()
        slug = _slugify(raw_slug, "")
        if not slug:
            console.print("Track ID must contain letters or digits.", markup=False)
            continue
        if slug in existing_ids:
            console.print(f"Track ID '{slug}' already exists. Choose a unique slug.", markup=False)
            continue
        break

    icon = (
        str(
            _ask_or_cancel(questionary.text("Track emoji icon:", default="🎯", style=style))
        ).strip()
        or "🎯"
    )
    description = str(
        _ask_or_cancel(questionary.text("Short description:", default="", style=style))
    ).strip()
    title_kw_raw = str(
        _ask_or_cancel(
            questionary.text(
                "Title keywords (comma-separated):",
                default=name.lower(),
                style=style,
            )
        )
    )
    body_kw_raw = str(
        _ask_or_cancel(
            questionary.text("Body keywords (comma-separated):", default="", style=style)
        )
    )
    queries_raw = str(
        _ask_or_cancel(
            questionary.text(
                "Search queries (comma-separated):",
                default=f"{name.lower()} graduate",
                style=style,
            )
        )
    )
    base_points = _prompt_int(
        "Base track weight (0-100):",
        default=24,
        min_value=0,
        max_value=100,
        style=style,
        console=console,
    )
    require_priority = bool(
        _ask_or_cancel(
            questionary.confirm(
                "Require a priority employer for this track?",
                default=False,
                style=style,
            )
        )
    )
    return TrackConfig(
        id=slug,
        name=name,
        icon=icon,
        description=description,
        base_points=base_points,
        title_keywords=_dedupe_strings(_split_csv(title_kw_raw)),
        body_keywords=_dedupe_strings(_split_csv(body_kw_raw)),
        search_queries=_dedupe_strings(_split_csv(queries_raw)),
        require_priority_employer=require_priority,
    )


def _prompt_tracks(
    suggested_tracks: list[TrackConfig],
    *,
    style: Any | None,
    console: Console,
) -> tuple[TrackConfig, ...]:
    choices = [
        questionary.Choice(
            title=f"{track.icon} {track.name} ({track.id}) — {track.description or 'Suggested track'}",
            value=track.id,
            checked=True,
        )
        for track in suggested_tracks
    ]
    selected_ids = list(
        _ask_or_cancel(
            questionary.checkbox(
                "Select career tracks to keep:",
                choices=choices,
                style=style,
            )
        )
    )
    by_id = {track.id: track for track in suggested_tracks}
    active_tracks: list[TrackConfig] = [
        by_id[track_id] for track_id in selected_ids if track_id in by_id
    ]

    while True:
        if not active_tracks:
            console.print(
                "At least one career track is required. Please add a custom track.",
                markup=False,
            )
            custom = _add_custom_track_interactive(set(), style=style, console=console)
            active_tracks.append(custom)

        action_choices: list[str] = ["Continue with selected tracks"]
        if active_tracks:
            action_choices.append("Edit a track")
        action_choices.append("Add a custom track")

        action = _ask_or_cancel(
            questionary.select(
                f"Configured tracks ({len(active_tracks)}): what would you like to do?",
                choices=action_choices,
                style=style,
            )
        )
        if action == "Continue with selected tracks":
            return tuple(active_tracks)
        if action == "Edit a track":
            edit_choices = [
                questionary.Choice(
                    title=f"{track.icon} {track.name} ({track.id})",
                    value=idx,
                )
                for idx, track in enumerate(active_tracks)
            ]
            chosen_idx = int(
                _ask_or_cancel(
                    questionary.select(
                        "Select a track to edit:",
                        choices=edit_choices,
                        style=style,
                    )
                )
            )
            active_tracks[chosen_idx] = _edit_track_interactive(
                active_tracks[chosen_idx],
                style=style,
                console=console,
            )
        elif action == "Add a custom track":
            existing_ids = {track.id for track in active_tracks}
            active_tracks.append(
                _add_custom_track_interactive(existing_ids, style=style, console=console)
            )


def _prompt_relocation(
    default_relocation: bool | str,
    *,
    style: Any | None,
    console: Console,
) -> bool | str:
    default_choice = (
        "conditional"
        if isinstance(default_relocation, str)
        else ("yes" if default_relocation else "no")
    )
    note_default = default_relocation if isinstance(default_relocation, str) else ""
    while True:
        choice = _ask_or_cancel(
            questionary.select(
                "Relocation preference:",
                choices=[
                    questionary.Choice("Yes — open to relocation", value="yes"),
                    questionary.Choice("No — local / remote only", value="no"),
                    questionary.Choice("Conditional — enter a note", value="conditional"),
                ],
                default=default_choice,
                style=style,
            )
        )
        if choice == "yes":
            return True
        if choice == "no":
            return False
        note = str(
            _ask_or_cancel(
                questionary.text(
                    "Relocation note (e.g. 'EU/EEA cities only'; leave blank to choose again):",
                    default=note_default,
                    style=style,
                )
            )
        ).strip()
        if note:
            return note
        console.print(
            "Please enter a non-blank conditional relocation note, or select Yes/No.",
            markup=False,
        )


def _prompt_seniority_targets(
    defaults: Sequence[str],
    *,
    style: Any | None,
    console: Console,
) -> tuple[str, ...]:
    ordered_options = list(_dedupe_strings((*STANDARD_SENIORITY_CHOICES, *defaults)))
    default_set = {item.lower() for item in defaults}
    while True:
        choices = [
            questionary.Choice(
                title=option,
                value=option,
                checked=option.lower() in default_set,
            )
            for option in ordered_options
        ]
        selected = _dedupe_strings(
            _ask_or_cancel(
                questionary.checkbox(
                    "Confirm target seniority levels:",
                    choices=choices,
                    style=style,
                )
            )
        )
        if selected:
            return selected
        console.print("Select at least one seniority level.", markup=False)


def _prompt_hard_gates(
    *,
    style: Any | None,
    console: Console,
) -> HardGatesConfig:
    defaults = HardGatesConfig()
    gate_choices = [
        questionary.Choice(
            "Exclude senior / staff / principal / lead titles",
            value="exclude_senior_titles",
            checked=defaults.exclude_senior_titles,
        ),
        questionary.Choice(
            "Exclude pure frontend roles",
            value="exclude_pure_frontend",
            checked=defaults.exclude_pure_frontend,
        ),
        questionary.Choice(
            "Exclude non-technical PM roles",
            value="exclude_nontechnical_pm",
            checked=defaults.exclude_nontechnical_pm,
        ),
        questionary.Choice(
            "Allow roles that require a PhD",
            value="allow_phd_required",
            checked=defaults.allow_phd_required,
        ),
        questionary.Choice(
            "Allow roles that require security clearance",
            value="allow_security_clearance",
            checked=defaults.allow_security_clearance,
        ),
    ]
    selected = set(
        _ask_or_cancel(
            questionary.checkbox(
                "Confirm hard-gate rules:",
                choices=gate_choices,
                style=style,
            )
        )
    )
    max_years = _prompt_int(
        "Maximum years of experience required to accept (hard gate):",
        default=defaults.max_years_required,
        min_value=0,
        max_value=30,
        style=style,
        console=console,
    )
    max_stale_days = _prompt_int(
        "Maximum posting age in days to accept (hard gate, min 1):",
        default=defaults.max_stale_days,
        min_value=1,
        max_value=3650,
        style=style,
        console=console,
    )
    return HardGatesConfig(
        allow_phd_required="allow_phd_required" in selected,
        allow_security_clearance="allow_security_clearance" in selected,
        max_years_required=max_years,
        max_stale_days=max_stale_days,
        exclude_senior_titles="exclude_senior_titles" in selected,
        exclude_pure_frontend="exclude_pure_frontend" in selected,
        exclude_nontechnical_pm="exclude_nontechnical_pm" in selected,
    )


def _merge_board_targets(
    slugs: Sequence[str],
    starter_boards: Sequence[BoardTarget],
) -> tuple[BoardTarget, ...]:
    starter_by_slug = {board.slug.lower(): board for board in starter_boards}
    boards: list[BoardTarget] = []
    seen: set[str] = set()
    for raw_slug in slugs:
        slug = raw_slug.strip()
        if not slug:
            continue
        key = slug.lower()
        if key in seen:
            continue
        seen.add(key)
        boards.append(starter_by_slug.get(key, BoardTarget(slug=slug)))
    return tuple(boards)


def _prompt_sources(
    all_countries: Sequence[str],
    *,
    style: Any | None,
) -> SourcesConfig:
    starter = default_sources_config()
    norway_default = "NO" in set(all_countries)

    source_choices = [
        questionary.Choice(
            "Bindeleddet.no (Norway public API)",
            value="bindeleddet",
            checked=norway_default,
        ),
        questionary.Choice(
            "FINN.no (Norway public job search)",
            value="finn",
            checked=norway_default,
        ),
        questionary.Choice(
            "Greenhouse ATS boards",
            value="greenhouse",
            checked=starter.greenhouse.enabled,
        ),
        questionary.Choice(
            "Lever ATS boards",
            value="lever",
            checked=starter.lever.enabled,
        ),
        questionary.Choice(
            "Brave Web Search API (requires BRAVE_API_KEY)",
            value="brave_search",
            checked=starter.brave_search.enabled,
        ),
        questionary.Choice(
            "Agent-Reach LinkedIn staging (optional)",
            value="linkedin_staging",
            checked=starter.linkedin_staging.enabled,
        ),
    ]
    enabled_sources = set(
        _ask_or_cancel(
            questionary.checkbox(
                "Confirm initial discovery sources:",
                choices=source_choices,
                style=style,
            )
        )
    )

    gh_enabled = "greenhouse" in enabled_sources
    gh_boards = starter.greenhouse.boards
    if gh_enabled:
        gh_raw = str(
            _ask_or_cancel(
                questionary.text(
                    "Greenhouse board slugs (comma-separated):",
                    default=", ".join(board.slug for board in starter.greenhouse.boards),
                    style=style,
                )
            )
        )
        gh_boards = _merge_board_targets(_split_csv(gh_raw), starter.greenhouse.boards)

    lever_enabled = "lever" in enabled_sources
    lever_boards = starter.lever.boards
    if lever_enabled:
        lever_raw = str(
            _ask_or_cancel(
                questionary.text(
                    "Lever board slugs (comma-separated):",
                    default=", ".join(board.slug for board in starter.lever.boards),
                    style=style,
                )
            )
        )
        lever_boards = _merge_board_targets(_split_csv(lever_raw), starter.lever.boards)

    return SourcesConfig(
        version=1,
        bindeleddet=BindeleddetSourceConfig(
            enabled="bindeleddet" in enabled_sources,
            country=starter.bindeleddet.country,
        ),
        finn=FinnSourceConfig(
            enabled="finn" in enabled_sources,
            country=starter.finn.country,
            queries=starter.finn.queries,
            max_queries_per_run=starter.finn.max_queries_per_run,
            max_pages_per_query=starter.finn.max_pages_per_query,
        ),
        greenhouse=ATSBoardsConfig(enabled=gh_enabled, boards=gh_boards),
        lever=ATSBoardsConfig(enabled=lever_enabled, boards=lever_boards),
        brave_search=BraveSearchConfig(
            enabled="brave_search" in enabled_sources,
            max_queries_per_run=starter.brave_search.max_queries_per_run,
            max_results_per_query=starter.brave_search.max_results_per_query,
        ),
        linkedin_staging=LinkedInStagingConfig(
            enabled="linkedin_staging" in enabled_sources,
            path=starter.linkedin_staging.path,
            max_age_hours=starter.linkedin_staging.max_age_hours,
        ),
    )


def _prompt_delivery_channel(
    default_channel: Literal["terminal", "telegram"],
    *,
    style: Any | None,
) -> Literal["terminal", "telegram"]:
    selected = _ask_or_cancel(
        questionary.select(
            "Default digest delivery channel:",
            choices=[
                questionary.Choice("terminal — print digests in your terminal", value="terminal"),
                questionary.Choice("telegram — send digests via Telegram Bot API", value="telegram"),
            ],
            default=default_channel,
            style=style,
        )
    )
    if selected not in VALID_DELIVERY_CHANNELS:
        raise OnboardingError(f"Unsupported delivery channel: {selected!r}")
    return selected


def _build_non_interactive_sources(all_countries: Sequence[str]) -> SourcesConfig:
    starter = default_sources_config()
    targets_norway = "NO" in set(all_countries)
    return SourcesConfig(
        version=starter.version,
        bindeleddet=BindeleddetSourceConfig(
            enabled=targets_norway,
            country=starter.bindeleddet.country,
        ),
        finn=FinnSourceConfig(
            enabled=targets_norway,
            country=starter.finn.country,
            queries=starter.finn.queries,
            max_queries_per_run=starter.finn.max_queries_per_run,
            max_pages_per_query=starter.finn.max_pages_per_query,
        ),
        greenhouse=starter.greenhouse,
        lever=starter.lever,
        brave_search=starter.brave_search,
        linkedin_staging=starter.linkedin_staging,
    )


def _canonical_destination(path: Path) -> Path:
    return path.parent.resolve(strict=False) / path.name


def run_onboarding_wizard(
    cv_path: Path | str,
    *,
    llm_client: LLMClient,
    paths: AppPaths,
    non_interactive: bool = False,
    yes: bool = False,
    accept_disclosure: bool = False,
    primary_countries: Sequence[str] | None = None,
    secondary_countries: Sequence[str] | None = None,
    preferred_cities: Sequence[str] | None = None,
    remote_ok: bool | None = None,
    seniority_targets: Sequence[str] | None = None,
    languages: Sequence[str] | None = None,
    work_authorization: Sequence[str] | None = None,
    relocation: bool | str | None = None,
    delivery_channel: Literal["terminal", "telegram"] | None = None,
    include_default_employers: bool = True,
    plain: bool = False,
    console: Console | None = None,
    questionary_style: Any | None = None,
    confirm_fn: Callable[[str], bool] | None = None,
) -> OnboardingResult:
    """Run CV extraction, pre-LLM disclosure, LLM analysis, and YAML config creation."""
    active_console = console or Console()

    # Validate explicit arguments and non-interactive consent flags before touching the LLM.
    if delivery_channel is not None and delivery_channel not in VALID_DELIVERY_CHANNELS:
        raise OnboardingError(
            f"Invalid delivery channel {delivery_channel!r}. Expected 'terminal' or 'telegram'."
        )

    validated_primary: tuple[str, ...] | None = None
    if primary_countries is not None:
        try:
            validated_primary = _normalize_countries(primary_countries)
        except ValueError as exc:
            raise OnboardingError(f"Invalid primary country code: {exc}") from exc
        if not validated_primary:
            raise OnboardingError("At least one primary country code is required.")

    validated_secondary: tuple[str, ...] | None = None
    if secondary_countries is not None:
        try:
            validated_secondary = _normalize_countries(
                secondary_countries,
                exclude=validated_primary or (),
            )
        except ValueError as exc:
            raise OnboardingError(f"Invalid secondary country code: {exc}") from exc

    if non_interactive:
        if not accept_disclosure:
            raise DisclosureDeclinedError(
                "Pre-LLM privacy disclosure must be accepted explicitly "
                "(pass accept_disclosure=True / --accept-disclosure in non-interactive mode)."
            )
        if not yes:
            raise OnboardingError(
                "Non-interactive onboarding requires yes=True (--yes) to confirm writing config files."
            )

    # Track per-destination overwrite approvals in interactive mode.
    approved_overwrites: set[Path] = set()
    if not non_interactive:
        existing_configs = _existing_config_paths(paths)
        if existing_configs:
            _confirm_overwrite_interactive(existing_configs, style=questionary_style)
            approved_overwrites.update(
                _canonical_destination(path) for path in existing_configs
            )

    # 1. Extract plain text from CV (.pdf, .md, .txt).
    extracted = extract_cv(cv_path)
    bounded_cv_text, truncated = prepare_cv_text_for_llm(
        extracted.text,
        max_chars=MAX_CV_PROMPT_CHARS,
    )

    # 2. Build and display mandatory pre-LLM privacy disclosure.
    disclosure = build_privacy_disclosure(
        extracted,
        llm_client,
        sent_char_count=len(bounded_cv_text),
        truncated=truncated,
    )
    display_privacy_disclosure(disclosure, console=active_console, plain=plain)

    # Interactive runs ALWAYS require affirmative confirmation; accept_disclosure applies only
    # to non-interactive runs.
    if not non_interactive:
        confirm_prompt = (
            f"Send extracted text from '{disclosure.cv_filename}' "
            f"({disclosure.char_count:,} chars) to {disclosure.endpoint} "
            f"(model: {disclosure.model})?"
        )
        if confirm_fn is not None:
            approved = bool(confirm_fn(confirm_prompt))
        else:
            try:
                approved = bool(
                    questionary.confirm(
                        confirm_prompt,
                        default=False,
                        style=questionary_style,
                    ).ask()
                )
            except KeyboardInterrupt as exc:
                raise DisclosureDeclinedError(
                    "Pre-LLM privacy disclosure was cancelled before contacting the LLM."
                ) from exc
        if not approved:
            raise DisclosureDeclinedError(
                "Pre-LLM privacy disclosure was declined. No CV text was sent to the LLM."
            )

    # 3. Call LLM for structured CV analysis enforcing 3-6 CV-grounded tracks.
    user_prompt = build_cv_analysis_user_prompt(
        extracted.text,
        max_chars=MAX_CV_PROMPT_CHARS,
    )
    grounded_model = _build_cv_grounded_analysis_model(bounded_cv_text)
    validated_analysis = llm_client.complete_json(
        system=CV_ANALYSIS_SYSTEM_PROMPT,
        user=user_prompt,
        response_model=grounded_model,
    )
    analysis = validated_analysis.to_cv_analysis_result()
    suggested_tracks = _tracks_from_validated_analysis(validated_analysis.suggested_tracks)

    default_primary = (
        validated_primary
        if validated_primary is not None
        else DEFAULT_PRIMARY_COUNTRIES
    )
    default_secondary = (
        _normalize_countries(validated_secondary, exclude=default_primary)
        if validated_secondary is not None
        else _normalize_countries(DEFAULT_SECONDARY_COUNTRIES, exclude=default_primary)
    )
    default_cities = (
        _dedupe_strings(preferred_cities)
        if preferred_cities is not None
        else ()
    )
    default_remote = True if remote_ok is None else bool(remote_ok)
    if relocation is None:
        default_relocation: bool | str = True
    elif isinstance(relocation, str):
        default_relocation = relocation.strip() or True
    else:
        default_relocation = relocation

    inferred_seniority = _dedupe_strings(analysis.suggested_seniority)
    default_seniority = (
        _dedupe_strings(seniority_targets)
        if seniority_targets is not None
        else (inferred_seniority or DEFAULT_SENIORITY_TARGETS)
    )
    if not default_seniority:
        default_seniority = DEFAULT_SENIORITY_TARGETS

    inferred_languages = _dedupe_strings(analysis.languages)
    default_languages = (
        _dedupe_strings(languages)
        if languages is not None
        else (inferred_languages or ("English",))
    )
    default_work_auth = (
        _dedupe_strings(work_authorization)
        if work_authorization is not None
        else ()
    )
    default_delivery: Literal["terminal", "telegram"] = delivery_channel or "terminal"

    # 4. Collect interactive confirmations or finalize non-interactive configuration.
    if non_interactive:
        final_tracks = tuple(suggested_tracks)
        final_primary = default_primary
        final_secondary = default_secondary
        final_cities = default_cities
        final_remote = default_remote
        final_relocation = default_relocation
        final_seniority = default_seniority
        final_languages = default_languages
        final_work_auth = default_work_auth
        final_hard_gates = HardGatesConfig()
        final_delivery = default_delivery
        all_countries = _normalize_countries((*final_primary, *final_secondary))
        sources = _build_non_interactive_sources(all_countries)
    else:
        if analysis.summary.strip():
            active_console.print(f"Summary: {analysis.summary.strip()}", markup=False)

        final_tracks = _prompt_tracks(
            suggested_tracks,
            style=questionary_style,
            console=active_console,
        )
        final_primary = _prompt_countries(
            "Confirm primary countries (comma-separated ISO-2 codes, e.g. NO, IE, NL, CH):",
            default=default_primary,
            allow_empty=False,
            style=questionary_style,
            console=active_console,
        )
        final_secondary = _prompt_countries(
            "Confirm secondary countries (optional, comma-separated ISO-2 codes):",
            default=_normalize_countries(default_secondary, exclude=final_primary),
            allow_empty=True,
            exclude=final_primary,
            style=questionary_style,
            console=active_console,
        )
        cities_raw = str(
            _ask_or_cancel(
                questionary.text(
                    "Preferred cities (optional, comma-separated):",
                    default=", ".join(default_cities),
                    style=questionary_style,
                )
            )
        )
        final_cities = _dedupe_strings(_split_csv(cities_raw))
        final_remote = bool(
            _ask_or_cancel(
                questionary.confirm(
                    "Include remote-friendly roles?",
                    default=default_remote,
                    style=questionary_style,
                )
            )
        )
        final_relocation = _prompt_relocation(
            default_relocation,
            style=questionary_style,
            console=active_console,
        )
        final_seniority = _prompt_seniority_targets(
            default_seniority,
            style=questionary_style,
            console=active_console,
        )
        languages_raw = str(
            _ask_or_cancel(
                questionary.text(
                    "Confirm spoken/working languages (comma-separated):",
                    default=", ".join(default_languages),
                    style=questionary_style,
                )
            )
        )
        final_languages = _dedupe_strings(_split_csv(languages_raw))
        work_auth_raw = str(
            _ask_or_cancel(
                questionary.text(
                    "Confirm work authorization notes (optional, e.g. EU/EEA, UK):",
                    default=", ".join(default_work_auth),
                    style=questionary_style,
                )
            )
        )
        final_work_auth = _dedupe_strings(_split_csv(work_auth_raw))
        final_hard_gates = _prompt_hard_gates(
            style=questionary_style,
            console=active_console,
        )
        all_countries = _normalize_countries((*final_primary, *final_secondary))
        sources = _prompt_sources(all_countries, style=questionary_style)
        final_delivery = _prompt_delivery_channel(
            default_delivery,
            style=questionary_style,
        )

    valid_track_ids = {track.id for track in final_tracks}
    skill_signals = _normalize_skill_signals(analysis, valid_track_ids)
    employers = tuple(load_default_employer_targets()) if include_default_employers else ()

    profile = CandidateProfile(
        version=1,
        candidate=CandidateInfo(
            name=(analysis.candidate_name or "").strip() or None,
            summary=analysis.summary.strip(),
            graduation_year=_normalize_graduation_year(analysis.graduation_year),
            languages=final_languages,
            work_authorization=final_work_auth,
            relocation=final_relocation,
        ),
        tracks=final_tracks,
        skill_signals=skill_signals,
        geography=GeographyConfig(
            primary_countries=final_primary,
            secondary_countries=final_secondary,
            preferred_cities=final_cities,
            remote_ok=final_remote,
        ),
        seniority_targets=final_seniority,
        hard_gates=final_hard_gates,
        priority_employers=employers,
        coverage=CoverageConfig(mode="warn"),
        delivery=DeliveryConfig(default_channel=final_delivery),
    )

    profile_path, sources_path = _save_onboarding_configs(
        profile,
        sources,
        paths,
        require_overwrite_approval=not non_interactive,
        approved_overwrites=approved_overwrites,
        confirm_overwrite_fn=(
            None
            if non_interactive
            else lambda newly_found: _confirm_overwrite_interactive(
                newly_found,
                style=questionary_style,
            )
        ),
    )

    return OnboardingResult(
        profile=profile,
        sources=sources,
        profile_path=profile_path,
        sources_path=sources_path,
        analysis=analysis,
        disclosure=disclosure,
    )
