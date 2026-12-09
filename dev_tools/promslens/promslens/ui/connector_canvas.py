"""Centre canvas drawing live, scroll-aware Bézier connecting lines and acting as a draggable splitter."""
from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from typing import Callable, Literal

from promslens.models import MappingConfidence
from promslens.ui.themes import Theme, blend_colors, get_border_color, get_muted_fg

Visibility = Literal["visible", "above", "below"]


@dataclass(frozen=True)
class ConnectorLineSpec:
    """Geometry and style for a single connecting curve across the centre gutter."""

    left_y: float | None
    left_vis: Visibility
    right_y: float | None
    right_vis: Visibility
    confidence: MappingConfidence


class ConnectorCanvas(tk.Canvas):
    """Slim centre canvas between XML (left) and FHIR JSON (right) panes with drag-to-resize grip."""

    def __init__(
        self,
        parent: tk.Misc,
        theme: Theme,
        width: int = 46,
        on_drag_resize: Callable[[int], None] | None = None,
        on_double_click: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            width=width,
            bd=0,
            highlightthickness=0,
            bg=theme.bg,
            cursor="sb_h_double_arrow",
        )
        self._theme = theme
        self._specs: list[ConnectorLineSpec] = []
        self._on_drag_resize = on_drag_resize
        self._on_double_click = on_double_click
        self._hovering = False
        self._dragging = False

        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_motion)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Double-Button-1>", self._on_double)

    def _on_enter(self, _event: tk.Event[tk.Canvas]) -> None:
        self._hovering = True
        self.redraw()

    def _on_leave(self, _event: tk.Event[tk.Canvas]) -> None:
        self._hovering = False
        if not self._dragging:
            self.redraw()

    def _on_press(self, _event: tk.Event[tk.Canvas]) -> None:
        self._dragging = True
        self.redraw()

    def _on_motion(self, event: tk.Event[tk.Canvas]) -> None:
        if self._dragging and self._on_drag_resize is not None:
            self._on_drag_resize(event.x_root)

    def _on_release(self, _event: tk.Event[tk.Canvas]) -> None:
        self._dragging = False
        self.redraw()

    def _on_double(self, _event: tk.Event[tk.Canvas]) -> None:
        if self._on_double_click is not None:
            self._on_double_click()

    def apply_theme(self, theme: Theme) -> None:
        self._theme = theme
        self.configure(bg=theme.bg)
        self.redraw()

    def set_connectors(self, specs: list[ConnectorLineSpec]) -> None:
        self._specs = specs
        self.redraw()

    def clear(self) -> None:
        self._specs = []
        self.redraw()

    def _draw_grip(self, w: int, h: int) -> None:
        """Draw a tactile vertical grab bar with subtle contrast and centred grip dots."""
        cx = w / 2.0
        mid_y = h / 2.0
        active = self._hovering or self._dragging
        bar_half = 5.0
        bar_fill = (
            blend_colors(self._theme.bg, self._theme.accent, 0.28)
            if active
            else blend_colors(self._theme.bg, self._theme.fg, 0.08)
        )
        bar_outline = self._theme.accent if active else get_border_color(self._theme)
        dot_color = self._theme.accent if active else get_muted_fg(self._theme)

        self.create_rectangle(
            cx - bar_half,
            8,
            cx + bar_half,
            max(16, h - 8),
            fill=bar_fill,
            outline=bar_outline,
            width=1,
        )
        for dy in (-18, -9, 0, 9, 18):
            y = mid_y + dy
            self.create_oval(cx - 2, y - 2, cx + 2, y + 2, fill=dot_color, outline="")

    def redraw(self) -> None:
        self.delete("all")
        w = max(20, self.winfo_width())
        h = max(40, self.winfo_height())
        self._draw_grip(w, h)
        if not self._specs:
            return

        x0 = 3.0
        x3 = float(w - 3)
        cx1 = w * 0.42
        cx2 = w * 0.58

        for spec in self._specs:
            color = self._color_for(spec.confidence)
            dash = (5, 3) if spec.confidence == "inferred" else ()

            # Right-only (synthetic / transformer-generated)
            if spec.left_y is None and spec.right_y is not None:
                ry = spec.right_y
                self.create_line(x3 - 14, ry, x3, ry, fill=color, width=2, dash=(2, 2))
                self.create_oval(x3 - 5, ry - 4, x3 + 1, ry + 4, fill=color, outline="")
                continue

            # Left-only (unmapped XML tag)
            if spec.left_y is not None and spec.right_y is None:
                ly = spec.left_y
                self.create_line(x0, ly, x0 + 14, ly, fill=color, width=2, dash=(2, 2))
                self.create_oval(x0 - 1, ly - 4, x0 + 5, ly + 4, fill=color, outline="")
                continue

            if spec.left_y is None or spec.right_y is None:
                continue

            ly = spec.left_y
            ry = spec.right_y

            # Sample cubic Bézier into smooth polyline points
            pts: list[float] = []
            steps = 20
            for i in range(steps + 1):
                t = i / steps
                mt = 1.0 - t
                x = (mt**3) * x0 + 3 * (mt**2) * t * cx1 + 3 * mt * (t**2) * cx2 + (t**3) * x3
                y = (mt**3) * ly + 3 * (mt**2) * t * ly + 3 * mt * (t**2) * ry + (t**3) * ry
                pts.extend((x, y))

            self.create_line(*pts, fill=color, width=2.4, dash=dash, capstyle=tk.ROUND)

            # Left endpoint dot or off-screen chevron
            if spec.left_vis == "visible":
                self.create_oval(x0 - 3, ly - 4, x0 + 5, ly + 4, fill=color, outline="")
            else:
                arrow = "▲" if spec.left_vis == "above" else "▼"
                self.create_text(x0 + 6, ly, text=arrow, fill=color, font=("Segoe UI", 8, "bold"))

            # Right endpoint dot or off-screen chevron
            if spec.right_vis == "visible":
                self.create_oval(x3 - 5, ry - 4, x3 + 3, ry + 4, fill=color, outline="")
            else:
                arrow = "▲" if spec.right_vis == "above" else "▼"
                self.create_text(x3 - 6, ry, text=arrow, fill=color, font=("Segoe UI", 8, "bold"))

    def _color_for(self, confidence: MappingConfidence) -> str:
        if confidence == "exact":
            return self._theme.connector_exact
        if confidence == "inferred":
            return self._theme.connector_inferred
        if confidence == "mismatch":
            return self._theme.connector_mismatch
        return get_muted_fg(self._theme)
