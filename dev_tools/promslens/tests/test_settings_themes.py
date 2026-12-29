"""Unit tests for themes, colour overrides, and user preferences."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from promslens.settings import AppPreferences, load_preferences, save_preferences
from promslens.ui.themes import DEFAULT_THEME_NAME, get_theme, is_dark_theme


class TestSettingsAndThemes(unittest.TestCase):
    """Tests for theme resolution and settings persistence."""

    def test_dhcw_light_and_dark_themes_exist(self) -> None:
        light = get_theme("DHCW Light")
        dark = get_theme("DHCW Dark")
        self.assertFalse(is_dark_theme(light))
        self.assertTrue(is_dark_theme(dark))
        self.assertEqual(light.accent, "#325083")
        self.assertEqual(dark.accent, "#12A3C9")

    def test_color_override_applies_safely(self) -> None:
        base = get_theme("DHCW Light")
        custom = get_theme(
            "DHCW Light",
            {"pane_fg": "#112233", "unknown_field": "#999999", "syntax_keyword": "not-a-hex"},
        )
        self.assertEqual(custom.pane_fg, "#112233")
        self.assertEqual(custom.syntax_keyword, base.syntax_keyword)

    def test_unknown_theme_falls_back_to_default(self) -> None:
        t = get_theme("Nonexistent Theme")
        self.assertEqual(t.name, DEFAULT_THEME_NAME)

    def test_preferences_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.json"
            prefs = AppPreferences(
                theme="DHCW Dark",
                ui_font_family="Arial",
                ui_font_size=11,
                code_font_family="Consolas",
                code_font_size=12,
                color_overrides={"pane_bg": "#101820"},
                show_connectors=False,
            )
            save_preferences(prefs, path=settings_path)
            loaded = load_preferences(path=settings_path)

            self.assertEqual(loaded.theme, "DHCW Dark")
            self.assertEqual(loaded.ui_font_size, 11)
            self.assertEqual(loaded.code_font_size, 12)
            self.assertEqual(loaded.color_overrides, {"pane_bg": "#101820"})
            self.assertFalse(loaded.show_connectors)


if __name__ == "__main__":
    unittest.main()
