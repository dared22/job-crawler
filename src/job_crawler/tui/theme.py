"""Refined obsidian-and-pink Textual theme, layout CSS, and responsive block-art logo."""

from __future__ import annotations

from rich.text import Text
from textual.theme import Theme

from job_crawler.cli.theme import (
    AMBER_WARNING,
    CORAL_ERROR,
    CYAN_ACCENT,
    MINT_SUCCESS,
    ORCHID_ACCENT,
    PINK_PRIMARY,
)

# Architectural obsidian canvas & surface elevation ladder (WCAG AA contrast)
BG_CANVAS = "#0B0C11"
BG_CHROME = "#0F1119"
BG_SURFACE = "#131520"
BG_PANEL = "#1A1D2B"
BG_HOVER = "#222638"
BG_PINK_TINT = "#241427"
BORDER_SUBTLE = "#25293C"
BORDER_STRONG = "#393F5B"

FG_PRIMARY = "#F3F4F8"
FG_SECONDARY = "#C5C9DC"
FG_MUTED = "#8E93AC"
FG_DIM = "#575C75"

FG_LOGO_LEFT = "#9EA3BA"
FG_LOGO_LEFT_SHADE = "#51566D"
FG_LOGO_RIGHT = PINK_PRIMARY
FG_LOGO_RIGHT_SHADE = "#A5278B"

PASHAS_THEME = Theme(
    name="pashas-pink",
    primary=PINK_PRIMARY,
    secondary=CYAN_ACCENT,
    accent=ORCHID_ACCENT,
    warning=AMBER_WARNING,
    error=CORAL_ERROR,
    success=MINT_SUCCESS,
    foreground=FG_PRIMARY,
    background=BG_CANVAS,
    surface=BG_SURFACE,
    panel=BG_PANEL,
    boost=BG_HOVER,
    dark=True,
)

# Crisp 5-row block pixel font (5 columns wide per glyph) for "PashasJobAgent"
# Uses 'X' for bright pixels and 'S' for subtle mid-tone shading.
_GLYPHS: dict[str, tuple[str, str, str, str, str]] = {
    "P": (
        "XXXX ",
        "X  XX",
        "XXXX ",
        "SS   ",
        "XX   ",
    ),
    "A": (
        " XXX ",
        "XX XX",
        "XXXXX",
        "SS SS",
        "XX XX",
    ),
    "S": (
        " XXXX",
        "XX   ",
        " XXX ",
        "   SS",
        "XXXX ",
    ),
    "H": (
        "XX XX",
        "XX XX",
        "XXXXX",
        "SS SS",
        "XX XX",
    ),
    "J": (
        "  XXX",
        "   XX",
        "   XX",
        "SS SS",
        " XXX ",
    ),
    "O": (
        " XXX ",
        "XX XX",
        "XX XX",
        "SS SS",
        " XXX ",
    ),
    "B": (
        "XXXX ",
        "XX XX",
        "XXXX ",
        "SS SS",
        "XXXX ",
    ),
    "G": (
        " XXXX",
        "XX   ",
        "XX XX",
        "SS SS",
        " XXXX",
    ),
    "E": (
        "XXXXX",
        "XX   ",
        "XXXX ",
        "SS   ",
        "XXXXX",
    ),
    "N": (
        "XX XX",
        "XXXXX",
        "XXXXX",
        "SS SS",
        "XX XX",
    ),
    "T": (
        "XXXXX",
        "  XX ",
        "  XX ",
        "  SS ",
        "  XX ",
    ),
    " ": (
        "  ",
        "  ",
        "  ",
        "  ",
        "  ",
    ),
}


def _render_word_rows(
    word: str,
    *,
    main_color: str,
    shade_color: str,
) -> list[Text]:
    rows = [Text() for _ in range(5)]
    chars = word.upper()
    for idx, ch in enumerate(chars):
        glyph = _GLYPHS.get(ch, _GLYPHS[" "])
        for row_idx in range(5):
            if idx > 0:
                rows[row_idx].append(" ")
            for pixel in glyph[row_idx]:
                if pixel == "X":
                    rows[row_idx].append("█", style=main_color)
                elif pixel == "S":
                    rows[row_idx].append("█", style=shade_color)
                else:
                    rows[row_idx].append(" ")
    return rows


def render_brand_logo(width: int = 100) -> Text:
    """Render responsive two-tone block-art logo for `PashasJobAgent`."""
    if width >= 88:
        left_rows = _render_word_rows(
            "PASHAS",
            main_color=FG_LOGO_LEFT,
            shade_color=FG_LOGO_LEFT_SHADE,
        )
        right_rows = _render_word_rows(
            "JOBAGENT",
            main_color=FG_LOGO_RIGHT,
            shade_color=FG_LOGO_RIGHT_SHADE,
        )
        out = Text(justify="center")
        for idx in range(5):
            if idx > 0:
                out.append("\n")
            out.append_text(left_rows[idx])
            out.append("  ")
            out.append_text(right_rows[idx])
        return out

    if width >= 54:
        top_rows = _render_word_rows(
            "PASHAS",
            main_color=FG_LOGO_LEFT,
            shade_color=FG_LOGO_LEFT_SHADE,
        )
        bot_rows = _render_word_rows(
            "JOBAGENT",
            main_color=FG_LOGO_RIGHT,
            shade_color=FG_LOGO_RIGHT_SHADE,
        )
        out = Text(justify="center")
        for idx, row in enumerate(top_rows):
            if idx > 0:
                out.append("\n")
            out.append_text(row)
        out.append("\n\n")
        for idx, row in enumerate(bot_rows):
            if idx > 0:
                out.append("\n")
            out.append_text(row)
        return out

    return Text.assemble(
        ("Pashas", f"bold {FG_LOGO_LEFT}"),
        ("JobAgent", f"bold {PINK_PRIMARY}"),
    )


APP_CSS = f"""
/* Global hairline scrollbars & obsidian canvas */
* {{
    scrollbar-color: {BORDER_STRONG};
    scrollbar-color-hover: {FG_MUTED};
    scrollbar-color-active: {PINK_PRIMARY};
    scrollbar-background: {BG_CANVAS};
    scrollbar-background-hover: {BG_CANVAS};
    scrollbar-background-active: {BG_CANVAS};
    scrollbar-size-vertical: 1;
    scrollbar-size-horizontal: 1;
}}

/* Prevent horizontal scrollbars inside single-line Input fields */
Input {{
    scrollbar-size-horizontal: 0;
    scrollbar-size-vertical: 0;
    padding: 0 1;
}}

Screen {{
    background: {BG_CANVAS};
    color: {FG_PRIMARY};
}}

/* ---------------- UNIFIED TOP NAVIGATION BAR ---------------- */
#top-nav {{
    dock: top;
    height: 3;
    width: 100%;
    background: {BG_CHROME};
    border-bottom: solid {BORDER_SUBTLE};
    padding: 0 2;
    align: left middle;
}}

#nav-brand {{
    width: auto;
    height: 1;
    margin-right: 1;
    content-align: left middle;
}}

#nav-tabs {{
    width: 1fr;
    height: 1;
    align: left middle;
}}

Button.nav-btn {{
    min-width: 0;
    width: auto;
    height: 1;
    margin: 0;
    padding: 0 1;
    background: transparent;
    color: {FG_MUTED};
    border: none;
    text-style: none;
}}

Button.nav-btn:hover {{
    color: {FG_PRIMARY};
    background: {BG_HOVER};
    border: none;
}}

Button.nav-btn:focus {{
    text-style: bold;
    border: none;
}}

Button.nav-btn.-active {{
    color: {BG_CANVAS};
    background: {PINK_PRIMARY};
    text-style: bold;
    border: none;
}}

Button.nav-btn.-active:hover {{
    color: {BG_CANVAS};
    background: #FF74E2;
    border: none;
}}

#status-pill-box {{
    width: auto;
    max-width: 34;
    height: 1;
    padding: 0 1;
    margin-left: 1;
    background: {BG_PANEL};
    color: {FG_SECONDARY};
    content-align: right middle;
}}

#status-pill-box.running {{
    background: {BG_PINK_TINT};
    color: {PINK_PRIMARY};
    text-style: bold;
}}

#status-pill-box.ok {{
    background: #10241A;
    color: {MINT_SUCCESS};
}}

#status-pill-box.warn {{
    background: #261E0F;
    color: {AMBER_WARNING};
}}

#status-pill-box.error {{
    background: #28131A;
    color: {CORAL_ERROR};
}}

/* Main content stage */
#main-switcher {{
    width: 100%;
    height: 1fr;
    background: {BG_CANVAS};
}}

/* ---------------- HOME HUB VIEW ---------------- */
#view-home {{
    width: 100%;
    height: 100%;
    align: center middle;
    padding: 1 3;
    overflow-y: auto;
}}

#home-hero {{
    width: 100%;
    max-width: 92;
    height: auto;
    align: center middle;
}}

#home-logo {{
    width: 100%;
    height: auto;
    content-align: center middle;
    margin-bottom: 1;
}}

#home-subtitle {{
    width: 100%;
    height: 1;
    content-align: center middle;
    color: {FG_MUTED};
    margin-bottom: 2;
}}

#home-command-card {{
    width: 100%;
    max-width: 90;
    height: auto;
    background: {BG_SURFACE};
    border: solid {BORDER_STRONG};
    border-left: heavy {PINK_PRIMARY};
    padding: 1 2;
}}

#home-command-card:focus-within {{
    border: solid {PINK_PRIMARY};
    border-left: heavy {PINK_PRIMARY};
}}

#home-search-row {{
    width: 100%;
    height: 1;
    align: left middle;
    margin-bottom: 1;
}}

#home-search-prompt {{
    width: 3;
    height: 1;
    color: {PINK_PRIMARY};
    text-style: bold;
    content-align: left middle;
}}

#home-search-input {{
    width: 1fr;
    height: 1;
    background: transparent;
    border: none;
    padding: 0;
    color: {FG_PRIMARY};
}}

#home-search-input:focus {{
    border: none;
    background: transparent;
}}

#home-meta-divider {{
    width: 100%;
    height: 1;
    color: {BORDER_SUBTLE};
}}

#home-meta-bar {{
    width: 100%;
    height: 1;
    color: {FG_MUTED};
}}

#home-results-panel {{
    width: 100%;
    max-width: 90;
    height: auto;
    max-height: 12;
    margin-top: 1;
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    padding: 0 1;
}}

#home-results-list {{
    width: 100%;
    height: auto;
    max-height: 10;
    background: transparent;
    border: none;
}}

#home-results-list > ListItem {{
    height: 1;
    padding: 0 1;
    background: transparent;
}}

#home-results-list > ListItem.--highlight {{
    background: {BG_HOVER};
}}

#home-quick-stats {{
    width: 100%;
    max-width: 88;
    margin-top: 1;
    height: 1;
    color: {FG_MUTED};
    content-align: center middle;
}}

/* ---------------- SHARED WORKSPACE ARCHITECTURE ---------------- */
.view-container {{
    width: 100%;
    height: 100%;
    padding: 1 2;
}}

.view-header {{
    height: 3;
    width: 100%;
    align: left middle;
    margin-bottom: 1;
}}

.view-title {{
    width: 1fr;
    height: 3;
    color: {FG_PRIMARY};
    text-style: bold;
    content-align: left middle;
}}

.toolbar {{
    width: auto;
    height: 3;
    align: right middle;
}}

.toolbar Button {{
    min-width: 6;
    padding: 0 1;
    margin-left: 1;
}}

/* Surface cards & 2-column grids (explicit height: auto to prevent collapse in VerticalScroll) */
.grid-row {{
    width: 100%;
    height: auto;
    margin-bottom: 1;
}}

.grid-col {{
    width: 1fr;
    height: auto;
}}

.grid-col-left {{
    width: 1fr;
    height: auto;
    padding-right: 1;
}}

.grid-col-right {{
    width: 1fr;
    height: auto;
    padding-left: 1;
}}

.grid-col-wide {{
    width: 3fr;
    height: auto;
    padding-right: 1;
}}

.grid-col-narrow {{
    width: 2fr;
    height: auto;
    padding-left: 1;
}}

.card {{
    width: 100%;
    height: auto;
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    padding: 1 2;
    margin-bottom: 1;
}}

.accent-card {{
    width: 100%;
    height: auto;
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    border-left: heavy {PINK_PRIMARY};
    padding: 1 2;
    margin-bottom: 1;
}}

.card-header {{
    width: 100%;
    height: 3;
    align: left middle;
    margin-bottom: 1;
}}

.section-heading {{
    width: 1fr;
    height: auto;
    color: {FG_PRIMARY};
    text-style: bold;
    margin-bottom: 1;
}}

.card-header > .section-heading {{
    height: 3;
    margin-bottom: 0;
    content-align: left middle;
}}

.section-caption {{
    width: 100%;
    height: auto;
    color: {FG_MUTED};
    margin-bottom: 1;
}}

/* ---------------- FORM CONTROLS & PIXEL-ALIGNED ROWS ---------------- */
.field-row {{
    width: 100%;
    height: 3;
    align: left middle;
    margin-bottom: 1;
}}

.field-row-tight {{
    width: 100%;
    height: 3;
    align: left middle;
    margin-bottom: 0;
}}

.field-label {{
    width: 20;
    height: 3;
    color: {FG_MUTED};
    content-align: left middle;
    padding-right: 1;
}}

.field-label-wide {{
    width: 22;
    height: 3;
    color: {FG_MUTED};
    content-align: left middle;
    padding-right: 1;
}}

.field-label-sm {{
    width: 15;
    height: 3;
    color: {FG_MUTED};
    content-align: left middle;
    padding-right: 1;
}}

.field-sub-label {{
    width: auto;
    height: 3;
    color: {FG_MUTED};
    content-align: left middle;
    padding: 0 1 0 1;
}}

.field-input {{
    width: 1fr;
    height: 3;
    padding: 0 1;
    background: {BG_PANEL};
    border: solid {BORDER_SUBTLE};
    color: {FG_PRIMARY};
}}

.field-input:focus {{
    border: solid {PINK_PRIMARY};
    background: {BG_HOVER};
}}

.field-input-sm {{
    width: 12;
    height: 3;
    padding: 0 1;
    background: {BG_PANEL};
    border: solid {BORDER_SUBTLE};
    color: {FG_PRIMARY};
}}

.field-input-sm:focus {{
    border: solid {PINK_PRIMARY};
    background: {BG_HOVER};
}}

.field-input-xs {{
    width: 10;
    height: 3;
    padding: 0 1;
    background: {BG_PANEL};
    border: solid {BORDER_SUBTLE};
    color: {FG_PRIMARY};
}}

.field-input-xs:focus {{
    border: solid {PINK_PRIMARY};
    background: {BG_HOVER};
}}

Select {{
    width: 1fr;
    height: 3;
}}

Select > SelectCurrent {{
    background: {BG_PANEL};
    border: solid {BORDER_SUBTLE};
    color: {FG_PRIMARY};
}}

Select:focus > SelectCurrent {{
    border: solid {PINK_PRIMARY};
}}

.switch-row {{
    width: 100%;
    height: 3;
    align: left middle;
    margin-bottom: 0;
}}

.switch-label {{
    width: auto;
    height: 3;
    color: {FG_SECONDARY};
    content-align: left middle;
    padding: 0 1 0 1;
}}

.switch-label-fixed {{
    width: 20;
    height: 3;
    color: {FG_MUTED};
    content-align: left middle;
    padding-right: 1;
}}

.switch-spacer {{
    width: 3;
    height: 3;
}}

Switch {{
    height: 3;
    background: {BG_PANEL};
    border: solid {BORDER_SUBTLE};
}}

Switch.-on {{
    border: solid {MINT_SUCCESS};
}}

/* ---------------- BUTTONS & SEGMENTED CONTROLS ---------------- */
Button {{
    min-width: 8;
    width: auto;
    height: 3;
    padding: 0 2;
    background: {BG_PANEL};
    color: {FG_PRIMARY};
    border: solid {BORDER_STRONG};
    text-style: none;
}}

Button:hover {{
    background: {BG_HOVER};
    border: solid {PINK_PRIMARY};
}}

Button:focus {{
    border: solid {PINK_PRIMARY};
    text-style: bold;
}}

Button.-primary {{
    background: {PINK_PRIMARY};
    color: {BG_CANVAS};
    border: solid {PINK_PRIMARY};
    text-style: bold;
}}

Button.-primary:hover {{
    background: #FF74E2;
    border: solid #FF74E2;
    color: {BG_CANVAS};
}}

Button.-primary:focus {{
    background: #FF74E2;
    color: {BG_CANVAS};
}}

Button.-success {{
    background: {MINT_SUCCESS};
    color: {BG_CANVAS};
    border: solid {MINT_SUCCESS};
    text-style: bold;
}}

Button.-error {{
    background: {CORAL_ERROR};
    color: {BG_CANVAS};
    border: solid {CORAL_ERROR};
    text-style: bold;
}}

.inline-btn {{
    margin-left: 1;
}}

.seg-group {{
    width: auto;
    height: 3;
    background: {BG_SURFACE};
    border: solid {BORDER_STRONG};
    padding: 0;
    align: left middle;
    margin-right: 1;
}}

.seg-btn {{
    min-width: 8;
    width: auto;
    height: 1;
    margin: 0;
    padding: 0 2;
    border: none;
    background: transparent;
    color: {FG_MUTED};
}}

.seg-btn:hover {{
    background: {BG_HOVER};
    color: {FG_PRIMARY};
    border: none;
}}

.seg-btn.-primary {{
    background: {PINK_PRIMARY};
    color: {BG_CANVAS};
    border: none;
    text-style: bold;
}}

.seg-btn.-primary:hover {{
    background: #FF74E2;
    color: {BG_CANVAS};
    border: none;
}}

/* ---------------- DATA TABLES ---------------- */
DataTable {{
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    height: 1fr;
    width: 100%;
}}

DataTable:focus {{
    border: solid {BORDER_STRONG};
}}

DataTable > .datatable--header {{
    background: {BG_PANEL};
    color: {FG_SECONDARY};
    text-style: bold;
}}

DataTable > .datatable--cursor {{
    background: {BG_HOVER};
    color: {FG_PRIMARY};
    text-style: bold;
}}

DataTable > .datatable--hover {{
    background: #1A1E2E;
}}

.embedded-table {{
    height: 9;
    min-height: 6;
    border: solid {BORDER_SUBTLE};
    background: {BG_PANEL};
}}

#prof-tracks-table {{
    height: 9;
    min-height: 6;
    border: solid {BORDER_SUBTLE};
    background: {BG_PANEL};
}}

/* ---------------- SPLIT WORKSPACE LAYOUTS ---------------- */
.split-horizontal {{
    width: 100%;
    height: 1fr;
}}

.split-left {{
    width: 3fr;
    height: 100%;
    padding-right: 1;
}}

.split-right {{
    width: 2fr;
    height: 100%;
    padding-left: 1;
}}

.split-even-left {{
    width: 1fr;
    height: 100%;
    padding-right: 1;
}}

.split-even-right {{
    width: 1fr;
    height: 100%;
    padding-left: 1;
}}

.detail-scroll {{
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    border-left: heavy {ORCHID_ACCENT};
    padding: 1 2;
    height: 1fr;
}}

.env-scroll {{
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    padding: 1 2;
    height: 1fr;
}}

.log-box {{
    height: 7;
    background: {BG_CHROME};
    border: solid {BORDER_SUBTLE};
    margin-top: 1;
    padding: 0 2;
}}

.code-scroll {{
    background: {BG_CHROME};
    border: solid {BORDER_SUBTLE};
    border-left: heavy {PINK_PRIMARY};
    padding: 1 2;
    height: 1fr;
}}

/* ---------------- FOOTER KEYBINDING BAR ---------------- */
#bottom-bar {{
    dock: bottom;
    height: 1;
    width: 100%;
    background: {BG_CHROME};
    border-top: none;
    color: {FG_MUTED};
    padding: 0 2;
    content-align: left middle;
}}

/* ---------------- MODALS ---------------- */
ModalScreen {{
    align: center middle;
    background: rgba(6, 7, 12, 0.82);
}}

.modal-dialog {{
    width: 90;
    max-width: 94%;
    height: auto;
    max-height: 92%;
    background: {BG_SURFACE};
    border: solid {BORDER_STRONG};
    border-left: heavy {PINK_PRIMARY};
    padding: 1 2;
}}

.modal-dialog-compact {{
    width: 78;
    max-width: 94%;
    height: auto;
    max-height: 88%;
    background: {BG_SURFACE};
    border: solid {BORDER_STRONG};
    border-left: heavy {PINK_PRIMARY};
    padding: 1 2;
}}

.modal-title {{
    width: 100%;
    height: 1;
    color: {FG_PRIMARY};
    text-style: bold;
    margin-bottom: 1;
}}

.modal-subtitle {{
    width: 100%;
    height: auto;
    color: {FG_MUTED};
    margin-bottom: 1;
}}

.modal-status {{
    width: 100%;
    height: auto;
    margin-top: 0;
    margin-bottom: 0;
}}

#model-picker-table {{
    height: 8;
    margin-bottom: 1;
}}

#cv-disclosure-box {{
    width: 100%;
    height: auto;
    margin-bottom: 1;
}}

.modal-actions {{
    width: 100%;
    height: 3;
    align: right middle;
    margin-top: 1;
}}

.modal-actions Button {{
    margin-left: 1;
}}
"""
