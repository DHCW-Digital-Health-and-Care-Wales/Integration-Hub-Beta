"""Colour theme definitions for PromsLens (DHCW brand defaults + Ultra7 palette + custom overrides)."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping


@dataclass(frozen=True)
class Theme:
    """A full colour palette applied across PromsLens widgets and connectors."""

    name: str
    bg: str
    fg: str
    pane_bg: str
    pane_fg: str
    accent: str
    select_bg: str
    select_fg: str
    syntax_keyword: str
    syntax_punct: str
    syntax_string: str
    syntax_accent: str
    border: str = ""
    connector_exact: str = "#12A3C9"
    connector_inferred: str = "#D99B00"
    connector_mismatch: str = "#D93025"
    highlight_bg: str = ""


DEFAULT_THEME_NAME = "DHCW Light"

THEMES: tuple[Theme, ...] = (
    Theme(
        "DHCW Light",
        bg="#F4F7FB",
        fg="#1B294A",
        pane_bg="#FFFFFF",
        pane_fg="#1B294A",
        accent="#325083",
        select_bg="#12A3C9",
        select_fg="#FFFFFF",
        syntax_keyword="#1B294A",
        syntax_punct="#12A3C9",
        syntax_string="#325083",
        syntax_accent="#B8860B",
        border="#D4DCE8",
        connector_exact="#12A3C9",
        connector_inferred="#D99B00",
        connector_mismatch="#D93025",
        highlight_bg="#DCF4FB",
    ),
    Theme(
        "DHCW Dark",
        bg="#131D35",
        fg="#E6EDF7",
        pane_bg="#1B294A",
        pane_fg="#F1F5FB",
        accent="#12A3C9",
        select_bg="#325083",
        select_fg="#FFFFFF",
        syntax_keyword="#5CD1F0",
        syntax_punct="#9FB3D1",
        syntax_string="#F8CA4D",
        syntax_accent="#7EE787",
        border="#2B3E6B",
        connector_exact="#12A3C9",
        connector_inferred="#F8CA4D",
        connector_mismatch="#FF6B6B",
        highlight_bg="#24476B",
    ),
    Theme(
        "GitHub Light",
        bg="#F6F8FA",
        fg="#1F2328",
        pane_bg="#FFFFFF",
        pane_fg="#1F2328",
        accent="#0969DA",
        select_bg="#0969DA",
        select_fg="#FFFFFF",
        syntax_keyword="#CF222E",
        syntax_punct="#57606A",
        syntax_string="#0A3069",
        syntax_accent="#0550AE",
        border="#D0D7DE",
        highlight_bg="#DDF4FF",
    ),
    Theme(
        "Catppuccin Latte",
        bg="#EFF1F5",
        fg="#4C4F69",
        pane_bg="#FFFFFF",
        pane_fg="#4C4F69",
        accent="#1E66F5",
        select_bg="#1E66F5",
        select_fg="#FFFFFF",
        syntax_keyword="#8839EF",
        syntax_punct="#6C6F85",
        syntax_string="#40A02B",
        syntax_accent="#DF8E1D",
        border="#CCD0DA",
        highlight_bg="#DCE8FF",
    ),
    Theme(
        "Catppuccin Mocha",
        bg="#1E1E2E",
        fg="#CDD6F4",
        pane_bg="#181825",
        pane_fg="#CDD6F4",
        accent="#89B4FA",
        select_bg="#45475A",
        select_fg="#CDD6F4",
        syntax_keyword="#CBA6F7",
        syntax_punct="#9399B2",
        syntax_string="#A6E3A1",
        syntax_accent="#F9E2AF",
        border="#313244",
        connector_inferred="#F9E2AF",
        connector_mismatch="#F38BA8",
        highlight_bg="#2A324B",
    ),
    Theme(
        "Tokyo Night",
        bg="#1A1B26",
        fg="#C0CAF5",
        pane_bg="#16161E",
        pane_fg="#C0CAF5",
        accent="#7AA2F7",
        select_bg="#33467C",
        select_fg="#FFFFFF",
        syntax_keyword="#BB9AF7",
        syntax_punct="#89DDFF",
        syntax_string="#9ECE6A",
        syntax_accent="#E0AF68",
        border="#292E42",
        connector_inferred="#E0AF68",
        connector_mismatch="#F7768E",
        highlight_bg="#263357",
    ),
    Theme(
        "Dark",
        bg="#1E1E1E",
        fg="#D4D4D4",
        pane_bg="#252526",
        pane_fg="#D4D4D4",
        accent="#569CD6",
        select_bg="#264F78",
        select_fg="#FFFFFF",
        syntax_keyword="#569CD6",
        syntax_punct="#D4D4D4",
        syntax_string="#CE9178",
        syntax_accent="#DCDCAA",
        border="#3C3C3C",
        connector_inferred="#F8CA4D",
        connector_mismatch="#F48771",
        highlight_bg="#264F78",
    ),
    Theme(
        "One Dark",
        bg="#282C34",
        fg="#ABB2BF",
        pane_bg="#21252B",
        pane_fg="#ABB2BF",
        accent="#61AFEF",
        select_bg="#3E4451",
        select_fg="#FFFFFF",
        syntax_keyword="#C678DD",
        syntax_punct="#ABB2BF",
        syntax_string="#98C379",
        syntax_accent="#E5C07B",
        border="#3E4451",
        connector_inferred="#E5C07B",
        connector_mismatch="#E06C75",
        highlight_bg="#2C3A4E",
    ),
    Theme(
        "Dracula",
        bg="#282A36",
        fg="#F8F8F2",
        pane_bg="#21222C",
        pane_fg="#F8F8F2",
        accent="#BD93F9",
        select_bg="#44475A",
        select_fg="#F8F8F2",
        syntax_keyword="#FF79C6",
        syntax_punct="#F8F8F2",
        syntax_string="#F1FA8C",
        syntax_accent="#8BE9FD",
        border="#44475A",
        connector_inferred="#F1FA8C",
        connector_mismatch="#FF5555",
        highlight_bg="#3A3D58",
    ),
    Theme(
        "Nord",
        bg="#2E3440",
        fg="#D8DEE9",
        pane_bg="#3B4252",
        pane_fg="#E5E9F0",
        accent="#88C0D0",
        select_bg="#4C566A",
        select_fg="#ECEFF4",
        syntax_keyword="#81A1C1",
        syntax_punct="#D8DEE9",
        syntax_string="#A3BE8C",
        syntax_accent="#EBCB8B",
        border="#434C5E",
        connector_inferred="#EBCB8B",
        connector_mismatch="#BF616A",
        highlight_bg="#435266",
    ),
    Theme(
        "Solarized Light",
        bg="#FDF6E3",
        fg="#657B83",
        pane_bg="#EEE8D5",
        pane_fg="#586E75",
        accent="#268BD2",
        select_bg="#268BD2",
        select_fg="#FDF6E3",
        syntax_keyword="#268BD2",
        syntax_punct="#586E75",
        syntax_string="#2AA198",
        syntax_accent="#B58900",
        border="#DDD6C1",
        highlight_bg="#D8E8EE",
    ),
    Theme(
        "Solarized Dark",
        bg="#002B36",
        fg="#839496",
        pane_bg="#073642",
        pane_fg="#93A1A1",
        accent="#268BD2",
        select_bg="#268BD2",
        select_fg="#002B36",
        syntax_keyword="#268BD2",
        syntax_punct="#93A1A1",
        syntax_string="#2AA198",
        syntax_accent="#B58900",
        border="#094E5C",
        connector_inferred="#B58900",
        connector_mismatch="#DC322F",
        highlight_bg="#0E4B5A",
    ),
    Theme(
        "Monokai",
        bg="#272822",
        fg="#F8F8F2",
        pane_bg="#1E1F1C",
        pane_fg="#F8F8F2",
        accent="#A6E22E",
        select_bg="#49483E",
        select_fg="#F8F8F2",
        syntax_keyword="#F92672",
        syntax_punct="#F8F8F2",
        syntax_string="#E6DB74",
        syntax_accent="#66D9EF",
        border="#3E3D32",
        connector_inferred="#E6DB74",
        connector_mismatch="#F92672",
        highlight_bg="#3E3D32",
    ),
    Theme(
        "Gruvbox Dark",
        bg="#282828",
        fg="#EBDBB2",
        pane_bg="#32302F",
        pane_fg="#EBDBB2",
        accent="#FE8019",
        select_bg="#504945",
        select_fg="#FBF1C7",
        syntax_keyword="#83A598",
        syntax_punct="#EBDBB2",
        syntax_string="#B8BB26",
        syntax_accent="#FABD2F",
        border="#3C3836",
        connector_inferred="#FABD2F",
        connector_mismatch="#FB4934",
        highlight_bg="#494440",
    ),
    Theme(
        "High Contrast",
        bg="#000000",
        fg="#FFFFFF",
        pane_bg="#000000",
        pane_fg="#FFFFFF",
        accent="#FFFF00",
        select_bg="#FFFF00",
        select_fg="#000000",
        syntax_keyword="#00FFFF",
        syntax_punct="#FFFFFF",
        syntax_string="#00FF00",
        syntax_accent="#FFFF00",
        border="#666666",
        connector_exact="#00FFFF",
        connector_inferred="#FFFF00",
        connector_mismatch="#FF4444",
        highlight_bg="#2A2A00",
    ),
)

_THEME_BY_NAME: dict[str, Theme] = {t.name: t for t in THEMES}

OVERRIDABLE_COLOR_FIELDS: tuple[tuple[str, str], ...] = (
    ("pane_fg", "Code Text"),
    ("pane_bg", "Code Background"),
    ("syntax_keyword", "XML Tags / JSON Keys"),
    ("syntax_string", "String Values"),
    ("syntax_accent", "Numbers & Literals"),
    ("connector_exact", "Exact Connector Line"),
    ("connector_inferred", "Inferred Connector Line"),
    ("highlight_bg", "Active Block Highlight"),
)


def get_theme(name: str, overrides: Mapping[str, str] | None = None) -> Theme:
    """Resolve a Theme by name and apply any valid hex colour overrides."""
    base = _THEME_BY_NAME.get(name, _THEME_BY_NAME[DEFAULT_THEME_NAME])
    if not overrides:
        return base
    valid_keys = {field_name for field_name, _ in OVERRIDABLE_COLOR_FIELDS}
    updates = {
        k: v
        for k, v in overrides.items()
        if k in valid_keys and isinstance(v, str) and v.startswith("#") and len(v) in (4, 7)
    }
    return replace(base, **updates) if updates else base


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def is_dark_theme(theme: Theme) -> bool:
    """Return True if the theme's pane background is dark."""
    r, g, b = _hex_to_rgb(theme.pane_bg)
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return luminance < 0.5


def blend_colors(c1: str, c2: str, ratio: float) -> str:
    """Linearly blend two hex colours (ratio=0 -> c1, ratio=1 -> c2)."""
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    r = int(round(r1 + (r2 - r1) * ratio))
    g = int(round(g1 + (g2 - g1) * ratio))
    b = int(round(b1 + (b2 - b1) * ratio))
    return f"#{r:02X}{g:02X}{b:02X}"


def get_border_color(theme: Theme) -> str:
    return theme.border or blend_colors(theme.bg, theme.fg, 0.2)


def get_muted_fg(theme: Theme) -> str:
    return blend_colors(theme.fg, theme.bg, 0.42)


def get_highlight_bg(theme: Theme) -> str:
    if theme.highlight_bg:
        return theme.highlight_bg
    return blend_colors(theme.pane_bg, theme.accent, 0.18 if is_dark_theme(theme) else 0.14)
