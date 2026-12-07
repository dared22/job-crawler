"""Modal dialogs for PashasJobAgent TUI (tracks, ATS boards, CV onboarding, help)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, cast

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Select, Static, Switch

from job_crawler.models.delivery import DeliveryChannelType
from job_crawler.models.profile import TrackConfig, normalize_country_code
from job_crawler.models.source import BoardTarget
from job_crawler.tui.backend import TUIBackend
from job_crawler.tui.theme import BG_SURFACE, PINK_PRIMARY

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_]+")


def _split_csv(text: str) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for part in text.split(","):
        cleaned = part.strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            out.append(cleaned)
    return tuple(out)


class BoardModal(ModalScreen[BoardTarget | None]):
    """Modal dialog to add a Greenhouse or Lever board target."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, provider: Literal["greenhouse", "lever"]) -> None:
        super().__init__()
        self.provider = provider

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog"):
            yield Static(
                f"◆ Add {self.provider.title()} Board",
                classes="modal-title",
            )
            with Horizontal(classes="field-row"):
                yield Static("Board slug *", classes="field-label")
                yield Input(
                    placeholder="e.g. optiverus, stripe, apolloresearch",
                    id="board-slug",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Company name", classes="field-label")
                yield Input(
                    placeholder="e.g. Optiver (optional)",
                    id="board-company",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Default country", classes="field-label")
                yield Input(
                    placeholder="ISO-2 e.g. NO, NL, CH, IE, UK (optional)",
                    id="board-country",
                    classes="field-input",
                )
            yield Static("", id="board-error")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="board-cancel")
                yield Button("Add Board", id="board-save", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#board-slug", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "board-cancel":
            self.dismiss(None)
            return
        if event.button.id == "board-save":
            self._submit()

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()

    def _submit(self) -> None:
        slug = self.query_one("#board-slug", Input).value.strip()
        company = self.query_one("#board-company", Input).value.strip() or None
        country = self.query_one("#board-country", Input).value.strip() or None
        err = self.query_one("#board-error", Static)
        try:
            board = BoardTarget(
                slug=slug,
                company=company,
                default_country=country,
                enabled=True,
            )
        except Exception as exc:
            err.update(f"[#FB7185]Invalid board: {exc}[/]")
            return
        self.dismiss(board)


class TrackModal(ModalScreen[TrackConfig | None]):
    """Modal dialog to create or edit a CandidateProfile TrackConfig."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, track: TrackConfig | None = None) -> None:
        super().__init__()
        self.existing = track

    def compose(self) -> ComposeResult:
        t = self.existing
        title = f"◆ Edit Track: {t.name}" if t else "◆ New Role Track"
        with VerticalScroll(classes="modal-dialog"):
            yield Static(title, classes="modal-title")
            with Horizontal(classes="field-row"):
                yield Static("Track Name *", classes="field-label")
                yield Input(
                    value=t.name if t else "",
                    placeholder="e.g. AI Research",
                    id="track-name",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Track ID", classes="field-label")
                yield Input(
                    value=t.id if t else "",
                    placeholder="auto-generated e.g. ai_research",
                    id="track-id",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Icon & Base Points", classes="field-label")
                yield Input(
                    value=t.icon if t else "🎯",
                    placeholder="🎯",
                    id="track-icon",
                    classes="field-input",
                )
                yield Input(
                    value=str(t.base_points if t else 25),
                    placeholder="25",
                    id="track-points",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Description", classes="field-label")
                yield Input(
                    value=t.description if t else "",
                    placeholder="Short focus description",
                    id="track-desc",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Title Keywords", classes="field-label")
                yield Input(
                    value=", ".join(t.title_keywords) if t else "",
                    placeholder="comma-separated e.g. ml engineer, research engineer",
                    id="track-title-kw",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Body Keywords", classes="field-label")
                yield Input(
                    value=", ".join(t.body_keywords) if t else "",
                    placeholder="comma-separated e.g. pytorch, forecasting, llm",
                    id="track-body-kw",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Search Queries", classes="field-label")
                yield Input(
                    value=", ".join(t.search_queries) if t else "",
                    placeholder="comma-separated e.g. machine learning intern",
                    id="track-queries",
                    classes="field-input",
                )
            with Horizontal(classes="switch-row"):
                yield Static("Priority Employer Only", classes="switch-label")
                yield Switch(
                    value=t.require_priority_employer if t else False,
                    id="track-priority-only",
                )
            yield Static("", id="track-error")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="track-cancel")
                yield Button("Save Track", id="track-save", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#track-name", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "track-cancel":
            self.dismiss(None)
            return
        if event.button.id == "track-save":
            self._submit()

    def _submit(self) -> None:
        name = self.query_one("#track-name", Input).value.strip()
        raw_id = self.query_one("#track-id", Input).value.strip()
        if not raw_id and name:
            raw_id = _SLUG_CLEAN_RE.sub("_", name.lower()).strip("_") or "track"
        icon = self.query_one("#track-icon", Input).value.strip() or "🎯"
        raw_pts = self.query_one("#track-points", Input).value.strip() or "25"
        desc = self.query_one("#track-desc", Input).value.strip()
        title_kw = _split_csv(self.query_one("#track-title-kw", Input).value)
        body_kw = _split_csv(self.query_one("#track-body-kw", Input).value)
        queries = _split_csv(self.query_one("#track-queries", Input).value)
        req_priority = self.query_one("#track-priority-only", Switch).value
        err = self.query_one("#track-error", Static)

        try:
            points = int(raw_pts)
            track = TrackConfig(
                id=raw_id,
                name=name,
                icon=icon,
                description=desc,
                base_points=points,
                title_keywords=title_kw,
                body_keywords=body_kw,
                search_queries=queries,
                require_priority_employer=req_priority,
            )
        except Exception as exc:
            err.update(f"[#FB7185]Invalid track: {exc}[/]")
            return
        self.dismiss(track)


class CVOnboardingModal(ModalScreen[bool]):
    """In-app CV onboarding modal with explicit privacy disclosure before LLM call."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, backend: TUIBackend) -> None:
        super().__init__()
        self.backend = backend
        self._disclosure_confirmed_for: str | None = None

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="modal-dialog"):
            yield Static("◆ CV Onboarding Wizard", classes="modal-title")
            yield Static(
                "[#7C7F93]Extract your CV (.pdf, .md, or .txt), review the privacy disclosure, "
                "and generate tailored tracks + sources.yaml (including FINN.no for NO).[/]"
            )
            with Horizontal(classes="field-row"):
                yield Static("CV File Path *", classes="field-label")
                yield Input(
                    placeholder="/path/to/your_cv.pdf",
                    id="cv-path",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Target Countries", classes="field-label")
                yield Input(
                    value="NO, NL, CH, IE",
                    placeholder="ISO-2 comma-separated e.g. NO, NL, CH, IE",
                    id="cv-countries",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Seniority Targets", classes="field-label")
                yield Input(
                    value="internship, graduate, junior",
                    placeholder="internship, graduate, junior",
                    id="cv-seniority",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Delivery Channel", classes="field-label")
                yield Select(
                    [("Telegram", "telegram"), ("Terminal", "terminal")],
                    value="telegram",
                    allow_blank=False,
                    id="cv-delivery",
                )
            yield Static("", id="cv-disclosure-box")
            yield Static("", id="cv-status")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="cv-cancel")
                yield Button("Preview Privacy Disclosure", id="cv-preview")
                yield Button(
                    "Analyze CV & Save",
                    id="cv-run",
                    variant="primary",
                    disabled=True,
                )

    def on_mount(self) -> None:
        self.query_one("#cv-path", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "cv-path":
            self._disclosure_confirmed_for = None
            self.query_one("#cv-run", Button).disabled = True

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cv-cancel":
            self.dismiss(False)
        elif event.button.id == "cv-preview":
            self._preview_disclosure()
        elif event.button.id == "cv-run":
            self._start_onboarding()

    def _preview_disclosure(self) -> None:
        raw_path = self.query_one("#cv-path", Input).value.strip()
        status = self.query_one("#cv-status", Static)
        box = self.query_one("#cv-disclosure-box", Static)
        if not raw_path:
            status.update("[#FB7185]Please enter a path to your CV file (.pdf, .md, or .txt).[/]")
            return
        cv_path = Path(raw_path).expanduser()
        try:
            _, disclosure = self.backend.prepare_cv_disclosure(cv_path)
        except Exception as exc:
            status.update(f"[#FB7185]Could not read CV: {exc}[/]")
            box.update("")
            self.query_one("#cv-run", Button).disabled = True
            return

        trunc = (
            f" (truncated from {disclosure.original_char_count:,} chars)"
            if disclosure.truncated
            else ""
        )
        box.update(
            f"[bold {PINK_PRIMARY}]Privacy Disclosure[/]\n"
            f"  File: [#F4F4F8]{disclosure.cv_filename}[/] "
            f"({disclosure.char_count:,} chars{trunc})\n"
            f"  Endpoint: [#38BDF8]{disclosure.endpoint}[/] · Model: [#38BDF8]{disclosure.model}[/]\n"
            f"  Sent: [#7C7F93]{disclosure.data_summary}[/]"
        )
        status.update("[#4ADE80]Disclosure ready. Click 'Analyze CV & Save' to proceed.[/]")
        self._disclosure_confirmed_for = str(cv_path)
        self.query_one("#cv-run", Button).disabled = False

    def _start_onboarding(self) -> None:
        raw_path = self.query_one("#cv-path", Input).value.strip()
        cv_path = Path(raw_path).expanduser()
        status = self.query_one("#cv-status", Static)
        if self._disclosure_confirmed_for != str(cv_path):
            status.update("[#FBBF24]Preview privacy disclosure first.[/]")
            return

        raw_countries = _split_csv(self.query_one("#cv-countries", Input).value)
        try:
            countries = tuple(normalize_country_code(c, strict=True) for c in raw_countries)
        except ValueError as exc:
            status.update(f"[#FB7185]Invalid country code: {exc}[/]")
            return
        if not countries:
            status.update("[#FB7185]Enter at least one ISO-2 country code (e.g. NO, NL).[/]")
            return

        seniority = _split_csv(self.query_one("#cv-seniority", Input).value) or (
            "internship",
            "graduate",
            "junior",
        )
        delivery_val = self.query_one("#cv-delivery", Select).value
        delivery = cast(
            DeliveryChannelType,
            delivery_val if delivery_val in {"telegram", "terminal"} else "telegram",
        )

        self.query_one("#cv-run", Button).disabled = True
        self.query_one("#cv-preview", Button).disabled = True
        status.update(f"[bold {PINK_PRIMARY}]Analyzing CV with LLM… please wait…[/]")

        self.run_worker(
            lambda: self.backend.run_cv_onboarding(
                cv_path=cv_path,
                countries=countries,
                seniority=seniority,
                delivery=delivery,
            ),
            thread=True,
            exclusive=True,
            name="cv-onboarding",
        )

    def on_worker_state_changed(self, event: object) -> None:
        from textual.worker import Worker, WorkerState

        worker = getattr(event, "worker", None)
        if not isinstance(worker, Worker) or worker.name != "cv-onboarding":
            return
        status = self.query_one("#cv-status", Static)
        if worker.state == WorkerState.SUCCESS:
            self.dismiss(True)
        elif worker.state == WorkerState.ERROR:
            err = worker.error
            status.update(f"[#FB7185]Onboarding failed: {err}[/]")
            self.query_one("#cv-run", Button).disabled = False
            self.query_one("#cv-preview", Button).disabled = False


class HelpModal(ModalScreen[None]):
    """Quick keyboard shortcuts & navigation overlay."""

    BINDINGS = [("escape", "close", "Close"), ("q", "close", "Close"), ("?", "close", "Close")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="modal-dialog"):
            yield Static("◆ PashasJobAgent Shortcuts & Navigation", classes="modal-title")
            yield Static(
                f"[bold {PINK_PRIMARY}]Global Keys[/]\n"
                "  [bold #38BDF8]Ctrl+P[/]       Open fuzzy Command Palette (run any action)\n"
                "  [bold #38BDF8]Tab[/]          Cycle through app views (when not typing)\n"
                "  [bold #38BDF8]1–7[/]          Jump directly: 1 Home · 2 Discover · 3 Sources · "
                "4 Profile · 5 Deliveries · 6 Doctor · 7 Schedule\n"
                "  [bold #38BDF8]/[/]            Focus Home quick command / job search bar\n"
                "  [bold #38BDF8]r[/]            Quick-start a discovery crawl\n"
                "  [bold #38BDF8]d[/]            Open Doctor & Settings\n"
                "  [bold #38BDF8]?[/]            Toggle this help overlay\n"
                "  [bold #38BDF8]Ctrl+Q[/]       Quit PashasJobAgent\n\n"
                f"[bold {PINK_PRIMARY}]Home Quick Bar Commands[/]\n"
                "  Type any command ([bold]run[/], [bold]dry[/], [bold]sources[/], "
                "[bold]finn[/], [bold]profile[/], [bold]cv[/], [bold]deliver[/], "
                "[bold]retry[/], [bold]doctor[/], [bold]schedule[/]) or any job keyword "
                "([bold]oslo[/], [bold]pytorch[/], [bold]optiver[/]) and press [bold]Enter[/].",
                id="help-body",
            )
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="help-close", variant="primary")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)
