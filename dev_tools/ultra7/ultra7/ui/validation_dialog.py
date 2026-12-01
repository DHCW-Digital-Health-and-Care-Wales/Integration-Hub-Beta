"""Non-modal Message Validation Inspector dialog with jump-to-issue editor navigation."""
from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Callable

from ultra7.models import Endpoint, Message
from ultra7.ui.themes import (
    DEFAULT_THEME_NAME,
    Theme,
    get_border_color,
    get_semantic_colors,
    get_theme,
    is_dark_theme,
)
from ultra7.ui.widgets import StatusPill, attach_tooltip, center_window
from ultra7.validation import (
    VALIDATION_PROFILE_LABELS,
    ValidationIssue,
    ValidationProfile,
    ValidationReport,
    validate_message,
    validate_project_messages,
)

_LABEL_TO_PROFILE: dict[str, ValidationProfile] = {
    label: key for key, label in VALIDATION_PROFILE_LABELS.items()
}


@dataclass(frozen=True)
class _DiagnosticRow:
    """Binds a diagnostic row to its originating project and message snapshot."""

    project_key: str
    msg_id: int
    msg_name: str
    content_snapshot: str
    msg_index: int
    issue: ValidationIssue


class ValidationDialog(tk.Toplevel):
    """Inspect validation errors & warnings for the active message or all project messages."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        get_current_message: Callable[[], tuple[int, Message] | None],
        get_all_messages: Callable[[], list[Message]],
        get_endpoint: Callable[[], Endpoint | None],
        get_project_key: Callable[[], str] | None = None,
        on_jump_to_issue: Callable[[int, ValidationIssue], None] | None = None,
        initial_profile: ValidationProfile = "auto",
        validate_all: bool = False,
        theme: Theme | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Ultra7 — Message Validation Inspector")
        self.geometry("960x580")
        self.minsize(740, 420)
        self.transient(parent)  # type: ignore[call-overload]
        self._theme = theme or get_theme(DEFAULT_THEME_NAME)
        self.configure(bg=self._theme.bg)

        self._get_current_message = get_current_message
        self._get_all_messages = get_all_messages
        self._get_endpoint = get_endpoint
        self._get_project_key = get_project_key
        self._on_jump_to_issue = on_jump_to_issue
        self._validate_all_mode = validate_all
        self._row_items: dict[str, _DiagnosticRow] = {}
        self._report_text = ""

        # Top control bar
        top = ttk.Frame(self)
        top.pack(fill=tk.X, padx=12, pady=(10, 6))

        ttk.Label(top, text="Profile", style="Muted.TLabel").pack(side=tk.LEFT, padx=(0, 6))
        self._profile_var = tk.StringVar(
            value=VALIDATION_PROFILE_LABELS.get(initial_profile, VALIDATION_PROFILE_LABELS["auto"])
        )
        self._profile_combo = ttk.Combobox(
            top,
            textvariable=self._profile_var,
            values=tuple(VALIDATION_PROFILE_LABELS.values()),
            state="readonly",
            width=30,
        )
        self._profile_combo.pack(side=tk.LEFT, padx=(0, 8))
        self._profile_combo.bind("<<ComboboxSelected>>", lambda _e: self.run_validation())

        self._revalidate_btn = ttk.Button(
            top, text="✓ Validate Current", style="Accent.TButton", command=self._validate_current
        )
        self._revalidate_btn.pack(side=tk.LEFT, padx=(0, 6))

        self._validate_all_btn = ttk.Button(
            top, text="Validate All Messages", command=self._validate_all
        )
        self._validate_all_btn.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(top, text="Close", command=self.destroy).pack(side=tk.RIGHT, padx=(4, 0))
        self._copy_btn = ttk.Button(top, text="Copy Report", command=self._copy_report)
        self._copy_btn.pack(side=tk.RIGHT, padx=(4, 0))

        attach_tooltip(
            self._profile_combo,
            "Choose Auto (infers Integration Hub flow from endpoint) or a specific schema/profile",
        )
        attach_tooltip(
            self._revalidate_btn,
            "Validate the active message (includes Integration Hub XSD / hl7apy schema checks)",
        )
        attach_tooltip(self._validate_all_btn, "Validate every message in the current project")

        # Summary + severity filter row
        summary_row = ttk.Frame(self)
        summary_row.pack(fill=tk.X, padx=12, pady=(0, 6))

        self._status_pill = StatusPill(summary_row, text="", tone="muted", theme=self._theme)
        self._status_pill.pack(side=tk.LEFT, padx=(0, 8))

        self._summary_var = tk.StringVar(value="")
        ttk.Label(summary_row, textvariable=self._summary_var, style="Muted.TLabel").pack(side=tk.LEFT)

        self._show_info_var = tk.BooleanVar(value=True)
        self._show_warn_var = tk.BooleanVar(value=True)
        self._show_err_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            summary_row, text="Info", variable=self._show_info_var, command=self._apply_filters
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Checkbutton(
            summary_row, text="Warnings", variable=self._show_warn_var, command=self._apply_filters
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Checkbutton(
            summary_row, text="Errors", variable=self._show_err_var, command=self._apply_filters
        ).pack(side=tk.RIGHT)

        # Issues Treeview
        table_frame = ttk.Frame(self)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 6))
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        columns = ("severity", "message", "code", "line", "path", "detail")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("severity", text="Severity", anchor="w")
        self.tree.heading("message", text="Message", anchor="w")
        self.tree.heading("code", text="Rule", anchor="w")
        self.tree.heading("line", text="Line", anchor="e")
        self.tree.heading("path", text="Location / Path", anchor="w")
        self.tree.heading("detail", text="Description", anchor="w")

        self.tree.column("severity", width=88, minwidth=72, stretch=False)
        self.tree.column("message", width=130, minwidth=80, stretch=False)
        self.tree.column("code", width=135, minwidth=95, stretch=False)
        self.tree.column("line", width=52, minwidth=44, stretch=False, anchor="e")
        self.tree.column("path", width=190, minwidth=110, stretch=False)
        self.tree.column("detail", width=340, minwidth=180, stretch=True)

        v_scroll = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        h_scroll = ttk.Scrollbar(table_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        v_scroll.grid(row=0, column=1, sticky="ns")
        h_scroll.grid(row=1, column=0, sticky="ew")

        colors = get_semantic_colors(self._theme)
        dark = is_dark_theme(self._theme)
        self.tree.tag_configure("error", foreground=colors["error"], background="#34191F" if dark else "#FEF2F2")
        self.tree.tag_configure(
            "warning", foreground="#FBBF24" if dark else "#B45309", background="#332814" if dark else "#FFFBEB"
        )
        self.tree.tag_configure("info", foreground=colors["info"])

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double_click)

        # Selected issue detail box
        border = get_border_color(self._theme)
        self._detail_box = tk.Text(
            self,
            height=4,
            wrap="word",
            font=("Menlo", 9),
            bd=0,
            padx=10,
            pady=6,
            highlightthickness=1,
            bg=self._theme.pane_bg,
            fg=self._theme.pane_fg,
            highlightbackground=border,
            state="disabled",
        )
        self._detail_box.pack(fill=tk.X, padx=12, pady=(0, 10))

        self._all_entries: list[_DiagnosticRow] = []
        self.bind("<Escape>", lambda _e: self.destroy())
        center_window(self, parent)
        self.run_validation()

    def current_profile(self) -> ValidationProfile:
        return _LABEL_TO_PROFILE.get(self._profile_var.get(), "auto")

    def _current_project_key(self) -> str:
        return self._get_project_key() if self._get_project_key is not None else ""

    def _validate_current(self) -> None:
        self._validate_all_mode = False
        self.run_validation()

    def _validate_all(self) -> None:
        self._validate_all_mode = True
        self.run_validation()

    def run_validation(self) -> None:
        profile = self.current_profile()
        endpoint = self._get_endpoint()
        project_key = self._current_project_key()
        self._all_entries.clear()

        if self._validate_all_mode:
            messages = self._get_all_messages()
            results = validate_project_messages(
                messages, profile=profile, endpoint=endpoint, include_schema=True, enabled_only=False
            )
            total_err = 0
            total_warn = 0
            report_blocks: list[str] = []
            for idx, msg, report in results:
                total_err += report.error_count
                total_warn += report.warning_count
                report_blocks.append(report.format_text(msg.name))
                for issue in report.issues:
                    self._all_entries.append(
                        _DiagnosticRow(
                            project_key=project_key,
                            msg_id=id(msg),
                            msg_name=msg.name,
                            content_snapshot=msg.content,
                            msg_index=idx,
                            issue=issue,
                        )
                    )
            self._report_text = "\n\n---\n\n".join(report_blocks) if report_blocks else "No messages in project."
            self._update_summary(
                total_err=total_err,
                total_warn=total_warn,
                subtitle=f"Checked {len(results)} message(s)  ·  Profile: {VALIDATION_PROFILE_LABELS[profile]}",
            )
        else:
            current = self._get_current_message()
            if current is None:
                self._report_text = "No message selected."
                self._update_summary(total_err=0, total_warn=0, subtitle="Select a message to validate.")
                self._apply_filters()
                return
            idx, msg = current
            single_report: ValidationReport = validate_message(
                msg.content, msg.format, profile=profile, endpoint=endpoint, include_schema=True
            )
            self._report_text = single_report.format_text(msg.name)
            for issue in single_report.issues:
                self._all_entries.append(
                    _DiagnosticRow(
                        project_key=project_key,
                        msg_id=id(msg),
                        msg_name=msg.name,
                        content_snapshot=msg.content,
                        msg_index=idx,
                        issue=issue,
                    )
                )
            self._update_summary(
                total_err=single_report.error_count,
                total_warn=single_report.warning_count,
                subtitle=(
                    f"{msg.name}  ·  {single_report.detected_kind}  ·  {single_report.effective_profile}  "
                    "(double-click a row to jump to editor)"
                ),
            )

        self._apply_filters()

    def _update_summary(self, *, total_err: int, total_warn: int, subtitle: str) -> None:
        if total_err > 0:
            label = f"✗ {total_err} error{'s' if total_err != 1 else ''}"
            if total_warn > 0:
                label += f", {total_warn} warning{'s' if total_warn != 1 else ''}"
            self._status_pill.set_state(text=label, tone="error")
        elif total_warn > 0:
            self._status_pill.set_state(
                text=f"⚠ {total_warn} warning{'s' if total_warn != 1 else ''}", tone="warn"
            )
        else:
            self._status_pill.set_state(text="✓ Valid — No issues", tone="ok")
        self._summary_var.set(subtitle)

    def _apply_filters(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._row_items.clear()

        allowed: set[str] = set()
        if self._show_err_var.get():
            allowed.add("error")
        if self._show_warn_var.get():
            allowed.add("warning")
        if self._show_info_var.get():
            allowed.add("info")

        sev_labels = {"error": "✗ Error", "warning": "⚠ Warning", "info": "ℹ Info"}
        for row in self._all_entries:
            issue = row.issue
            if issue.severity not in allowed:
                continue
            line_str = str(issue.line) if issue.line is not None else "—"
            iid = self.tree.insert(
                "",
                tk.END,
                values=(
                    sev_labels.get(issue.severity, issue.severity),
                    row.msg_name,
                    issue.code,
                    line_str,
                    issue.path,
                    issue.message,
                ),
                tags=(issue.severity,),
            )
            self._row_items[iid] = row

        if not self._row_items:
            self._set_detail_text(
                "No validation issues match the current filter." if self._all_entries else "All checks passed."
            )
        else:
            first_iid = next(iter(self._row_items))
            self.tree.selection_set(first_iid)
            self._show_issue_detail(first_iid)

    def _set_detail_text(self, text: str) -> None:
        self._detail_box.configure(state="normal")
        self._detail_box.delete("1.0", tk.END)
        self._detail_box.insert("1.0", text)
        self._detail_box.configure(state="disabled")

    def _show_issue_detail(self, iid: str) -> None:
        row = self._row_items.get(iid)
        if row is None:
            return
        issue = row.issue
        loc = f"Line {issue.line}" if issue.line is not None else "Line —"
        detail = f"[{issue.severity.upper()}] {issue.code} ({issue.source}) · {loc} · {issue.path}\n{issue.message}"
        self._set_detail_text(detail)

    def _on_select(self, _event: tk.Event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self._show_issue_detail(sel[0])

    def _resolve_live_message_index(self, row: _DiagnosticRow) -> int | None:
        """Resolve *row* against the live project/message list, rejecting stale or edited targets."""
        if self._current_project_key() != row.project_key:
            return None
        live_messages = self._get_all_messages()
        for idx, msg in enumerate(live_messages):
            if id(msg) == row.msg_id:
                return idx if msg.content == row.content_snapshot else None
        for idx, msg in enumerate(live_messages):
            if msg.name == row.msg_name and msg.content == row.content_snapshot:
                return idx
        return None

    def _on_double_click(self, _event: tk.Event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        row = self._row_items.get(sel[0])
        if row is None or self._on_jump_to_issue is None:
            return
        live_idx = self._resolve_live_message_index(row)
        if live_idx is None:
            self.run_validation()
            return
        self._on_jump_to_issue(live_idx, row.issue)

    def _copy_report(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self._report_text)
        self._copy_btn.configure(text="Copied ✓")
        self.after(1200, lambda: self.winfo_exists() and self._copy_btn.configure(text="Copy Report"))
