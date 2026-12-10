"""Reusable rounded-corner button widget for Tkinter using smooth Canvas geometry."""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Optional

from promslens.ui.themes import Theme, blend_colors, get_border_color, is_dark_theme
from promslens.ui.window_utils import monitor_work_area


class WidgetTooltip:
    """Theme-aware hover tooltip with a short delay and screen-edge clamping."""

    def __init__(
        self,
        widget: tk.Misc,
        text: str,
        theme: Theme,
        font: tuple[str, int] | tuple[str, int, str] = ("Segoe UI", 9),
        delay_ms: int = 400,
    ) -> None:
        self._widget = widget
        self._text = text
        self._theme = theme
        self._font = font
        self._delay_ms = delay_ms
        self._after_id: Optional[str] = None
        self._tip_win: Optional[tk.Toplevel] = None

        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def update_theme(
        self,
        theme: Theme,
        font: tuple[str, int] | tuple[str, int, str] | None = None,
    ) -> None:
        self._theme = theme
        if font is not None:
            self._font = font

    def _schedule(self, _event: tk.Event[tk.Misc]) -> None:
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
        if self._tip_win is not None or not self._widget.winfo_exists():
            return
        t = self._theme
        dark = is_dark_theme(t)
        tip_bg = blend_colors(t.pane_bg, t.fg, 0.10 if dark else 0.04)
        border = t.accent if dark else get_border_color(t)

        win = tk.Toplevel(self._widget)
        win.wm_overrideredirect(True)
        win.configure(bg=border)
        lbl = tk.Label(
            win,
            text=self._text,
            bg=tip_bg,
            fg=t.fg,
            font=self._font,
            padx=9,
            pady=4,
            justify="left",
        )
        lbl.pack(padx=1, pady=1)

        win.update_idletasks()
        tip_w = win.winfo_reqwidth()
        tip_h = win.winfo_reqheight()
        # Clamp to the monitor the app is on: winfo_screenwidth() is the primary monitor only, which
        # pushed tooltips onto the wrong screen when PromsLens ran on a secondary monitor.
        left, top, right, bottom = monitor_work_area(self._widget)
        x = self._widget.winfo_rootx() + (self._widget.winfo_width() - tip_w) // 2
        x = max(left + 6, min(x, right - tip_w - 8))
        y = self._widget.winfo_rooty() + self._widget.winfo_height() + 6
        if y + tip_h > bottom:
            y = max(top, self._widget.winfo_rooty() - tip_h - 6)
        win.wm_geometry(f"+{x}+{y}")
        self._tip_win = win

    def _hide(self, _event: Optional[tk.Event[tk.Misc]] = None) -> None:
        self._cancel()
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except tk.TclError:
                pass
            self._tip_win = None


def _rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
    """Return polygon vertices for a smooth rounded rectangle (`smooth=True`)."""
    r = min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0)
    return [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]


class RoundedButton(tk.Canvas):
    """Canvas-backed button with rounded corners, hover/press states, and theme awareness."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        theme: Theme,
        font: tuple[str, int] | tuple[str, int, str] = ("Segoe UI", 10),
        accent: bool = False,
        radius: int = 9,
        pad_x: int = 12,
        pad_y: int = 5,
        parent_bg: str | None = None,
        tooltip: str | None = None,
        selectable: bool = False,
    ) -> None:
        self._selectable = selectable
        self._selected = False
        self._text = text
        self._command = command
        self._theme = theme
        self._font = font
        self._accent = accent
        self._radius = radius
        self._pad_x = pad_x
        self._pad_y = pad_y
        self._parent_bg = parent_bg or theme.bg
        self._hover = False
        self._pressed = False
        self._tooltip: Optional[WidgetTooltip] = None

        super().__init__(
            parent,
            bd=0,
            highlightthickness=0,
            bg=self._parent_bg,
            cursor="hand2",
        )
        self._resize_to_text()
        self._redraw()

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

        if tooltip:
            tip_font = (font[0], max(8, font[1] - 1))
            self._tooltip = WidgetTooltip(self, tooltip, theme=theme, font=tip_font)

    def set_text(self, text: str) -> None:
        self._text = text
        self._resize_to_text()
        self._redraw()

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self._redraw()

    def _bold_font(self) -> tuple[str, int, str]:
        return (self._font[0], self._font[1], "bold")

    def _current_font(self) -> tuple[str, int] | tuple[str, int, str]:
        return self._bold_font() if self._selected else self._font

    def apply_theme(
        self,
        theme: Theme,
        font: tuple[str, int] | tuple[str, int, str] | None = None,
        parent_bg: str | None = None,
    ) -> None:
        self._theme = theme
        if font is not None:
            self._font = font
        self._parent_bg = parent_bg if parent_bg is not None else theme.bg
        self.configure(bg=self._parent_bg)
        if self._tooltip is not None:
            tip_font = (self._font[0], max(8, self._font[1] - 1))
            self._tooltip.update_theme(theme, font=tip_font)
        self._resize_to_text()
        self._redraw()

    def _resize_to_text(self) -> None:
        # Selectable chips reserve bold width so toggling selection never shifts neighbours.
        f = tkfont.Font(font=self._bold_font() if self._selectable else self._font)
        tw = f.measure(self._text)
        th = f.metrics("linespace")
        w = max(28, tw + self._pad_x * 2)
        h = max(24, th + self._pad_y * 2)
        self.configure(width=w, height=h)

    def _colors(self) -> tuple[str, str, str]:
        t = self._theme
        dark = is_dark_theme(t)
        if self._accent:
            base = t.accent
            if self._pressed:
                fill = blend_colors(base, "#000000", 0.20)
            elif self._hover:
                fill = blend_colors(base, "#FFFFFF", 0.14)
            else:
                fill = base
            fg = "#000000" if base.upper() == "#FFFF00" else "#FFFFFF"
            return fill, fill, fg

        base = blend_colors(t.bg, t.fg, 0.10 if dark else 0.06)
        if self._selected:
            fill = blend_colors(t.bg, t.accent, 0.30 if self._hover or self._pressed else 0.20)
            return fill, t.accent, t.fg
        if self._pressed:
            fill = blend_colors(t.bg, t.accent, 0.35)
        elif self._hover:
            fill = blend_colors(t.bg, t.accent, 0.22)
        else:
            fill = base
        outline = t.accent if self._hover else get_border_color(t)
        return fill, outline, t.fg

    def _redraw(self) -> None:
        self.delete("all")
        w = int(self.cget("width"))
        h = int(self.cget("height"))
        fill, outline, fg = self._colors()
        bw = 2 if self._selected else 1
        pts = _rounded_rect_points(bw, bw, w - bw, h - bw, float(self._radius))
        self.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=bw)
        self.create_text(w / 2.0, h / 2.0, text=self._text, fill=fg, font=self._current_font())

    def _on_enter(self, _event: tk.Event[tk.Canvas]) -> None:
        self._hover = True
        self._redraw()

    def _on_leave(self, _event: tk.Event[tk.Canvas]) -> None:
        self._hover = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _event: tk.Event[tk.Canvas]) -> None:
        self._pressed = True
        self._redraw()

    def _on_release(self, event: tk.Event[tk.Canvas]) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._redraw()
        if was_pressed and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            self._command()


class RoundedBadge(tk.Canvas):
    """Non-interactive pill/badge with smooth rounded corners."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        fill: str,
        fg: str,
        parent_bg: str,
        font: tuple[str, int] | tuple[str, int, str] = ("Segoe UI", 9, "bold"),
        radius: int = 9,
        pad_x: int = 10,
        pad_y: int = 3,
    ) -> None:
        self._text = text
        self._fill = fill
        self._fg = fg
        self._parent_bg = parent_bg
        self._font = font
        self._radius = radius
        self._pad_x = pad_x
        self._pad_y = pad_y

        super().__init__(parent, bd=0, highlightthickness=0, bg=self._parent_bg)
        self._resize_to_text()
        self._redraw()

    def set_badge(
        self,
        text: str | None = None,
        fill: str | None = None,
        fg: str | None = None,
        font: tuple[str, int] | tuple[str, int, str] | None = None,
        parent_bg: str | None = None,
    ) -> None:
        if text is not None:
            self._text = text
        if fill is not None:
            self._fill = fill
        if fg is not None:
            self._fg = fg
        if font is not None:
            self._font = font
        if parent_bg is not None:
            self._parent_bg = parent_bg
            self.configure(bg=self._parent_bg)
        self._resize_to_text()
        self._redraw()

    def _resize_to_text(self) -> None:
        f = tkfont.Font(font=self._font)
        tw = f.measure(self._text)
        th = f.metrics("linespace")
        w = max(28, tw + self._pad_x * 2)
        h = max(20, th + self._pad_y * 2)
        self.configure(width=w, height=h)

    def _redraw(self) -> None:
        self.delete("all")
        w = int(self.cget("width"))
        h = int(self.cget("height"))
        pts = _rounded_rect_points(1, 1, w - 1, h - 1, float(self._radius))
        self.create_polygon(pts, smooth=True, fill=self._fill, outline=self._fill, width=1)
        self.create_text(w / 2.0, h / 2.0, text=self._text, fill=self._fg, font=self._font)

