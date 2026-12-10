"""Searchable, theme-aware built-in Help Guide dialog for PromsLens."""
from __future__ import annotations

import re
import tkinter as tk
from tkinter import ttk

from promslens.help_content import HelpTopic, build_help_topics, search_help_topics
from promslens.ui.rounded_button import RoundedButton
from promslens.ui.themes import (
    DEFAULT_THEME_NAME,
    Theme,
    blend_colors,
    get_border_color,
    get_theme,
    is_dark_theme,
)
from promslens.ui.window_utils import center_on_monitor

_INLINE_TOKEN_RE = re.compile(r"(`[^`]+`|\*\*[^*]+\*\*)")


class HelpDialog(tk.Toplevel):
    """Non-modal searchable Help Guide window."""

    def __init__(
        self,
        parent: tk.Misc,
        theme: Theme | None = None,
        ui_font: str = "Rubik",
        code_font: str = "Consolas",
        initial_topic_id: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("PromsLens — Help Guide")
        center_on_monitor(self, parent, 920, 620)
        self._theme = theme or get_theme(DEFAULT_THEME_NAME)
        self._ui_font = ui_font
        self._code_font = code_font
        self.configure(bg=self._theme.bg)

        self._all_topics: tuple[HelpTopic, ...] = build_help_topics()
        self._visible_topics: list[HelpTopic] = list(self._all_topics)

        # Header
        header = ttk.Frame(self)
        header.pack(fill=tk.X, padx=14, pady=(12, 8))
        ttk.Label(header, text="PromsLens Help Guide", font=(ui_font, 14, "bold")).pack(side=tk.LEFT)
        RoundedButton(header, text="Close", command=self.destroy, theme=self._theme, font=(ui_font, 10), radius=9).pack(
            side=tk.RIGHT
        )
        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=14, pady=(0, 8))

        # Split layout
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 14))

        left = ttk.Frame(paned)
        paned.add(left, weight=0)

        search_row = ttk.Frame(left)
        search_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(search_row, text="Search").pack(side=tk.LEFT, padx=(0, 6))
        self._search_var = tk.StringVar(value="")
        search_entry = ttk.Entry(search_row, textvariable=self._search_var, width=22)
        search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        search_entry.bind("<KeyRelease>", lambda _e: self._apply_search())
        RoundedButton(
            search_row, text="×", command=self._clear_search, theme=self._theme, font=(ui_font, 10), radius=8,
            pad_x=7, pad_y=2,
        ).pack(side=tk.LEFT, padx=(4, 0))

        border = get_border_color(self._theme)
        list_frame = ttk.Frame(left)
        list_frame.pack(fill=tk.BOTH, expand=True)
        self._listbox = tk.Listbox(
            list_frame,
            width=30,
            exportselection=False,
            font=(ui_font, 10),
            activestyle="none",
            bd=0,
            highlightthickness=1,
            bg=self._theme.pane_bg,
            fg=self._theme.pane_fg,
            selectbackground=self._theme.select_bg,
            selectforeground=self._theme.select_fg,
            highlightbackground=border,
            highlightcolor=self._theme.accent,
        )
        list_scroll = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self._listbox.yview)
        self._listbox.configure(yscrollcommand=list_scroll.set)
        self._listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        list_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._listbox.bind("<<ListboxSelect>>", self._on_topic_select)

        right = ttk.Frame(paned)
        paned.add(right, weight=1)
        right_inner = ttk.Frame(right)
        right_inner.pack(fill=tk.BOTH, expand=True, padx=(10, 0))
        right_inner.rowconfigure(0, weight=1)
        right_inner.columnconfigure(0, weight=1)

        self._reader = tk.Text(
            right_inner,
            wrap="word",
            font=(ui_font, 10),
            bd=0,
            padx=18,
            pady=14,
            spacing1=2,
            spacing3=4,
            highlightthickness=1,
            bg=self._theme.pane_bg,
            fg=self._theme.pane_fg,
            selectbackground=self._theme.select_bg,
            selectforeground=self._theme.select_fg,
            highlightbackground=border,
            highlightcolor=self._theme.accent,
        )
        reader_scroll = ttk.Scrollbar(right_inner, orient=tk.VERTICAL, command=self._reader.yview)
        self._reader.configure(yscrollcommand=reader_scroll.set)
        self._reader.grid(row=0, column=0, sticky="nsew")
        reader_scroll.grid(row=0, column=1, sticky="ns")

        code_bg = blend_colors(self._theme.pane_bg, self._theme.fg, 0.12 if is_dark_theme(self._theme) else 0.06)
        self._reader.tag_configure("heading", font=(ui_font, 12, "bold"), foreground=self._theme.accent)
        self._reader.tag_configure("bold", font=(ui_font, 10, "bold"))
        self._reader.tag_configure(
            "code", font=(code_font, 10), background=code_bg, foreground=self._theme.syntax_keyword
        )

        self._populate_list(initial_topic_id)
        self.bind("<Escape>", lambda _e: self.destroy())

    def _populate_list(self, select_id: str | None = None) -> None:
        self._listbox.delete(0, tk.END)
        select_idx = 0
        for idx, topic in enumerate(self._visible_topics):
            self._listbox.insert(tk.END, topic.title)
            if select_id and topic.topic_id == select_id:
                select_idx = idx
        if self._visible_topics:
            self._listbox.selection_set(select_idx)
            self._render_topic(self._visible_topics[select_idx])
        else:
            self._reader.configure(state="normal")
            self._reader.delete("1.0", tk.END)
            self._reader.insert(tk.END, "No matching help topics found.")
            self._reader.configure(state="disabled")

    def _apply_search(self) -> None:
        self._visible_topics = search_help_topics(self._all_topics, self._search_var.get())
        self._populate_list()

    def _clear_search(self) -> None:
        self._search_var.set("")
        self._apply_search()

    def _on_topic_select(self, _event: tk.Event[tk.Listbox]) -> None:
        sel = self._listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self._visible_topics):
            self._render_topic(self._visible_topics[idx])

    def _render_topic(self, topic: HelpTopic) -> None:
        self._reader.configure(state="normal")
        self._reader.delete("1.0", tk.END)
        self._reader.insert(tk.END, f"{topic.title}\n\n", ("heading",))

        for line in topic.body.strip().splitlines():
            pos = 0
            for match in _INLINE_TOKEN_RE.finditer(line):
                if match.start() > pos:
                    self._reader.insert(tk.END, line[pos : match.start()])
                token = match.group(0)
                if token.startswith("`"):
                    self._reader.insert(tk.END, token[1:-1], ("code",))
                elif token.startswith("**"):
                    self._reader.insert(tk.END, token[2:-2], ("bold",))
                pos = match.end()
            if pos < len(line):
                self._reader.insert(tk.END, line[pos:])
            self._reader.insert(tk.END, "\n")

        self._reader.configure(state="disabled")
