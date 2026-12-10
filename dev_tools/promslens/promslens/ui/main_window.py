"""Main PromsLens Tkinter application window."""
from __future__ import annotations

import json
import re
import sys
import tkinter as tk
import traceback
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from types import TracebackType
from typing import Literal, Optional

from promslens import __version__
from promslens.compare_engine import compare_xml_and_fhir
from promslens.models import FieldLink, LineSpan, MappingConfidence, ResourceEntryInfo, ReverseResult
from promslens.reverse_mapper import reverse_map_fhir_bundle
from promslens.round_trip import check_wpas_xml, is_wpas_xml_empty, transform_xml_to_fhir, verify_round_trip
from promslens.settings import (
    MAX_CODE_FONT_SIZE,
    MIN_CODE_FONT_SIZE,
    AppPreferences,
    load_preferences,
    save_preferences,
)
from promslens.ui.code_pane import CodePane
from promslens.ui.connector_canvas import ConnectorCanvas, ConnectorLineSpec
from promslens.ui.help_dialog import HelpDialog
from promslens.ui.preferences_dialog import PreferencesDialog
from promslens.ui.round_trip_dialog import RoundTripDialog
from promslens.ui.rounded_button import RoundedBadge, RoundedButton, WidgetTooltip
from promslens.ui.themes import (
    Theme,
    blend_colors,
    get_border_color,
    get_muted_fg,
    get_theme,
    is_dark_theme,
)

_ENTRY_PATH_RE = re.compile(r"^entry\[(\d+)\]")
_LIVE_TRANSFORM_DELAY_MS = 500
_EMPTY_STATE_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    "<!-- Paste a FHIR R4 Bundle on the right (or click Sample) to reconstruct XML -->\n"
    "<PromsEventRequest />\n"
)

# Built-in sample REFERRAL bundle (matching real Azure Service Bus Explorer output)
SAMPLE_REFERRAL_JSON = json.dumps(
    {
        "resourceType": "Bundle",
        "meta": {
            "profile": [
                "https://wpas-integration-ig.tools.labs.promptly.health/StructureDefinition/wpas-messagebundle"
            ]
        },
        "type": "message",
        "entry": [
            {
                "fullUrl": "urn:uuid:83063835-c70c-4c0f-8d34-40b9ec59260f",
                "resource": {
                    "resourceType": "MessageHeader",
                    "id": "83063835-c70c-4c0f-8d34-40b9ec59260f",
                    "meta": {
                        "profile": [
                            "https://wpas-integration-ig.tools.labs.promptly.health/StructureDefinition/wpas-messageheader"
                        ]
                    },
                    "eventCoding": {
                        "system": "https://wpas-integration-ig.tools.labs.promptly.health/CodeSystem/wpas-event-codes",
                        "code": "referral",
                        "display": "Patient Referral",
                    },
                    "destination": [
                        {
                            "name": "FHIR Promptly Collect",
                            "endpoint": "https://wpas-fhir.stg.labs.promptly.health/fhir/r4/$process-message",
                        }
                    ],
                    "sender": {
                        "reference": "urn:uuid:cd395017-3822-4a14-a817-3f4508cf0143",
                        "type": "Organization",
                        "display": "Hywel Dda University Health Board",
                    },
                    "source": {
                        "name": "Hywel Dda University Health Board",
                        "endpoint": "https://fhir.nhs.uk/source-system/wpas/149",
                    },
                    "focus": [
                        {
                            "reference": "urn:uuid:98a8137a-aa8d-4b7e-8814-532ce592e737",
                            "type": "Patient",
                            "display": "Aneurin Bevan",
                        },
                        {
                            "reference": "urn:uuid:d2012a9a-8544-443c-a37a-236b3d070e3d",
                            "type": "ServiceRequest",
                        },
                        {
                            "reference": "urn:uuid:5cabaa81-1494-4750-a421-68bfc3657423",
                            "type": "PractitionerRole",
                        },
                    ],
                },
            },
            {
                "fullUrl": "urn:uuid:98a8137a-aa8d-4b7e-8814-532ce592e737",
                "resource": {
                    "resourceType": "Patient",
                    "id": "98a8137a-aa8d-4b7e-8814-532ce592e737",
                    "meta": {
                        "profile": [
                            "https://wpas-integration-ig.tools.labs.promptly.health/StructureDefinition/wpas-patient"
                        ]
                    },
                    "identifier": [
                        {"system": "https://fhir.nhs.uk/Id/nhs-number", "value": "9434765919"},
                        {"system": "https://fhir.hduhb.nhs.wales/Id/pas-identifier", "value": "SB0099887"},
                    ],
                    "active": True,
                    "name": [{"family": "Bevan", "given": ["Aneurin"]}],
                    "gender": "male",
                    "birthDate": "1897-11-15",
                    "address": [{"postalCode": "NP22 3AA"}],
                },
            },
            {
                "fullUrl": "urn:uuid:d2012a9a-8544-443c-a37a-236b3d070e3d",
                "resource": {
                    "resourceType": "ServiceRequest",
                    "id": "d2012a9a-8544-443c-a37a-236b3d070e3d",
                    "meta": {
                        "profile": [
                            "https://wpas-integration-ig.tools.labs.promptly.health/StructureDefinition/wpas-servicerequest"
                        ]
                    },
                    "identifier": [
                        {
                            "system": "https://wpas-integration-ig.tools.labs.promptly.health/id/wpas-servicerequest",
                            "value": "7A22867970",
                        }
                    ],
                    "status": "active",
                    "intent": "order",
                    "doNotPerform": False,
                    "code": {
                        "coding": [
                            {
                                "system": "https://wpas-integration-ig.tools.labs.promptly.health/CodeSystem/wpas-proms-pathway",
                                "code": "ORTHO",
                            }
                        ]
                    },
                    "subject": {"reference": "urn:uuid:98a8137a-aa8d-4b7e-8814-532ce592e737", "type": "Patient"},
                    "occurrenceDateTime": "2024-06-12",
                    "performer": [
                        {"reference": "urn:uuid:0a6fb55d-f40b-4393-8ea6-0f0609f40783", "type": "Practitioner"}
                    ],
                },
            },
            {
                "fullUrl": "urn:uuid:5cabaa81-1494-4750-a421-68bfc3657423",
                "resource": {
                    "resourceType": "PractitionerRole",
                    "id": "5cabaa81-1494-4750-a421-68bfc3657423",
                    "meta": {
                        "profile": [
                            "https://wpas-integration-ig.tools.labs.promptly.health/StructureDefinition/wpas-practitionerrole"
                        ]
                    },
                    "identifier": [
                        {
                            "system": "https://wpas-integration-ig.tools.labs.promptly.health/id/wpas-practitionerrole",
                            "value": "HANJO",
                        }
                    ],
                    "practitioner": {
                        "reference": "urn:uuid:0a6fb55d-f40b-4393-8ea6-0f0609f40783",
                        "type": "Practitioner",
                    },
                    "organization": {
                        "reference": "urn:uuid:cd395017-3822-4a14-a817-3f4508cf0143",
                        "type": "Organization",
                    },
                },
            },
            {
                "fullUrl": "urn:uuid:0a6fb55d-f40b-4393-8ea6-0f0609f40783",
                "resource": {
                    "resourceType": "Practitioner",
                    "id": "0a6fb55d-f40b-4393-8ea6-0f0609f40783",
                    "meta": {
                        "profile": [
                            "https://wpas-integration-ig.tools.labs.promptly.health/StructureDefinition/wpas-practitioner"
                        ]
                    },
                    "identifier": [
                        {"system": "https://fhir.hduhb.nhs.wales/Id/wpas-consultant-code", "value": "HANJO"}
                    ],
                    "name": [{"text": "Jones, Hannah"}],
                },
            },
            {
                "fullUrl": "urn:uuid:cd395017-3822-4a14-a817-3f4508cf0143",
                "resource": {
                    "resourceType": "Organization",
                    "id": "cd395017-3822-4a14-a817-3f4508cf0143",
                    "meta": {
                        "profile": [
                            "https://wpas-integration-ig.tools.labs.promptly.health/StructureDefinition/wpas-organization"
                        ]
                    },
                    "identifier": [{"system": "https://fhir.nhs.uk/Id/ods-organization-code", "value": "7A2"}],
                    "active": True,
                    "name": "Hywel Dda University Health Board",
                },
            },
        ],
    }
)


class PromsLensApp(tk.Tk):
    """Main desktop window for PromsLens."""

    def __init__(self) -> None:
        super().__init__()
        self.title(f"PromsLens v{__version__} — PROMS FHIR ↔ WPAS XML Inspector")
        self.geometry("1380x860")
        self.minsize(980, 620)

        self._prefs: AppPreferences = load_preferences()
        self._theme: Theme = get_theme(self._prefs.theme, self._prefs.color_overrides)
        self._mode: Literal["reverse", "compare"] = "reverse"
        self._result: Optional[ReverseResult] = None
        self._direction: Literal["fhir_to_xml", "xml_to_fhir"] = "fhir_to_xml"
        self._live_transform_job: Optional[str] = None
        self._active_links: list[FieldLink] = []
        self._locked_links: list[FieldLink] = []
        self._resource_pills: dict[int, RoundedButton] = {}
        self._history: list[tuple[str, str]] = []  # (label, raw_json)
        self._help_window: Optional[HelpDialog] = None
        self._tooltip_win: Optional[tk.Toplevel] = None
        self._find_visible = False

        self._style = ttk.Style(self)
        try:
            self._style.theme_use("clam")
        except tk.TclError:
            pass

        self._build_menu()
        self._build_toolbar()
        self._build_summary_banner()
        self._build_find_bar()
        self._build_workspace()
        self._build_inspector_bar()
        self._bind_shortcuts()

        self._apply_preferences(self._prefs, save=False)
        self._show_empty_state()
        self._set_direction("fhir_to_xml")

    def report_callback_exception(self, exc: type[BaseException], val: BaseException, tb: TracebackType | None) -> None:
        """Surface unexpected UI errors - the windowed exe has no console, so they'd otherwise vanish."""
        detail = "".join(traceback.format_exception(exc, val, tb))
        if sys.stderr is not None:
            sys.stderr.write(detail)
        messagebox.showerror(
            "PromsLens — Unexpected Error",
            f"{exc.__name__}: {val}\n\n{detail[-1500:]}",
            parent=self,
        )

    # --- UI construction -----------------------------------------------------

    def _build_menu(self) -> None:
        menubar = tk.Menu(self)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Paste FHIR from Clipboard", accelerator="Ctrl+Shift+V", command=self.paste_fhir)
        file_menu.add_command(label="Load FHIR JSON…", accelerator="Ctrl+O", command=self.load_fhir_file)
        file_menu.add_command(label="Load Real WPAS XML (Compare)…", command=self.load_xml_file)
        file_menu.add_separator()
        file_menu.add_command(label="Save Reconstructed XML…", command=self.save_xml_file)
        file_menu.add_command(label="Save Pretty FHIR JSON…", command=self.save_json_file)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.destroy)
        menubar.add_cascade(label="File", menu=file_menu)

        mode_menu = tk.Menu(menubar, tearoff=0)
        self._mode_var = tk.StringVar(value="reverse")
        mode_menu.add_radiobutton(
            label="Reverse Mode (FHIR → XML)", variable=self._mode_var, value="reverse", command=self._on_mode_change
        )
        mode_menu.add_radiobutton(
            label="Compare Mode (Real XML ↔ FHIR)",
            variable=self._mode_var,
            value="compare",
            command=self._on_mode_change,
        )
        menubar.add_cascade(label="Mode", menu=mode_menu)
        self._mode_menu = mode_menu

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="Toggle Light / Dark Theme", command=self.toggle_light_dark)
        view_menu.add_command(label="Find in Panes", accelerator="Ctrl+F", command=self.toggle_find_bar)
        view_menu.add_separator()
        view_menu.add_command(label="Zoom In Code", accelerator="Ctrl+=", command=lambda: self._zoom_code(1))
        view_menu.add_command(label="Zoom Out Code", accelerator="Ctrl+-", command=lambda: self._zoom_code(-1))
        view_menu.add_separator()
        view_menu.add_command(label="Preferences…", accelerator="Ctrl+,", command=self.open_preferences)
        menubar.add_cascade(label="View", menu=view_menu)

        tools_menu = tk.Menu(menubar, tearoff=0)
        tools_menu.add_command(label="Transform XML → FHIR", command=self.run_forward_transform)
        tools_menu.add_command(label="Round-Trip Verify", command=self.run_round_trip)
        tools_menu.add_command(label="Load Sample REFERRAL Bundle", command=self.load_sample)
        menubar.add_cascade(label="Tools", menu=tools_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Help Guide", accelerator="F1", command=self.open_help)
        help_menu.add_command(label="About PromsLens", command=self._show_about)
        menubar.add_cascade(label="Help", menu=help_menu)

        self.configure(menu=menubar)

    def _build_toolbar(self) -> None:
        self._toolbar = ttk.Frame(self, padding=(12, 8))
        self._toolbar.pack(fill=tk.X)
        self._rounded_buttons: list[RoundedButton] = []
        self._tooltips: list[WidgetTooltip] = []

        ui_font = (self._prefs.ui_font_family, self._prefs.ui_font_size)
        ui_bold = (self._prefs.ui_font_family, self._prefs.ui_font_size, "bold")
        tip_font = (self._prefs.ui_font_family, max(8, self._prefs.ui_font_size - 1))

        def _tb_btn(
            text: str,
            cmd: object,
            *,
            tooltip: str,
            accent: bool = False,
            pack_side: Literal["left", "right"] | None = "left",
            padx: tuple[int, int] = (0, 6),
        ) -> RoundedButton:
            btn = RoundedButton(
                self._toolbar,
                text=text,
                command=cmd,  # type: ignore[arg-type]
                theme=self._theme,
                font=ui_bold if accent else ui_font,
                accent=accent,
                radius=10,
                pad_x=12,
                pad_y=5,
                tooltip=tooltip,
            )
            self._rounded_buttons.append(btn)
            if pack_side is not None:
                btn.pack(side=pack_side, padx=padx)
            return btn

        self._direction_btn = _tb_btn(
            "FHIR → XML  ⇄",
            self.toggle_direction,
            tooltip="Switch direction: FHIR → XML (reverse-map a FHIR bundle) or XML → FHIR (run the transformer)",
            accent=True,
            padx=(0, 6),
        )
        self._transform_btn = _tb_btn(
            "Run Transform",
            self.run_forward_transform,
            tooltip="Run the WPAS XML pane through the real PROMS transformer and show the FHIR output",
            pack_side=None,
        )
        ttk.Separator(self._toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)

        _tb_btn("Sample", self.load_sample, tooltip="Load a built-in example REFERRAL bundle", padx=(0, 10))

        ttk.Separator(self._toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)

        ttk.Label(self._toolbar, text="Mode:").pack(side=tk.LEFT, padx=(4, 4))
        rev_rb = ttk.Radiobutton(
            self._toolbar, text="Reverse", variable=self._mode_var, value="reverse", command=self._on_mode_change
        )
        rev_rb.pack(side=tk.LEFT, padx=(0, 4))
        self._rev_rb = rev_rb
        self._tooltips.append(
            WidgetTooltip(rev_rb, "Reconstruct originating WPAS XML from pasted FHIR JSON", self._theme, tip_font)
        )

        cmp_rb = ttk.Radiobutton(
            self._toolbar, text="Compare", variable=self._mode_var, value="compare", command=self._on_mode_change
        )
        cmp_rb.pack(side=tk.LEFT, padx=(0, 6))
        self._cmp_rb = cmp_rb
        self._tooltips.append(
            WidgetTooltip(cmp_rb, "Diff real WPAS XML against pasted FHIR JSON", self._theme, tip_font)
        )

        self._compare_btn = _tb_btn(
            "Run Compare",
            self._run_compare,
            tooltip="Compare the left WPAS XML against the right FHIR JSON",
            pack_side=None,
        )

        ttk.Separator(self._toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)

        _tb_btn(
            "Round-Trip Verify",
            self.run_round_trip,
            tooltip="Re-run the XML through the transformer and check for differences",
        )

        # Right-aligned controls
        _tb_btn(
            "Help",
            self.open_help,
            tooltip="Open the searchable PromsLens help guide (F1)",
            pack_side="right",
            padx=(6, 0),
        )
        _tb_btn(
            "Preferences",
            self.open_preferences,
            tooltip="Change theme, fonts, colours, and display options (Ctrl+,)",
            pack_side="right",
            padx=(6, 0),
        )
        self._theme_toggle_btn = _tb_btn(
            "🌙 Dark",
            self.toggle_light_dark,
            tooltip="Quick-switch between Light and Dark theme",
            pack_side="right",
            padx=(6, 0),
        )

        self._history_var = tk.StringVar(value="History (0)")
        self._history_combo = ttk.Combobox(
            self._toolbar, textvariable=self._history_var, state="readonly", width=26, values=[]
        )
        self._history_combo.pack(side=tk.RIGHT, padx=(6, 6))
        self._history_combo.bind("<<ComboboxSelected>>", self._on_history_selected)
        self._tooltips.append(
            WidgetTooltip(self._history_combo, "Reload a recently inspected FHIR bundle", self._theme, tip_font)
        )

    def _build_summary_banner(self) -> None:
        self._banner_outer = tk.Frame(self, bd=0, highlightthickness=1)
        self._banner_outer.pack(fill=tk.X, padx=12, pady=(0, 6))

        # Row 1: Decoded summary strip
        self._summary_row = tk.Frame(self._banner_outer, padx=10, pady=6)
        self._summary_row.pack(fill=tk.X)

        self._event_pill = RoundedBadge(
            self._summary_row,
            text="NO BUNDLE",
            fill=self._theme.accent,
            fg="#FFFFFF",
            parent_bg=self._theme.bg,
            font=(self._prefs.ui_font_family, self._prefs.ui_font_size, "bold"),
            radius=9,
            pad_x=10,
            pad_y=3,
        )
        self._event_pill.pack(side=tk.LEFT, padx=(0, 10))

        self._summary_label = tk.Label(
            self._summary_row,
            text="Paste a PROMS FHIR JSON bundle (Ctrl+Shift+V) or click Sample to begin.",
            anchor="w",
        )
        self._summary_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        # Row 2: Clickable Resource Jump Pills
        self._pills_row = tk.Frame(self._banner_outer, padx=10, pady=4)
        self._pills_row.pack(fill=tk.X)

    def _build_find_bar(self) -> None:
        self._find_bar = ttk.Frame(self, padding=(12, 4))
        ttk.Label(self._find_bar, text="Find:").pack(side=tk.LEFT, padx=(0, 6))
        self._find_var = tk.StringVar()
        self._find_entry = ttk.Entry(self._find_bar, textvariable=self._find_var, width=32)
        self._find_entry.pack(side=tk.LEFT, padx=(0, 6))
        self._find_entry.bind("<KeyRelease>", lambda _e: self._run_find())
        self._find_entry.bind("<Return>", lambda _e: self._find_next(1))
        ui_font = (self._prefs.ui_font_family, self._prefs.ui_font_size)
        prev_btn = RoundedButton(
            self._find_bar, text="Prev", command=lambda: self._find_next(-1),
            theme=self._theme, font=ui_font, radius=8, pad_x=10, pad_y=3,
        )
        prev_btn.pack(side=tk.LEFT, padx=(0, 4))
        next_btn = RoundedButton(
            self._find_bar, text="Next", command=lambda: self._find_next(1),
            theme=self._theme, font=ui_font, radius=8, pad_x=10, pad_y=3,
        )
        next_btn.pack(side=tk.LEFT, padx=(0, 8))
        self._find_count_label = ttk.Label(self._find_bar, text="")
        self._find_count_label.pack(side=tk.LEFT)
        close_btn = RoundedButton(
            self._find_bar, text="×", command=self.hide_find_bar,
            theme=self._theme, font=ui_font, radius=8, pad_x=8, pad_y=2,
        )
        close_btn.pack(side=tk.RIGHT)
        self._rounded_buttons.extend((prev_btn, next_btn, close_btn))

    def _build_workspace(self) -> None:
        self._workspace = ttk.Frame(self, padding=(12, 0, 12, 6))
        self._workspace.pack(fill=tk.BOTH, expand=True)
        self._workspace.rowconfigure(0, weight=1)
        self._workspace.columnconfigure(0, weight=500, minsize=220, uniform="split")
        self._workspace.columnconfigure(1, weight=0)
        self._workspace.columnconfigure(2, weight=500, minsize=220, uniform="split")

        ui_font = (self._prefs.ui_font_family, self._prefs.ui_font_size)
        code_font = (self._prefs.code_font_family, self._prefs.code_font_size)

        self._xml_pane = CodePane(
            self._workspace,
            title="Originating WPAS XML (<PromsEventRequest>)",
            fmt="xml",
            theme=self._theme,
            ui_font=ui_font,
            code_font=code_font,
            readonly=True,
            show_line_numbers=self._prefs.show_line_numbers,
            word_wrap=self._prefs.word_wrap,
            on_hover_line=self._on_hover_xml_line,
            on_click_line=self._on_click_xml_line,
            on_scroll=self._redraw_connectors,
            on_content_cleared=self._on_xml_cleared,
            on_user_edit=self._on_xml_edited,
        )
        self._xml_pane.grid(row=0, column=0, sticky="nsew")
        self._load_xml_icon = self._xml_pane.add_header_action(
            "open", self.load_xml_file, "Open a WPAS XML file"
        )
        self._xml_pane.add_header_action("copy", self.copy_xml, "Copy all WPAS XML to the clipboard")

        self._connector = ConnectorCanvas(
            self._workspace,
            theme=self._theme,
            width=46,
            on_drag_resize=self._on_splitter_drag,
            on_double_click=self._reset_splitter,
        )
        self._connector.grid(row=0, column=1, sticky="ns", pady=(24, 4))

        self._fhir_pane = CodePane(
            self._workspace,
            title="FHIR R4 Bundle JSON",
            fmt="json",
            theme=self._theme,
            ui_font=ui_font,
            code_font=code_font,
            readonly=False,
            show_line_numbers=self._prefs.show_line_numbers,
            word_wrap=self._prefs.word_wrap,
            on_hover_line=self._on_hover_fhir_line,
            on_click_line=self._on_click_fhir_line,
            on_scroll=self._redraw_connectors,
            on_hover_uuid=self._on_hover_uuid,
            on_content_modified=self._on_fhir_pasted_in_pane,
        )
        self._fhir_pane.grid(row=0, column=2, sticky="nsew")
        self._fhir_pane.add_header_action(
            "paste", self.paste_fhir, "Paste FHIR JSON from the clipboard and inspect (Ctrl+Shift+V)"
        )
        self._fhir_pane.add_header_action("open", self.load_fhir_file, "Open a FHIR JSON file (Ctrl+O)")

    def _build_inspector_bar(self) -> None:
        self._inspector_frame = tk.Frame(self, bd=0, highlightthickness=1, padx=12, pady=8)
        self._inspector_frame.pack(fill=tk.X, padx=12, pady=(0, 10))

        top_row = tk.Frame(self._inspector_frame)
        top_row.pack(fill=tk.X)
        self._insp_top = top_row

        self._conf_badge = RoundedBadge(
            top_row,
            text="READY",
            fill=get_border_color(self._theme),
            fg=self._theme.fg,
            parent_bg=self._theme.bg,
            font=(self._prefs.ui_font_family, max(8, self._prefs.ui_font_size - 1), "bold"),
            radius=9,
            pad_x=10,
            pad_y=3,
        )
        self._conf_badge.pack(side=tk.LEFT, padx=(0, 10))

        self._insp_mapping_label = tk.Label(
            top_row,
            text="Hover over any FHIR JSON field or XML tag to trace its relationship.",
            anchor="w",
        )
        self._insp_mapping_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self._lock_label = tk.Label(top_row, text="", anchor="e")
        self._lock_label.pack(side=tk.RIGHT)

        self._insp_note_label = tk.Label(self._inspector_frame, text="", anchor="w")
        self._insp_note_label.pack(fill=tk.X, pady=(4, 0))

    def _bind_shortcuts(self) -> None:
        self.bind_all("<Control-Shift-V>", lambda _e: self.paste_fhir())
        self.bind_all("<Control-Shift-v>", lambda _e: self.paste_fhir())
        self.bind_all("<Control-o>", lambda _e: self.load_fhir_file())
        self.bind_all("<Control-f>", lambda _e: self.toggle_find_bar())
        self.bind_all("<Control-equal>", lambda _e: self._zoom_code(1))
        self.bind_all("<Control-plus>", lambda _e: self._zoom_code(1))
        self.bind_all("<Control-minus>", lambda _e: self._zoom_code(-1))
        self.bind_all("<Control-comma>", lambda _e: self.open_preferences())
        self.bind_all("<F1>", lambda _e: self.open_help())
        self.bind_all("<Escape>", lambda _e: self._handle_escape())

    # --- Theme & Preferences application -------------------------------------

    def _apply_preferences(self, prefs: AppPreferences, save: bool = True) -> None:
        self._prefs = prefs
        if save:
            save_preferences(prefs)

        t = get_theme(prefs.theme, prefs.color_overrides)
        self._theme = t
        dark = is_dark_theme(t)
        border = get_border_color(t)
        muted = get_muted_fg(t)
        ui_font = (prefs.ui_font_family, prefs.ui_font_size)
        ui_bold = (prefs.ui_font_family, prefs.ui_font_size, "bold")
        code_font = (prefs.code_font_family, prefs.code_font_size)

        self.configure(bg=t.bg)

        # Configure ttk styles across main window and all child dialogs
        ctrl_bg = blend_colors(t.bg, t.fg, 0.09 if dark else 0.05)
        hover_bg = blend_colors(t.bg, t.accent, 0.24)
        self._style.configure(".", background=t.bg, foreground=t.fg, font=ui_font)
        self._style.configure("TFrame", background=t.bg)
        self._style.configure("TPanedwindow", background=t.bg)
        self._style.configure("Sash", background=t.bg, sashthickness=5)
        self._style.configure("TSeparator", background=border)
        self._style.configure("TLabel", background=t.bg, foreground=t.fg, font=ui_font)
        self._style.configure(
            "TRadiobutton",
            background=t.bg,
            foreground=t.fg,
            font=ui_font,
            indicatorbackground=t.pane_bg,
            indicatorforeground=t.accent,
        )
        self._style.map(
            "TRadiobutton",
            background=[("active", t.bg)],
            foreground=[("active", t.accent)],
            indicatorbackground=[("selected", t.accent), ("active", hover_bg)],
            indicatorcolor=[("selected", t.accent)],
        )
        self._style.configure(
            "TCheckbutton",
            background=t.bg,
            foreground=t.fg,
            font=ui_font,
            indicatorbackground=t.pane_bg,
            indicatorforeground=t.accent,
        )
        self._style.map(
            "TCheckbutton",
            background=[("active", t.bg)],
            foreground=[("active", t.accent)],
            indicatorbackground=[("selected", t.accent), ("active", hover_bg)],
            indicatorcolor=[("selected", t.accent)],
        )
        self._style.configure(
            "TEntry",
            fieldbackground=t.pane_bg,
            foreground=t.pane_fg,
            insertcolor=t.pane_fg,
            bordercolor=border,
            selectbackground=t.select_bg,
            selectforeground=t.select_fg,
        )
        self._style.configure(
            "TCombobox",
            fieldbackground=t.pane_bg,
            background=ctrl_bg,
            foreground=t.pane_fg,
            arrowcolor=t.fg,
            bordercolor=border,
            lightcolor=border,
            darkcolor=border,
            selectbackground=t.pane_bg,
            selectforeground=t.pane_fg,
        )
        self._style.map(
            "TCombobox",
            fieldbackground=[("readonly", t.pane_bg), ("disabled", t.bg)],
            foreground=[("readonly", t.pane_fg), ("disabled", muted)],
            background=[("readonly", ctrl_bg), ("active", hover_bg), ("pressed", hover_bg)],
            arrowcolor=[("disabled", muted), ("active", t.accent)],
            selectbackground=[("readonly", t.pane_bg)],
            selectforeground=[("readonly", t.pane_fg)],
        )
        # Style the Tk popup Listbox inside every ttk.Combobox (History + Preferences dropdowns)
        self.option_add("*TCombobox*Listbox.background", t.pane_bg)
        self.option_add("*TCombobox*Listbox.foreground", t.pane_fg)
        self.option_add("*TCombobox*Listbox.selectBackground", t.select_bg)
        self.option_add("*TCombobox*Listbox.selectForeground", t.select_fg)
        try:
            popdown = self.tk.call("ttk::combobox::PopdownWindow", str(self._history_combo))
            self.tk.call(
                f"{popdown}.f.l",
                "configure",
                "-background",
                t.pane_bg,
                "-foreground",
                t.pane_fg,
                "-selectbackground",
                t.select_bg,
                "-selectforeground",
                t.select_fg,
            )
        except tk.TclError:
            pass
        self._style.configure(
            "TSpinbox",
            fieldbackground=t.pane_bg,
            background=ctrl_bg,
            foreground=t.pane_fg,
            arrowcolor=t.fg,
            bordercolor=border,
            lightcolor=border,
            darkcolor=border,
        )
        self._style.map(
            "TSpinbox",
            fieldbackground=[("readonly", t.pane_bg), ("disabled", t.bg)],
            foreground=[("readonly", t.pane_fg), ("disabled", muted)],
            background=[("active", hover_bg), ("pressed", hover_bg)],
            arrowcolor=[("active", t.accent)],
        )
        self._style.configure(
            "TScrollbar",
            background=blend_colors(t.pane_bg, t.fg, 0.22 if dark else 0.16),
            troughcolor=t.pane_bg,
            bordercolor=t.pane_bg,
            arrowcolor=muted,
        )
        self._style.map(
            "TScrollbar",
            background=[("active", t.accent)],
        )

        self._theme_toggle_btn.set_text("☀ Light" if dark else "🌙 Dark")
        for btn in self._rounded_buttons:
            btn.apply_theme(t, font=ui_bold if btn._accent else ui_font, parent_bg=t.bg)
        tip_font = (prefs.ui_font_family, max(8, prefs.ui_font_size - 1))
        for tip in self._tooltips:
            tip.update_theme(t, font=tip_font)

        # Banner & Inspector styling
        card_bg = blend_colors(t.pane_bg, t.bg, 0.25)
        self._banner_outer.configure(bg=card_bg, highlightbackground=border)
        self._summary_row.configure(bg=card_bg)
        self._pills_row.configure(bg=card_bg)
        self._event_pill.set_badge(fill=t.accent, fg="#FFFFFF", font=ui_bold, parent_bg=card_bg)
        self._summary_label.configure(bg=card_bg, fg=t.fg, font=ui_font)

        self._inspector_frame.configure(bg=card_bg, highlightbackground=border)
        self._insp_top.configure(bg=card_bg)
        self._insp_mapping_label.configure(bg=card_bg, fg=t.fg, font=ui_bold)
        self._lock_label.configure(bg=card_bg, fg=muted, font=(prefs.ui_font_family, max(8, prefs.ui_font_size - 1)))
        self._insp_note_label.configure(bg=card_bg, fg=muted, font=ui_font)
        self._conf_badge.set_badge(
            font=(prefs.ui_font_family, max(8, prefs.ui_font_size - 1), "bold"),
            parent_bg=card_bg,
        )

        # Panes & Connector
        self._xml_pane.apply_appearance(t, ui_font, code_font, prefs.show_line_numbers, prefs.word_wrap)
        self._fhir_pane.apply_appearance(t, ui_font, code_font, prefs.show_line_numbers, prefs.word_wrap)
        self._connector.apply_theme(t)

        if prefs.show_connectors:
            self._connector.grid()
        else:
            self._connector.grid_remove()

        self._rebuild_resource_pills()
        self._update_inspector(self._active_links)
        self._redraw_connectors()

    # --- Core actions --------------------------------------------------------

    def _show_empty_state(self) -> None:
        self._xml_pane.set_text(_EMPTY_STATE_XML)
        self._fhir_pane.set_text("")
        self._fhir_pane.set_subtitle("Paste minified or formatted FHIR JSON here")
        self._xml_pane.set_subtitle("Reconstructed (read-only)")

    def paste_fhir(self) -> None:
        try:
            raw = self.clipboard_get()
        except tk.TclError:
            messagebox.showinfo("Clipboard Empty", "Nothing found on the clipboard.", parent=self)
            return
        self._accept_fhir_input(raw)

    def _accept_fhir_input(self, raw: str) -> None:
        """Route FHIR from paste/file/history: reverse-map it, or in XML → FHIR compare it against the XML pane."""
        if self._direction == "xml_to_fhir":
            self._fhir_pane.set_text(raw)
            if self._xml_pane.get_text().strip():
                self._run_compare()
            return
        self._inspect_fhir(raw)

    # --- Direction (FHIR → XML / XML → FHIR) ---------------------------------

    def toggle_direction(self) -> None:
        self._set_direction("fhir_to_xml" if self._direction == "xml_to_fhir" else "xml_to_fhir")

    def _set_direction(self, direction: Literal["fhir_to_xml", "xml_to_fhir"]) -> None:
        """Switch input direction. XML → FHIR pins Compare mode; the input pane gets an accent border."""
        self._direction = direction
        xml_to_fhir = direction == "xml_to_fhir"
        self._direction_btn.set_text("XML → FHIR  ⇄" if xml_to_fhir else "FHIR → XML  ⇄")
        self._xml_pane.set_emphasis(xml_to_fhir)
        self._fhir_pane.set_emphasis(not xml_to_fhir)

        radio_state = ["disabled"] if xml_to_fhir else ["!disabled"]
        self._rev_rb.state(radio_state)
        self._cmp_rb.state(radio_state)
        for idx in range((self._mode_menu.index("end") or 0) + 1):
            self._mode_menu.entryconfigure(idx, state="disabled" if xml_to_fhir else "normal")

        if xml_to_fhir:
            self._transform_btn.pack(side=tk.LEFT, padx=(0, 6), after=self._direction_btn)
            if self._xml_pane.get_text() == _EMPTY_STATE_XML:
                self._xml_pane.set_text("")
            self._mode_var.set("compare")
            self._on_mode_change()
            self._xml_pane.set_subtitle("Paste or load WPAS XML, then click Run Transform")
        else:
            self._transform_btn.pack_forget()
            self._mode_var.set("reverse")
            self._on_mode_change()  # re-runs the reverse mapping if a FHIR bundle is loaded
            if not self._fhir_pane.get_text().strip():
                self._on_xml_cleared()
                self._show_empty_state()

    def load_sample(self) -> None:
        if self._direction == "xml_to_fhir":
            self._xml_pane.set_text(reverse_map_fhir_bundle(SAMPLE_REFERRAL_JSON).xml_text)
            self.run_forward_transform()
            return
        self._mode_var.set("reverse")
        self._on_mode_change()
        self._inspect_fhir(SAMPLE_REFERRAL_JSON)

    def load_fhir_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Open FHIR JSON File",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Read Error", f"Could not read file:\n{exc}", parent=self)
            return
        self._accept_fhir_input(raw)

    def load_xml_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Open WPAS XML File",
            filetypes=[("XML files", "*.xml"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            raw_xml = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Read Error", f"Could not read XML file:\n{exc}", parent=self)
            return
        self._mode_var.set("compare")
        self._on_mode_change()
        self._xml_pane.set_text(raw_xml)
        if self._fhir_pane.get_text().strip():
            self._run_compare()

    def save_xml_file(self) -> None:
        content = self._xml_pane.get_text().strip()
        if not content:
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Save WPAS XML",
            defaultextension=".xml",
            filetypes=[("XML files", "*.xml"), ("All files", "*.*")],
        )
        if path:
            Path(path).write_text(content + "\n", encoding="utf-8")

    def save_json_file(self) -> None:
        content = self._fhir_pane.get_text().strip()
        if not content:
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Save Pretty FHIR JSON",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if path:
            Path(path).write_text(content + "\n", encoding="utf-8")

    def copy_xml(self) -> None:
        content = self._xml_pane.get_text().strip()
        if not content:
            return
        self.clipboard_clear()
        self.clipboard_append(content)
        self._insp_note_label.configure(text="Copied WPAS XML to clipboard.")

    def _on_xml_cleared(self) -> None:
        """User emptied the (editable, Compare-mode) XML pane: clear the FHIR side so nothing stale remains."""
        self._locked_links = []
        self._result = None
        self._fhir_pane.set_text("")
        self._fhir_pane.set_subtitle("Paste minified or formatted FHIR JSON here")
        self._xml_pane.set_subtitle(
            "Paste or load WPAS XML, then click Run Transform"
            if self._direction == "xml_to_fhir"
            else "Paste or load real WPAS XML, then click Run Compare"
        )
        self._event_pill.set_badge(text="NO BUNDLE")
        self._summary_label.configure(
            text=(
                "Paste or load WPAS XML, then click Run Transform (or Sample)."
                if self._direction == "xml_to_fhir"
                else "Paste a PROMS FHIR JSON bundle (Ctrl+Shift+V) or click Sample to begin."
            )
        )
        self._rebuild_resource_pills()
        self._clear_active_highlights()

    def _on_xml_edited(self) -> None:
        """In XML → FHIR, re-run the transformer shortly after the user stops typing (debounced)."""
        if self._direction != "xml_to_fhir":
            return
        if self._live_transform_job is not None:
            self.after_cancel(self._live_transform_job)
        self._live_transform_job = self.after(_LIVE_TRANSFORM_DELAY_MS, self._live_transform)

    def _live_transform(self) -> None:
        self._live_transform_job = None
        if self._direction != "xml_to_fhir":
            return
        xml_text = self._xml_pane.get_text()
        if is_wpas_xml_empty(xml_text):
            self._on_xml_cleared()
            return
        problem = check_wpas_xml(xml_text)
        result = transform_xml_to_fhir(xml_text) if problem is None else None
        if problem is None and result is not None and result.error:
            problem = result.error
        if problem is not None or result is None:
            self._mark_fhir_stale(problem or "Transformer produced no output.")
            return

        # _run_compare re-renders the XML pane; keep the user's cursor and scroll position while they edit.
        cursor = self._xml_pane.text.index(tk.INSERT)
        scroll = self._xml_pane.text.yview()[0]
        self._fhir_pane.set_text(result.fhir_json)
        self._run_compare()
        self._xml_pane.text.mark_set(tk.INSERT, cursor)
        self._xml_pane.text.yview_moveto(scroll)
        self._fhir_pane.set_subtitle("Live transformer output")

    def _mark_fhir_stale(self, reason: str) -> None:
        """Keep the last good FHIR visible but flag it as out of date with the reason, without a popup."""
        self._locked_links = []
        self._result = None
        self._rebuild_resource_pills()
        self._clear_active_highlights()
        first_line = reason.strip().splitlines()[0] if reason.strip() else reason
        self._fhir_pane.set_subtitle("⚠ Out of date - XML can't be transformed")
        self._event_pill.set_badge(text="⚠ OUT OF DATE")
        self._summary_label.configure(text=f"FHIR no longer matches the XML: {first_line}")

    def _on_fhir_pasted_in_pane(self) -> None:
        raw = self._fhir_pane.get_text().strip()
        if not raw:
            return
        if self._mode == "compare" and self._xml_pane.get_text().strip():
            self._run_compare()
        else:
            self._inspect_fhir(raw)

    def _inspect_fhir(self, raw_json: str) -> None:
        try:
            result = reverse_map_fhir_bundle(raw_json)
        except ValueError as exc:
            messagebox.showerror("Invalid FHIR JSON", str(exc), parent=self)
            return

        self._locked_links = []
        self._active_links = []
        self._result = result

        self._fhir_pane.set_text(result.pretty_json)
        self._xml_pane.set_text(result.xml_text)
        line_count = len(result.pretty_json.splitlines())
        self._fhir_pane.set_subtitle(f"{line_count} lines · {len(result.resources)} resources")
        self._xml_pane.set_subtitle(
            "Reconstructed (read-only)" if self._mode == "reverse" else "Editable real WPAS XML"
        )

        self._record_history(result, raw_json)
        self._update_summary_banner(result)
        self._rebuild_resource_pills()
        self._clear_active_highlights()

    def _run_compare(self) -> None:
        raw_fhir = self._fhir_pane.get_text().strip()
        raw_xml = self._xml_pane.get_text().strip()
        if not raw_fhir or not raw_xml:
            messagebox.showinfo(
                "Compare Mode",
                "Paste both a WPAS XML payload (left) and a FHIR JSON bundle (right), then click Run Compare.",
                parent=self,
            )
            return
        try:
            result = compare_xml_and_fhir(raw_fhir, raw_xml)
        except ValueError as exc:
            messagebox.showerror("Compare Error", str(exc), parent=self)
            return

        self._locked_links = []
        self._active_links = []
        self._result = result

        self._fhir_pane.set_text(result.pretty_json)
        self._xml_pane.set_text(result.xml_text)
        mismatches = sum(1 for lnk in result.links if lnk.confidence == "mismatch")
        unmapped = sum(1 for lnk in result.links if lnk.confidence == "unmapped")
        self._xml_pane.set_subtitle(f"Compare: {mismatches} mismatch(es), {unmapped} unmapped XML tag(s)")

        self._update_summary_banner(result)
        self._rebuild_resource_pills()
        self._clear_active_highlights()

    def _on_mode_change(self) -> None:
        new_mode = self._mode_var.get()
        self._mode = "compare" if new_mode == "compare" else "reverse"
        if self._mode == "compare":
            self._xml_pane.set_readonly(False)
            self._xml_pane.set_subtitle("Paste or load real WPAS XML, then click Run Compare")
            self._xml_pane.set_header_action_visible(self._load_xml_icon, True)
            if self._direction == "xml_to_fhir":
                # Run Transform already compares, and the live update keeps it current.
                self._compare_btn.pack_forget()
            else:
                self._compare_btn.pack(side=tk.LEFT, padx=(0, 6))
        else:
            self._xml_pane.set_readonly(True)
            self._xml_pane.set_subtitle("Reconstructed (read-only)")
            self._xml_pane.set_header_action_visible(self._load_xml_icon, False)
            self._compare_btn.pack_forget()
            if self._fhir_pane.get_text().strip():
                self._inspect_fhir(self._fhir_pane.get_text())

    def run_forward_transform(self) -> None:
        """Transform the WPAS XML pane into FHIR with the real transformer, then show lineage via Compare."""
        xml_text = self._xml_pane.get_text().strip()
        problem = check_wpas_xml(xml_text)
        if problem:
            messagebox.showinfo("XML → FHIR", problem, parent=self)
            return
        result = transform_xml_to_fhir(xml_text)
        if result.error:
            messagebox.showerror("XML → FHIR", result.error, parent=self)
            return
        if self._direction != "xml_to_fhir":
            self._set_direction("xml_to_fhir")
        self._xml_pane.set_text(xml_text)
        self._fhir_pane.set_text(result.fhir_json)
        self._run_compare()

    def run_round_trip(self) -> None:
        fhir_text = self._fhir_pane.get_text().strip()
        xml_text = self._xml_pane.get_text().strip()
        if not fhir_text or not xml_text:
            messagebox.showinfo("Round-Trip Verify", "Load or paste a FHIR bundle first.", parent=self)
            return
        rt = verify_round_trip(fhir_text, xml_text)
        RoundTripDialog(
            self,
            rt,
            theme=self._theme,
            ui_font=(self._prefs.ui_font_family, self._prefs.ui_font_size),
            code_font=(self._prefs.code_font_family, self._prefs.code_font_size),
        )

    # --- Summary Banner & Resource Jump Pills --------------------------------

    def _update_summary_banner(self, result: ReverseResult) -> None:
        s = result.summary
        event_text = s.event_code or "BUNDLE"
        self._event_pill.set_badge(text=event_text)

        parts: list[str] = []
        if s.health_board_name or s.system_id:
            hb = f"{s.health_board_name} ({s.system_id})" if s.health_board_name and s.system_id else (
                s.health_board_name or f"System {s.system_id}"
            )
            parts.append(hb)
        if s.patient_name:
            parts.append(s.patient_name)
        ids = [p for p in (f"NHS: {s.nhs_number}" if s.nhs_number else "", f"CRN: {s.crn}" if s.crn else "") if p]
        if ids:
            parts.append(" / ".join(ids))
        if s.pathway:
            parts.append(f"Pathway: {s.pathway}")
        if s.event_date:
            parts.append(s.event_date)
        parts.append(f"{s.resource_count} resources")

        if result.mode == "compare":
            mismatches = sum(1 for lnk in result.links if lnk.confidence == "mismatch")
            parts.append(f"Compare: {mismatches} mismatch(es)" if mismatches else "Compare: All matched")

        self._summary_label.configure(text="  ·  ".join(parts))

    def _rebuild_resource_pills(self) -> None:
        for child in self._pills_row.winfo_children():
            child.destroy()
        self._resource_pills = {}
        if not self._result or not self._result.resources:
            return

        t = self._theme
        row_bg = str(self._pills_row.cget("bg"))
        ui_small = (self._prefs.ui_font_family, max(8, self._prefs.ui_font_size - 1))

        tk.Label(
            self._pills_row, text="Jump to:", bg=row_bg, fg=get_muted_fg(t), font=ui_small
        ).pack(side=tk.LEFT, padx=(0, 6))
        for res in self._result.resources:
            def _make_jump(target: ResourceEntryInfo = res) -> None:
                self._jump_to_resource(target)

            btn = RoundedButton(
                self._pills_row,
                text=res.role_label,
                command=_make_jump,
                theme=t,
                font=ui_small,
                radius=11,
                pad_x=10,
                pad_y=3,
                parent_bg=row_bg,
                selectable=True,
            )
            btn.pack(side=tk.LEFT, padx=(0, 6))
            self._resource_pills[res.entry_index] = btn

    def _jump_to_resource(self, res: ResourceEntryInfo) -> None:
        if not self._result:
            return
        self._fhir_pane.scroll_to_span(res.fhir_span)
        prefix = f"entry[{res.entry_index}]."
        res_links = [lnk for lnk in self._result.links if lnk.fhir_path.startswith(prefix) and lnk.xml_span is not None]
        if res_links:
            self._locked_links = res_links
            self._activate_links(res_links)
            first_xml = res_links[0].xml_span
            if first_xml and self._prefs.auto_scroll_opposite:
                self._xml_pane.scroll_to_span(first_xml)
        else:
            self._fhir_pane.highlight_spans([(res.fhir_span, "synthetic")])
            self._xml_pane.clear_highlight()
            self._connector.clear()
            self._set_active_entries([res])

    # --- Interactive Hover / Click Linking -----------------------------------

    def _links_for_fhir_line(self, line: int) -> list[FieldLink]:
        if not self._result:
            return []
        matches = [lnk for lnk in self._result.links if lnk.fhir_span and lnk.fhir_span.contains(line)]
        if not matches:
            return []
        # Prefer the most specific (narrowest) FHIR span(s) covering this line
        min_width = min(
            (lnk.fhir_span.end_line - lnk.fhir_span.start_line) for lnk in matches if lnk.fhir_span is not None
        )
        return [
            lnk
            for lnk in matches
            if lnk.fhir_span is not None and (lnk.fhir_span.end_line - lnk.fhir_span.start_line) == min_width
        ]

    def _links_for_xml_line(self, line: int) -> list[FieldLink]:
        if not self._result:
            return []
        return [lnk for lnk in self._result.links if lnk.xml_span and lnk.xml_span.contains(line)]

    def _on_hover_fhir_line(self, line: Optional[int]) -> None:
        if self._locked_links:
            return
        if line is None:
            self._clear_active_highlights()
            return
        links = self._links_for_fhir_line(line)
        self._activate_links(links)
        if not links:
            # No mapped field on this line (e.g. fullUrl/meta) - still tint the entry it sits in.
            entry = self._entry_containing_line(line)
            self._set_active_entries([entry] if entry else [])

    def _on_hover_xml_line(self, line: Optional[int]) -> None:
        if self._locked_links:
            return
        if line is None:
            self._clear_active_highlights()
            return
        self._activate_links(self._links_for_xml_line(line))

    def _on_click_fhir_line(self, line: int) -> None:
        links = self._links_for_fhir_line(line)
        if not links:
            self._locked_links = []
            self._clear_active_highlights()
            return
        self._locked_links = links
        self._activate_links(links)
        if self._prefs.auto_scroll_opposite:
            xml_spans = [lnk.xml_span for lnk in links if lnk.xml_span is not None]
            if xml_spans:
                self._xml_pane.scroll_to_span(xml_spans[0])

    def _on_click_xml_line(self, line: int) -> None:
        links = self._links_for_xml_line(line)
        if not links:
            self._locked_links = []
            self._clear_active_highlights()
            return
        self._locked_links = links
        self._activate_links(links)
        if self._prefs.auto_scroll_opposite:
            fhir_spans = [lnk.fhir_span for lnk in links if lnk.fhir_span is not None]
            if fhir_spans:
                self._fhir_pane.scroll_to_span(fhir_spans[0])

    def _activate_links(self, links: list[FieldLink]) -> None:
        self._active_links = links
        if not links:
            self._clear_active_highlights()
            return

        fhir_spans: list[tuple[LineSpan, MappingConfidence]] = [
            (lnk.fhir_span, lnk.confidence) for lnk in links if lnk.fhir_span is not None
        ]
        xml_spans: list[tuple[LineSpan, MappingConfidence]] = [
            (lnk.xml_span, lnk.confidence) for lnk in links if lnk.xml_span is not None
        ]
        self._fhir_pane.highlight_spans(fhir_spans)
        self._xml_pane.highlight_spans(xml_spans)
        self._set_active_entries(self._entries_for_links(links))
        self._update_inspector(links)
        self._redraw_connectors()

    def _entries_for_links(self, links: list[FieldLink]) -> list[ResourceEntryInfo]:
        """Every distinct bundle entry the given links belong to."""
        if not self._result:
            return []
        by_index = {res.entry_index: res for res in self._result.resources}
        entries: list[ResourceEntryInfo] = []
        for lnk in links:
            match = _ENTRY_PATH_RE.match(lnk.fhir_path)
            if not match:
                continue
            res = by_index.get(int(match.group(1)))
            if res is not None and res not in entries:
                entries.append(res)
        return entries

    def _set_active_entries(self, entries: list[ResourceEntryInfo]) -> None:
        """Tint the given entries' blocks in the FHIR pane and select their Jump-to chips."""
        self._fhir_pane.highlight_blocks([res.fhir_span for res in entries])
        active = {res.entry_index for res in entries}
        for idx, pill in self._resource_pills.items():
            pill.set_selected(idx in active)

    def _entry_containing_line(self, line: int) -> Optional[ResourceEntryInfo]:
        if not self._result:
            return None
        for res in self._result.resources:
            if res.fhir_span.contains(line):
                return res
        return None

    def _on_splitter_drag(self, x_root: int) -> None:
        """Resize left XML and right FHIR panes 1:1 as the centre grab bar is dragged."""
        ws_x = self._workspace.winfo_rootx() + 12
        ws_w = max(1, self._workspace.winfo_width() - 24 - self._connector.winfo_width())
        rel_x = x_root - ws_x - (self._connector.winfo_width() / 2.0)
        ratio = max(0.18, min(0.82, rel_x / ws_w))
        left_weight = max(1, int(round(ratio * 1000)))
        right_weight = max(1, 1000 - left_weight)
        self._workspace.columnconfigure(0, weight=left_weight, uniform="split")
        self._workspace.columnconfigure(2, weight=right_weight, uniform="split")
        self._redraw_connectors()

    def _reset_splitter(self) -> None:
        """Double-clicking the centre grab bar resets the two panes to a 50/50 split."""
        self._workspace.columnconfigure(0, weight=500, uniform="split")
        self._workspace.columnconfigure(2, weight=500, uniform="split")
        self._redraw_connectors()

    def _clear_active_highlights(self) -> None:
        self._active_links = []
        self._fhir_pane.clear_highlight()
        self._xml_pane.clear_highlight()
        self._set_active_entries([])
        self._connector.clear()
        self._update_inspector([])

    def _redraw_connectors(self) -> None:
        if not self._prefs.show_connectors or not self._active_links:
            self._connector.clear()
            return

        specs: list[ConnectorLineSpec] = []
        for lnk in self._active_links:
            left_y: float | None = None
            left_vis: Literal["visible", "above", "below"] = "visible"
            right_y: float | None = None
            right_vis: Literal["visible", "above", "below"] = "visible"

            if lnk.xml_span is not None:
                left_y, left_vis = self._xml_pane.span_y_in_root(lnk.xml_span, self._connector)
            if lnk.fhir_span is not None:
                right_y, right_vis = self._fhir_pane.span_y_in_root(lnk.fhir_span, self._connector)

            specs.append(
                ConnectorLineSpec(
                    left_y=left_y,
                    left_vis=left_vis,
                    right_y=right_y,
                    right_vis=right_vis,
                    confidence=lnk.confidence,
                )
            )
        self._connector.set_connectors(specs)

    def _update_inspector(self, links: list[FieldLink]) -> None:
        t = self._theme
        if not links:
            self._conf_badge.set_badge(text="READY", fill=get_border_color(t), fg=t.fg)
            self._insp_mapping_label.configure(
                text="Hover over any FHIR JSON field or XML tag to trace its relationship."
            )
            self._insp_note_label.configure(text="")
            self._lock_label.configure(text="")
            return

        primary = links[0]
        badge_styles: dict[MappingConfidence, tuple[str, str, str]] = {
            "exact": ("EXACT 1:1", t.connector_exact, "#FFFFFF"),
            "inferred": ("INFERRED", t.connector_inferred, "#1B294A"),
            "synthetic": ("GENERATED", get_muted_fg(t), "#FFFFFF"),
            "mismatch": ("MISMATCH", t.connector_mismatch, "#FFFFFF"),
            "unmapped": ("XML ONLY", get_muted_fg(t), "#FFFFFF"),
        }
        badge_text, bg, fg = badge_styles[primary.confidence]
        self._conf_badge.set_badge(text=badge_text, fill=bg, fg=fg)

        if len(links) == 1:
            xml_part = f"<{primary.xml_tag}>" if primary.xml_tag else "(no XML source)"
            self._insp_mapping_label.configure(text=f"{primary.fhir_label}   ◄──►   {xml_part}")
            self._insp_note_label.configure(text=f"{primary.note}   [{primary.mapper_source}]")
        else:
            tags = ", ".join(f"<{lnk.xml_tag}>" for lnk in links if lnk.xml_tag)
            self._insp_mapping_label.configure(text=f"{len(links)} linked fields   ◄──►   {tags}")
            self._insp_note_label.configure(text=primary.note)

        self._lock_label.configure(text="Pinned · Esc to unlock" if self._locked_links else "Click to pin")

    # --- urn:uuid tooltip ----------------------------------------------------

    def _on_hover_uuid(self, urn: Optional[str], x_root: int, y_root: int) -> None:
        if self._tooltip_win is not None:
            self._tooltip_win.destroy()
            self._tooltip_win = None
        if not urn or not self._result:
            return
        info = self._result.uuid_map.get(urn)
        if not info:
            return
        tip = tk.Toplevel(self)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x_root + 16}+{y_root + 14}")
        lbl = tk.Label(
            tip,
            text=f"→ {info.display_summary}  (entry[{info.entry_index}])",
            bg=self._theme.accent,
            fg="#FFFFFF",
            padx=8,
            pady=4,
            font=(self._prefs.ui_font_family, max(8, self._prefs.ui_font_size - 1), "bold"),
        )
        lbl.pack()
        self._tooltip_win = tip

    # --- History, Find, Theme Toggle, Dialogs --------------------------------

    def _record_history(self, result: ReverseResult, raw_json: str) -> None:
        s = result.summary
        label = f"{s.event_code or 'BUNDLE'} · {s.patient_name or s.nhs_number or 'unnamed'}"
        self._history = [(lbl, j) for lbl, j in self._history if j != raw_json]
        self._history.insert(0, (label, raw_json))
        self._history = self._history[:10]
        self._history_combo.configure(values=[lbl for lbl, _ in self._history])
        self._history_var.set(f"History ({len(self._history)})")

    def _on_history_selected(self, _event: tk.Event[ttk.Combobox]) -> None:
        idx = self._history_combo.current()
        if 0 <= idx < len(self._history):
            _, raw_json = self._history[idx]
            self._accept_fhir_input(raw_json)

    def toggle_find_bar(self) -> None:
        if self._find_visible:
            self._find_entry.focus_set()
            self._find_entry.select_range(0, tk.END)
            return
        self._find_bar.pack(fill=tk.X, before=self._workspace)
        self._find_visible = True
        self._find_entry.focus_set()

    def hide_find_bar(self) -> None:
        if not self._find_visible:
            return
        self._find_bar.pack_forget()
        self._find_visible = False
        self._xml_pane.search("")
        self._fhir_pane.search("")
        self._find_count_label.configure(text="")

    def _run_find(self) -> None:
        q = self._find_var.get()
        c1 = self._xml_pane.search(q)
        c2 = self._fhir_pane.search(q)
        self._find_count_label.configure(text=f"XML: {c1}  |  FHIR: {c2}" if q else "")

    def _find_next(self, delta: int) -> None:
        self._xml_pane.next_search_match(delta)
        self._fhir_pane.next_search_match(delta)

    def _handle_escape(self) -> None:
        if self._find_visible:
            self.hide_find_bar()
        if self._locked_links:
            self._locked_links = []
            self._clear_active_highlights()

    def toggle_light_dark(self) -> None:
        new_name = "DHCW Light" if is_dark_theme(self._theme) else "DHCW Dark"
        self._apply_preferences(replace(self._prefs, theme=new_name))

    def _zoom_code(self, delta: int) -> None:
        new_size = max(MIN_CODE_FONT_SIZE, min(MAX_CODE_FONT_SIZE, self._prefs.code_font_size + delta))
        if new_size != self._prefs.code_font_size:
            self._apply_preferences(replace(self._prefs, code_font_size=new_size))

    def open_preferences(self) -> None:
        PreferencesDialog(self, self._prefs, on_apply=lambda p: self._apply_preferences(p))

    def open_help(self) -> None:
        if self._help_window is not None and self._help_window.winfo_exists():
            self._help_window.lift()
            return
        self._help_window = HelpDialog(
            self,
            theme=self._theme,
            ui_font=self._prefs.ui_font_family,
            code_font=self._prefs.code_font_family,
        )

    def _show_about(self) -> None:
        messagebox.showinfo(
            "About PromsLens",
            f"PromsLens v{__version__}\n\n"
            "Interactive PROMS FHIR R4 ↔ WPAS XML inspector\n"
            "Built for NHS Wales Integration Hub (DHCW).",
            parent=self,
        )


def run_app() -> None:
    app = PromsLensApp()
    app.mainloop()
