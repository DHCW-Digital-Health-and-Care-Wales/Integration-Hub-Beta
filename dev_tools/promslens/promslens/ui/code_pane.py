"""Line-numbered, syntax-highlighted XML/JSON code pane with hover/click span detection."""
from __future__ import annotations

import re
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Literal, Optional

from promslens.models import LineSpan, MappingConfidence
from promslens.ui.rounded_button import RoundedButton, WidgetTooltip
from promslens.ui.themes import (
    Theme,
    blend_colors,
    get_border_color,
    get_highlight_bg,
    get_muted_fg,
    is_dark_theme,
)

PaneFormat = Literal["xml", "json"]

_JSON_KEY_RE = re.compile(r'"(?:\\.|[^"\\])*"(?=\s*:)')
_JSON_STR_RE = re.compile(r'"(?:\\.|[^"\\])*"(?!\s*:)')
_JSON_LIT_RE = re.compile(r"\b(?:true|false|null|-?\d+(?:\.\d+)?)\b")
_JSON_PUNCT_RE = re.compile(r"[{}\[\]:,]")

_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_XML_DECL_RE = re.compile(r"<\?.*?\?>")
_XML_TAG_RE = re.compile(r"</?[\w:.-]+(?:\s+[^>]*)?/?>")
_XML_VALUE_RE = re.compile(r"(?<=>)([^<\n]+)(?=<)")

_URN_UUID_RE = re.compile(r"urn:uuid:[0-9a-fA-F-]+")

# Windows icon fonts (Fluent on Windows 11, MDL2 on Windows 10) share these code points.
_ICON_FONT_CANDIDATES = ("Segoe Fluent Icons", "Segoe MDL2 Assets")
_ICON_GLYPHS = {"paste": "\uE77F", "copy": "\uE8C8", "open": "\uE8E5"}
_ICON_FALLBACKS = {"paste": "📋", "copy": "⧉", "open": "📂"}
_icon_family_cache: list[Optional[str]] = []


def _icon_font_family(widget: tk.Misc) -> Optional[str]:
    """Return the first installed Windows icon font, or None (looked up once per process)."""
    if not _icon_family_cache:
        installed = set(tkfont.families(widget))
        _icon_family_cache.append(next((f for f in _ICON_FONT_CANDIDATES if f in installed), None))
    return _icon_family_cache[0]


class CodePane(ttk.Frame):
    """Scrollable, line-numbered XML or JSON text pane with interactive line highlighting."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        fmt: PaneFormat,
        theme: Theme,
        ui_font: tuple[str, int],
        code_font: tuple[str, int],
        readonly: bool = False,
        show_line_numbers: bool = True,
        word_wrap: bool = False,
        on_hover_line: Callable[[Optional[int]], None] | None = None,
        on_click_line: Callable[[int], None] | None = None,
        on_scroll: Callable[[], None] | None = None,
        on_hover_uuid: Callable[[Optional[str], int, int], None] | None = None,
        on_content_modified: Callable[[], None] | None = None,
        on_content_cleared: Callable[[], None] | None = None,
        on_user_edit: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._fmt = fmt
        self._theme = theme
        self._ui_font = ui_font
        self._code_font = code_font
        self._readonly = readonly
        self._show_line_numbers = show_line_numbers
        self._word_wrap = word_wrap

        self._on_hover_line = on_hover_line
        self._on_click_line = on_click_line
        self._on_scroll = on_scroll
        self._on_hover_uuid = on_hover_uuid
        self._on_content_modified = on_content_modified
        self._on_content_cleared = on_content_cleared
        self._on_user_edit = on_user_edit
        self._last_content = ""
        self._was_empty = True

        self._last_hover_line: Optional[int] = None
        self._emphasised = False
        self._last_hover_uuid: Optional[str] = None
        self._suppress_modify = False
        self._search_matches: list[tuple[str, str]] = []
        self._search_idx = -1

        # Header bar
        self._header = ttk.Frame(self)
        self._header.pack(fill=tk.X, pady=(0, 4))
        self._title_label = ttk.Label(self._header, text=title, font=(ui_font[0], ui_font[1], "bold"))
        self._title_label.pack(side=tk.LEFT)
        # Icon actions sit at the far right of the header, with the subtitle just to their left.
        self._actions_frame = ttk.Frame(self._header)
        self._actions_frame.pack(side=tk.RIGHT, padx=(8, 0))
        self._header_actions: list[tuple[RoundedButton, WidgetTooltip]] = []
        self._hidden_actions: set[RoundedButton] = set()
        self._subtitle_label = ttk.Label(self._header, text="")
        self._subtitle_label.pack(side=tk.RIGHT)

        # Text + Gutter + Scrollbars container
        container = ttk.Frame(self)
        container.pack(fill=tk.BOTH, expand=True)
        container.rowconfigure(0, weight=1)
        container.columnconfigure(1, weight=1)

        border = get_border_color(theme)

        self._gutter = tk.Canvas(
            container,
            width=26,
            bd=0,
            highlightthickness=0,
            bg=theme.bg,
        )
        if show_line_numbers:
            self._gutter.grid(row=0, column=0, sticky="ns")

        self.text = tk.Text(
            container,
            width=1,
            height=1,
            wrap="word" if word_wrap else "none",
            font=code_font,
            bd=0,
            padx=8,
            pady=6,
            undo=True,
            highlightthickness=1,
            bg=theme.pane_bg,
            fg=theme.pane_fg,
            insertbackground=theme.pane_fg,
            selectbackground=theme.select_bg,
            selectforeground=theme.select_fg,
            highlightbackground=border,
            highlightcolor=theme.accent,
        )
        self.text.grid(row=0, column=1, sticky="nsew")

        self._vscroll = ttk.Scrollbar(container, orient=tk.VERTICAL, command=self._on_vscroll)
        self._vscroll.grid(row=0, column=2, sticky="ns")
        self._vscroll.grid_remove()
        self._vscroll_visible = False

        self._hscroll = ttk.Scrollbar(container, orient=tk.HORIZONTAL, command=self.text.xview)
        self._hscroll.grid(row=1, column=1, sticky="ew")
        self._hscroll.grid_remove()
        self._hscroll_visible = False

        self.text.configure(yscrollcommand=self._on_text_yscroll, xscrollcommand=self._on_text_xscroll)

        self._configure_tags()

        # Bind interactive events
        self.text.bind("<Motion>", self._handle_motion)
        self.text.bind("<Leave>", self._handle_leave)
        self.text.bind("<Button-1>", self._handle_click)
        self.text.bind("<Configure>", lambda _e: self._after_scroll())
        self.text.bind("<KeyRelease>", self._handle_key_release)
        self.text.bind("<<Paste>>", self._handle_paste)
        self.text.bind("<<Cut>>", lambda _e: self.after(10, self._check_cleared))
        self.text.bind("<<Paste>>", lambda _e: self.after(70, self._check_cleared), add="+")
        self.text.bind("<Button-3>", self._show_context_menu)
        self.text.bind("<Shift-F10>", self._show_context_menu)
        self.text.bind("<App>", self._show_context_menu)
        self._context_menu = tk.Menu(self.text, tearoff=0)

        if readonly:
            self.text.configure(state="disabled")

    def set_subtitle(self, text: str) -> None:
        self._subtitle_label.configure(text=text)

    def _icon_font(self) -> tuple[str, int]:
        return (_icon_font_family(self) or self._ui_font[0], self._ui_font[1])

    def add_header_action(
        self, icon: Literal["paste", "copy", "open"], command: Callable[[], None], tooltip: str
    ) -> RoundedButton:
        """Add an icon-only button to the right of the pane header."""
        has_icon_font = _icon_font_family(self) is not None
        btn = RoundedButton(
            self._actions_frame,
            text=_ICON_GLYPHS[icon] if has_icon_font else _ICON_FALLBACKS[icon],
            command=command,
            theme=self._theme,
            font=self._icon_font(),
            radius=8,
            pad_x=6,
            pad_y=4,
        )
        # Own tooltip so its text uses the UI font, not the icon font.
        tip = WidgetTooltip(btn, tooltip, self._theme, (self._ui_font[0], max(8, self._ui_font[1] - 1)))
        self._header_actions.append((btn, tip))
        self._repack_header_actions()
        return btn

    def set_header_action_visible(self, btn: RoundedButton, visible: bool) -> None:
        if visible:
            self._hidden_actions.discard(btn)
        else:
            self._hidden_actions.add(btn)
        self._repack_header_actions()

    def _repack_header_actions(self) -> None:
        for btn, _tip in self._header_actions:
            btn.pack_forget()
        for btn, _tip in self._header_actions:
            if btn not in self._hidden_actions:
                btn.pack(side=tk.LEFT, padx=(4, 0))

    def set_readonly(self, readonly: bool) -> None:
        self._readonly = readonly
        self.text.configure(state="disabled" if readonly else "normal")

    def set_emphasis(self, emphasised: bool) -> None:
        """Mark this pane as the input side with a thick accent border (kept regardless of focus)."""
        self._emphasised = emphasised
        self._apply_border()

    def _apply_border(self) -> None:
        if self._emphasised:
            self.text.configure(
                highlightthickness=3, highlightbackground=self._theme.accent, highlightcolor=self._theme.accent
            )
        else:
            self.text.configure(
                highlightthickness=1,
                highlightbackground=get_border_color(self._theme),
                highlightcolor=self._theme.accent,
            )

    def get_text(self) -> str:
        return self.text.get("1.0", "end-1c")

    def set_text(self, content: str) -> None:
        self._suppress_modify = True
        self.text.configure(state="normal")
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", content)
        self._apply_syntax_highlighting(content)
        self.text.configure(state="disabled" if self._readonly else "normal")
        self._suppress_modify = False
        self._last_content = self.get_text()
        self._was_empty = not content.strip()
        self._redraw_gutter()

    def apply_appearance(
        self,
        theme: Theme,
        ui_font: tuple[str, int],
        code_font: tuple[str, int],
        show_line_numbers: bool,
        word_wrap: bool,
    ) -> None:
        self._theme = theme
        self._ui_font = ui_font
        self._code_font = code_font
        self._show_line_numbers = show_line_numbers
        self._word_wrap = word_wrap

        border = get_border_color(theme)
        self._title_label.configure(font=(ui_font[0], ui_font[1], "bold"))
        self.text.configure(
            font=code_font,
            wrap="word" if word_wrap else "none",
            bg=theme.pane_bg,
            fg=theme.pane_fg,
            insertbackground=theme.pane_fg,
            selectbackground=theme.select_bg,
            selectforeground=theme.select_fg,
            highlightbackground=border,
            highlightcolor=theme.accent,
        )
        self._gutter.configure(bg=theme.bg)
        self._apply_border()
        tip_font = (ui_font[0], max(8, ui_font[1] - 1))
        for btn, tip in self._header_actions:
            btn.apply_theme(theme, font=self._icon_font(), parent_bg=theme.bg)
            tip.update_theme(theme, font=tip_font)
        if show_line_numbers:
            self._gutter.grid(row=0, column=0, sticky="ns")
        else:
            self._gutter.grid_remove()

        self._configure_tags()
        self._apply_syntax_highlighting(self.get_text())
        self._redraw_gutter()

    def _configure_tags(self) -> None:
        t = self._theme
        hl = get_highlight_bg(t)
        dark = is_dark_theme(t)
        inferred_bg = blend_colors(t.pane_bg, t.connector_inferred, 0.24 if dark else 0.18)
        mismatch_bg = blend_colors(t.pane_bg, t.connector_mismatch, 0.28 if dark else 0.18)
        synthetic_bg = blend_colors(t.pane_bg, t.fg, 0.14 if dark else 0.08)
        find_bg = blend_colors(t.pane_bg, "#F8CA4D", 0.45 if dark else 0.55)

        self.text.tag_configure("syn_keyword", foreground=t.syntax_keyword)
        self.text.tag_configure("syn_string", foreground=t.syntax_string)
        self.text.tag_configure("syn_accent", foreground=t.syntax_accent)
        self.text.tag_configure("syn_punct", foreground=t.syntax_punct)
        self.text.tag_configure("syn_comment", foreground=get_muted_fg(t))

        self.text.tag_configure("hl_exact", background=hl)
        self.text.tag_configure("hl_inferred", background=inferred_bg)
        self.text.tag_configure("hl_mismatch", background=mismatch_bg)
        self.text.tag_configure("hl_synthetic", background=synthetic_bg)
        self.text.tag_configure("hl_unmapped", background=synthetic_bg)
        self.text.tag_configure("find_match", background=find_bg)
        # Faint tint for the whole resource/bundle entry around the active field.
        self.text.tag_configure("hl_block", background=blend_colors(t.pane_bg, t.accent, 0.11 if dark else 0.07))

        # Ensure highlight tags sit behind selection but stay visible
        for tag in ("hl_exact", "hl_inferred", "hl_mismatch", "hl_synthetic", "hl_unmapped"):
            self.text.tag_lower(tag)
        # Block tint lowest of all so field highlights draw on top of it.
        self.text.tag_lower("hl_block")

    def _apply_syntax_highlighting(self, content: str) -> None:
        for tag in ("syn_keyword", "syn_string", "syn_accent", "syn_punct", "syn_comment"):
            self.text.tag_remove(tag, "1.0", tk.END)
        if not content:
            return

        if self._fmt == "json":
            self._tag_regex(_JSON_PUNCT_RE, content, "syn_punct")
            self._tag_regex(_JSON_LIT_RE, content, "syn_accent")
            self._tag_regex(_JSON_STR_RE, content, "syn_string")
            self._tag_regex(_JSON_KEY_RE, content, "syn_keyword")
        else:
            self._tag_regex(_XML_VALUE_RE, content, "syn_string")
            self._tag_regex(_XML_TAG_RE, content, "syn_keyword")
            self._tag_regex(_XML_DECL_RE, content, "syn_accent")
            self._tag_regex(_XML_COMMENT_RE, content, "syn_comment")

    def _tag_regex(self, pattern: re.Pattern[str], content: str, tag: str) -> None:
        for match in pattern.finditer(content):
            start = f"1.0+{match.start()}c"
            end = f"1.0+{match.end()}c"
            self.text.tag_add(tag, start, end)

    def highlight_spans(self, spans: list[tuple[LineSpan, MappingConfidence]]) -> None:
        self.clear_highlight()
        for span, confidence in spans:
            tag = f"hl_{confidence}"
            self.text.tag_add(tag, f"{span.start_line}.0", f"{span.end_line + 1}.0")

    def clear_highlight(self) -> None:
        for tag in ("hl_exact", "hl_inferred", "hl_mismatch", "hl_synthetic", "hl_unmapped"):
            self.text.tag_remove(tag, "1.0", tk.END)

    def highlight_blocks(self, spans: list[LineSpan]) -> None:
        """Lightly tint whole blocks (e.g. bundle entries); pass [] to clear."""
        self.text.tag_remove("hl_block", "1.0", tk.END)
        for span in spans:
            self.text.tag_add("hl_block", f"{span.start_line}.0", f"{span.end_line + 1}.0")

    def scroll_to_span(self, span: LineSpan) -> None:
        """Scroll so `span.start_line` sits comfortably in view."""
        self.text.see(f"{max(1, span.start_line - 2)}.0")
        self.text.see(f"{span.end_line + 2}.0")
        self.text.see(f"{span.start_line}.0")
        self._after_scroll()

    def span_y_in_root(
        self, span: LineSpan, reference_widget: tk.Misc
    ) -> tuple[float, Literal["visible", "above", "below"]]:
        """Compute the vertical pixel centre of `span` relative to `reference_widget`."""
        text_top_y = self.text.winfo_rooty() - reference_widget.winfo_rooty()
        text_height = max(1, self.text.winfo_height())

        # Check visible lines
        mid_line = int(round(span.mid_line))
        info = self.text.dlineinfo(f"{mid_line}.0")
        if info is None:
            # Try start_line or end_line
            info = self.text.dlineinfo(f"{span.start_line}.0") or self.text.dlineinfo(f"{span.end_line}.0")
        if info is not None:
            _x, y, _w, h, _base = info
            return text_top_y + y + (h / 2.0), "visible"

        # Determine whether span is above or below current viewport
        first_visible = int(self.text.index("@0,0").split(".")[0])
        if span.end_line < first_visible:
            return text_top_y + 10.0, "above"
        return text_top_y + text_height - 10.0, "below"

    # --- Find support --------------------------------------------------------

    def search(self, query: str) -> int:
        self.text.tag_remove("find_match", "1.0", tk.END)
        self._search_matches.clear()
        self._search_idx = -1
        if not query:
            return 0
        start = "1.0"
        while True:
            pos = self.text.search(query, start, stopindex=tk.END, nocase=True)
            if not pos:
                break
            end = f"{pos}+{len(query)}c"
            self.text.tag_add("find_match", pos, end)
            self._search_matches.append((pos, end))
            start = end
        if self._search_matches:
            self._search_idx = 0
            self.text.see(self._search_matches[0][0])
            self._after_scroll()
        return len(self._search_matches)

    def next_search_match(self, delta: int = 1) -> None:
        if not self._search_matches:
            return
        self._search_idx = (self._search_idx + delta) % len(self._search_matches)
        pos, _end = self._search_matches[self._search_idx]
        self.text.see(pos)
        self._after_scroll()

    # --- Internal event handlers ---------------------------------------------

    def _on_vscroll(self, *args: object) -> None:
        self.text.yview(*args)  # type: ignore[arg-type]
        self._after_scroll()

    def _on_text_yscroll(self, first: float | str, last: float | str) -> None:
        self._vscroll.set(first, last)
        needed = not (float(first) <= 0.0 and float(last) >= 1.0)
        if needed and not self._vscroll_visible:
            self._vscroll.grid()
            self._vscroll_visible = True
        elif not needed and self._vscroll_visible:
            self._vscroll.grid_remove()
            self._vscroll_visible = False
        self._after_scroll()

    def _on_text_xscroll(self, first: float | str, last: float | str) -> None:
        self._hscroll.set(first, last)
        needed = not (float(first) <= 0.0 and float(last) >= 1.0)
        if needed and not self._hscroll_visible:
            self._hscroll.grid()
            self._hscroll_visible = True
        elif not needed and self._hscroll_visible:
            self._hscroll.grid_remove()
            self._hscroll_visible = False

    def _after_scroll(self) -> None:
        self._redraw_gutter()
        if self._on_scroll is not None:
            self._on_scroll()

    def _redraw_gutter(self) -> None:
        if not self._show_line_numbers:
            return
        total_lines = int(self.text.index("end-1c").split(".")[0])
        digits = max(2, len(str(total_lines)))
        char_w = tkfont.Font(font=self._code_font).measure("9")
        gutter_w = max(24, digits * char_w + 10)
        if int(self._gutter.cget("width")) != gutter_w:
            self._gutter.configure(width=gutter_w)

        self._gutter.delete("all")
        muted = get_muted_fg(self._theme)
        x_right = gutter_w - 5
        idx = self.text.index("@0,0")
        while True:
            dline = self.text.dlineinfo(idx)
            if dline is None:
                break
            y = dline[1]
            line_num = idx.split(".")[0]
            self._gutter.create_text(
                x_right,
                y + 1,
                anchor="ne",
                text=line_num,
                fill=muted,
                font=self._code_font,
            )
            next_idx = self.text.index(f"{idx}+1line")
            if next_idx == idx:
                break
            idx = next_idx

    def _line_from_event(self, event: tk.Event[tk.Text]) -> int:
        index = self.text.index(f"@{event.x},{event.y}")
        return int(index.split(".")[0])

    def _handle_motion(self, event: tk.Event[tk.Text]) -> None:
        line = self._line_from_event(event)
        if line != self._last_hover_line:
            self._last_hover_line = line
            if self._on_hover_line is not None:
                self._on_hover_line(line)

        if self._on_hover_uuid is not None and self._fmt == "json":
            line_text = self.text.get(f"{line}.0", f"{line}.end")
            match = _URN_UUID_RE.search(line_text)
            found_uuid = match.group(0) if match else None
            if found_uuid != self._last_hover_uuid:
                self._last_hover_uuid = found_uuid
                self._on_hover_uuid(found_uuid, event.x_root, event.y_root)

    def _handle_leave(self, _event: tk.Event[tk.Text]) -> None:
        self._last_hover_line = None
        if self._on_hover_line is not None:
            self._on_hover_line(None)
        if self._last_hover_uuid is not None and self._on_hover_uuid is not None:
            self._last_hover_uuid = None
            self._on_hover_uuid(None, 0, 0)

    def _handle_click(self, event: tk.Event[tk.Text]) -> None:
        line = self._line_from_event(event)
        if self._on_click_line is not None:
            self._on_click_line(line)

    def _handle_key_release(self, _event: tk.Event[tk.Text]) -> None:
        self._redraw_gutter()
        self._check_cleared()

    def _check_cleared(self) -> None:
        """After a user edit: fire on_user_edit if the text changed, and on_content_cleared once when it empties."""
        if self._readonly or self._suppress_modify:
            return
        content = self.get_text()
        if content != self._last_content:
            self._last_content = content
            if self._on_user_edit is not None:
                self._on_user_edit()
        is_empty = not content.strip()
        if is_empty and not self._was_empty and self._on_content_cleared is not None:
            self._on_content_cleared()
        self._was_empty = is_empty

    def _show_context_menu(self, event: tk.Event[tk.Text]) -> str:
        """Standard Windows edit menu; editing entries are disabled in read-only panes."""
        keyboard = event.type == tk.EventType.KeyPress
        if not keyboard:
            # Like Windows: right-clicking outside the selection moves the caret there and drops the selection.
            click_idx = self.text.index(f"@{event.x},{event.y}")
            sel = self.text.tag_ranges("sel")
            inside = bool(sel) and self.text.compare(sel[0], "<=", click_idx) and self.text.compare(
                click_idx, "<", sel[1]
            )
            if not inside:
                self.text.tag_remove("sel", "1.0", tk.END)
                self.text.mark_set(tk.INSERT, click_idx)
        self.text.focus_set()

        has_sel = bool(self.text.tag_ranges("sel"))
        editable = not self._readonly
        try:
            has_clip = bool(self.clipboard_get())
        except tk.TclError:
            has_clip = False

        def state(enabled: bool) -> Literal["normal", "disabled"]:
            return "normal" if enabled else "disabled"

        menu = self._context_menu
        menu.delete(0, tk.END)
        # No custom colours/font: on Windows that makes Tk owner-draw the menu with fuzzy text.
        # The native menu matches the menubar and every other Windows app.
        menu.add_command(label="Undo", accelerator="Ctrl+Z", state=state(editable), command=self._menu_undo)
        menu.add_command(label="Redo", accelerator="Ctrl+Y", state=state(editable), command=self._menu_redo)
        menu.add_separator()
        menu.add_command(
            label="Cut", accelerator="Ctrl+X", state=state(editable and has_sel),
            command=lambda: self._menu_edit("<<Cut>>"),
        )
        menu.add_command(
            label="Copy", accelerator="Ctrl+C", state=state(has_sel),
            command=lambda: self.text.event_generate("<<Copy>>"),
        )
        menu.add_command(
            label="Paste", accelerator="Ctrl+V", state=state(editable and has_clip),
            command=lambda: self.text.event_generate("<<Paste>>"),
        )
        menu.add_command(
            label="Delete", accelerator="Del", state=state(editable and has_sel),
            command=lambda: self._menu_edit("<<Clear>>"),
        )
        menu.add_separator()
        menu.add_command(label="Select All", accelerator="Ctrl+A", command=self._menu_select_all)

        if keyboard:
            bbox = self.text.bbox(tk.INSERT)
            x, y = (bbox[0], bbox[1] + bbox[3]) if bbox else (10, 10)
            x_root, y_root = self.text.winfo_rootx() + x, self.text.winfo_rooty() + y
        else:
            x_root, y_root = event.x_root, event.y_root
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()
        return "break"

    def _menu_edit(self, virtual_event: str) -> None:
        self.text.event_generate(virtual_event)
        self._redraw_gutter()
        self._check_cleared()

    def _menu_undo(self) -> None:
        try:
            self.text.edit_undo()
        except tk.TclError:
            return  # nothing to undo
        self._redraw_gutter()
        self._check_cleared()

    def _menu_redo(self) -> None:
        try:
            self.text.edit_redo()
        except tk.TclError:
            return  # nothing to redo
        self._redraw_gutter()
        self._check_cleared()

    def _menu_select_all(self) -> None:
        self.text.tag_add("sel", "1.0", "end-1c")
        self.text.mark_set(tk.INSERT, "1.0")

    def _handle_paste(self, _event: tk.Event[tk.Text]) -> None:
        if not self._readonly and not self._suppress_modify and self._on_content_modified is not None:
            self.after(60, self._on_content_modified)
