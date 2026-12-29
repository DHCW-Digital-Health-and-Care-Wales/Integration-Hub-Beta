"""Modal Preferences dialog with Theme selector, Font pickers, Custom Colour Chooser, and Live Preview."""
from __future__ import annotations

import tkinter as tk
from dataclasses import replace
from tkinter import colorchooser, ttk
from tkinter import font as tkfont
from typing import Callable

from promslens.settings import (
    MAX_CODE_FONT_SIZE,
    MAX_UI_FONT_SIZE,
    MIN_CODE_FONT_SIZE,
    MIN_UI_FONT_SIZE,
    AppPreferences,
)
from promslens.ui.rounded_button import RoundedButton
from promslens.ui.themes import (
    OVERRIDABLE_COLOR_FIELDS,
    THEMES,
    Theme,
    get_border_color,
    get_highlight_bg,
    get_theme,
)
from promslens.ui.window_utils import center_on_monitor

_PREFERRED_UI_FONTS = (
    "Rubik",
    "Segoe UI",
    "SF Pro Text",
    "Inter",
    "Helvetica Neue",
    "Arial",
    "DejaVu Sans",
    "TkDefaultFont",
)

_PREFERRED_MONO_FONTS = (
    "Cascadia Code",
    "Consolas",
    "JetBrains Mono",
    "Fira Code",
    "Menlo",
    "SF Mono",
    "Courier New",
    "DejaVu Sans Mono",
    "TkFixedFont",
)


def _available_font_choices(preferred: tuple[str, ...], current: str) -> list[str]:
    try:
        installed = set(tkfont.families())
    except tk.TclError:
        installed = set()
    choices: list[str] = []
    for name in (current, *preferred):
        if name and name not in choices and (not installed or name in installed or name.startswith("Tk")):
            choices.append(name)
    if not choices:
        choices.append(current or "TkDefaultFont")
    return choices


class PreferencesDialog(tk.Toplevel):
    """Configures appearance (theme, custom colours), fonts, sizes, and editor behaviour."""

    def __init__(
        self,
        parent: tk.Misc,
        preferences: AppPreferences,
        on_apply: Callable[[AppPreferences], None] | None = None,
    ) -> None:
        super().__init__(parent)
        # Hidden while building so it doesn't flash at the default position before being centred.
        self.withdraw()
        self.title("PromsLens — Preferences")
        self.resizable(False, False)
        self.transient(parent)  # type: ignore[call-overload]
        self._on_apply = on_apply
        self.result: AppPreferences | None = None

        self._overrides: dict[str, str] = dict(preferences.color_overrides)
        active_theme = get_theme(preferences.theme, self._overrides)
        self.configure(bg=active_theme.bg)

        self._theme_var = tk.StringVar(value=active_theme.name)
        self._ui_font_var = tk.StringVar(value=preferences.ui_font_family)
        self._ui_size_var = tk.StringVar(value=str(preferences.ui_font_size))
        self._code_font_var = tk.StringVar(value=preferences.code_font_family)
        self._code_size_var = tk.StringVar(value=str(preferences.code_font_size))
        self._wrap_var = tk.BooleanVar(value=preferences.word_wrap)
        self._line_nums_var = tk.BooleanVar(value=preferences.show_line_numbers)
        self._connectors_var = tk.BooleanVar(value=preferences.show_connectors)
        self._autoscroll_var = tk.BooleanVar(value=preferences.auto_scroll_opposite)

        self._swatch_buttons: dict[str, tk.Button] = {}

        body = ttk.Frame(self, padding=16)
        body.pack(fill=tk.BOTH, expand=True)

        ttk.Label(body, text="Preferences", font=(preferences.ui_font_family, 14, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 10)
        )

        # --- Theme & Fonts ---------------------------------------------------
        row = 1
        ttk.Label(body, text="APPEARANCE & FONTS", font=(preferences.ui_font_family, 9, "bold")).grid(
            row=row, column=0, columnspan=4, sticky="w", pady=(2, 6)
        )
        row += 1

        ttk.Label(body, text="Colour Theme").grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
        theme_names = [t.name for t in THEMES]
        theme_combo = ttk.Combobox(body, textvariable=self._theme_var, values=theme_names, state="readonly", width=24)
        theme_combo.grid(row=row, column=1, columnspan=3, sticky="ew", pady=4)
        theme_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_theme_changed())
        row += 1

        ttk.Label(body, text="UI Font").grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
        ui_fonts = _available_font_choices(_PREFERRED_UI_FONTS, preferences.ui_font_family)
        ui_combo = ttk.Combobox(body, textvariable=self._ui_font_var, values=ui_fonts, state="readonly", width=20)
        ui_combo.grid(row=row, column=1, sticky="ew", pady=4)
        ui_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_preview())

        ttk.Label(body, text="Size").grid(row=row, column=2, sticky="e", padx=(10, 6), pady=4)
        ui_spin = ttk.Spinbox(
            body,
            from_=MIN_UI_FONT_SIZE,
            to=MAX_UI_FONT_SIZE,
            textvariable=self._ui_size_var,
            width=5,
            command=self._refresh_preview,
        )
        ui_spin.grid(row=row, column=3, sticky="w", pady=4)
        row += 1

        ttk.Label(body, text="Code Font").grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
        code_fonts = _available_font_choices(_PREFERRED_MONO_FONTS, preferences.code_font_family)
        code_combo = ttk.Combobox(body, textvariable=self._code_font_var, values=code_fonts, state="readonly", width=20)
        code_combo.grid(row=row, column=1, sticky="ew", pady=4)
        code_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_preview())

        ttk.Label(body, text="Size").grid(row=row, column=2, sticky="e", padx=(10, 6), pady=4)
        code_spin = ttk.Spinbox(
            body,
            from_=MIN_CODE_FONT_SIZE,
            to=MAX_CODE_FONT_SIZE,
            textvariable=self._code_size_var,
            width=5,
            command=self._refresh_preview,
        )
        code_spin.grid(row=row, column=3, sticky="w", pady=4)
        row += 1

        # --- Custom Colour Chooser -------------------------------------------
        ttk.Separator(body, orient=tk.HORIZONTAL).grid(row=row, column=0, columnspan=4, sticky="ew", pady=(10, 8))
        row += 1

        color_hdr = ttk.Frame(body)
        color_hdr.grid(row=row, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        ttk.Label(color_hdr, text="TEXT & SYNTAX COLOURS", font=(preferences.ui_font_family, 9, "bold")).pack(
            side=tk.LEFT
        )
        RoundedButton(
            color_hdr,
            text="Reset Colours to Theme",
            command=self._reset_colors,
            theme=self._current_theme(),
            font=(preferences.ui_font_family, preferences.ui_font_size),
            radius=9,
            pad_x=10,
            pad_y=4,
        ).pack(side=tk.RIGHT)
        row += 1

        swatch_grid = ttk.Frame(body)
        swatch_grid.grid(row=row, column=0, columnspan=4, sticky="ew", pady=(0, 8))
        for idx, (field_name, label) in enumerate(OVERRIDABLE_COLOR_FIELDS):
            r = idx // 2
            c = (idx % 2) * 2
            ttk.Label(swatch_grid, text=label).grid(row=r, column=c, sticky="w", padx=(0, 8), pady=3)
            def _make_picker(fn: str = field_name, lbl: str = label) -> None:
                self._pick_color(fn, lbl)

            btn = tk.Button(
                swatch_grid,
                width=10,
                relief="solid",
                bd=1,
                cursor="hand2",
                command=_make_picker,
            )
            btn.grid(row=r, column=c + 1, sticky="w", padx=(0, 18), pady=3)
            self._swatch_buttons[field_name] = btn
        row += 1

        # --- Live Preview ----------------------------------------------------
        ttk.Label(body, text="LIVE PREVIEW", font=(preferences.ui_font_family, 9, "bold")).grid(
            row=row, column=0, columnspan=4, sticky="w", pady=(4, 4)
        )
        row += 1

        self._preview = tk.Text(
            body,
            height=4,
            width=62,
            bd=0,
            highlightthickness=1,
            padx=10,
            pady=8,
            wrap="none",
        )
        self._preview.grid(row=row, column=0, columnspan=4, sticky="ew", pady=(0, 10))
        row += 1

        # --- Behaviour Toggles -----------------------------------------------
        toggles = ttk.Frame(body)
        toggles.grid(row=row, column=0, columnspan=4, sticky="ew", pady=(0, 12))
        ttk.Checkbutton(toggles, text="Show line numbers", variable=self._line_nums_var).grid(
            row=0, column=0, sticky="w", padx=(0, 16), pady=2
        )
        ttk.Checkbutton(toggles, text="Show connecting lines", variable=self._connectors_var).grid(
            row=0, column=1, sticky="w", pady=2
        )
        ttk.Checkbutton(toggles, text="Word wrap in code panes", variable=self._wrap_var).grid(
            row=1, column=0, sticky="w", padx=(0, 16), pady=2
        )
        ttk.Checkbutton(toggles, text="Auto-scroll opposite pane on click", variable=self._autoscroll_var).grid(
            row=1, column=1, sticky="w", pady=2
        )
        row += 1

        # --- Action buttons --------------------------------------------------
        btn_bar = ttk.Frame(body)
        btn_bar.grid(row=row, column=0, columnspan=4, sticky="e")
        cur_t = self._current_theme()
        btn_font = (preferences.ui_font_family, preferences.ui_font_size)
        btn_bold = (preferences.ui_font_family, preferences.ui_font_size, "bold")
        RoundedButton(btn_bar, text="Cancel", command=self.destroy, theme=cur_t, font=btn_font, radius=9).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        RoundedButton(btn_bar, text="Apply", command=self._apply_only, theme=cur_t, font=btn_font, radius=9).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        RoundedButton(
            btn_bar, text="OK", command=self._save_and_close, theme=cur_t, font=btn_bold, accent=True, radius=9
        ).pack(side=tk.RIGHT)

        self._refresh_swatches()
        self._refresh_preview()

        self.bind("<Escape>", lambda _e: self.destroy())
        center_on_monitor(self, parent)
        self.deiconify()
        self.grab_set()
        self.wait_visibility()
        self.focus_set()

    def _current_theme(self) -> Theme:
        return get_theme(self._theme_var.get(), self._overrides)

    def _on_theme_changed(self) -> None:
        self._refresh_swatches()
        self._refresh_preview()

    def _pick_color(self, field_name: str, label: str) -> None:
        theme = self._current_theme()
        initial = getattr(theme, field_name) or get_highlight_bg(theme)
        _rgb, hex_color = colorchooser.askcolor(color=initial, title=f"Choose {label} Colour", parent=self)
        if hex_color:
            self._overrides[field_name] = hex_color.upper()
            self._refresh_swatches()
            self._refresh_preview()

    def _reset_colors(self) -> None:
        self._overrides.clear()
        self._refresh_swatches()
        self._refresh_preview()

    def _refresh_swatches(self) -> None:
        theme = self._current_theme()
        for field_name, btn in self._swatch_buttons.items():
            color = getattr(theme, field_name) or get_highlight_bg(theme)
            btn.configure(bg=color, activebackground=color, text=color, fg=self._contrast_text(color))

    @staticmethod
    def _contrast_text(hex_color: str) -> str:
        c = hex_color.lstrip("#")
        if len(c) == 3:
            c = "".join(ch * 2 for ch in c)
        try:
            r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        except ValueError:
            return "#000000"
        lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
        return "#FFFFFF" if lum < 0.5 else "#111111"

    def _refresh_preview(self) -> None:
        theme = self._current_theme()
        border = get_border_color(theme)
        hl_bg = get_highlight_bg(theme)
        try:
            code_size = max(MIN_CODE_FONT_SIZE, min(MAX_CODE_FONT_SIZE, int(self._code_size_var.get())))
        except ValueError:
            code_size = 11
        font_spec = (self._code_font_var.get() or "Consolas", code_size)

        self._preview.configure(
            state="normal",
            bg=theme.pane_bg,
            fg=theme.pane_fg,
            font=font_spec,
            highlightbackground=border,
            highlightcolor=theme.accent,
        )
        self._preview.delete("1.0", tk.END)
        self._preview.tag_configure("kw", foreground=theme.syntax_keyword)
        self._preview.tag_configure("str", foreground=theme.syntax_string)
        self._preview.tag_configure("acc", foreground=theme.syntax_accent)
        self._preview.tag_configure("hl", background=hl_bg)
        self._preview.tag_configure("conn", foreground=theme.connector_exact)

        self._preview.insert(tk.END, "<nhsNumber>", ("kw", "hl"))
        self._preview.insert(tk.END, "9434765919", ("str", "hl"))
        self._preview.insert(tk.END, "</nhsNumber>", ("kw", "hl"))
        self._preview.insert(tk.END, "  ───►  ", ("conn",))
        self._preview.insert(tk.END, '"value"', ("kw", "hl"))
        self._preview.insert(tk.END, ": ")
        self._preview.insert(tk.END, '"9434765919"\n', ("str", "hl"))
        self._preview.insert(tk.END, "<eventCode>", ("kw",))
        self._preview.insert(tk.END, "REFERRAL", ("str",))
        self._preview.insert(tk.END, "</eventCode>   ")
        self._preview.insert(tk.END, '"active"', ("kw",))
        self._preview.insert(tk.END, ": ")
        self._preview.insert(tk.END, "true", ("acc",))
        self._preview.configure(state="disabled")

    def _build_prefs(self) -> AppPreferences:
        base = AppPreferences()
        try:
            ui_size = max(MIN_UI_FONT_SIZE, min(MAX_UI_FONT_SIZE, int(self._ui_size_var.get())))
        except ValueError:
            ui_size = base.ui_font_size
        try:
            code_size = max(MIN_CODE_FONT_SIZE, min(MAX_CODE_FONT_SIZE, int(self._code_size_var.get())))
        except ValueError:
            code_size = base.code_font_size
        return replace(
            base,
            theme=self._theme_var.get(),
            ui_font_family=self._ui_font_var.get(),
            ui_font_size=ui_size,
            code_font_family=self._code_font_var.get(),
            code_font_size=code_size,
            word_wrap=self._wrap_var.get(),
            show_line_numbers=self._line_nums_var.get(),
            show_connectors=self._connectors_var.get(),
            auto_scroll_opposite=self._autoscroll_var.get(),
            color_overrides=dict(self._overrides),
        )

    def _apply_only(self) -> None:
        prefs = self._build_prefs()
        self.result = prefs
        if self._on_apply is not None:
            self._on_apply(prefs)

    def _save_and_close(self) -> None:
        self._apply_only()
        self.destroy()
