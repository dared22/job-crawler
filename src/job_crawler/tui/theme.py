"""OpenCode-inspired dark + hot-pink Textual theme, CSS, and block-art logo."""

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

# Dark canvas & elevated surfaces tuned for high-contrast hot-pink aesthetics
BG_CANVAS = "#0A0A0F"
BG_SURFACE = "#14141D"
BG_PANEL = "#1B1B28"
BG_HOVER = "#232334"
BORDER_SUBTLE = "#2A2A3D"
FG_PRIMARY = "#F4F4F8"
FG_MUTED = "#7C7F93"
FG_LOGO_LEFT = "#8D8FA3"
FG_LOGO_LEFT_SHADE = "#4E5063"
FG_LOGO_RIGHT = PINK_PRIMARY
FG_LOGO_RIGHT_SHADE = "#A8288F"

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
# Uses 'X' for bright pixels and 'S' for subtle mid-tone shading (OpenCode two-tone look).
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
        ("◆ ", f"bold {PINK_PRIMARY}"),
        ("Pashas", f"bold {FG_LOGO_LEFT}"),
        ("JobAgent", f"bold {PINK_PRIMARY}"),
    )


APP_CSS = f"""
Screen {{
    background: {BG_CANVAS};
    color: {FG_PRIMARY};
    layers: base overlay;
}}

/* Top-right OpenCode-style status badge */
#status-pill {{
    layer: overlay;
    dock: top;
    height: 3;
    width: 100%;
    align: right top;
    padding: 0 2 0 0;
    background: transparent;
}}

#status-pill-box {{
    width: auto;
    min-width: 24;
    max-width: 56;
    height: 3;
    background: {BG_SURFACE};
    border-left: tall {CYAN_ACCENT};
    border-right: tall {CYAN_ACCENT};
    border-bottom: solid {BORDER_SUBTLE};
    padding: 0 2;
    content-align: center middle;
    color: {FG_PRIMARY};
}}

#status-pill-box.running {{
    border-left: tall {PINK_PRIMARY};
    border-right: tall {PINK_PRIMARY};
    color: {PINK_PRIMARY};
}}

#status-pill-box.ok {{
    border-left: tall {MINT_SUCCESS};
    border-right: tall {MINT_SUCCESS};
}}

#status-pill-box.warn {{
    border-left: tall {AMBER_WARNING};
    border-right: tall {AMBER_WARNING};
}}

#status-pill-box.error {{
    border-left: tall {CORAL_ERROR};
    border-right: tall {CORAL_ERROR};
}}

/* Navigation bar (compact, sleek, dark with hot-pink active tab) */
#top-nav {{
    dock: top;
    height: 3;
    background: {BG_CANVAS};
    border-bottom: solid {BORDER_SUBTLE};
    padding: 0 2;
    align: left middle;
}}

#nav-brand {{
    width: auto;
    margin-right: 3;
    content-align: left middle;
    color: {PINK_PRIMARY};
    text-style: bold;
}}

.nav-btn {{
    min-width: 10;
    height: 1;
    margin: 0 1 0 0;
    padding: 0 1;
    background: transparent;
    color: {FG_MUTED};
    border: none;
}}

.nav-btn:hover {{
    color: {FG_PRIMARY};
    background: {BG_HOVER};
}}

.nav-btn.-active {{
    color: {BG_CANVAS};
    background: {PINK_PRIMARY};
    text-style: bold;
}}

#main-switcher {{
    width: 100%;
    height: 1fr;
}}

/* ---------------- HOME VIEW (OpenCode Hero Layout) ---------------- */
#view-home {{
    width: 100%;
    height: 100%;
    align: center middle;
    padding: 1 3;
    overflow-y: auto;
}}

#home-hero {{
    width: 100%;
    max-width: 96;
    height: auto;
    align: center middle;
}}

#home-logo {{
    width: 100%;
    content-align: center middle;
    margin-bottom: 2;
}}

#home-command-card {{
    width: 100%;
    max-width: 84;
    height: auto;
    background: {BG_SURFACE};
    border-left: tall {PINK_PRIMARY};
    padding: 1 2;
}}

#home-search-input {{
    width: 100%;
    background: transparent;
    border: none;
    padding: 0;
    margin-bottom: 1;
    color: {FG_PRIMARY};
}}

#home-search-input:focus {{
    border: none;
    background: transparent;
}}

#home-meta-bar {{
    width: 100%;
    height: 1;
    color: {FG_MUTED};
}}

#home-hints {{
    width: 100%;
    max-width: 84;
    height: 1;
    margin-top: 1;
    content-align: right middle;
    color: {FG_MUTED};
}}

#home-results-panel {{
    width: 100%;
    max-width: 84;
    height: auto;
    max-height: 14;
    margin-top: 1;
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    padding: 0 1;
}}

#home-results-list {{
    width: 100%;
    height: auto;
    max-height: 12;
    background: transparent;
    border: none;
}}

#home-results-list > ListItem {{
    padding: 0 1;
    background: transparent;
}}

#home-results-list > ListItem.--highlight {{
    background: {BG_HOVER};
    border-left: tall {PINK_PRIMARY};
}}

#home-quick-stats {{
    width: 100%;
    max-width: 84;
    margin-top: 1;
    height: auto;
    color: {FG_MUTED};
    content-align: center middle;
}}

/* ---------------- SHARED WORKSPACE VIEWS ---------------- */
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
    color: {PINK_PRIMARY};
    text-style: bold;
    content-align: left middle;
}}

.toolbar {{
    width: auto;
    height: 3;
    align: right middle;
}}

.toolbar Button {{
    margin-left: 1;
}}

.card {{
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    padding: 1 2;
    margin-bottom: 1;
}}

.accent-card {{
    background: {BG_SURFACE};
    border-left: tall {PINK_PRIMARY};
    padding: 1 2;
    margin-bottom: 1;
}}

.section-heading {{
    color: {PINK_PRIMARY};
    text-style: bold;
    margin-bottom: 1;
}}

.field-row {{
    height: 3;
    align: left middle;
    margin-bottom: 1;
}}

.field-label {{
    width: 24;
    color: {FG_MUTED};
    content-align: left middle;
}}

.field-input {{
    width: 1fr;
    background: {BG_PANEL};
    border: solid {BORDER_SUBTLE};
}}

.field-input:focus {{
    border: solid {PINK_PRIMARY};
}}

.switch-row {{
    height: 3;
    align: left middle;
}}

.switch-label {{
    width: 26;
    color: {FG_PRIMARY};
    content-align: left middle;
}}

/* Buttons */
Button {{
    background: {BG_PANEL};
    color: {FG_PRIMARY};
    border: solid {BORDER_SUBTLE};
}}

Button:hover {{
    background: {BG_HOVER};
    border: solid {PINK_PRIMARY};
}}

Button.-primary {{
    background: {PINK_PRIMARY};
    color: {BG_CANVAS};
    border: solid {PINK_PRIMARY};
    text-style: bold;
}}

Button.-primary:hover {{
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

/* DataTables */
DataTable {{
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    height: 1fr;
}}

DataTable > .datatable--header {{
    background: {BG_PANEL};
    color: {PINK_PRIMARY};
    text-style: bold;
}}

DataTable > .datatable--cursor {{
    background: {BG_HOVER};
    color: {FG_PRIMARY};
    text-style: bold;
}}

/* Split layouts */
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

.detail-scroll {{
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    border-left: tall {ORCHID_ACCENT};
    padding: 1 2;
    height: 1fr;
}}

.log-box {{
    height: 9;
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
    margin-top: 1;
    padding: 0 1;
}}

.inline-filter {{
    width: 100%;
    margin-bottom: 1;
    background: {BG_SURFACE};
    border: solid {BORDER_SUBTLE};
}}

.inline-filter:focus {{
    border: solid {PINK_PRIMARY};
}}

/* Footer */
#bottom-bar {{
    dock: bottom;
    height: 1;
    background: {BG_SURFACE};
    color: {FG_MUTED};
    padding: 0 2;
    content-align: left middle;
}}

/* Modals */
ModalScreen {{
    align: center middle;
    background: rgba(5, 5, 10, 0.78);
}}

.modal-dialog {{
    width: 84;
    max-width: 94%;
    max-height: 90%;
    background: {BG_SURFACE};
    border: solid {PINK_PRIMARY};
    border-left: tall {PINK_PRIMARY};
    padding: 1 2;
}}

#model-picker-table {{
    height: 12;
    margin-bottom: 1;
}}

.modal-title {{
    color: {PINK_PRIMARY};
    text-style: bold;
    margin-bottom: 1;
}}

.modal-actions {{
    height: 3;
    align: right middle;
    margin-top: 1;
}}

.modal-actions Button {{
    margin-left: 1;
}}
"""
