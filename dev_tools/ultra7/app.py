"""Ultra7 entry point — window chrome, layout, and wiring between UI panels.

Run with:
    cd dev_tools/ultra7
    uv run python app.py
"""
from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable

from ultra7.export import extension_for, sanitize_filename, unique_filename
from ultra7.models import Endpoint, Message, MllpMode, Project
from ultra7.senders.base import SendResult
from ultra7.senders.connectivity import INTEGRATION_HUB_PRESETS
from ultra7.settings import (
    MAX_EDITOR_FONT_SIZE,
    MIN_EDITOR_FONT_SIZE,
    AppPreferences,
    load_preferences,
    save_preferences,
)
from ultra7.storage import ProjectStore, project_filename
from ultra7.templates import BUILTIN_TEMPLATES, create_message_from_template
from ultra7.ui.diff_dialog import DiffDialog
from ultra7.ui.editor_pane import EditorPane
from ultra7.ui.endpoint_dialog import EndpointDialog
from ultra7.ui.help_dialog import AboutDialog, HelpDialog
from ultra7.ui.log_panel import LogPanel
from ultra7.ui.mock_receiver_dialog import MockReceiverDialog
from ultra7.ui.preferences_dialog import PreferencesDialog
from ultra7.ui.send_controls import SendControls
from ultra7.ui.sidebar import Sidebar
from ultra7.ui.themes import (
    THEMES,
    Theme,
    blend_colors,
    get_accent_fg,
    get_border_color,
    get_hover_bg,
    get_muted_fg,
    get_semantic_colors,
    get_theme,
)
from ultra7.ui.validation_dialog import ValidationDialog
from ultra7.ui.widgets import StatusPill, WelcomePanel, attach_tooltip, create_app_icon
from ultra7.validation import validate_project_messages

# DHCW brand colours.
DHCW_NAVY = "#1B294A"
DHCW_BLUE = "#12A3C9"
DHCW_YELLOW = "#F8CA4D"
NHS_BLUE = "#325083"
BG = "#F5F7FA"

_SIDEBAR_EXPANDED_WIDTH = 240
_EDITOR_LOG_SASH_HEIGHT = 500


def _project_key(name: str) -> str:
    """Return the normalized ProjectStore filename stem matching Sidebar rows."""
    return Path(project_filename(name)).stem


def _format_endpoint_summary(endpoint: Endpoint) -> str:
    if not endpoint.is_configured:
        return "No endpoint configured — click Configure Endpoint…"
    if endpoint.kind == "mllp":
        mode_tag = {"stream": " (Stream)", "pipelined": " (Pipelined)"}.get(endpoint.mllp_mode, "")
        return f"MLLP{mode_tag} · {endpoint.host}:{endpoint.port}"
    return f"{endpoint.kind.upper()} · {endpoint.url}"


class Ultra7App(tk.Tk):
    """Top-level Ultra7 window."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Ultra7 — NHS Wales Integration Hub Endpoint Tester")
        self._prefs: AppPreferences = load_preferences()
        self.geometry(self._prefs.window_geometry or "1240x820")
        self.minsize(920, 600)
        self.configure(bg=BG)

        # Crisp embedded DHCW-branded Ultra7 window icon.
        try:
            self._app_icon = create_app_icon(self)
            self.iconphoto(True, self._app_icon)
        except tk.TclError:
            self._app_icon = None  # type: ignore[assignment]

        self.store = ProjectStore()
        self.current_project: Project | None = None
        self._dirty = False
        self._theme: Theme = get_theme(self._prefs.theme)
        self._mock_receiver_win: MockReceiverDialog | None = None
        self._validation_win: ValidationDialog | None = None
        self._help_win: HelpDialog | None = None
        self._prefs_win: PreferencesDialog | None = None
        self._endpoint_dialog: EndpointDialog | None = None
        self._log_visible = self._prefs.log_visible
        self._saved_log_sash = self._prefs.editor_log_sash

        self._build_menu()
        self._build_layout()
        self._bind_shortcuts()
        self._refresh_sidebar()
        self._apply_preferences(self._prefs, save=False)
        if self._prefs.default_left_view == "structure":
            self.editor_pane.set_left_view("structure")
        if not self._prefs.sidebar_visible:
            self._toggle_sidebar()
        if not self._prefs.log_visible:
            self.after_idle(self._apply_initial_log_hidden)
        if self._prefs.last_project and self.store.exists(self._prefs.last_project):
            self._select_project(self._prefs.last_project)
            self.sidebar.set_projects(self.store.list_projects(), select=self._prefs.last_project)

    # -- construction ----------------------------------------------------------

    def _build_menu(self) -> None:
        accel = "Cmd" if sys.platform == "darwin" else "Ctrl"
        menubar = tk.Menu(self)
        file_menu = tk.Menu(menubar, tearoff=False)
        file_menu.add_command(label="New Project", command=self._new_project)
        file_menu.add_command(label="Save Project", accelerator=f"{accel}+S", command=self._save_current_project)
        file_menu.add_separator()
        file_menu.add_command(label="Export Selected Message(s)…", command=self._export_selected_messages)
        file_menu.add_command(label="Export Messages…", command=self._export_messages)
        file_menu.add_separator()
        file_menu.add_command(label="Preferences…", accelerator=f"{accel}+,", command=self._open_preferences)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self._on_exit)
        menubar.add_cascade(label="File", menu=file_menu)

        view_menu = tk.Menu(menubar, tearoff=False)
        view_menu.add_command(label="Toggle Sidebar", accelerator=f"{accel}+B", command=self._toggle_sidebar)
        view_menu.add_command(
            label="Toggle Structure View", accelerator=f"{accel}+T", command=self._toggle_structure_view
        )
        view_menu.add_command(label="Toggle Log Panel", accelerator=f"{accel}+L", command=self._toggle_log_panel)
        view_menu.add_separator()
        view_menu.add_command(
            label="Increase Editor Font", accelerator=f"{accel}++", command=lambda: self._adjust_editor_font(1)
        )
        view_menu.add_command(
            label="Decrease Editor Font", accelerator=f"{accel}+-", command=lambda: self._adjust_editor_font(-1)
        )
        view_menu.add_command(
            label="Reset Editor Font", accelerator=f"{accel}+0", command=self._reset_editor_font
        )
        menubar.add_cascade(label="View", menu=view_menu)

        tools_menu = tk.Menu(menubar, tearoff=False)
        tools_menu.add_command(label="Find / Replace…", accelerator=f"{accel}+F", command=self._open_find)
        tools_menu.add_command(label="Pretty Print", accelerator=f"{accel}+Shift+F", command=self._pretty_print)
        tools_menu.add_separator()
        tools_menu.add_command(
            label="Validate Message…", accelerator=f"{accel}+Shift+V", command=lambda: self._open_validation(False)
        )
        tools_menu.add_command(
            label="Validate All Messages…", command=lambda: self._open_validation(True)
        )
        tools_menu.add_separator()
        tools_menu.add_command(label="Compare Messages…", command=self._compare_messages)
        tools_menu.add_command(label="Scrub PII (Anonymise)", command=self._scrub_pii)
        tools_menu.add_command(label="Preview Iteration Sends…", command=self._preview_iterations)
        tools_menu.add_separator()
        tools_menu.add_command(label="Mock Receiver…", command=self._open_mock_receiver)
        menubar.add_cascade(label="Tools", menu=tools_menu)

        self._theme_var = tk.StringVar(value=self._prefs.theme)
        theme_menu = tk.Menu(menubar, tearoff=False)
        for theme in THEMES:
            theme_menu.add_radiobutton(
                label=theme.name,
                value=theme.name,
                variable=self._theme_var,
                command=lambda name=theme.name: self._apply_theme(name),  # type: ignore[misc]
            )
        theme_menu.add_separator()
        theme_menu.add_command(label="Fonts & Preferences…", accelerator=f"{accel}+,", command=self._open_preferences)
        menubar.add_cascade(label="Theme", menu=theme_menu)

        help_menu = tk.Menu(menubar, tearoff=False)
        help_menu.add_command(label="Ultra7 Help Guide", accelerator="F1", command=lambda: self._open_help())
        help_menu.add_command(label="Keyboard Shortcuts", command=lambda: self._open_help("shortcuts"))
        help_menu.add_command(label="HL7 v2.x Quick Reference", command=lambda: self._open_help("hl7-reference"))
        help_menu.add_command(label="FHIR R4 / R4B Quick Reference", command=lambda: self._open_help("fhir-reference"))
        help_menu.add_separator()
        help_menu.add_command(label="About Ultra7", command=self._open_about)
        menubar.add_cascade(label="Help", menu=help_menu)

        self.configure(menu=menubar)
        self.protocol("WM_DELETE_WINDOW", self._on_exit)
        if sys.platform == "darwin":
            try:
                self.createcommand("tk::mac::ShowPreferences", self._open_preferences)
                self.createcommand("tk::mac::Quit", self._on_exit)
            except tk.TclError:
                pass

    def _is_main_window_focused(self, event: tk.Event) -> bool:
        widget = getattr(event, "widget", None)
        if widget is None:
            return True
        try:
            return widget.winfo_toplevel() is self
        except tk.TclError:
            return False

    def _bind_main_shortcut(self, sequence: str, fn: Callable[[], None]) -> None:
        def _handler(event: tk.Event) -> None:
            if self._is_main_window_focused(event):
                fn()

        self.bind_all(sequence, _handler)

    def _handle_send_once_shortcut(self) -> None:
        if self.current_project is not None and not self._is_endpoint_dialog_open():
            self.send_controls._start_send_once()  # noqa: SLF001

    def _bind_shortcuts(self) -> None:
        mod = "Command" if sys.platform == "darwin" else "Control"
        self._bind_main_shortcut(f"<{mod}-s>", self._save_current_project)
        self._bind_main_shortcut(f"<{mod}-Shift-N>", self._new_project)
        self._bind_main_shortcut(f"<{mod}-e>", self._configure_endpoint)
        self.bind_all(f"<{mod}-comma>", lambda _e: self._open_preferences())
        self._bind_main_shortcut(f"<{mod}-f>", self._open_find)
        self._bind_main_shortcut(f"<{mod}-Shift-F>", self._pretty_print)
        self._bind_main_shortcut(f"<{mod}-Shift-V>", lambda: self._open_validation(False))
        self._bind_main_shortcut(f"<{mod}-b>", self._toggle_sidebar)
        self._bind_main_shortcut(f"<{mod}-t>", self._toggle_structure_view)
        self._bind_main_shortcut(f"<{mod}-l>", self._toggle_log_panel)
        self.bind_all(f"<{mod}-equal>", lambda _e: self._adjust_editor_font(1))
        self.bind_all(f"<{mod}-plus>", lambda _e: self._adjust_editor_font(1))
        self.bind_all(f"<{mod}-minus>", lambda _e: self._adjust_editor_font(-1))
        self.bind_all(f"<{mod}-0>", lambda _e: self._reset_editor_font())
        self._bind_main_shortcut(f"<{mod}-Return>", self._handle_send_once_shortcut)
        self.bind_all("<F1>", lambda _e: self._open_help())

    def _build_layout(self) -> None:
        main = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        main.pack(fill=tk.BOTH, expand=True)
        self._main_pane = main
        self._sidebar_visible = True
        self._sidebar_expanded_width = self._prefs.sidebar_width

        self.sidebar = Sidebar(
            main,
            on_select=self._select_project,
            on_new=self._new_project,
            on_remove=self._remove_project,
            on_run_selected=self._run_selected_projects,
            on_rename=self._rename_project,
            on_duplicate=self._duplicate_project,
        )
        main.add(self.sidebar, weight=0)

        right = ttk.Frame(main)
        main.add(right, weight=1)
        self._right_container = right

        header = ttk.Frame(right)
        header.pack(fill=tk.X, padx=10, pady=(10, 8))
        sidebar_btn = ttk.Button(header, text="☰", width=3, style="Subtle.TButton", command=self._toggle_sidebar)
        sidebar_btn.pack(side=tk.LEFT, padx=(0, 10))
        attach_tooltip(sidebar_btn, "Toggle Projects sidebar (Cmd/Ctrl+B)")

        title_box = ttk.Frame(header)
        title_box.pack(side=tk.LEFT, fill=tk.Y)
        title_row = ttk.Frame(title_box)
        title_row.pack(anchor="w")
        self._project_label_var = tk.StringVar(value="No project selected")
        self._project_title_label = ttk.Label(
            title_row, textvariable=self._project_label_var, font=("Rubik", 14, "bold")
        )
        self._project_title_label.pack(side=tk.LEFT)
        self._endpoint_pill = StatusPill(
            title_row,
            text="",
            tone="muted",
            theme=self._theme,
            clickable=True,
            command=self._configure_endpoint,
        )
        self._endpoint_summary_var = tk.StringVar(value="Select or create a project in the sidebar")
        ttk.Label(title_box, textvariable=self._endpoint_summary_var, style="Muted.TLabel").pack(anchor="w")

        help_btn = ttk.Button(header, text="?", width=3, style="Subtle.TButton", command=self._open_help)
        help_btn.pack(side=tk.RIGHT, padx=(6, 0))
        attach_tooltip(help_btn, "Open Built-in Help Guide (F1)")

        self._save_btn = ttk.Button(header, text="Save", style="Accent.TButton", command=self._save_current_project)
        self._save_btn.pack(side=tk.RIGHT, padx=(6, 0))
        attach_tooltip(self._save_btn, "Save current project (Cmd/Ctrl+S)")

        self._configure_endpoint_btn = ttk.Button(
            header, text="Configure Endpoint…", command=self._configure_endpoint
        )
        self._configure_endpoint_btn.pack(side=tk.RIGHT)
        attach_tooltip(self._configure_endpoint_btn, "Configure MLLP, REST/FHIR, or SOAP endpoint (Cmd/Ctrl+E)")

        ttk.Separator(right, orient=tk.HORIZONTAL).pack(fill=tk.X, padx=10, pady=(0, 2))

        self._welcome_panel = WelcomePanel(
            right,
            on_new_project=self._new_project,
            on_quick_preset=self._create_quick_start_project,
            on_open_mock=self._open_mock_receiver,
            on_open_help=lambda: self._open_help(),
        )

        body = ttk.PanedWindow(right, orient=tk.VERTICAL)
        self._body_pane = body

        self.editor_pane = EditorPane(
            body,
            on_change=self._mark_dirty,
            on_validate=lambda: self._open_validation(False),
            get_endpoint=self._get_current_endpoint,
        )
        body.add(self.editor_pane, weight=3)

        bottom = ttk.Frame(body)
        self._bottom_pane = bottom
        self.send_controls = SendControls(
            bottom,
            get_endpoint=self._require_endpoint,
            get_messages=self.editor_pane.get_messages,
            get_selected_messages=self.editor_pane.get_selected_messages,
            on_result=self._log_result,
            on_info=self._log_info,
            on_change=self._mark_dirty,
            on_mllp_mode_change=self._handle_inline_mllp_mode_change,
            on_unconfigured_endpoint=self._prompt_configure_endpoint,
            on_before_send=self._confirm_before_send,
            on_before_batch_send=self._confirm_before_batch_send,
        )
        self.send_controls.pack(fill=tk.X, padx=4, pady=4)

        self.log_panel = LogPanel(bottom)
        if self._log_visible:
            self.log_panel.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 4))

        body.add(bottom, weight=1)

        self._set_project_controls_enabled(False)
        self._show_welcome_or_workspace()
        self.after_idle(self._restore_initial_sidebar_sash)

    def _restore_initial_sidebar_sash(self) -> None:
        if self._sidebar_visible and len(self._main_pane.panes()) > 1:
            self._main_pane.sashpos(0, self._sidebar_expanded_width)

    def _toggle_sidebar(self) -> None:
        if self._sidebar_visible:
            if self._main_pane.winfo_ismapped() and len(self._main_pane.panes()) > 1:
                pos = self._main_pane.sashpos(0)
                if pos > 80:
                    self._sidebar_expanded_width = pos
            self._main_pane.forget(self.sidebar)
        else:
            self._main_pane.insert(0, self.sidebar, weight=0)
            if self._main_pane.winfo_ismapped() and len(self._main_pane.panes()) > 1:
                self._main_pane.sashpos(0, self._sidebar_expanded_width)
            else:
                self.after_idle(self._restore_initial_sidebar_sash)
        self._sidebar_visible = not self._sidebar_visible

    def _toggle_structure_view(self) -> None:
        self.editor_pane.toggle_left_view()

    def _apply_theme(self, name: str, *, save: bool = True) -> None:
        theme = get_theme(name)
        self._theme = theme
        self._prefs.theme = theme.name
        self._theme_var.set(theme.name)
        self.configure(bg=theme.bg)
        border_color = get_border_color(theme)
        muted_fg = get_muted_fg(theme)
        hover_bg = get_hover_bg(theme)
        accent_fg = get_accent_fg(theme)
        accent_hover = blend_colors(theme.accent, accent_fg, 0.14)
        disabled_bg = blend_colors(theme.pane_bg, theme.bg, 0.5)
        colors = get_semantic_colors(theme)

        ui_family = self._prefs.ui_font_family
        ui_size = self._prefs.ui_font_size
        small_size = max(8, ui_size - 1)
        section_size = max(7, ui_size - 2)
        self._project_title_label.configure(font=(ui_family, ui_size + 4, "bold"))

        style = ttk.Style(self)
        if style.theme_use() != "clam":
            style.theme_use("clam")
        style.configure(".", background=theme.bg, foreground=theme.fg, font=(ui_family, ui_size))
        style.configure("TFrame", background=theme.bg)
        style.configure("TLabel", background=theme.bg, foreground=theme.fg, font=(ui_family, ui_size))
        style.configure("Muted.TLabel", background=theme.bg, foreground=muted_fg, font=(ui_family, small_size))
        style.configure(
            "Section.TLabel", background=theme.bg, foreground=muted_fg, font=(ui_family, section_size, "bold")
        )
        style.configure("TCheckbutton", background=theme.bg, foreground=theme.fg, font=(ui_family, small_size))
        style.map("TCheckbutton", background=[("active", theme.bg)])

        style.configure(
            "TButton",
            background=theme.pane_bg,
            foreground=theme.fg,
            bordercolor=border_color,
            lightcolor=theme.pane_bg,
            darkcolor=theme.pane_bg,
            focuscolor=theme.accent,
            borderwidth=1,
            relief="flat",
            padding=(10, 5),
            font=(ui_family, small_size),
        )
        style.map(
            "TButton",
            background=[("disabled", disabled_bg), ("pressed", hover_bg), ("active", hover_bg)],
            foreground=[("disabled", muted_fg)],
            bordercolor=[("focus", theme.accent), ("active", theme.accent)],
        )

        style.configure(
            "Accent.TButton",
            background=theme.accent,
            foreground=accent_fg,
            bordercolor=theme.accent,
            lightcolor=theme.accent,
            darkcolor=theme.accent,
            focuscolor=accent_fg,
            borderwidth=1,
            relief="flat",
            padding=(12, 5),
            font=(ui_family, small_size, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[("disabled", disabled_bg), ("pressed", accent_hover), ("active", accent_hover)],
            foreground=[("disabled", muted_fg), ("pressed", accent_fg), ("active", accent_fg)],
            bordercolor=[("disabled", border_color)],
        )

        style.configure(
            "Subtle.TButton",
            background=theme.bg,
            foreground=theme.fg,
            bordercolor=theme.bg,
            lightcolor=theme.bg,
            darkcolor=theme.bg,
            borderwidth=0,
            relief="flat",
            padding=(8, 4),
            font=(ui_family, small_size),
        )
        style.map(
            "Subtle.TButton",
            background=[("disabled", theme.bg), ("active", hover_bg), ("pressed", hover_bg)],
            foreground=[("disabled", muted_fg)],
        )

        style.configure(
            "Danger.TButton",
            background=theme.pane_bg,
            foreground=colors["danger"],
            bordercolor=border_color,
            lightcolor=theme.pane_bg,
            darkcolor=theme.pane_bg,
            borderwidth=1,
            relief="flat",
            padding=(10, 5),
            font=(ui_family, small_size),
        )
        style.map(
            "Danger.TButton",
            background=[("disabled", disabled_bg), ("active", colors["danger"]), ("pressed", colors["danger"])],
            foreground=[("disabled", muted_fg), ("active", "#FFFFFF"), ("pressed", "#FFFFFF")],
            bordercolor=[("active", colors["danger"])],
        )

        style.configure(
            "TEntry",
            fieldbackground=theme.pane_bg,
            foreground=theme.pane_fg,
            insertcolor=theme.pane_fg,
            bordercolor=border_color,
            lightcolor=theme.pane_bg,
            darkcolor=theme.pane_bg,
            padding=(8, 5),
            relief="flat",
            font=(ui_family, ui_size),
        )
        style.map(
            "TEntry",
            bordercolor=[("focus", theme.accent)],
            fieldbackground=[("disabled", disabled_bg)],
            foreground=[("disabled", muted_fg)],
        )

        style.configure(
            "TSpinbox",
            fieldbackground=theme.pane_bg,
            foreground=theme.pane_fg,
            background=theme.pane_bg,
            arrowcolor=muted_fg,
            bordercolor=border_color,
            padding=(6, 4),
            relief="flat",
            font=(ui_family, ui_size),
        )
        style.map("TSpinbox", bordercolor=[("focus", theme.accent)])

        style.configure(
            "TCombobox",
            fieldbackground=theme.pane_bg,
            background=theme.pane_bg,
            foreground=theme.pane_fg,
            arrowcolor=muted_fg,
            bordercolor=border_color,
            padding=(6, 4),
            relief="flat",
            font=(ui_family, small_size),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", theme.pane_bg)],
            foreground=[("readonly", theme.pane_fg)],
            selectbackground=[("readonly", theme.pane_bg)],
            selectforeground=[("readonly", theme.pane_fg)],
            bordercolor=[("focus", theme.accent), ("active", theme.accent)],
        )

        style.configure(
            "TMenubutton",
            background=theme.pane_bg,
            foreground=theme.fg,
            bordercolor=border_color,
            arrowcolor=muted_fg,
            padding=(8, 5),
            relief="flat",
            font=(ui_family, small_size),
        )
        style.map("TMenubutton", background=[("active", hover_bg)], bordercolor=[("active", theme.accent)])

        style.configure("TPanedwindow", background=border_color, sashwidth=4, sashrelief="flat")
        style.configure(
            "TScrollbar",
            background=border_color,
            troughcolor=theme.pane_bg,
            bordercolor=theme.pane_bg,
            lightcolor=border_color,
            darkcolor=border_color,
            arrowcolor=muted_fg,
            arrowsize=0,
            relief="flat",
            borderwidth=0,
        )
        style.map("TScrollbar", background=[("active", muted_fg), ("pressed", theme.accent)])
        style.configure("Horizontal.TSeparator", background=border_color)
        style.configure("Vertical.TSeparator", background=border_color)
        style.configure(
            "Treeview",
            background=theme.pane_bg,
            foreground=theme.pane_fg,
            fieldbackground=theme.pane_bg,
            bordercolor=border_color,
            lightcolor=theme.pane_bg,
            darkcolor=theme.pane_bg,
            font=(ui_family, small_size),
            rowheight=self._prefs.tree_row_height,
        )
        style.map(
            "Treeview",
            background=[("selected", theme.select_bg)],
            foreground=[("selected", theme.select_fg)],
        )
        style.configure(
            "Treeview.Heading",
            background=theme.bg,
            foreground=muted_fg,
            bordercolor=border_color,
            lightcolor=theme.bg,
            darkcolor=theme.bg,
            font=(ui_family, section_size, "bold"),
            relief="flat",
        )

        self.option_add("*TCombobox*Listbox.background", theme.pane_bg)
        self.option_add("*TCombobox*Listbox.foreground", theme.pane_fg)
        self.option_add("*TCombobox*Listbox.selectBackground", theme.select_bg)
        self.option_add("*TCombobox*Listbox.selectForeground", theme.select_fg)

        self.editor_pane.apply_theme(theme)
        self.log_panel.apply_theme(theme)
        self.sidebar.apply_theme(theme)
        self._endpoint_pill.apply_theme(theme, ui_family, ui_size)
        if save:
            save_preferences(self._prefs)

    def _apply_preferences(self, prefs: AppPreferences, *, save: bool = True) -> None:
        self._prefs = prefs
        self._apply_theme(prefs.theme, save=False)
        self.editor_pane.apply_preferences(prefs)
        self.log_panel.apply_preferences(prefs)
        self.sidebar.apply_preferences(prefs)
        if save:
            save_preferences(self._prefs)

    def _open_preferences(self) -> None:
        if self._prefs_win is not None and self._prefs_win.winfo_exists():
            self._prefs_win.lift()
            self._prefs_win.focus_set()
            return
        original = AppPreferences.from_dict(self._prefs.to_dict())
        self._prefs_win = PreferencesDialog(
            self,
            original,
            on_apply=lambda updated: self._apply_preferences(updated, save=True),
        )
        self._prefs_win.lift()
        self._prefs_win.focus_set()

    def _adjust_editor_font(self, delta: int) -> None:
        new_size = max(MIN_EDITOR_FONT_SIZE, min(MAX_EDITOR_FONT_SIZE, self._prefs.editor_font_size + delta))
        if new_size != self._prefs.editor_font_size:
            self._prefs.editor_font_size = new_size
            self._apply_preferences(self._prefs, save=True)

    def _reset_editor_font(self) -> None:
        default_size = AppPreferences().editor_font_size
        if self._prefs.editor_font_size != default_size:
            self._prefs.editor_font_size = default_size
            self._apply_preferences(self._prefs, save=True)

    # -- project lifecycle -------------------------------------------------------

    def _refresh_sidebar(self, select: str | None = None) -> None:
        names = self.store.list_projects()
        self.sidebar.set_projects(names, select=select)

    def _is_endpoint_dialog_open(self) -> bool:
        if self._endpoint_dialog is not None and self._endpoint_dialog.winfo_exists():
            self._endpoint_dialog.lift()
            self._endpoint_dialog.focus_set()
            return True
        return False

    def _new_project(self) -> None:
        if self._is_endpoint_dialog_open():
            return
        name = simpledialog.askstring("New Project", "Project name:", parent=self)
        if not name:
            return
        if self.store.exists(name):
            messagebox.showerror("Ultra7", f"A project named '{name}' already exists.")
            return
        project = Project(name=name)
        self.store.save(project)
        self._refresh_sidebar(select=name)
        self._load_project(project)

    def _select_project(self, name: str) -> None:
        if self._is_endpoint_dialog_open():
            if self.current_project is not None:
                self._refresh_sidebar(select=self.current_project.name)
            return
        if self.current_project and self.current_project.name == name:
            return
        self._save_if_dirty()
        try:
            project = self.store.load(name)
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("Ultra7", f"Could not load project '{name}': {exc}")
            return
        self._load_project(project)

    def _show_welcome_or_workspace(self) -> None:
        if self.current_project is None:
            self._body_pane.pack_forget()
            if self._welcome_panel.winfo_manager() != "pack":
                self._welcome_panel.pack(fill=tk.BOTH, expand=True)
        else:
            self._welcome_panel.pack_forget()
            if self._body_pane.winfo_manager() != "pack":
                self._body_pane.pack(fill=tk.BOTH, expand=True)
            if self._log_visible:
                if self.log_panel.winfo_manager() != "pack":
                    self.log_panel.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 4))
                self.after_idle(lambda: self._body_pane.sashpos(0, self._saved_log_sash))
            else:
                self.log_panel.pack_forget()
                self.after_idle(self._collapse_log_sash)

    def _create_quick_start_project(self, preset_name: str) -> None:
        """One-click welcome flow: create a pre-configured project with a matching synthetic template."""
        if self._is_endpoint_dialog_open():
            return
        preset_map = dict(INTEGRATION_HUB_PRESETS)
        endpoint = preset_map.get(preset_name)
        if endpoint is None:
            return
        base_name = preset_name.split(" (", 1)[0].replace("→", "to")
        name = base_name
        suffix = 2
        while self.store.exists(name):
            name = f"{base_name} {suffix}"
            suffix += 1

        template_by_preset = {
            "PHW → MPI (MLLP :2575)": "hl7-adt-a01",
            "WPAS → PROMS (REST :8084)": "wpas-proms-xml",
            "Promptly FHIR Mock (REST :8086)": "proms-fhir-bundle",
            "RISP → WRRS (REST :8085)": "risp-rest-json",
        }
        tmpl_id = template_by_preset.get(preset_name)
        tmpl = next((t for t in BUILTIN_TEMPLATES if t.id == tmpl_id), None)
        messages = [create_message_from_template(tmpl)] if tmpl is not None else []
        project = Project(name=name, endpoint=Endpoint.from_dict(endpoint.to_dict()), messages=messages)
        self.store.save(project)
        self._refresh_sidebar(select=name)
        self._load_project(project)
        if messages:
            self.editor_pane._refresh_listbox(select=0)  # noqa: SLF001

    def _rename_project(self, old_name: str) -> None:
        if self._is_endpoint_dialog_open():
            return
        new_name = simpledialog.askstring("Rename Project", f"New name for '{old_name}':", parent=self)
        if not new_name or new_name.strip() == old_name:
            return
        new_name = new_name.strip()
        try:
            old_file = project_filename(old_name)
            new_file = project_filename(new_name)
        except ValueError as exc:
            messagebox.showerror("Ultra7", str(exc))
            return
        if new_file != old_file and self.store.exists(new_name):
            messagebox.showerror("Ultra7", f"A project named '{new_name}' already exists.")
            return
        active = self.current_project
        is_active = active is not None and project_filename(active.name) == old_file
        if is_active and active is not None:
            self._save_if_dirty()
            project = active
        else:
            try:
                project = self.store.load(old_name)
            except (OSError, ValueError, KeyError) as exc:
                messagebox.showerror("Ultra7", f"Could not load project '{old_name}': {exc}")
                return
        project.name = new_name
        self.store.save(project)
        if new_file != old_file:
            self.store.delete(old_name)
        if is_active:
            self._refresh_sidebar(select=_project_key(new_name))
            self._load_project(project)
        else:
            active_key = _project_key(self.current_project.name) if self.current_project is not None else None
            self._refresh_sidebar(select=active_key)

    def _duplicate_project(self, source_name: str) -> None:
        if self._is_endpoint_dialog_open():
            return
        self._save_if_dirty()
        try:
            src = self.store.load(source_name)
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("Ultra7", f"Could not duplicate project '{source_name}': {exc}")
            return
        copy_name = f"{source_name} copy"
        suffix = 2
        while self.store.exists(copy_name):
            copy_name = f"{source_name} copy {suffix}"
            suffix += 1
        cloned = Project.from_dict(src.to_dict())
        cloned.name = copy_name
        self.store.save(cloned)
        self._refresh_sidebar(select=copy_name)
        self._load_project(cloned)

    def _remove_project(self, name: str) -> None:
        if self._is_endpoint_dialog_open():
            return
        if not messagebox.askyesno("Ultra7", f"Remove project '{name}'? This cannot be undone."):
            return
        self.store.delete(name)
        if self.current_project and self.current_project.name == name:
            self.current_project = None
            self._dirty = False
            self._update_window_title()
            self._project_label_var.set("No project selected")
            self._endpoint_summary_var.set("Select or create a project in the sidebar")
            self._endpoint_pill.pack_forget()
            self.editor_pane.set_messages([])
            self._set_project_controls_enabled(False)
            self._show_welcome_or_workspace()
            if self._validation_win is not None and self._validation_win.winfo_exists():
                self._validation_win.run_validation()
        self._refresh_sidebar()

    def _load_project(self, project: Project) -> None:
        self.current_project = project
        self._dirty = False
        self._project_label_var.set(project.name)
        self._show_welcome_or_workspace()
        self.editor_pane.set_messages(project.messages)
        self.send_controls.set_repeat_and_delay(project.repeat_count, project.delay_ms)
        self._set_project_controls_enabled(True)
        self._refresh_endpoint_ui()
        self._update_window_title()
        if self._validation_win is not None and self._validation_win.winfo_exists():
            self._validation_win.run_validation()

    def _update_window_title(self) -> None:
        if self.current_project is None:
            self.title("Ultra7 — NHS Wales Integration Hub Endpoint Tester")
            self._save_btn.configure(text="Save")
            return
        marker = " •" if self._dirty else ""
        self.title(f"Ultra7 — {self.current_project.name}{marker}")
        self._save_btn.configure(text="Save •" if self._dirty else "Save")

    def _refresh_endpoint_ui(self) -> None:
        if self.current_project is None:
            self._endpoint_summary_var.set("Select or create a project in the sidebar")
            self._endpoint_pill.pack_forget()
            self._configure_endpoint_btn.configure(style="TButton")
            return
        endpoint = self.current_project.endpoint
        self._endpoint_summary_var.set(_format_endpoint_summary(endpoint))
        if endpoint.is_configured:
            if endpoint.kind == "mllp":
                mode_tag = {"stream": " · Stream", "pipelined": " · Pipelined"}.get(endpoint.mllp_mode, "")
                pill_text = f"MLLP{mode_tag}"
            else:
                pill_text = endpoint.kind.upper()
            self._endpoint_pill.set_state(text=pill_text, tone="info")
            self._configure_endpoint_btn.configure(style="TButton")
        else:
            self._endpoint_pill.set_state(text="Unconfigured", tone="warn")
            self._configure_endpoint_btn.configure(style="Accent.TButton")
        self._endpoint_pill.pack(side=tk.LEFT, padx=(8, 0))
        self.send_controls.sync_endpoint(endpoint)
        self.editor_pane.refresh_validation()

    def _handle_inline_mllp_mode_change(self, mode: MllpMode) -> None:
        if self.current_project is None or self.current_project.endpoint.kind != "mllp":
            return
        self.current_project.endpoint.mllp_mode = mode
        self._refresh_endpoint_ui()
        self._mark_dirty()

    def _prompt_configure_endpoint(self) -> bool:
        """Open Configure Endpoint when sending on an unconfigured flow; returns True if configured."""
        if self.current_project is None:
            return False
        target_project = self.current_project
        self._configure_endpoint()
        return self.current_project is target_project and target_project.endpoint.is_configured

    def _save_current_project(self) -> None:
        if self.current_project is None:
            return
        self.current_project.messages = self.editor_pane.get_messages()
        self.current_project.repeat_count = self.send_controls.get_repeat_count()
        self.current_project.delay_ms = self.send_controls.get_delay_ms()
        self.store.save(self.current_project)
        self._dirty = False
        self._update_window_title()
        self._save_btn.configure(text="Saved ✓")
        self.after(1200, self._restore_title_after_save)

    def _restore_title_after_save(self) -> None:
        if self.winfo_exists():
            self._update_window_title()

    def _save_if_dirty(self) -> None:
        if self._dirty and self.current_project is not None:
            self._save_current_project()

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_window_title()

    def _export_selected_messages(self) -> None:
        messages = self.editor_pane.get_selected_messages()
        if not messages:
            messagebox.showinfo("Ultra7", "No message selected.")
            return
        if len(messages) == 1:
            self._export_single_message(messages[0])
        else:
            self._export_messages_to_folder(messages, title="Export selected messages to folder")

    def _export_messages(self) -> None:
        messages = self.editor_pane.get_messages()
        if not messages:
            messagebox.showinfo("Ultra7", "No messages to export.")
            return
        self._export_messages_to_folder(messages, title="Export messages to folder")

    def _export_single_message(self, message: Message) -> None:
        ext = extension_for(message.format)
        path = filedialog.asksaveasfilename(
            title="Export message",
            defaultextension=ext,
            initialfile=f"{sanitize_filename(message.name)}{ext}",
            filetypes=[(f"{message.format.upper()} files", f"*{ext}"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(message.content)
        except OSError as exc:
            messagebox.showerror("Ultra7", f"Could not export message: {exc}")

    def _export_messages_to_folder(self, messages: list[Message], title: str) -> None:
        directory = filedialog.askdirectory(title=title)
        if not directory:
            return

        used_names: set[str] = set()
        errors: list[str] = []
        for message in messages:
            filename = unique_filename(sanitize_filename(message.name), extension_for(message.format), used_names)
            try:
                with open(Path(directory) / filename, "w", encoding="utf-8") as f:
                    f.write(message.content)
            except OSError as exc:
                errors.append(f"{filename}: {exc}")

        if errors:
            messagebox.showerror("Ultra7", "Some messages failed to export:\n" + "\n".join(errors))
        else:
            messagebox.showinfo("Ultra7", f"Exported {len(messages)} message(s) to {directory}")

    def _require_endpoint(self) -> Endpoint:
        if self.current_project is None:
            return Endpoint()
        return self.current_project.endpoint

    def _configure_endpoint(self) -> None:
        if self._is_endpoint_dialog_open():
            return
        if self.current_project is None:
            messagebox.showinfo("Ultra7", "Select or create a project first.")
            return
        target_project = self.current_project
        dialog = EndpointDialog(self, target_project.endpoint, theme=self._theme)
        self._endpoint_dialog = dialog
        self.send_controls.set_enabled(False)
        try:
            self.wait_window(dialog)
        finally:
            self._endpoint_dialog = None
            self.send_controls.set_enabled(self.current_project is not None)
        if dialog.result is not None and self.current_project is target_project:
            target_project.endpoint = dialog.result
            self._refresh_endpoint_ui()
            self._mark_dirty()
            self._save_current_project()

    def _run_selected_projects(self, selected_names: list[str]) -> None:
        """Run all selected projects in batch mode."""
        if self._is_endpoint_dialog_open():
            return
        if not selected_names:
            messagebox.showinfo("Ultra7", "No projects selected. Check projects to run them.")
            return

        # Load selected projects
        if self.current_project is not None and self.current_project.name in selected_names:
            self._save_current_project()

        projects: list[Project] = []
        errors: list[str] = []
        for name in selected_names:
            try:
                project = self.store.load(name)
                projects.append(project)
            except (OSError, ValueError, KeyError) as exc:
                errors.append(f"{name}: {exc}")

        if errors:
            messagebox.showerror("Ultra7", "Some projects failed to load:\n" + "\n".join(errors))

        if not projects:
            return

        if not self.send_controls.start_batch(projects):
            messagebox.showinfo("Ultra7", "A send is already in progress.")

    def _set_project_controls_enabled(self, enabled: bool) -> None:
        self.editor_pane.set_project_enabled(enabled)
        self.send_controls.set_enabled(enabled)
        state = "normal" if enabled else "disabled"
        self._save_btn.configure(state=state)
        self._configure_endpoint_btn.configure(state=state)
        if not enabled:
            self._configure_endpoint_btn.configure(style="TButton")

    # -- logging / exit -------------------------------------------------------

    def _log_result(self, name: str, result: SendResult) -> None:
        self.log_panel.append(name, result)

    def _log_info(self, text: str) -> None:
        self.log_panel.append_info(text)

    def _apply_initial_log_hidden(self) -> None:
        self.log_panel.pack_forget()
        self._collapse_log_sash()

    def _collapse_log_sash(self) -> None:
        if self._body_pane.winfo_ismapped():
            total_h = self._body_pane.winfo_height()
            if total_h > 100:
                self._body_pane.sashpos(0, max(120, total_h - 46))

    def _toggle_log_panel(self) -> None:
        if self._log_visible:
            if self._body_pane.winfo_ismapped():
                pos = self._body_pane.sashpos(0)
                if pos > 100:
                    self._saved_log_sash = pos
            self.log_panel.pack_forget()
            self._log_visible = False
            self._collapse_log_sash()
        else:
            self.log_panel.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 4))
            self._log_visible = True
            if self._body_pane.winfo_ismapped():
                self._body_pane.sashpos(0, self._saved_log_sash)

    def _get_current_endpoint(self) -> Endpoint | None:
        return self.current_project.endpoint if self.current_project is not None else None

    def _get_current_project_key(self) -> str:
        return self.current_project.name if self.current_project is not None else ""

    def _confirm_before_send(self, endpoint: Endpoint, messages: list[Message]) -> bool:
        if not self._prefs.validate_before_send:
            return True
        results = validate_project_messages(messages, endpoint=endpoint, include_schema=True)
        failing = [(msg.name, rep.error_count) for _, msg, rep in results if not rep.is_valid]
        if not failing:
            return True
        total_errors = sum(count for _, count in failing)
        preview = "\n".join(f"  • {name}: {count} error(s)" for name, count in failing[:5])
        if len(failing) > 5:
            preview += f"\n  … and {len(failing) - 5} more message(s)"
        proceed = messagebox.askyesno(
            "Validation Errors Detected",
            f"Found {total_errors} validation error(s) across {len(failing)} message(s):\n\n"
            f"{preview}\n\n"
            "Send anyway? (Choose No to open the Validation Inspector.)",
            parent=self,
        )
        if not proceed:
            self._open_validation(validate_all=len(messages) > 1)
        return proceed

    def _confirm_before_batch_send(self, projects: list[Project]) -> bool:
        if not self._prefs.validate_before_send:
            return True
        failing: list[tuple[str, int]] = []
        for project in projects:
            if not project.endpoint.is_configured:
                continue
            enabled_msgs = [m for m in project.messages if m.enabled]
            if not enabled_msgs:
                continue
            results = validate_project_messages(enabled_msgs, endpoint=project.endpoint, include_schema=True)
            for _, msg, rep in results:
                if not rep.is_valid:
                    failing.append((f"{project.name} / {msg.name}", rep.error_count))
        if not failing:
            return True
        total_errors = sum(count for _, count in failing)
        preview = "\n".join(f"  • {label}: {count} error(s)" for label, count in failing[:6])
        if len(failing) > 6:
            preview += f"\n  … and {len(failing) - 6} more message(s)"
        return messagebox.askyesno(
            "Validation Errors Detected in Batch",
            f"Found {total_errors} validation error(s) across {len(failing)} message(s) in selected projects:\n\n"
            f"{preview}\n\n"
            "Run batch anyway?",
            parent=self,
        )

    def _open_validation(self, validate_all: bool = False) -> None:
        if self.current_project is None:
            messagebox.showinfo("Ultra7", "Select or create a project first.")
            return
        if self._validation_win is not None and self._validation_win.winfo_exists():
            self._validation_win._validate_all_mode = validate_all  # noqa: SLF001
            self._validation_win.run_validation()
            self._validation_win.lift()
            return
        self._validation_win = ValidationDialog(
            self,
            get_current_message=self.editor_pane.get_current_message_with_index,
            get_all_messages=self.editor_pane.get_messages,
            get_endpoint=self._get_current_endpoint,
            get_project_key=self._get_current_project_key,
            on_jump_to_issue=self.editor_pane.jump_to_validation_issue,
            validate_all=validate_all,
            theme=self._theme,
        )

    def _open_find(self) -> None:
        self.editor_pane.show_find_bar()

    def _pretty_print(self) -> None:
        self.editor_pane._format_message()  # noqa: SLF001

    def _scrub_pii(self) -> None:
        self.editor_pane.scrub_pii()

    def _preview_iterations(self) -> None:
        self.editor_pane.preview_iterations()

    def _compare_messages(self) -> None:
        messages = self.editor_pane.get_messages()
        if len(messages) < 2:
            messagebox.showinfo("Ultra7", "Add at least two messages to compare.")
            return
        selected = self.editor_pane.listbox.curselection()
        left_idx = selected[0] if len(selected) >= 1 else 0
        right_idx = selected[1] if len(selected) >= 2 else (1 if left_idx == 0 else 0)
        DiffDialog(self, messages, initial_left=left_idx, initial_right=right_idx, theme=self._theme)

    def _open_mock_receiver(self) -> None:
        if self._mock_receiver_win is not None and self._mock_receiver_win.winfo_exists():
            self._mock_receiver_win.lift()
            return
        self._mock_receiver_win = MockReceiverDialog(
            self, on_import_message=self._import_received_message, theme=self._theme
        )

    def _import_received_message(self, message: Message) -> None:
        if self.current_project is None:
            messagebox.showinfo("Ultra7", "Select or create a project first to import messages.")
            return
        self.editor_pane.add_message(message)

    def _open_help(self, topic_id: str | None = None) -> None:
        if self._help_win is not None and self._help_win.winfo_exists():
            if topic_id is not None:
                self._help_win.select_topic(topic_id)
            self._help_win.lift()
            return
        self._help_win = HelpDialog(self, initial_topic_id=topic_id, theme=self._theme)

    def _open_about(self) -> None:
        AboutDialog(self, theme=self._theme)

    def _on_exit(self) -> None:
        if self._mock_receiver_win is not None and self._mock_receiver_win.winfo_exists():
            self._mock_receiver_win.stop_server()
        self._save_if_dirty()
        try:
            self._prefs.window_geometry = self.geometry()
            self._prefs.sidebar_visible = self._sidebar_visible
            if self._sidebar_visible and self._main_pane.winfo_ismapped():
                w = self._main_pane.sashpos(0)
                if w >= 160:
                    self._prefs.sidebar_width = w
            self._prefs.log_visible = self._log_visible
            if self._log_visible and self._body_pane.winfo_ismapped():
                sash = self._body_pane.sashpos(0)
                if sash >= 200:
                    self._prefs.editor_log_sash = sash
            self._prefs.last_project = self.current_project.name if self.current_project is not None else ""
            save_preferences(self._prefs)
        except (tk.TclError, OSError):
            pass
        self.destroy()


def main() -> None:
    app = Ultra7App()
    app.lift()
    app.attributes("-topmost", True)
    app.after(100, lambda: app.attributes("-topmost", False))
    app.focus_force()
    app.mainloop()


if __name__ == "__main__":
    main()
