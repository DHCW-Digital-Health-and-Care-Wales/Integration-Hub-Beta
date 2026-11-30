"""Togglable bottom panel showing a log of sends, semantic stat pills, and a FHIR-aware Response Inspector."""
from __future__ import annotations

import math
import queue
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime, timezone
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from ultra7.formats.detect import detect_format
from ultra7.formats.fhir_dictionary import parse_operation_outcome
from ultra7.formats.highlighting import configure_tags, highlight
from ultra7.formats.pretty_print import pretty_print
from ultra7.senders.base import SendResult
from ultra7.senders.http_sender import poll_status_url
from ultra7.settings import AppPreferences
from ultra7.ui.themes import (
    DEFAULT_THEME_NAME,
    Theme,
    get_border_color,
    get_semantic_colors,
    get_theme,
    is_dark_theme,
)
from ultra7.ui.widgets import StatusPill, attach_tooltip, center_window


@dataclass(frozen=True)
class LoggedEntry:
    """Full record for a single send attempt, backing the Response Inspector."""

    timestamp: str
    label: str
    result: SendResult


def _find_header_ci(headers: dict[str, str], target: str) -> str:
    low = target.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return ""


class ResponseInspectorDialog(tk.Toplevel):
    """Popup showing full response, FHIR OperationOutcome banner, headers, and 202 status polling."""

    def __init__(
        self,
        parent: tk.Misc,
        entry: LoggedEntry,
        theme: Theme,
        get_request_headers: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title(f"Response Inspector — {entry.label}")
        self.geometry("820x540")
        self.transient(parent)  # type: ignore[call-overload]
        self._theme = theme
        self._entry = entry
        self._get_request_headers = get_request_headers
        self._poll_queue: queue.Queue[SendResult] = queue.Queue()
        self._headers_visible = False
        self.configure(bg=theme.bg)

        # Header bar
        header = ttk.Frame(self)
        header.pack(fill=tk.X, padx=12, pady=(10, 6))

        self._status_pill = StatusPill(header, text="", tone="muted", theme=theme)
        self._status_pill.pack(side=tk.LEFT, padx=(0, 8))

        self._meta_var = tk.StringVar(value="")
        ttk.Label(header, textvariable=self._meta_var, style="Muted.TLabel").pack(side=tk.LEFT)

        ttk.Button(header, text="Close", command=self.destroy).pack(side=tk.RIGHT, padx=(4, 0))
        self._copy_btn = ttk.Button(header, text="Copy", command=self._copy_body)
        self._copy_btn.pack(side=tk.RIGHT, padx=(4, 0))

        self._poll_btn = ttk.Button(
            header, text="⟳ Poll Status", style="Accent.TButton", command=self._start_poll
        )

        # FHIR OperationOutcome banner (hidden when not applicable)
        self._outcome_frame = tk.Frame(self, padx=10, pady=6, highlightthickness=1)
        self._outcome_label = tk.Label(
            self._outcome_frame,
            text="",
            font=("Rubik", 9, "bold"),
            justify=tk.LEFT,
            anchor="w",
            wraplength=760,
        )
        self._outcome_label.pack(fill=tk.X)

        # Error line (shown when error + response body both present)
        self._err_var = tk.StringVar(value="")
        self._err_label = ttk.Label(self, textvariable=self._err_var, font=("Rubik", 9, "bold"), wraplength=780)

        # Collapsible HTTP headers bar
        self._headers_toggle_btn = ttk.Button(
            self, text="▸ Response Headers", style="Subtle.TButton", command=self._toggle_headers
        )
        self._headers_text = tk.Text(
            self,
            height=5,
            wrap="none",
            font=("Menlo", 9),
            bd=0,
            padx=8,
            pady=6,
            highlightthickness=1,
            bg=theme.pane_bg,
            fg=theme.pane_fg,
            highlightbackground=get_border_color(theme),
        )

        # Body pane with both scrollbars
        self._body_frame = ttk.Frame(self)
        self._body_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=(4, 12))
        self._body_frame.rowconfigure(0, weight=1)
        self._body_frame.columnconfigure(0, weight=1)
        border = get_border_color(theme)
        self._text = tk.Text(
            self._body_frame,
            wrap="none",
            font=("Menlo", 10),
            bd=0,
            padx=10,
            pady=10,
            highlightthickness=1,
            bg=theme.pane_bg,
            fg=theme.pane_fg,
            selectbackground=theme.select_bg,
            selectforeground=theme.select_fg,
            highlightbackground=border,
            highlightcolor=theme.accent,
        )
        v_scroll = ttk.Scrollbar(self._body_frame, orient=tk.VERTICAL, command=self._text.yview)
        h_scroll = ttk.Scrollbar(self._body_frame, orient=tk.HORIZONTAL, command=self._text.xview)
        self._text.configure(yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set)
        self._text.grid(row=0, column=0, sticky="nsew")
        v_scroll.grid(row=0, column=1, sticky="ns")
        h_scroll.grid(row=1, column=0, sticky="ew")
        configure_tags(self._text, theme)

        self._body_to_copy = ""
        self._content_location = ""
        self._render_result(entry.result, entry.timestamp)

        self.bind("<Escape>", lambda _e: self.destroy())
        center_window(self, parent)

    def _render_result(self, result: SendResult, timestamp: str) -> None:
        colors = get_semantic_colors(self._theme)
        if result.status_code is not None:
            badge_text = f"HTTP {result.status_code}"
        else:
            badge_text = "OK" if result.ok else "ERROR"
        tone = "ok" if result.ok else "error"
        if result.status_code == 202 and result.ok:
            tone = "info"
        self._status_pill.set_state(text=badge_text, tone=tone)
        self._meta_var.set(f"{self._entry.label}  ·  {result.latency_ms:.1f} ms  ·  {timestamp} UTC")

        # Async 202 Content-Location polling button
        self._content_location = _find_header_ci(result.response_headers, "Content-Location")
        if self._content_location and result.request_url:
            self._poll_btn.pack(side=tk.RIGHT, padx=(4, 0))
            attach_tooltip(self._poll_btn, f"GET {self._content_location}")
        else:
            self._poll_btn.pack_forget()

        # FHIR OperationOutcome banner
        raw = result.response_summary or result.error or "(empty response)"
        outcome = parse_operation_outcome(raw)
        if outcome is not None:
            dark = is_dark_theme(self._theme)
            bg = "#3B191E" if (outcome.has_error and dark) else (
                "#FEE2E2" if outcome.has_error else ("#163326" if dark else "#DCFCE7")
            )
            fg = colors["error"] if outcome.has_error else colors["ok"]
            lines = [f"FHIR OperationOutcome — {outcome.primary_text}"]
            for issue in outcome.issues[1:4]:
                lines.append(f"  • {issue.severity}/{issue.code}: {issue.diagnostics}")
            self._outcome_frame.configure(bg=bg, highlightbackground=fg)
            self._outcome_label.configure(bg=bg, fg=fg, text="\n".join(lines))
            self._outcome_frame.pack(fill=tk.X, padx=12, pady=(0, 6), before=self._body_frame)
        else:
            self._outcome_frame.pack_forget()

        if result.error and result.response_summary and outcome is None:
            self._err_label.configure(foreground=colors["error"])
            self._err_var.set(f"Error: {result.error}")
            self._err_label.pack(anchor="w", padx=12, pady=(0, 4), before=self._body_frame)
        else:
            self._err_label.pack_forget()

        # Collapsible HTTP headers
        if result.response_headers:
            count = len(result.response_headers)
            arrow = "▾" if self._headers_visible else "▸"
            self._headers_toggle_btn.configure(text=f"{arrow} Response Headers ({count})")
            self._headers_toggle_btn.pack(anchor="w", padx=12, pady=(0, 4), before=self._body_frame)
            self._headers_text.configure(state="normal")
            self._headers_text.delete("1.0", tk.END)
            for k, v in sorted(result.response_headers.items()):
                self._headers_text.insert(tk.END, f"{k}: {v}\n")
            self._headers_text.configure(state="disabled")
            if self._headers_visible:
                self._headers_text.pack(fill=tk.X, padx=12, pady=(0, 6), before=self._body_frame)
        else:
            self._headers_toggle_btn.pack_forget()
            self._headers_text.pack_forget()

        # Format body cleanly (pretty-print JSON/XML)
        body_to_display = raw
        if raw.startswith("HTTP ") and ": " in raw[:18]:
            prefix, payload = raw.split(": ", 1)
            fmt = detect_format(payload)
            try:
                formatted = pretty_print(payload, fmt)
            except ValueError:
                formatted = payload
            body_to_display = f"{prefix}\n\n{formatted}" if formatted.strip() else prefix
            highlight_fmt = fmt
        else:
            highlight_fmt = detect_format(raw)
            try:
                body_to_display = pretty_print(raw, highlight_fmt)
            except ValueError:
                body_to_display = raw.replace("\r", "\n")

        self._body_to_copy = body_to_display
        self._text.configure(state="normal")
        self._text.delete("1.0", tk.END)
        self._text.insert("1.0", body_to_display)
        highlight(self._text, highlight_fmt)
        self._text.configure(state="disabled")

    def _toggle_headers(self) -> None:
        self._headers_visible = not self._headers_visible
        count = len(self._entry.result.response_headers)
        if self._headers_visible:
            self._headers_toggle_btn.configure(text=f"▾ Response Headers ({count})")
            self._headers_text.pack(fill=tk.X, padx=12, pady=(0, 6), before=self._body_frame)
        else:
            self._headers_toggle_btn.configure(text=f"▸ Response Headers ({count})")
            self._headers_text.pack_forget()

    def _start_poll(self) -> None:
        if not self._content_location or not self._entry.result.request_url:
            return
        self._poll_btn.configure(state="disabled", text="Polling…")
        base_url = self._entry.result.request_url
        location = self._content_location
        headers = self._get_request_headers() if self._get_request_headers is not None else {}

        def _worker() -> None:
            res = poll_status_url(base_url, location, headers=headers)
            self._poll_queue.put(res)

        threading.Thread(target=_worker, daemon=True).start()
        self.after(100, self._check_poll_queue)

    def _check_poll_queue(self) -> None:
        if not self.winfo_exists():
            return
        try:
            res = self._poll_queue.get_nowait()
        except queue.Empty:
            self.after(100, self._check_poll_queue)
            return
        self._poll_btn.configure(state="normal", text="⟳ Poll Status")
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
        self._entry = LoggedEntry(timestamp=ts, label=f"{self._entry.label} [poll]", result=res)
        self._render_result(res, ts)

    def _copy_body(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self._body_to_copy)
        self._copy_btn.configure(text="Copied ✓")
        self.after(1200, lambda: self.winfo_exists() and self._copy_btn.configure(text="Copy"))


class LogPanel(ttk.Frame):
    """Read-only, auto-scrolling log of send attempts with semantic stat pills and Response Inspector."""

    def __init__(
        self,
        parent: tk.Misc,
        get_request_headers: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme: Theme = get_theme(DEFAULT_THEME_NAME)
        self._get_request_headers = get_request_headers
        self._entries_by_line: dict[int, LoggedEntry] = {}
        self._latencies: list[float] = []
        self._ok_count = 0
        self._err_count = 0

        toolbar = ttk.Frame(self)
        toolbar.pack(fill=tk.X, padx=8, pady=(6, 4))
        ttk.Label(toolbar, text="ACTIVITY LOG", style="Section.TLabel").pack(side=tk.LEFT)

        # Semantic stat pills (hidden when 0 sends)
        self._pills_frame = ttk.Frame(toolbar)
        self._pills_frame.pack(side=tk.LEFT, padx=(10, 0))
        self._sent_pill = StatusPill(self._pills_frame, text="", tone="muted", theme=self._theme)
        self._ok_pill = StatusPill(self._pills_frame, text="", tone="ok", theme=self._theme)
        self._err_pill = StatusPill(self._pills_frame, text="", tone="error", theme=self._theme)
        self._stats_var = tk.StringVar(value="")
        self._latency_var = tk.StringVar(value="")
        self._latency_lbl = ttk.Label(toolbar, textvariable=self._latency_var, style="Muted.TLabel")
        self._latency_lbl.pack(side=tk.LEFT, padx=(8, 0))

        clear_btn = ttk.Button(toolbar, text="Clear", style="Subtle.TButton", command=self.clear)
        clear_btn.pack(side=tk.RIGHT, padx=(4, 0))
        save_btn = ttk.Button(toolbar, text="Save Log…", style="Subtle.TButton", command=self.save_to_disk)
        save_btn.pack(side=tk.RIGHT, padx=(4, 0))
        attach_tooltip(clear_btn, "Clear activity log and reset latency counters")
        attach_tooltip(save_btn, "Export activity log to a .log file")

        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 6))
        self.text = tk.Text(
            body,
            height=8,
            state="disabled",
            wrap="word",
            font=("Menlo", 10),
            bd=0,
            padx=10,
            pady=8,
            highlightthickness=1,
        )
        self.text.tag_configure("ok", foreground="#15803D")
        self.text.tag_configure("error", foreground="#DC2626")
        self.text.tag_configure("info", foreground="#64748B")
        scrollbar = ttk.Scrollbar(body, command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.text.bind("<Double-Button-1>", self._inspect_clicked_line)
        self.text.bind("<Motion>", self._update_hover_cursor)
        right_click = "<Button-2>" if sys.platform == "darwin" else "<Button-3>"
        self.text.bind(right_click, self._show_context_menu)
        self.text.bind("<Button-3>", self._show_context_menu)
        self._last_was_info = False

    def apply_theme(self, theme: Theme) -> None:
        """Apply theme-aware colours for the log surface, pills, and semantic status tags."""
        self._theme = theme
        colors = get_semantic_colors(theme)
        border = get_border_color(theme)
        self.text.configure(
            bg=theme.pane_bg,
            fg=theme.pane_fg,
            insertbackground=theme.pane_fg,
            selectbackground=theme.select_bg,
            selectforeground=theme.select_fg,
            highlightbackground=border,
            highlightcolor=theme.accent,
        )
        self.text.tag_configure("ok", foreground=colors["ok"])
        self.text.tag_configure("error", foreground=colors["error"])
        self.text.tag_configure("info", foreground=colors["info"])
        for pill in (self._sent_pill, self._ok_pill, self._err_pill):
            pill.apply_theme(theme)

    def apply_preferences(self, prefs: AppPreferences) -> None:
        """Apply monospace font family and log font size preferences."""
        self.text.configure(font=(prefs.editor_font_family, prefs.log_font_size))
        for pill in (self._sent_pill, self._ok_pill, self._err_pill):
            pill.apply_theme(self._theme, prefs.ui_font_family, prefs.ui_font_size)

    def _update_hover_cursor(self, event: tk.Event) -> None:
        index = self.text.index(f"@{event.x},{event.y}")
        line_num = int(index.split(".", 1)[0])
        self.text.configure(cursor="hand2" if line_num in self._entries_by_line else "")

    def _show_context_menu(self, event: tk.Event) -> None:
        index = self.text.index(f"@{event.x},{event.y}")
        line_num = int(index.split(".", 1)[0])
        entry = self._entries_by_line.get(line_num)
        menu = tk.Menu(self, tearoff=False)
        if entry is not None:
            menu.add_command(
                label="Inspect Response…",
                command=lambda: ResponseInspectorDialog(
                    self, entry, self._theme, get_request_headers=self._get_request_headers
                ),
            )
            menu.add_command(
                label="Copy Response Body",
                command=lambda: self._copy_text(entry.result.response_summary or entry.result.error or ""),
            )
            menu.add_separator()
        line_text = self.text.get(f"{line_num}.0", f"{line_num}.end")
        if line_text.strip():
            menu.add_command(label="Copy Log Line", command=lambda: self._copy_text(line_text))
        menu.add_command(label="Clear Log", command=self.clear)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _copy_text(self, value: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(value)

    def _update_stats(self) -> None:
        total = self._ok_count + self._err_count
        if total == 0:
            self._sent_pill.pack_forget()
            self._ok_pill.pack_forget()
            self._err_pill.pack_forget()
            self._stats_var.set("")
            self._latency_var.set("")
            return
        avg_ms = sum(self._latencies) / total
        sorted_lat = sorted(self._latencies)
        p95_idx = min(len(sorted_lat) - 1, math.ceil(0.95 * len(sorted_lat)) - 1)
        p95_ms = sorted_lat[p95_idx]
        self._sent_pill.set_state(text=f"{total} sent", tone="muted")
        self._sent_pill.pack(side=tk.LEFT, padx=(0, 4))
        self._ok_pill.set_state(text=f"{self._ok_count} OK", tone="ok")
        self._ok_pill.pack(side=tk.LEFT, padx=(0, 4))
        if self._err_count > 0:
            self._err_pill.set_state(text=f"{self._err_count} ERR", tone="error")
            self._err_pill.pack(side=tk.LEFT, padx=(0, 4))
        else:
            self._err_pill.pack_forget()
        self._stats_var.set(
            f"{total} sent · {self._ok_count} OK · {self._err_count} ERR · "
            f"avg {avg_ms:.1f} ms · p95 {p95_ms:.1f} ms  (double-click row to inspect)"
        )
        self._latency_var.set(f"avg {avg_ms:.1f} ms · p95 {p95_ms:.1f} ms  (double-click row to inspect)")

    def _inspect_clicked_line(self, event: tk.Event) -> None:
        index = self.text.index(f"@{event.x},{event.y}")
        line_num = int(index.split(".", 1)[0])
        entry = self._entries_by_line.get(line_num)
        if entry is not None:
            ResponseInspectorDialog(
                self, entry, self._theme, get_request_headers=self._get_request_headers
            )

    def append_info(self, text: str) -> None:
        """Log a plain informational line (e.g. announcing an in-progress send)."""
        timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
        line = f"[{timestamp}] {text}"

        self.text.configure(state="normal")
        if self.text.index("end-1c") != "1.0":
            self.text.insert(tk.END, "\n")
        self.text.insert(tk.END, line + "\n", "info")
        self.text.see(tk.END)
        self.text.configure(state="disabled")
        self._last_was_info = True

    def append(self, message_name: str, result: SendResult) -> None:
        timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
        tag = "ok" if result.ok else "error"
        status = "OK" if result.ok else "ERROR"
        line = f"[{timestamp}] {message_name} — {status} ({result.latency_ms:.1f} ms)"
        detail = _format_log_detail(result)
        if detail:
            compact = " ".join(detail.splitlines())
            if len(compact) > 220:
                compact = compact[:217] + "…"
            line += f" — {compact}"

        self.text.configure(state="normal")
        if not self._last_was_info and self.text.index("end-1c") != "1.0":
            self.text.insert(tk.END, "\n")
        line_num = int(self.text.index("end-1c").split(".", 1)[0])
        self.text.insert(tk.END, line + "\n", tag)
        self.text.see(tk.END)
        self.text.configure(state="disabled")
        self._last_was_info = False

        self._entries_by_line[line_num] = LoggedEntry(timestamp=timestamp, label=message_name, result=result)
        self._latencies.append(result.latency_ms)
        if result.ok:
            self._ok_count += 1
        else:
            self._err_count += 1
        self._update_stats()

    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", tk.END)
        self.text.configure(state="disabled")
        self._last_was_info = False
        self._entries_by_line.clear()
        self._latencies.clear()
        self._ok_count = 0
        self._err_count = 0
        self._update_stats()

    def save_to_disk(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save log", defaultextension=".log", filetypes=[("Log files", "*.log"), ("All files", "*.*")]
        )
        if not path:
            return
        content = self.text.get("1.0", "end-1c")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        except OSError as exc:
            messagebox.showerror("Ultra7", f"Could not save log: {exc}")


def _format_log_detail(result: SendResult) -> str:
    """Include both concise error and response excerpt so HTTP 4xx/5xx & HL7 NAK detail is visible."""
    if result.error and result.response_summary:
        # Avoid repeating if error already contains an OperationOutcome summary
        if "OperationOutcome" in result.error or "—" in result.error:
            return result.error
        return f"{result.error}: {result.response_summary}"
    if result.ok and result.status_code == 202:
        loc = _find_header_ci(result.response_headers, "Content-Location")
        if loc:
            return f"HTTP 202 Accepted (poll: {loc})"
    return result.error or result.response_summary
