"""Reusable commercial-grade UI primitives for Ultra7: tooltips, badges, icon, line numbers, welcome view."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from ultra7.ui.themes import (
    DEFAULT_THEME_NAME,
    Theme,
    get_accent_fg,
    get_border_color,
    get_muted_fg,
    get_semantic_colors,
    get_theme,
    is_dark_theme,
)


class Tooltip:
    """Lightweight delayed hover tooltip attached to any Tk/ttk widget."""

    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 450) -> None:
        self._widget = widget
        self._text = text
        self._delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip: tk.Toplevel | None = None

        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def set_text(self, text: str) -> None:
        self._text = text

    def _schedule(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        if not self._text:
            return
        self._after_id = self._widget.after(self._delay_ms, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self._widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if not self._widget.winfo_exists() or not self._text:
            return
        try:
            x = self._widget.winfo_rootx() + 12
            y = self._widget.winfo_rooty() + self._widget.winfo_height() + 6
        except tk.TclError:
            return
        tip = tk.Toplevel(self._widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            tip,
            text=self._text,
            bg="#1B294A",
            fg="#F8FAFC",
            font=("Rubik", 9),
            padx=8,
            pady=4,
            relief=tk.SOLID,
            bd=1,
            highlightthickness=0,
        )
        label.pack()
        self._tip = tip

    def _hide(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


def attach_tooltip(widget: tk.Widget, text: str) -> Tooltip:
    """Attach a hover tooltip to *widget* and return the Tooltip handle."""
    return Tooltip(widget, text)


def center_window(win: tk.Toplevel, parent: tk.Misc) -> None:
    """Center a transient Toplevel cleanly over *parent* without forcing an unsafe update()."""
    try:
        if not parent.winfo_ismapped():
            return
        win.update_idletasks()
        pw = parent.winfo_width()
        ph = parent.winfo_height()
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        ww = win.winfo_reqwidth()
        wh = win.winfo_reqheight()
        if pw > 100 and ph > 100:
            x = max(20, px + (pw - ww) // 2)
            y = max(20, py + (ph - wh) // 2)
            win.geometry(f"+{x}+{y}")
    except tk.TclError:
        pass


def create_app_icon(master: tk.Misc) -> tk.PhotoImage:
    """Render a crisp 32×32 DHCW-branded Ultra7 app icon using pure Tk PhotoImage."""
    size = 32
    img = tk.PhotoImage(master=master, width=size, height=size)
    navy = "#1B294A"
    cyan = "#12A3C9"
    yellow = "#F8CA4D"
    white = "#FFFFFF"

    # Rounded square navy background with subtle cyan accent stripe at bottom.
    for y in range(size):
        row_colors: list[str] = []
        for x in range(size):
            # Round 4 corners lightly
            corner = (x < 3 or x >= size - 3) and (y < 3 or y >= size - 3)
            if corner:
                row_colors.append(navy)
            elif y >= size - 4:
                row_colors.append(cyan)
            else:
                row_colors.append(navy)
        img.put("{" + " ".join(row_colors) + "}", to=(0, y))

    # Draw crisp "U" (white) on left and "7" (DHCW yellow) on right.
    u_pixels: set[tuple[int, int]] = set()
    for y in range(8, 22):
        for dx in (5, 6, 13, 14):
            u_pixels.add((dx, y))
    for x in range(6, 14):
        u_pixels.add((x, 21))
        u_pixels.add((x, 22))
    for px, py in u_pixels:
        img.put(white, to=(px, py))

    seven_pixels: set[tuple[int, int]] = set()
    for x in range(18, 27):
        seven_pixels.add((x, 8))
        seven_pixels.add((x, 9))
    for step in range(13):
        sx = 25 - (step * 6) // 12
        sy = 10 + step
        seven_pixels.add((sx, sy))
        seven_pixels.add((sx + 1, sy))
    for px, py in seven_pixels:
        img.put(yellow, to=(px, py))

    return img


class StatusPill(tk.Label):
    """Compact rounded-feel semantic status badge (ok / warn / error / accent / muted)."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str = "",
        tone: str = "muted",
        theme: Theme | None = None,
        clickable: bool = False,
        command: Callable[[], None] | None = None,
    ) -> None:
        self._theme = theme or get_theme(DEFAULT_THEME_NAME)
        self._tone = tone
        self._command = command
        super().__init__(
            parent,
            text=text,
            font=("Rubik", 9, "bold"),
            padx=9,
            pady=3,
            bd=0,
            highlightthickness=1,
            cursor="hand2" if clickable or command is not None else "",
        )
        if command is not None:
            self.bind("<Button-1>", lambda _e: command())
        self.set_state(text=text, tone=tone)

    def set_state(self, text: str | None = None, tone: str | None = None) -> None:
        if text is not None:
            self.configure(text=text)
        if tone is not None:
            self._tone = tone
        self._apply_colors()

    def apply_theme(self, theme: Theme, font_family: str = "Rubik", font_size: int = 9) -> None:
        self._theme = theme
        self.configure(font=(font_family, max(8, font_size - 1), "bold"))
        self._apply_colors()

    def _apply_colors(self) -> None:
        sem = get_semantic_colors(self._theme)
        is_dark = is_dark_theme(self._theme)
        warn_fg = "#FBBF24" if is_dark else "#B45309"
        info_fg = "#38BDF8" if is_dark else "#0369A1"
        muted_fg = get_muted_fg(self._theme)
        palette: dict[str, tuple[str, str, str]] = {
            "ok": ("#163326" if is_dark else "#DCFCE7", sem["ok"], sem["ok"]),
            "warn": ("#3B2F12" if is_dark else "#FEF3C7", warn_fg, warn_fg),
            "error": ("#3B191E" if is_dark else "#FEE2E2", sem["error"], sem["error"]),
            "accent": (self._theme.accent, get_accent_fg(self._theme), self._theme.accent),
            "info": ("#152D40" if is_dark else "#E0F2FE", info_fg, info_fg),
            "muted": (self._theme.pane_bg, muted_fg, get_border_color(self._theme)),
        }
        bg, fg, border = palette.get(self._tone, palette["muted"])
        self.configure(bg=bg, fg=fg, highlightbackground=border, highlightcolor=border)


class LineNumberGutter(tk.Canvas):
    """Lightweight line-number gutter synchronized with a tk.Text widget."""

    def __init__(self, parent: tk.Misc, text_widget: tk.Text, theme: Theme | None = None) -> None:
        self._text = text_widget
        self._theme = theme or get_theme(DEFAULT_THEME_NAME)
        self._font = ("Menlo", 10)
        super().__init__(parent, width=38, highlightthickness=0, bd=0)
        self.apply_theme(self._theme, "Menlo", 10)

    def apply_theme(self, theme: Theme, font_family: str, font_size: int) -> None:
        self._theme = theme
        self._font = (font_family, max(8, font_size - 1))
        self.configure(bg=theme.bg)
        self.redraw()

    def redraw(self, _event: tk.Event | None = None) -> None:
        if not self.winfo_exists() or not self.winfo_ismapped():
            return
        self.delete("all")
        muted_fg = get_muted_fg(self._theme)
        border = get_border_color(self._theme)
        width = max(36, self.winfo_width())
        height = max(1, self.winfo_height())
        self.create_line(width - 1, 0, width - 1, height, fill=border)

        index = self._text.index("@0,0")
        while True:
            dline = self._text.dlineinfo(index)
            if dline is None:
                break
            y = dline[1]
            linenum = index.split(".")[0]
            self.create_text(
                width - 7,
                y + 1,
                anchor="ne",
                text=linenum,
                fill=muted_fg,
                font=self._font,
            )
            next_index = self._text.index(f"{index}+1line")
            if next_index == index:
                break
            index = next_index


class WelcomePanel(ttk.Frame):
    """Branded DHCW welcome screen shown when no project is currently selected."""

    def __init__(
        self,
        parent: tk.Misc,
        on_new_project: Callable[[], None],
        on_quick_preset: Callable[[str], None],
        on_open_mock: Callable[[], None],
        on_open_help: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._card = ttk.Frame(self, padding=28)
        self._card.place(relx=0.5, rely=0.45, anchor="center")

        ttk.Label(self._card, text="ULTRA7", style="Section.TLabel").pack(anchor="w")
        ttk.Label(
            self._card,
            text="NHS Wales Integration Hub Endpoint Tester",
            font=("Rubik", 16, "bold"),
        ).pack(anchor="w", pady=(2, 4))
        ttk.Label(
            self._card,
            text="Compose, inspect, anonymise, and stream HL7 v2.x, FHIR R4/R4B, XML, and JSON messages.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(0, 18))

        primary_row = ttk.Frame(self._card)
        primary_row.pack(fill=tk.X, pady=(0, 14))
        ttk.Button(
            primary_row, text="+ Create New Project", style="Accent.TButton", command=on_new_project
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(primary_row, text="Mock Receiver…", command=on_open_mock).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(primary_row, text="Help Guide (F1)", command=on_open_help).pack(side=tk.LEFT)

        ttk.Separator(self._card, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(4, 12))
        ttk.Label(self._card, text="QUICK-START FLOWS", style="Section.TLabel").pack(anchor="w", pady=(0, 8))

        quick_row = ttk.Frame(self._card)
        quick_row.pack(fill=tk.X)
        quick_flows = (
            ("PHW → MPI (HL7)", "PHW → MPI (MLLP :2575)"),
            ("WPAS → PROMS (XML)", "WPAS → PROMS (REST :8084)"),
            ("Promptly FHIR (:8086)", "Promptly FHIR Mock (REST :8086)"),
            ("RISP → WRRS (REST)", "RISP → WRRS (REST :8085)"),
        )
        for label, preset_name in quick_flows:
            ttk.Button(
                quick_row,
                text=label,
                style="Subtle.TButton",
                command=lambda p=preset_name: on_quick_preset(p),  # type: ignore[misc]
            ).pack(side=tk.LEFT, padx=(0, 6))
