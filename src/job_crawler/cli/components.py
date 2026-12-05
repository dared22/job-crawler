"""Reusable Rich and plain-text terminal components for PashasJobAgent."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from job_crawler.cli.theme import (
    AMBER_WARNING,
    CORAL_ERROR,
    CYAN_ACCENT,
    MINT_SUCCESS,
    MUTED_GRAY,
    ORCHID_ACCENT,
    PINK_PRIMARY,
    is_plain_console,
)
from job_crawler.models.delivery import DeliveryResult
from job_crawler.models.job import DigestArtifact, SelectedJob
from job_crawler.models.profile import CandidateProfile, TrackConfig
from job_crawler.models.source import SourceAttempt, SourceStatus

DoctorStatus = Literal["ok", "warn", "error", "skip"]
MessageLevel = Literal["info", "success", "warning", "error"]


@dataclass(frozen=True)
class DoctorCheck:
    """Single diagnostic check displayed by `job-crawler doctor`."""

    name: str
    status: DoctorStatus
    detail: str


_DOCTOR_BADGES: Mapping[DoctorStatus, tuple[str, str]] = {
    "ok": ("✓ OK", f"bold {MINT_SUCCESS}"),
    "warn": ("! WARN", f"bold {AMBER_WARNING}"),
    "error": ("✗ ERROR", f"bold {CORAL_ERROR}"),
    "skip": ("– SKIP", MUTED_GRAY),
}

_SOURCE_STATUS_STYLES: Mapping[SourceStatus, tuple[str, str]] = {
    "ok": ("ok", f"bold {MINT_SUCCESS}"),
    "nothing_new": ("nothing_new", CYAN_ACCENT),
    "blocked": ("blocked", f"bold {AMBER_WARNING}"),
    "stale": ("stale", f"bold {AMBER_WARNING}"),
    "error": ("error", f"bold {CORAL_ERROR}"),
    "skipped": ("skipped", MUTED_GRAY),
}

_LEVEL_STYLES: Mapping[MessageLevel, tuple[str, str]] = {
    "info": ("INFO", PINK_PRIMARY),
    "success": ("OK", MINT_SUCCESS),
    "warning": ("WARN", AMBER_WARNING),
    "error": ("ERROR", CORAL_ERROR),
}


def _resolve_plain(console: Console, plain: bool | None) -> bool:
    return is_plain_console(console) if plain is None else bool(plain)


def _print_plain(console: Console, text: str) -> None:
    """Emit raw plain Unicode text without Rich markup parsing or ANSI codes."""
    console.print(text, markup=False, highlight=False, emoji=False)


@contextmanager
def status_spinner(
    console: Console,
    message: str,
    *,
    plain: bool | None = None,
    quiet_plain: bool = False,
) -> Iterator[None]:
    """Show a hot-pink Rich spinner interactively, or a clean status line in plain mode."""
    use_plain = _resolve_plain(console, plain)
    if use_plain:
        if not quiet_plain:
            _print_plain(console, f"... {message}")
        yield
        return

    with console.status(
        Text(message, style=f"bold {CYAN_ACCENT}"),
        spinner="dots",
        spinner_style=PINK_PRIMARY,
    ):
        yield


def create_progress(
    console: Console,
    *,
    plain: bool | None = None,
) -> Progress:
    """Build a themed Rich Progress bar that disables live control codes in plain mode."""
    use_plain = _resolve_plain(console, plain)
    return Progress(
        SpinnerColumn(style=PINK_PRIMARY),
        TextColumn("{task.description}", style=f"bold {CYAN_ACCENT}", markup=False),
        BarColumn(
            bar_width=28,
            style=MUTED_GRAY,
            complete_style=PINK_PRIMARY,
            finished_style=MINT_SUCCESS,
            pulse_style=ORCHID_ACCENT,
        ),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=True,
        disable=use_plain,
    )


def render_summary_panel(
    console: Console,
    title: str,
    items: Sequence[tuple[str, str]],
    *,
    plain: bool | None = None,
    border_style: str = PINK_PRIMARY,
) -> None:
    """Render a key-value summary panel in rich mode or clean lines in plain mode."""
    use_plain = _resolve_plain(console, plain)
    if use_plain:
        lines = [f"=== {title} ==="]
        for key, value in items:
            lines.append(f"{key}: {value}")
        _print_plain(console, "\n".join(lines))
        return

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style=f"bold {CYAN_ACCENT}", no_wrap=True)
    grid.add_column()
    for key, value in items:
        grid.add_row(Text(key, style=f"bold {CYAN_ACCENT}"), Text(value))

    console.print(
        Panel(
            grid,
            title=Text(title, style=f"bold {border_style}"),
            title_align="left",
            box=box.ROUNDED,
            border_style=border_style,
            padding=(0, 1),
        )
    )


def render_message_panel(
    console: Console,
    title: str,
    body: str,
    *,
    level: MessageLevel = "info",
    plain: bool | None = None,
) -> None:
    """Render a status notice panel in rich mode or prefixed plain text in plain mode."""
    label, color = _LEVEL_STYLES[level]
    use_plain = _resolve_plain(console, plain)
    if use_plain:
        _print_plain(console, f"[{label}] {title}: {body}")
        return

    console.print(
        Panel(
            Text(body),
            title=Text(title, style=f"bold {color}"),
            title_align="left",
            box=box.ROUNDED,
            border_style=color,
            padding=(0, 1),
        )
    )


def build_doctor_table(checks: Sequence[DoctorCheck]) -> Table:
    """Build an aligned Rich Table for `job-crawler doctor` diagnostics."""
    table = Table(
        title=Text("Environment & Configuration Diagnostics", style=f"bold {PINK_PRIMARY}"),
        box=box.ROUNDED,
        border_style=PINK_PRIMARY,
        header_style=f"bold {CYAN_ACCENT}",
        expand=True,
    )
    table.add_column("Check", style="bold", ratio=1)
    table.add_column("Status", no_wrap=True)
    table.add_column("Details", ratio=2, overflow="fold")

    for check in checks:
        badge_text, badge_style = _DOCTOR_BADGES[check.status]
        table.add_row(
            Text(check.name),
            Text(badge_text, style=badge_style),
            Text(check.detail),
        )
    return table


def render_doctor_checks(
    console: Console,
    checks: Sequence[DoctorCheck],
    *,
    plain: bool | None = None,
) -> None:
    """Render doctor checks as a styled table or clean plain-text lines."""
    use_plain = _resolve_plain(console, plain)
    if use_plain:
        lines = ["Diagnostics:"]
        for check in checks:
            tag = check.status.upper()
            lines.append(f"[{tag}] {check.name}: {check.detail}")
        _print_plain(console, "\n".join(lines))
        return

    console.print(build_doctor_table(checks))


def build_source_health_table(attempts: Sequence[SourceAttempt]) -> Table:
    """Build an aligned Rich Table summarizing discovery source attempts."""
    table = Table(
        title=Text("Source Health", style=f"bold {PINK_PRIMARY}"),
        box=box.ROUNDED,
        border_style=PINK_PRIMARY,
        header_style=f"bold {CYAN_ACCENT}",
        expand=True,
    )
    table.add_column("Source", style=CYAN_ACCENT, no_wrap=True)
    table.add_column("Country", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Fetched", justify="right", no_wrap=True)
    table.add_column("New", justify="right", no_wrap=True)
    table.add_column("Notes", ratio=1)

    for attempt in attempts:
        label, style = _SOURCE_STATUS_STYLES[attempt.status]
        table.add_row(
            Text(attempt.id, style=CYAN_ACCENT),
            Text(attempt.country),
            Text(label, style=style),
            Text(str(attempt.fetched_count)),
            Text(str(attempt.new_count)),
            Text(attempt.warning or "", style=AMBER_WARNING if attempt.warning else MUTED_GRAY),
        )
    return table


def render_source_health(
    console: Console,
    attempts: Sequence[SourceAttempt],
    *,
    plain: bool | None = None,
) -> None:
    """Render discovery source health in rich or plain mode."""
    use_plain = _resolve_plain(console, plain)
    if not attempts:
        if use_plain:
            _print_plain(console, "Source Health: no sources queried.")
        else:
            render_message_panel(
                console,
                "Source Health",
                "No sources were queried during this run.",
                level="info",
                plain=False,
            )
        return

    if use_plain:
        lines = ["Source Health:"]
        for attempt in attempts:
            note = f" ({attempt.warning})" if attempt.warning else ""
            lines.append(
                f"- {attempt.id} [{attempt.country}]: {attempt.status} "
                f"(fetched={attempt.fetched_count}, new={attempt.new_count}){note}"
            )
        _print_plain(console, "\n".join(lines))
        return

    console.print(build_source_health_table(attempts))


def _resolve_track_label(
    lane: str,
    tracks: Mapping[str, TrackConfig] | None,
) -> str:
    if tracks and lane in tracks:
        track = tracks[lane]
        return f"{track.icon} {track.name}"
    return lane


def build_match_summary_table(
    jobs: Sequence[SelectedJob],
    tracks: Mapping[str, TrackConfig] | None = None,
) -> Table:
    """Build an aligned Rich Table summarizing ranked post-run matches."""
    table = Table(
        title=Text(f"Matched Roles ({len(jobs)})", style=f"bold {PINK_PRIMARY}"),
        box=box.ROUNDED,
        border_style=PINK_PRIMARY,
        header_style=f"bold {CYAN_ACCENT}",
        expand=True,
    )
    table.add_column("#", justify="right", style=MUTED_GRAY, no_wrap=True)
    table.add_column("Score", justify="right", style=f"bold {PINK_PRIMARY}", no_wrap=True)
    table.add_column("Track", style=f"bold {ORCHID_ACCENT}", no_wrap=True)
    table.add_column("Company", style="bold")
    table.add_column("Role", ratio=1)
    table.add_column("Country", no_wrap=True)
    table.add_column("Level", style=MUTED_GRAY, no_wrap=True)

    for index, job in enumerate(jobs, start=1):
        table.add_row(
            Text(str(index)),
            Text(str(job.score), style=f"bold {PINK_PRIMARY}"),
            Text(_resolve_track_label(job.lane, tracks), style=f"bold {ORCHID_ACCENT}"),
            Text(job.company or "Unknown"),
            Text(job.title),
            Text(job.country),
            Text(job.seniority),
        )
    return table


def render_match_summary(
    console: Console,
    artifact: DigestArtifact,
    *,
    profile: CandidateProfile | None = None,
    plain: bool | None = None,
) -> None:
    """Render post-run match summary and any coverage warnings."""
    use_plain = _resolve_plain(console, plain)
    tracks = profile.track_map() if profile is not None else None

    if artifact.coverage_warnings:
        for warning in artifact.coverage_warnings:
            render_message_panel(
                console,
                "Coverage Warning",
                warning,
                level="warning",
                plain=use_plain,
            )

    if not artifact.selected_jobs:
        if use_plain:
            _print_plain(
                console,
                f"Matched Roles: 0 (generated {artifact.generated_at})",
            )
        else:
            render_message_panel(
                console,
                "Matched Roles",
                f"No new eligible roles selected (generated {artifact.generated_at}).",
                level="info",
                plain=False,
            )
        return

    if use_plain:
        lines = [f"Matched Roles ({len(artifact.selected_jobs)}) — generated {artifact.generated_at}:"]
        for idx, job in enumerate(artifact.selected_jobs, start=1):
            track_label = _resolve_track_label(job.lane, tracks)
            company = job.company or "Unknown"
            lines.append(
                f"{idx}. [{job.score}] {company} — {job.title} "
                f"({track_label} | {job.country} | {job.seniority})"
            )
        _print_plain(console, "\n".join(lines))
        return

    console.print(build_match_summary_table(artifact.selected_jobs, tracks=tracks))


def build_job_card(
    job: SelectedJob,
    *,
    rank: int | None = None,
    track: TrackConfig | None = None,
) -> Panel:
    """Build a styled Rich terminal job card for interactive `--terminal` output."""
    track_label = f"{track.icon} {track.name}" if track is not None else job.lane
    prefix = f"#{rank}  " if rank is not None else ""

    title_line = Text()
    title_line.append(prefix, style=MUTED_GRAY)
    title_line.append(job.title, style="bold")
    if job.company:
        title_line.append("  @  ", style=MUTED_GRAY)
        title_line.append(job.company, style=f"bold {CYAN_ACCENT}")

    meta_parts: list[tuple[str, str]] = [
        (track_label, f"bold {ORCHID_ACCENT}"),
        (f"Score {job.score}", f"bold {PINK_PRIMARY}"),
        (job.seniority, "default"),
        (
            f"{job.location} ({job.country})" if job.location else job.country,
            "default",
        ),
    ]
    if job.deadline:
        meta_parts.append((f"Deadline: {job.deadline}", AMBER_WARNING))
    elif job.rolling:
        meta_parts.append(("Rolling applications", MINT_SUCCESS))

    meta_line = Text()
    for idx, (text, style) in enumerate(meta_parts):
        if idx > 0:
            meta_line.append("  •  ", style=MUTED_GRAY)
        meta_line.append(text, style=style)

    body_parts: list[Text] = [title_line, meta_line]

    if job.why:
        body_parts.append(Text.assemble(("Why: ", f"bold {CYAN_ACCENT}"), (job.why, "")))
    if job.signals:
        body_parts.append(
            Text.assemble(
                ("Signals: ", f"bold {ORCHID_ACCENT}"),
                (", ".join(job.signals), ""),
            )
        )

    extra_items: list[str] = []
    if job.compensation:
        basis = f" ({job.compensation_basis})" if job.compensation_basis else ""
        extra_items.append(f"Comp: {job.compensation}{basis}")
    if job.language_requirement:
        extra_items.append(f"Lang: {job.language_requirement}")
    if job.work_authorization:
        extra_items.append(f"Auth: {job.work_authorization}")
    if job.source:
        extra_items.append(f"Source: {job.source}")
    if extra_items:
        body_parts.append(Text("  |  ".join(extra_items), style=MUTED_GRAY))

    body_parts.append(Text.assemble(("Apply: ", f"bold {PINK_PRIMARY}"), (job.url, f"underline {CYAN_ACCENT}")))

    return Panel(
        Group(*body_parts),
        box=box.ROUNDED,
        border_style=PINK_PRIMARY,
        padding=(0, 1),
    )


def _format_plain_job_card(
    job: SelectedJob,
    *,
    rank: int,
    track: TrackConfig | None = None,
) -> str:
    track_label = f"{track.icon} {track.name}" if track is not None else job.lane
    company = f" — {job.company}" if job.company else ""
    location = f"{job.location} ({job.country})" if job.location else job.country
    lines = [
        f"{rank}. {job.title}{company}",
        f"   Track: {track_label} | Score: {job.score} | Level: {job.seniority} | Location: {location}",
    ]
    if job.why:
        lines.append(f"   Why: {job.why}")
    if job.signals:
        lines.append(f"   Signals: {', '.join(job.signals)}")
    if job.deadline:
        lines.append(f"   Deadline: {job.deadline}")
    elif job.rolling:
        lines.append("   Deadline: Rolling")
    if job.compensation:
        basis = f" ({job.compensation_basis})" if job.compensation_basis else ""
        lines.append(f"   Compensation: {job.compensation}{basis}")
    lines.append(f"   URL: {job.url}")
    return "\n".join(lines)


def render_job_cards(
    console: Console,
    jobs: Sequence[SelectedJob],
    *,
    profile: CandidateProfile | None = None,
    plain: bool | None = None,
    plain_digest_text: str | None = None,
) -> None:
    """Render terminal job cards richly interactively, or strictly plain Unicode in plain mode."""
    use_plain = _resolve_plain(console, plain)
    tracks = profile.track_map() if profile is not None else {}

    if use_plain:
        if plain_digest_text is not None:
            _print_plain(console, plain_digest_text)
            return
        if not jobs:
            _print_plain(console, "No matching roles to display.")
            return
        cards = [
            _format_plain_job_card(job, rank=idx, track=tracks.get(job.lane))
            for idx, job in enumerate(jobs, start=1)
        ]
        _print_plain(console, "\n\n".join(cards))
        return

    if not jobs:
        render_message_panel(
            console,
            "Job Digest",
            "No matching roles to display.",
            level="info",
            plain=False,
        )
        return

    for idx, job in enumerate(jobs, start=1):
        console.print(build_job_card(job, rank=idx, track=tracks.get(job.lane)))


def render_delivery_result(
    console: Console,
    result: DeliveryResult,
    *,
    plain: bool | None = None,
) -> None:
    """Render delivery outcome summary with chunk progress and failure details."""
    record = result.record
    level: MessageLevel
    border: str
    if result.delivered:
        level = "success"
        border = MINT_SUCCESS
    elif record.status == "partially_sent":
        level = "warning"
        border = AMBER_WARNING
    else:
        level = "error"
        border = CORAL_ERROR

    items: list[tuple[str, str]] = [
        ("Delivery ID", record.delivery_id),
        ("Channel", record.channel),
        ("Status", record.status),
        ("Chunks", f"{result.sent_chunks}/{result.total_chunks} sent ({result.failed_chunks} failed)"),
    ]
    if result.error:
        items.append(("Error", result.error))

    use_plain = _resolve_plain(console, plain)
    if use_plain:
        render_summary_panel(console, f"Delivery ({level.upper()})", items, plain=True)
        return

    render_summary_panel(console, "Delivery Result", items, plain=False, border_style=border)


def _write_verbatim(console: Console, content: str) -> None:
    """Write text directly to the console stream without Rich wrapping or tab expansion."""
    payload = content if content.endswith("\n") else f"{content}\n"
    console.file.write(payload)
    console.file.flush()


def render_snippet(
    console: Console,
    title: str,
    content: str,
    *,
    note: str | None = None,
    plain: bool | None = None,
) -> None:
    """Render a copy-pasteable schedule snippet cleanly in both rich and plain modes.

    The snippet body is written verbatim so literal tabs and long lines are
    never altered by Rich tab expansion or terminal wrapping. In plain mode,
    only the raw snippet is emitted so stdout can be piped or redirected
    directly into a file without headers or ANSI codes.
    """
    use_plain = _resolve_plain(console, plain)
    if use_plain:
        _write_verbatim(console, content)
        return

    console.print(Rule(Text(title, style=f"bold {PINK_PRIMARY}"), style=PINK_PRIMARY))
    if note:
        console.print(Text(note, style=MUTED_GRAY))
    _write_verbatim(console, content)
    console.print(Rule(style=MUTED_GRAY))


__all__ = [
    "DoctorCheck",
    "DoctorStatus",
    "MessageLevel",
    "build_doctor_table",
    "build_job_card",
    "build_match_summary_table",
    "build_source_health_table",
    "create_progress",
    "render_delivery_result",
    "render_doctor_checks",
    "render_job_cards",
    "render_match_summary",
    "render_message_panel",
    "render_snippet",
    "render_source_health",
    "render_summary_panel",
    "status_spinner",
]
