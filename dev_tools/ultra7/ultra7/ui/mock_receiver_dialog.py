"""Non-modal tool window for Ultra7's built-in local Mock MLLP / HTTP / FHIR Receiver."""
from __future__ import annotations

import queue
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from ultra7.formats.highlighting import configure_tags, highlight
from ultra7.formats.pretty_print import pretty_print
from ultra7.mock_receiver import MockHttpServer, MockMllpServer, ReceivedMessage
from ultra7.models import Message
from ultra7.ui.themes import DEFAULT_THEME_NAME, Theme, get_border_color, get_theme
from ultra7.ui.widgets import StatusPill, center_window

_HTTP_RESPONSE_PRESETS: dict[str, tuple[str, str, str]] = {
    "JSON OK (200)": ("200", "application/json", '{"status": "ok"}'),
    "FHIR Outcome OK (200)": (
        "200",
        "application/fhir+json",
        '{"resourceType": "OperationOutcome", "issue": [{"severity": "information", "code": "informational", '
        '"diagnostics": "Bundle accepted"}]}',
    ),
    "FHIR Error (400)": (
        "400",
        "application/fhir+json",
        '{"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "invalid", '
        '"diagnostics": "Validation failed"}]}',
    ),
    "FHIR Outcome Error (200)": (
        "200",
        "application/fhir+json",
        '{"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "processing", '
        '"diagnostics": "Downstream processing error"}]}',
    ),
}


class MockReceiverDialog(tk.Toplevel):
    """Interactive local MLLP/HTTP/FHIR listener window with live capture and project import."""

    def __init__(
        self,
        parent: tk.Misc,
        on_import_message: Callable[[Message], None],
        theme: Theme | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Ultra7 — Mock Receiver")
        self.geometry("940x620")
        self._on_import_message = on_import_message
        self._theme = theme or get_theme(DEFAULT_THEME_NAME)
        self.configure(bg=self._theme.bg)

        self._server: MockMllpServer | MockHttpServer | None = None
        self._incoming: queue.Queue[ReceivedMessage] = queue.Queue()
        self._captured: list[ReceivedMessage] = []
        self._http_content_type = "application/json"

        # Config bar
        cfg = ttk.Frame(self)
        cfg.pack(fill=tk.X, padx=12, pady=(10, 6))

        ttk.Label(cfg, text="Protocol", style="Muted.TLabel").pack(side=tk.LEFT)
        self._proto_var = tk.StringVar(value="mllp")
        self._proto_combo = ttk.Combobox(
            cfg, textvariable=self._proto_var, values=("mllp", "http"), state="readonly", width=7
        )
        self._proto_combo.pack(side=tk.LEFT, padx=(6, 12))
        self._proto_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_proto_change(self._proto_var.get()))

        ttk.Label(cfg, text="Host", style="Muted.TLabel").pack(side=tk.LEFT)
        self._host_var = tk.StringVar(value="127.0.0.1")
        self._host_entry = ttk.Entry(cfg, textvariable=self._host_var, width=12)
        self._host_entry.pack(side=tk.LEFT, padx=(6, 10))

        ttk.Label(cfg, text="Port", style="Muted.TLabel").pack(side=tk.LEFT)
        self._port_var = tk.StringVar(value="2599")
        self._port_entry = ttk.Entry(cfg, textvariable=self._port_var, width=7)
        self._port_entry.pack(side=tk.LEFT, padx=(6, 10))

        ttk.Label(cfg, text="Delay (ms)", style="Muted.TLabel").pack(side=tk.LEFT)
        self._delay_var = tk.StringVar(value="0")
        self._delay_entry = ttk.Entry(cfg, textvariable=self._delay_var, width=6)
        self._delay_entry.pack(side=tk.LEFT, padx=(6, 12))

        self._toggle_btn = ttk.Button(cfg, text="▶ Start", style="Accent.TButton", command=self._toggle_server)
        self._toggle_btn.pack(side=tk.LEFT, padx=(0, 10))

        self._status_pill = StatusPill(cfg, text="○ Stopped", tone="muted", theme=self._theme)
        self._status_pill.pack(side=tk.LEFT)

        # Response config bar
        resp = ttk.Frame(self)
        resp.pack(fill=tk.X, padx=12, pady=(0, 8))
        ttk.Label(resp, text="MLLP ACK", style="Muted.TLabel").pack(side=tk.LEFT)
        self._ack_var = tk.StringVar(value="AA")
        self._ack_combo = ttk.Combobox(
            resp, textvariable=self._ack_var, values=("AA", "CA", "AE", "AR"), state="readonly", width=5
        )
        self._ack_combo.pack(side=tk.LEFT, padx=(6, 14))

        ttk.Label(resp, text="HTTP Preset", style="Muted.TLabel").pack(side=tk.LEFT)
        self._http_preset_var = tk.StringVar(value="JSON OK (200)")
        self._http_preset_combo = ttk.Combobox(
            resp,
            textvariable=self._http_preset_var,
            values=tuple(_HTTP_RESPONSE_PRESETS.keys()),
            state="readonly",
            width=22,
        )
        self._http_preset_combo.pack(side=tk.LEFT, padx=(6, 10))
        self._http_preset_combo.bind("<<ComboboxSelected>>", self._apply_http_preset)

        ttk.Label(resp, text="Status", style="Muted.TLabel").pack(side=tk.LEFT)
        self._http_status_var = tk.StringVar(value="200")
        self._http_status_entry = ttk.Entry(resp, textvariable=self._http_status_var, width=5)
        self._http_status_entry.pack(side=tk.LEFT, padx=(6, 10))

        ttk.Label(resp, text="Body", style="Muted.TLabel").pack(side=tk.LEFT)
        self._http_body_var = tk.StringVar(value='{"status": "ok"}')
        self._http_body_entry = ttk.Entry(resp, textvariable=self._http_body_var, width=26)
        self._http_body_entry.pack(side=tk.LEFT, padx=(6, 0), fill=tk.X, expand=True)

        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=12, pady=(0, 8))

        # Split capture list + preview (with scrollbars on both!)
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 10))

        left = ttk.Frame(paned)
        paned.add(left, weight=0)
        ttk.Label(left, text="RECEIVED MESSAGES", style="Section.TLabel").pack(anchor="w", pady=(0, 4))
        border = get_border_color(self._theme)

        list_wrap = ttk.Frame(left)
        list_wrap.pack(fill=tk.BOTH, expand=True)
        self.listbox = tk.Listbox(
            list_wrap,
            width=30,
            font=("Rubik", 9),
            bd=0,
            highlightthickness=1,
            bg=self._theme.pane_bg,
            fg=self._theme.pane_fg,
            selectbackground=self._theme.select_bg,
            selectforeground=self._theme.select_fg,
            highlightbackground=border,
            highlightcolor=self._theme.accent,
        )
        list_scroll = ttk.Scrollbar(list_wrap, orient=tk.VERTICAL, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=list_scroll.set)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        list_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        left_btns = ttk.Frame(left)
        left_btns.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(left_btns, text="Import to Project", command=self._import_selected).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(left_btns, text="Clear", style="Subtle.TButton", command=self._clear).pack(side=tk.RIGHT)

        right = ttk.Frame(paned)
        paned.add(right, weight=1)
        ttk.Label(right, text="CAPTURED PAYLOAD", style="Section.TLabel").pack(
            anchor="w", padx=(6, 0), pady=(0, 4)
        )
        preview_wrap = ttk.Frame(right)
        preview_wrap.pack(fill=tk.BOTH, expand=True, padx=(6, 0))
        preview_wrap.rowconfigure(0, weight=1)
        preview_wrap.columnconfigure(0, weight=1)
        self.preview_text = tk.Text(
            preview_wrap,
            wrap="none",
            font=("Menlo", 10),
            bd=0,
            padx=8,
            pady=8,
            highlightthickness=1,
            bg=self._theme.pane_bg,
            fg=self._theme.pane_fg,
            selectbackground=self._theme.select_bg,
            selectforeground=self._theme.select_fg,
            highlightbackground=border,
            highlightcolor=self._theme.accent,
        )
        p_vscroll = ttk.Scrollbar(preview_wrap, orient=tk.VERTICAL, command=self.preview_text.yview)
        p_hscroll = ttk.Scrollbar(preview_wrap, orient=tk.HORIZONTAL, command=self.preview_text.xview)
        self.preview_text.configure(yscrollcommand=p_vscroll.set, xscrollcommand=p_hscroll.set)
        self.preview_text.grid(row=0, column=0, sticky="nsew")
        p_vscroll.grid(row=0, column=1, sticky="ns")
        p_hscroll.grid(row=1, column=0, sticky="ew")
        configure_tags(self.preview_text, self._theme)
        self.preview_text.configure(state="disabled")

        self._on_proto_change("mllp")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())
        center_window(self, parent)
        self.after(150, self._poll_incoming)

    def _apply_http_preset(self, _event: tk.Event | None = None) -> None:
        preset = _HTTP_RESPONSE_PRESETS.get(self._http_preset_var.get())
        if preset is None:
            return
        status, ctype, body = preset
        self._http_status_var.set(status)
        self._http_content_type = ctype
        self._http_body_var.set(body)

    def _sync_protocol_controls(self, is_mllp: bool) -> None:
        self._ack_combo.configure(state="readonly" if is_mllp else "disabled")
        self._http_preset_combo.configure(state="disabled" if is_mllp else "readonly")
        http_state = "disabled" if is_mllp else "normal"
        self._http_status_entry.configure(state=http_state)
        self._http_body_entry.configure(state=http_state)

    def _on_proto_change(self, proto: str) -> None:
        if self._server is not None:
            return
        is_mllp = proto == "mllp"
        self._port_var.set("2599" if is_mllp else "8090")
        self._sync_protocol_controls(is_mllp)

    def _set_config_locked(self, locked: bool) -> None:
        is_mllp = self._proto_var.get() == "mllp"
        entry_state = "disabled" if locked else "normal"
        self._proto_combo.configure(state="disabled" if locked else "readonly")
        for widget in (self._host_entry, self._port_entry, self._delay_entry):
            widget.configure(state=entry_state)
        if locked:
            self._ack_combo.configure(state="disabled")
            self._http_preset_combo.configure(state="disabled")
            self._http_status_entry.configure(state="disabled")
            self._http_body_entry.configure(state="disabled")
        else:
            self._sync_protocol_controls(is_mllp)

    def _toggle_server(self) -> None:
        if self._server is not None:
            self.stop_server()
            return
        host = self._host_var.get().strip() or "127.0.0.1"
        try:
            port = int(self._port_var.get().strip())
        except ValueError:
            messagebox.showerror("Mock Receiver", "Port must be an integer.", parent=self)
            return
        try:
            delay_ms = max(0, int(self._delay_var.get().strip() or "0"))
        except ValueError:
            delay_ms = 0

        proto = self._proto_var.get()
        try:
            if proto == "mllp":
                srv: MockMllpServer | MockHttpServer = MockMllpServer(
                    host,
                    port,
                    ack_code=self._ack_var.get(),
                    delay_ms=delay_ms,
                    on_message=self._incoming.put,
                )
            else:
                try:
                    status = int(self._http_status_var.get().strip() or "200")
                except ValueError:
                    status = 200
                srv = MockHttpServer(
                    host,
                    port,
                    status_code=status,
                    response_body=self._http_body_var.get(),
                    content_type=self._http_content_type,
                    delay_ms=delay_ms,
                    on_message=self._incoming.put,
                )
            bound_port = srv.start()
        except OSError as exc:
            messagebox.showerror("Mock Receiver", f"Could not start listener: {exc}", parent=self)
            return

        self._server = srv
        self._set_config_locked(True)
        self._toggle_btn.configure(text="■ Stop", style="Danger.TButton")
        self._status_pill.set_state(text=f"● Listening ({proto.upper()}) :{bound_port}", tone="ok")

    def stop_server(self) -> None:
        if self._server is not None:
            self._server.stop()
            self._server = None
        self._set_config_locked(False)
        self._toggle_btn.configure(text="▶ Start", style="Accent.TButton")
        self._status_pill.set_state(text="○ Stopped", tone="muted")

    def _poll_incoming(self) -> None:
        try:
            while True:
                msg = self._incoming.get_nowait()
                self._captured.append(msg)
                label = f"[{msg.timestamp}] {msg.protocol.upper()} from {msg.remote}"
                self.listbox.insert(tk.END, label)
                self.listbox.see(tk.END)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self._poll_incoming)

    def _on_select(self, _event: tk.Event) -> None:
        sel = self.listbox.curselection()
        if not sel:
            return
        msg = self._captured[sel[0]]
        display = msg.content
        try:
            display = pretty_print(msg.content, msg.detected_format)
        except ValueError:
            display = msg.content.replace("\r", "\n")
        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", tk.END)
        self.preview_text.insert("1.0", display)
        highlight(self.preview_text, msg.detected_format)
        self.preview_text.configure(state="disabled")

    def _import_selected(self) -> None:
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo("Mock Receiver", "Select a received message first.", parent=self)
            return
        msg = self._captured[sel[0]]
        self._on_import_message(
            Message(
                name=f"Captured {msg.timestamp}",
                format=msg.detected_format,
                content=msg.content,
            )
        )

    def _clear(self) -> None:
        self._captured.clear()
        self.listbox.delete(0, tk.END)
        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", tk.END)
        self.preview_text.configure(state="disabled")

    def _on_close(self) -> None:
        self.stop_server()
        self.destroy()
