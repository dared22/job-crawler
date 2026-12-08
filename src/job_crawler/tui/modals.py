"""Modal dialogs for PashasJobAgent TUI (tracks, ATS boards, CV onboarding, help)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, cast

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Select, Static, Switch

from job_crawler.models.delivery import DeliveryChannelType
from job_crawler.models.profile import TrackConfig, normalize_country_code
from job_crawler.models.source import BoardTarget
from job_crawler.tui.backend import MODEL_PRESETS, ModelPreset, TUIBackend
from job_crawler.tui.theme import (
    AMBER_WARNING,
    CORAL_ERROR,
    CYAN_ACCENT,
    FG_DIM,
    FG_MUTED,
    FG_PRIMARY,
    FG_SECONDARY,
    MINT_SUCCESS,
    PINK_PRIMARY,
)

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
        with Vertical(classes="modal-dialog-compact"):
            yield Static(
                f"Add {self.provider.title()} Board",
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
            yield Static("", id="board-error", classes="modal-status")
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
        title = f"Edit Track: {t.name}" if t else "New Role Track"
        with VerticalScroll(classes="modal-dialog"):
            yield Static(title, classes="modal-title")
            with Horizontal(classes="field-row"):
                yield Static("Track name *", classes="field-label")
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
                yield Static("Icon", classes="field-label")
                yield Input(
                    value=t.icon if t else "🎯",
                    placeholder="🎯",
                    id="track-icon",
                    classes="field-input-xs",
                )
                yield Static("Base points", classes="field-sub-label")
                yield Input(
                    value=str(t.base_points if t else 25),
                    placeholder="25",
                    id="track-points",
                    classes="field-input-sm",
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
                yield Static("Title keywords", classes="field-label")
                yield Input(
                    value=", ".join(t.title_keywords) if t else "",
                    placeholder="comma-separated e.g. ml engineer, research engineer",
                    id="track-title-kw",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Body keywords", classes="field-label")
                yield Input(
                    value=", ".join(t.body_keywords) if t else "",
                    placeholder="comma-separated e.g. pytorch, forecasting, llm",
                    id="track-body-kw",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Search queries", classes="field-label")
                yield Input(
                    value=", ".join(t.search_queries) if t else "",
                    placeholder="comma-separated e.g. machine learning intern",
                    id="track-queries",
                    classes="field-input",
                )
            with Horizontal(classes="switch-row"):
                yield Static("Priority employer", classes="switch-label-fixed")
                yield Switch(
                    value=t.require_priority_employer if t else False,
                    id="track-priority-only",
                )
            yield Static("", id="track-error", classes="modal-status")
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
            yield Static("CV Onboarding Wizard", classes="modal-title")
            yield Static(
                f"[{FG_MUTED}]Extract your CV (.pdf, .md, or .txt), review the privacy disclosure, "
                "and generate tailored tracks and sources.yaml (including FINN.no for NO).[/]",
                classes="modal-subtitle",
            )
            with Horizontal(classes="field-row"):
                yield Static("CV file path *", classes="field-label")
                yield Input(
                    placeholder="/path/to/your_cv.pdf",
                    id="cv-path",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Target countries", classes="field-label")
                yield Input(
                    value="NO, NL, CH, IE",
                    placeholder="ISO-2 comma-separated e.g. NO, NL, CH, IE",
                    id="cv-countries",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Seniority targets", classes="field-label")
                yield Input(
                    value="internship, graduate, junior",
                    placeholder="internship, graduate, junior",
                    id="cv-seniority",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Delivery channel", classes="field-label")
                yield Select(
                    [("Telegram", "telegram"), ("Terminal", "terminal")],
                    value="telegram",
                    allow_blank=False,
                    id="cv-delivery",
                )
            yield Static("", id="cv-disclosure-box")
            yield Static("", id="cv-status", classes="modal-status")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="cv-cancel")
                yield Button("Preview Disclosure", id="cv-preview")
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
            exit_on_error=False,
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


class ModelPickerModal(ModalScreen[str | None]):
    """Interactive LLM model & OpenRouter API key switcher modal."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, backend: TUIBackend) -> None:
        super().__init__()
        self.backend = backend
        self._catalog: list[ModelPreset] = list(MODEL_PRESETS)
        self._filtered: list[ModelPreset] = list(MODEL_PRESETS)

    def compose(self) -> ComposeResult:
        snap = self.backend.load_snapshot()
        sec = snap.secrets
        provider = sec.effective_llm_provider()
        or_placeholder = (
            "Configured (leave blank to keep)" if sec.has_openrouter else "sk-or-v1-..."
        )
        with VerticalScroll(classes="modal-dialog"):
            yield Static("Switch LLM Model & Provider", classes="modal-title")
            yield Static(
                f"[{FG_MUTED}]Active:[/] [bold {CYAN_ACCENT}]{sec.openai_model}[/] "
                f"[{FG_DIM}]via[/] [bold {PINK_PRIMARY}]{provider}[/]  [{FG_DIM}]·[/]  "
                f"[{FG_MUTED}]OpenRouter key:[/] "
                + (
                    f"[{MINT_SUCCESS}]configured[/]"
                    if sec.has_openrouter
                    else f"[{AMBER_WARNING}]not set[/]"
                ),
                id="model-current-info",
                classes="modal-subtitle",
            )
            with Horizontal(classes="field-row-tight"):
                yield Static("Filter presets", classes="field-label")
                yield Input(
                    placeholder="Type china, qwen4, deepseek, kimi, glm, minimax, openai...",
                    id="model-filter",
                    classes="field-input",
                )
                yield Button("Live OpenRouter", id="model-fetch-live", classes="inline-btn")
            yield DataTable(id="model-picker-table", cursor_type="row")
            with Horizontal(classes="field-row-tight"):
                yield Static("Model ID *", classes="field-label")
                yield Input(
                    value=sec.openai_model,
                    placeholder="e.g. deepseek/deepseek-v4.1-flash or qwen/qwen4-max",
                    id="model-custom-id",
                    classes="field-input",
                )
            with Horizontal(classes="field-row-tight"):
                yield Static("Provider", classes="field-label")
                yield Select(
                    [
                        ("Auto (OpenRouter if '/' in ID)", "auto"),
                        ("OpenRouter (openrouter.ai)", "openrouter"),
                        ("OpenAI Direct (api.openai.com)", "openai"),
                    ],
                    value="openrouter" if sec.uses_openrouter else "auto",
                    allow_blank=False,
                    id="model-provider",
                )
            with Horizontal(classes="field-row-tight"):
                yield Static("OpenRouter key", classes="field-label")
                yield Input(
                    placeholder=or_placeholder,
                    password=True,
                    id="model-openrouter-key",
                    classes="field-input",
                )
            yield Static("", id="model-error", classes="modal-status")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="model-cancel")
                yield Button("Apply & Save", id="model-save", variant="primary")

    def on_mount(self) -> None:
        table = self.query_one("#model-picker-table", DataTable)
        table.add_columns("Model ID", "Name", "Provider", "Origin", "Notes")
        self._populate_table("")
        self.query_one("#model-filter", Input).focus()

    def _populate_table(self, query: str) -> None:
        cleaned = query.strip().lower()
        tokens = cleaned.split() if cleaned else []
        filtered: list[ModelPreset] = []
        for preset in self._catalog:
            hay = (
                f"{preset.model_id} {preset.name} {preset.provider} "
                f"{preset.origin} {preset.notes}"
            ).lower()
            if all(tok in hay for tok in tokens):
                filtered.append(preset)
        self._filtered = filtered

        table = self.query_one("#model-picker-table", DataTable)
        table.clear()
        for idx, preset in enumerate(filtered):
            table.add_row(
                preset.model_id[:25],
                preset.name[:16],
                preset.provider[:10],
                preset.origin[:5],
                preset.notes[:16],
                key=str(idx),
            )

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "model-filter":
            self._populate_table(event.value)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "model-picker-table":
            return
        if event.cursor_row is not None and 0 <= event.cursor_row < len(self._filtered):
            preset = self._filtered[event.cursor_row]
            self.query_one("#model-custom-id", Input).value = preset.model_id
            self.query_one("#model-provider", Select).value = (
                "openrouter" if preset.provider == "OpenRouter" else "openai"
            )

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "model-picker-table":
            return
        if event.cursor_row is not None and 0 <= event.cursor_row < len(self._filtered):
            preset = self._filtered[event.cursor_row]
            self.query_one("#model-custom-id", Input).value = preset.model_id
            self.query_one("#model-provider", Select).value = (
                "openrouter" if preset.provider == "OpenRouter" else "openai"
            )
            self._apply()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "model-cancel":
            self.dismiss(None)
        elif event.button.id == "model-save":
            self._apply()
        elif event.button.id == "model-fetch-live":
            self._fetch_live_catalog()

    def _fetch_live_catalog(self) -> None:
        err = self.query_one("#model-error", Static)
        btn = self.query_one("#model-fetch-live", Button)
        btn.disabled = True
        err.update(f"[{CYAN_ACCENT}]Fetching live models from OpenRouter…[/]")
        self.run_worker(
            self.backend.fetch_openrouter_models,
            thread=True,
            exclusive=True,
            exit_on_error=False,
            name="fetch-openrouter-models",
        )

    def on_worker_state_changed(self, event: object) -> None:
        from textual.worker import Worker, WorkerState

        worker = getattr(event, "worker", None)
        if not isinstance(worker, Worker) or worker.name != "fetch-openrouter-models":
            return
        err = self.query_one("#model-error", Static)
        btn = self.query_one("#model-fetch-live", Button)
        btn.disabled = False
        if worker.state == WorkerState.SUCCESS and isinstance(worker.result, list):
            self._catalog = worker.result
            self._populate_table(self.query_one("#model-filter", Input).value)
            err.update(f"[{MINT_SUCCESS}]Loaded {len(self._catalog)} models (including live OpenRouter catalog).[/]")
        elif worker.state == WorkerState.ERROR:
            err.update(f"[#FB7185]Could not fetch live OpenRouter catalog: {worker.error}[/]")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "model-filter":
            if self._filtered:
                preset = self._filtered[0]
                self.query_one("#model-custom-id", Input).value = preset.model_id
                self.query_one("#model-provider", Select).value = (
                    "openrouter" if preset.provider == "OpenRouter" else "openai"
                )
            self.query_one("#model-picker-table", DataTable).focus()
            return
        self._apply()

    def _apply(self) -> None:
        model_id = self.query_one("#model-custom-id", Input).value.strip()
        provider_val = self.query_one("#model-provider", Select).value
        provider_mode = str(provider_val) if provider_val in {"auto", "openrouter", "openai"} else "auto"
        or_key = self.query_one("#model-openrouter-key", Input).value.strip() or None
        err = self.query_one("#model-error", Static)
        try:
            self.backend.apply_model_selection(
                model_id,
                provider_mode=provider_mode,
                openrouter_api_key=or_key,
            )
        except Exception as exc:
            err.update(f"[#FB7185]Could not save model settings: {exc}[/]")
            return
        self.dismiss(model_id)


class TelegramSetupModal(ModalScreen[bool]):
    """Guided Telegram Bot setup modal with instructions, Chat ID detection, and test ping."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, backend: TUIBackend) -> None:
        super().__init__()
        self.backend = backend

    def compose(self) -> ComposeResult:
        snap = self.backend.load_snapshot()
        sec = snap.secrets
        tok_status = (
            f"[{MINT_SUCCESS}]configured[/]" if sec.telegram_bot_token else "[#FBBF24]not set[/]"
        )
        chat_status = (
            f"[{MINT_SUCCESS}]{sec.telegram_chat_id}[/]"
            if sec.telegram_chat_id
            else "[#FBBF24]not set[/]"
        )
        tok_placeholder = (
            "Configured (leave blank to keep)" if sec.telegram_bot_token else "123456789:AAH..."
        )
        with VerticalScroll(classes="modal-dialog"):
            yield Static("Configure Telegram Bot", classes="modal-title")
            yield Static(
                f"[{FG_MUTED}]Status:[/] Token {tok_status}  ·  Chat ID {chat_status}\n\n"
                f"[bold {PINK_PRIMARY}]Quick Setup Guide[/]\n"
                f"  [bold {CYAN_ACCENT}]1.[/] [{FG_SECONDARY}]Open [bold {FG_PRIMARY}]@BotFather[/] in Telegram and send "
                f"[bold {FG_PRIMARY}]/newbot[/] to create a bot and copy its Bot Token.[/]\n"
                f"  [bold {CYAN_ACCENT}]2.[/] [{FG_SECONDARY}]Open your new bot in Telegram and send "
                f"[bold {FG_PRIMARY}]/start[/] (or add it to a group/channel and send a message).[/]\n"
                f"  [bold {CYAN_ACCENT}]3.[/] [{FG_SECONDARY}]Paste the token below and click [bold {FG_PRIMARY}]Detect Chat ID[/] "
                "to fill your Chat ID automatically.[/]\n"
                f"  [bold {CYAN_ACCENT}]4.[/] [{FG_SECONDARY}]Click [bold {FG_PRIMARY}]Save & Send Test[/] — saved securely "
                "to ~/.config/job-crawler/.env (0600).[/]",
                id="tg-guide",
            )
            with Horizontal(classes="field-row"):
                yield Static("Bot Token", classes="field-label")
                yield Input(
                    placeholder=tok_placeholder,
                    password=True,
                    id="tg-bot-token",
                    classes="field-input",
                )
            with Horizontal(classes="field-row"):
                yield Static("Chat ID", classes="field-label")
                yield Input(
                    value=sec.telegram_chat_id or "",
                    placeholder="Numeric ID e.g. 123456789 (or -100... for group)",
                    id="tg-chat-id",
                    classes="field-input",
                )
                yield Button("Detect Chat ID", id="tg-detect")
            with Horizontal(classes="switch-row"):
                yield Static("Use Telegram as default", classes="switch-label")
                yield Switch(value=True, id="tg-set-default")
            yield Static("", id="tg-status")
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel", id="tg-cancel")
                yield Button("Save Only", id="tg-save")
                yield Button("Save & Send Test", id="tg-save-test", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#tg-bot-token", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "tg-cancel":
            self.dismiss(False)
        elif bid == "tg-detect":
            self._start_detect()
        elif bid == "tg-save":
            self._save_only()
        elif bid == "tg-save-test":
            self._save_and_test()

    def _set_busy(self, busy: bool) -> None:
        for btn_id in ("#tg-detect", "#tg-save", "#tg-save-test"):
            self.query_one(btn_id, Button).disabled = busy

    def _start_detect(self) -> None:
        token = self.query_one("#tg-bot-token", Input).value.strip() or None
        status = self.query_one("#tg-status", Static)
        self._set_busy(True)
        status.update(f"[{CYAN_ACCENT}]Checking Telegram Bot API (getMe + getUpdates)…[/]")
        self.run_worker(
            lambda: self.backend.detect_telegram_chat(token),
            thread=True,
            exclusive=True,
            exit_on_error=False,
            name="tg-detect",
        )

    def _save_only(self) -> None:
        token = self.query_one("#tg-bot-token", Input).value.strip() or None
        chat_id = self.query_one("#tg-chat-id", Input).value.strip()
        set_default = self.query_one("#tg-set-default", Switch).value
        status = self.query_one("#tg-status", Static)
        try:
            self.backend.save_telegram_settings(
                bot_token=token,
                chat_id=chat_id,
                set_default_channel=set_default,
            )
        except Exception as exc:
            status.update(f"[#FB7185]Could not save Telegram settings: {exc}[/]")
            return
        self.dismiss(True)

    def _save_and_test(self) -> None:
        token = self.query_one("#tg-bot-token", Input).value.strip() or None
        chat_id = self.query_one("#tg-chat-id", Input).value.strip()
        set_default = self.query_one("#tg-set-default", Switch).value
        status = self.query_one("#tg-status", Static)
        try:
            self.backend.save_telegram_settings(
                bot_token=token,
                chat_id=chat_id,
                set_default_channel=set_default,
            )
        except Exception as exc:
            status.update(f"[#FB7185]Could not save Telegram settings: {exc}[/]")
            return

        self._set_busy(True)
        status.update(f"[bold {PINK_PRIMARY}]Saved to .env — sending Telegram test message…[/]")
        self.run_worker(
            lambda: self.backend.send_telegram_test_message(
                bot_token=token,
                chat_id=chat_id or None,
            ),
            thread=True,
            exclusive=True,
            exit_on_error=False,
            name="tg-test",
        )

    def on_worker_state_changed(self, event: object) -> None:
        from textual.worker import Worker, WorkerState

        worker = getattr(event, "worker", None)
        if not isinstance(worker, Worker) or worker.name not in {"tg-detect", "tg-test"}:
            return
        self._set_busy(False)
        status = self.query_one("#tg-status", Static)

        if worker.name == "tg-detect":
            if worker.state == WorkerState.SUCCESS and isinstance(worker.result, tuple):
                _bot_user, detected_id, msg = worker.result
                if detected_id:
                    self.query_one("#tg-chat-id", Input).value = detected_id
                    status.update(f"[{MINT_SUCCESS}]{msg}[/]")
                else:
                    status.update(f"[#FBBF24]{msg}[/]")
            elif worker.state == WorkerState.ERROR:
                status.update(f"[#FB7185]{worker.error}[/]")
        elif worker.name == "tg-test":
            if worker.state == WorkerState.SUCCESS:
                self.dismiss(True)
            elif worker.state == WorkerState.ERROR:
                status.update(f"[#FB7185]Saved .env, but test send failed: {worker.error}[/]")


class HelpModal(ModalScreen[None]):
    """Quick keyboard shortcuts & navigation overlay."""

    BINDINGS = [("escape", "close", "Close"), ("q", "close", "Close"), ("?", "close", "Close")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="modal-dialog-compact"):
            yield Static("Keyboard Shortcuts & Navigation", classes="modal-title")
            yield Static(
                f"[bold {PINK_PRIMARY}]Global Keys[/]\n"
                f"  [bold {CYAN_ACCENT}]{'Ctrl+P':<10}[/] [{FG_SECONDARY}]Open command palette[/]\n"
                f"  [bold {CYAN_ACCENT}]{'Tab':<10}[/] [{FG_SECONDARY}]Cycle between views (when not typing)[/]\n"
                f"  [bold {CYAN_ACCENT}]{'1-7':<10}[/] [{FG_SECONDARY}]Jump directly to any view (1 Home through 7 Schedule)[/]\n"
                f"  [bold {CYAN_ACCENT}]{'/':<10}[/] [{FG_SECONDARY}]Focus Home command and job search bar[/]\n"
                f"  [bold {CYAN_ACCENT}]{'m':<10}[/] [{FG_SECONDARY}]Switch LLM model and OpenRouter API key[/]\n"
                f"  [bold {CYAN_ACCENT}]{'t':<10}[/] [{FG_SECONDARY}]Configure Telegram bot (guided setup, detect Chat ID & test)[/]\n"
                f"  [bold {CYAN_ACCENT}]{'r':<10}[/] [{FG_SECONDARY}]Start a discovery crawl[/]\n"
                f"  [bold {CYAN_ACCENT}]{'d':<10}[/] [{FG_SECONDARY}]Open Doctor & API settings[/]\n"
                f"  [bold {CYAN_ACCENT}]{'o':<10}[/] [{FG_SECONDARY}]Open selected job URL in browser (Discover view)[/]\n"
                f"  [bold {CYAN_ACCENT}]{'?':<10}[/] [{FG_SECONDARY}]Toggle this help overlay[/]\n"
                f"  [bold {CYAN_ACCENT}]{'Ctrl+Q':<10}[/] [{FG_SECONDARY}]Quit PashasJobAgent[/]\n\n"
                f"[bold {PINK_PRIMARY}]Home Quick Bar Commands[/]\n"
                f"  [{FG_SECONDARY}]Type a command ([bold {FG_PRIMARY}]run[/], [bold {FG_PRIMARY}]dry[/], "
                f"[bold {FG_PRIMARY}]model[/], [bold {FG_PRIMARY}]sources[/], [bold {FG_PRIMARY}]finn[/], "
                f"[bold {FG_PRIMARY}]profile[/], [bold {FG_PRIMARY}]cv[/], [bold {FG_PRIMARY}]deliveries[/], "
                f"[bold {FG_PRIMARY}]doctor[/], [bold {FG_PRIMARY}]schedule[/]) or any job keyword and press [bold {FG_PRIMARY}]Enter[/].[/]",
                id="help-body",
            )
            with Horizontal(classes="modal-actions"):
                yield Button("Close", id="help-close", variant="primary")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)
