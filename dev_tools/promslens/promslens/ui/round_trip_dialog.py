"""Modal dialog displaying Round-Trip Verify results and colour-coded unified diff."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from promslens.models import RoundTripResult
from promslens.ui.rounded_button import RoundedButton
from promslens.ui.themes import Theme, blend_colors, get_border_color, is_dark_theme
from promslens.ui.window_utils import center_on_monitor


class RoundTripDialog(tk.Toplevel):
    """Shows whether reconstructed XML reproduces the pasted FHIR Bundle via xml_fhir_proms_transformer."""

    def __init__(
        self,
        parent: tk.Misc,
        result: RoundTripResult,
        theme: Theme,
        ui_font: tuple[str, int],
        code_font: tuple[str, int],
    ) -> None:
        super().__init__(parent)
        self.title("PromsLens — Round-Trip Verify")
        center_on_monitor(self, parent, 860, 560)
        self.transient(parent)  # type: ignore[call-overload]
        self.configure(bg=theme.bg)
        self._result = result

        body = ttk.Frame(self, padding=14)
        body.pack(fill=tk.BOTH, expand=True)

        # Status banner
        if result.error:
            banner_bg = "#D93025"
            banner_fg = "#FFFFFF"
            status_text = f"Verification Error: {result.error}"
        elif result.matches:
            banner_bg = "#1E7E34"
            banner_fg = "#FFFFFF"
            status_text = "100% Match — Reconstructed XML reproduces the pasted FHIR Bundle (UUIDs normalised)."
        else:
            banner_bg = "#D99B00"
            banner_fg = "#1B294A"
            status_text = "Differences Found — Review the UUID-normalised unified diff below."

        banner = tk.Label(
            body,
            text=status_text,
            bg=banner_bg,
            fg=banner_fg,
            font=(ui_font[0], ui_font[1], "bold"),
            padx=12,
            pady=8,
            anchor="w",
            wraplength=800,
        )
        banner.pack(fill=tk.X, pady=(0, 10))

        # Diff viewer
        text_frame = ttk.Frame(body)
        text_frame.pack(fill=tk.BOTH, expand=True)
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(0, weight=1)

        border = get_border_color(theme)
        diff_text = tk.Text(
            text_frame,
            wrap="none",
            font=code_font,
            bd=0,
            padx=10,
            pady=8,
            highlightthickness=1,
            bg=theme.pane_bg,
            fg=theme.pane_fg,
            highlightbackground=border,
            highlightcolor=theme.accent,
        )
        vscroll = ttk.Scrollbar(text_frame, orient=tk.VERTICAL, command=diff_text.yview)
        hscroll = ttk.Scrollbar(text_frame, orient=tk.HORIZONTAL, command=diff_text.xview)
        diff_text.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)
        diff_text.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll.grid(row=1, column=0, sticky="ew")

        dark = is_dark_theme(theme)
        add_bg = blend_colors(theme.pane_bg, "#2EA043", 0.25 if dark else 0.18)
        del_bg = blend_colors(theme.pane_bg, "#D93025", 0.28 if dark else 0.16)
        diff_text.tag_configure("add", background=add_bg)
        diff_text.tag_configure("del", background=del_bg)
        diff_text.tag_configure("hdr", foreground=theme.accent, font=(code_font[0], code_font[1], "bold"))

        if result.error:
            diff_text.insert(tk.END, result.error)
        elif result.matches:
            diff_text.insert(
                tk.END,
                "No differences detected!\n\n"
                "Both bundles are identical after normalising random UUIDs.\n\n"
                "--- Normalised FHIR Bundle ---\n",
                ("hdr",),
            )
            diff_text.insert(tk.END, result.actual_json)
        else:
            for line in result.diff_lines:
                if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
                    diff_text.insert(tk.END, line + "\n", ("hdr",))
                elif line.startswith("+"):
                    diff_text.insert(tk.END, line + "\n", ("add",))
                elif line.startswith("-"):
                    diff_text.insert(tk.END, line + "\n", ("del",))
                else:
                    diff_text.insert(tk.END, line + "\n")

        diff_text.configure(state="disabled")

        # Footer buttons
        footer = ttk.Frame(body)
        footer.pack(fill=tk.X, pady=(10, 0))
        if result.diff_lines:
            RoundedButton(footer, text="Copy Diff", command=self._copy_diff, theme=theme, font=ui_font, radius=9).pack(
                side=tk.LEFT
            )
        RoundedButton(footer, text="Close", command=self.destroy, theme=theme, font=ui_font, radius=9).pack(
            side=tk.RIGHT
        )

        self.bind("<Escape>", lambda _e: self.destroy())
        self.grab_set()

    def _copy_diff(self) -> None:
        self.clipboard_clear()
        self.clipboard_append("\n".join(self._result.diff_lines))
