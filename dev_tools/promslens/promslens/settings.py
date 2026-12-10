"""Persist user preferences (theme, fonts, sizes, custom colours, UI toggles) to ~/.promslens/settings.json."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from promslens.ui.themes import DEFAULT_THEME_NAME, OVERRIDABLE_COLOR_FIELDS

DEFAULT_SETTINGS_PATH = Path.home() / ".promslens" / "settings.json"

MIN_UI_FONT_SIZE = 8
MAX_UI_FONT_SIZE = 20
MIN_CODE_FONT_SIZE = 8
MAX_CODE_FONT_SIZE = 28


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, parsed))


@dataclass
class AppPreferences:
    """User-configurable appearance and editor preferences."""

    theme: str = DEFAULT_THEME_NAME
    ui_font_family: str = "Rubik"
    ui_font_size: int = 10
    code_font_family: str = "Cascadia Code"
    code_font_size: int = 11
    word_wrap: bool = False
    show_line_numbers: bool = True
    show_connectors: bool = True
    auto_scroll_opposite: bool = True
    color_overrides: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme": self.theme,
            "ui_font_family": self.ui_font_family,
            "ui_font_size": self.ui_font_size,
            "code_font_family": self.code_font_family,
            "code_font_size": self.code_font_size,
            "word_wrap": self.word_wrap,
            "show_line_numbers": self.show_line_numbers,
            "show_connectors": self.show_connectors,
            "auto_scroll_opposite": self.auto_scroll_opposite,
            "color_overrides": dict(self.color_overrides),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppPreferences:
        defaults = cls()
        valid_color_keys = {k for k, _ in OVERRIDABLE_COLOR_FIELDS}
        raw_overrides = data.get("color_overrides")
        clean_overrides: dict[str, str] = {}
        if isinstance(raw_overrides, dict):
            for k, v in raw_overrides.items():
                if k in valid_color_keys and isinstance(v, str) and v.startswith("#") and len(v) in (4, 7):
                    clean_overrides[k] = v

        ui_family = str(data.get("ui_font_family") or defaults.ui_font_family).strip() or defaults.ui_font_family
        code_family = (
            str(data.get("code_font_family") or defaults.code_font_family).strip()
            or defaults.code_font_family
        )
        return cls(
            theme=str(data.get("theme") or DEFAULT_THEME_NAME),
            ui_font_family=ui_family,
            ui_font_size=_clamp_int(
                data.get("ui_font_size"), defaults.ui_font_size, MIN_UI_FONT_SIZE, MAX_UI_FONT_SIZE
            ),
            code_font_family=code_family,
            code_font_size=_clamp_int(
                data.get("code_font_size"), defaults.code_font_size, MIN_CODE_FONT_SIZE, MAX_CODE_FONT_SIZE
            ),
            word_wrap=bool(data.get("word_wrap", defaults.word_wrap)),
            show_line_numbers=bool(data.get("show_line_numbers", defaults.show_line_numbers)),
            show_connectors=bool(data.get("show_connectors", defaults.show_connectors)),
            auto_scroll_opposite=bool(data.get("auto_scroll_opposite", defaults.auto_scroll_opposite)),
            color_overrides=clean_overrides,
        )


def load_preferences(path: Path = DEFAULT_SETTINGS_PATH) -> AppPreferences:
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return AppPreferences()
    if not isinstance(data, dict):
        return AppPreferences()
    return AppPreferences.from_dict(data)


def save_preferences(prefs: AppPreferences, path: Path = DEFAULT_SETTINGS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(prefs.to_dict(), f, indent=2)
    os.replace(tmp_path, path)
