"""Tests for Ultra7's multi-format Message Validation engine and Validation Inspector UI."""
from __future__ import annotations

import gc
import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from ultra7.models import Endpoint, Message, Project
from ultra7.settings import AppPreferences, load_preferences, save_preferences
from ultra7.templates import BUILTIN_TEMPLATES, create_message_from_template
from ultra7.ui.editor_pane import _VALIDATION_ERR_TAG, EditorPane
from ultra7.ui.send_controls import SendControls
from ultra7.ui.themes import get_theme
from ultra7.ui.validation_dialog import ValidationDialog
from ultra7.validation import (
    HAS_HL7_VALIDATION_LIB,
    ValidationIssue,
    infer_profile_from_endpoint,
    validate_message,
    validate_project_messages,
)

_TK_OK: bool | None = None


def _tk_available() -> bool:
    global _TK_OK  # noqa: PLW0603
    if _TK_OK is None:
        try:
            root = tk.Tk()
            root.withdraw()
            root.destroy()
            _TK_OK = True
        except tk.TclError:
            _TK_OK = False
    return _TK_OK


class TestEndpointProfileInference(unittest.TestCase):
    def test_infers_integration_hub_profiles_from_endpoints(self) -> None:
        self.assertEqual(infer_profile_from_endpoint(Endpoint(kind="mllp", host="127.0.0.1", port=2575)), "phw")
        self.assertEqual(infer_profile_from_endpoint(Endpoint(kind="mllp", host="127.0.0.1", port=2577)), "paris")
        self.assertEqual(infer_profile_from_endpoint(Endpoint(kind="mllp", host="127.0.0.1", port=2578)), "chemo")
        self.assertEqual(infer_profile_from_endpoint(Endpoint(kind="mllp", host="127.0.0.1", port=2579)), "pims")
        self.assertEqual(infer_profile_from_endpoint(Endpoint(kind="mllp", host="127.0.0.1", port=2583)), "mosaiq")
        self.assertEqual(
            infer_profile_from_endpoint(Endpoint(kind="rest", url="http://127.0.0.1:8084/proms")), "proms_xml"
        )
        self.assertEqual(
            infer_profile_from_endpoint(Endpoint(kind="rest", url="http://127.0.0.1:8085/risp")), "risp"
        )
        self.assertEqual(
            infer_profile_from_endpoint(Endpoint(kind="rest", url="http://127.0.0.1:8086/fhir/r4/$process-message")),
            "fhir",
        )
        self.assertEqual(infer_profile_from_endpoint(None), "auto")
        # Malformed URL port must not raise ValueError
        self.assertEqual(
            infer_profile_from_endpoint(Endpoint(kind="rest", url="http://localhost:abc/ingest")), "auto"
        )


class TestBuiltinTemplatesValidation(unittest.TestCase):
    def test_all_builtin_templates_pass_validation_with_zero_errors(self) -> None:
        for tmpl in BUILTIN_TEMPLATES:
            msg = create_message_from_template(tmpl)
            report = validate_message(msg.content, msg.format, include_schema=False)
            self.assertTrue(
                report.is_valid,
                f"Template {tmpl.id} unexpectedly failed validation: {report.format_text(msg.name)}",
            )


class TestHl7Validation(unittest.TestCase):
    def test_detects_missing_msh_and_invalid_fields_and_bad_nhs_mod11(self) -> None:
        no_msh = validate_message("PID|1||9990000018", "hl7", include_schema=False)
        self.assertFalse(no_msh.is_valid)
        self.assertEqual(no_msh.issues[0].code, "HL7-MSH-MISSING")

        bad_hl7 = (
            "MSH|^~\\&|PHW|SITE|MPI|DHCW|BADDATE||ADT^A40||P|\n"
            "PID|1||9434765910^^^NHS^NH||TEST^CARYS||19850614|F\n"
            "BADSEG|1|foo"
        )
        report = validate_message(bad_hl7, "hl7", include_schema=False)
        codes = {i.code for i in report.issues}
        self.assertIn("HL7-MSH7-FORMAT", codes)
        self.assertIn("HL7-MSH10-EMPTY", codes)
        self.assertIn("HL7-MSH12-EMPTY", codes)
        self.assertIn("NHS-MOD11", codes)
        self.assertIn("HL7-SEG-MISSING", codes)  # missing MRG for ADT^A40
        self.assertIn("HL7-SEG-ID", codes)  # BADSEG
        nhs_issue = next(i for i in report.issues if i.code == "NHS-MOD11")
        self.assertEqual(nhs_issue.line, 2)
        self.assertIsNotNone(nhs_issue.start)
        self.assertIsNotNone(nhs_issue.end)

    def test_risp_rules_validate_msh3_and_version_on_raw_and_json_wrapped(self) -> None:
        valid_json = next(t for t in BUILTIN_TEMPLATES if t.id == "risp-rest-json").content
        ok_rep = validate_message(valid_json, "json", profile="risp", include_schema=False)
        self.assertTrue(ok_rep.is_valid, ok_rep.format_text())
        self.assertIn("RISP JSON", ok_rep.detected_kind)

        bad_sender_json = valid_json.replace("|350|", "|328|").replace("|2.5.1\\r", "|2.5\\r")
        bad_rep = validate_message(bad_sender_json, "json", profile="risp", include_schema=False)
        codes = {i.code for i in bad_rep.issues}
        self.assertIn("RISP-MSH3", codes)
        self.assertIn("RISP-VERSION", codes)

        bad_adt = (
            "MSH|^~\\&|350|7A3|MPI|DHCW|20260115093000||ADT^A28|000001|P|2.5.1\n"
            "PID|1||9990000018^^^NHS^NH||TEST^CARYS"
        )
        adt_rep = validate_message(bad_adt, "hl7", profile="risp", include_schema=False)
        self.assertIn("RISP-MSH3", {i.code for i in adt_rep.issues})

        # Missing or non-string messageContent must fail under RISP profile
        for bad_envelope in ("{}", '{"messageContent": 123}', '{"messageContent": "  "}'):
            env_rep = validate_message(bad_envelope, "json", profile="risp", include_schema=False)
            self.assertFalse(env_rep.is_valid)
            self.assertIn("RISP-ENVELOPE", {i.code for i in env_rep.issues})

    @unittest.skipUnless(HAS_HL7_VALIDATION_LIB, "requires hl7_validation_lib")
    def test_risp_structure_xsd_surfaces_validation_result_failures(self) -> None:
        # Missing required OBR/OBX content under 2_5_1 ORU_R01 XSD must surface HL7-XSD error
        bad_oru = (
            "MSH|^~\\&|350|7A3|WRRS|DHCW|20260115093000||ORU^R01^ORU_R01|000001|P|2.5.1\n"
            "PID|1||9990000018^^^NHS^NH||TEST^CARYS||19850614|F\n"
            "OBR|1||RAD0001|CHEST^Chest X-Ray\n"
            "OBX|1|TX|IMP^Impression||Text||||||F\n"
            "ZZZ|UNEXPECTED_SEGMENT"
        )
        rep = validate_message(bad_oru, "hl7", profile="risp", include_schema=True)
        self.assertIn("HL7-XSD", {i.code for i in rep.issues})

    @unittest.skipUnless(HAS_HL7_VALIDATION_LIB, "requires hl7_validation_lib")
    def test_flow_xsd_and_standard_validation_via_hl7_validation_lib(self) -> None:
        valid_phw_a28 = (
            "MSH|^~\\&|PHW|SITE|MPI|DHCW|20260115093000||ADT^A28^ADT_A05|000001|P|2.5\n"
            "EVN|A28|20260115093000\n"
            "PID|1||9990000018^^^NHS^NH||TEST^CARYS||19850614|F\n"
            "PV1|1|O"
        )
        rep = validate_message(valid_phw_a28, "hl7", profile="phw", include_schema=True)
        # Should execute flow XSD without crashing (no HL7-XSD-NO-SCHEMA warning)
        self.assertNotIn("HL7-XSD-NO-SCHEMA", {i.code for i in rep.issues})

        # Standard hl7apy validation rejects unsupported HL7 version cleanly as a warning
        old_ver = valid_phw_a28.replace("|2.5\n", "|2.3.1\n")
        std_rep = validate_message(old_ver, "hl7", profile="standard", include_schema=True)
        self.assertIn("HL7-STD-VERSION", {i.code for i in std_rep.issues})


class TestFhirAndXmlValidation(unittest.TestCase):
    def test_fhir_json_catches_unresolved_refs_bad_nhs_bad_date_and_missing_fields(self) -> None:
        broken_bundle = json.dumps({
            "resourceType": "Bundle",
            "type": "message",
            "entry": [
                {
                    "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111111",
                    "resource": {
                        "resourceType": "Patient",
                        "identifier": [{"system": "https://fhir.nhs.uk/Id/nhs-number", "value": "9434765910"}],
                        "birthDate": "15-01-1985",
                    },
                },
                {
                    "fullUrl": "urn:uuid:22222222-2222-4222-8222-222222222222",
                    "resource": {
                        "resourceType": "ServiceRequest",
                        "status": "active",
                        "subject": {"reference": "urn:uuid:99999999-9999-4999-8999-999999999999"},
                    },
                },
            ],
        }, indent=2)
        rep = validate_message(broken_bundle, "json", profile="fhir")
        codes = {i.code for i in rep.issues}
        self.assertIn("FHIR-MESSAGE-FIRST", codes)
        self.assertIn("NHS-MOD11", codes)
        self.assertIn("FHIR-DATE-FORMAT", codes)
        self.assertIn("FHIR-REQUIRED", codes)  # missing ServiceRequest.intent
        self.assertIn("FHIR-REF-UNRESOLVED", codes)
        # All issues have line numbers in formatted JSON
        for iss in rep.issues:
            self.assertIsNotNone(iss.line)

    def test_fhir_json_transaction_delete_and_response_entries_do_not_require_resource(self) -> None:
        tx_bundle = json.dumps({
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": [{"request": {"method": "DELETE", "url": "Patient/123"}}],
        })
        self.assertTrue(validate_message(tx_bundle, "json", profile="fhir").is_valid)

        resp_bundle = json.dumps({
            "resourceType": "Bundle",
            "type": "transaction-response",
            "entry": [{"response": {"status": "204 No Content"}}],
        })
        self.assertTrue(validate_message(resp_bundle, "json", profile="fhir").is_valid)

    def test_fhir_xml_empty_bundle_and_resource_required_fields(self) -> None:
        empty_msg_bundle = '<Bundle xmlns="http://hl7.org/fhir"><type value="message"/></Bundle>'
        rep_empty = validate_message(empty_msg_bundle, "xml", profile="fhir")
        self.assertIn("FHIR-BUNDLE-EMPTY", {i.code for i in rep_empty.issues})

        empty_entry_bundle = '<Bundle xmlns="http://hl7.org/fhir"><type value="message"/><entry/></Bundle>'
        rep_entry = validate_message(empty_entry_bundle, "xml", profile="fhir")
        entry_codes = {i.code for i in rep_entry.issues}
        self.assertIn("FHIR-ENTRY-RESOURCE", entry_codes)
        self.assertIn("FHIR-MESSAGE-FIRST", entry_codes)

        empty_mh = '<MessageHeader xmlns="http://hl7.org/fhir"/>'
        mh_rep = validate_message(empty_mh, "xml", profile="fhir")
        self.assertGreaterEqual(mh_rep.error_count, 2)
        self.assertIn("FHIR-REQUIRED", {i.code for i in mh_rep.issues})

        empty_sr = '<ServiceRequest xmlns="http://hl7.org/fhir"/>'
        sr_rep = validate_message(empty_sr, "xml", profile="fhir")
        self.assertEqual(sr_rep.error_count, 3)

    def test_proms_xml_accepts_unit_number_identifier(self) -> None:
        wpas_unit = (
            "<PromsEventRequest>"
            "<eventCode>REFERRAL</eventCode>"
            "<UNIT_NUMBER>U998877</UNIT_NUMBER>"
            "<SURNAME>TEST</SURNAME><FORENAME>CARYS</FORENAME>"
            "</PromsEventRequest>"
        )
        rep = validate_message(wpas_unit, "xml", profile="proms_xml")
        self.assertTrue(rep.is_valid, rep.format_text())

    def test_fhir_xml_catches_missing_ns_bad_nhs_and_unresolved_ref(self) -> None:
        bad_fhir_xml = (
            "<Bundle>"
            '<type value="message"/>'
            "<entry>"
            '<fullUrl value="urn:uuid:11111111-1111-4111-8111-111111111111"/>'
            "<resource><Patient>"
            '<identifier><system value="https://fhir.nhs.uk/Id/nhs-number"/><value value="9434765910"/></identifier>'
            '<birthDate value="bad-date"/>'
            '<generalPractitioner>'
            '<reference value="urn:uuid:99999999-9999-4999-8999-999999999999"/>'
            "</generalPractitioner>"
            "</Patient></resource>"
            "</entry>"
            "</Bundle>"
        )
        rep = validate_message(bad_fhir_xml, "xml", profile="fhir")
        codes = {i.code for i in rep.issues}
        self.assertIn("FHIR-XML-NS", codes)
        self.assertIn("FHIR-MESSAGE-FIRST", codes)
        self.assertIn("NHS-MOD11", codes)
        self.assertIn("FHIR-DATE-FORMAT", codes)
        self.assertIn("FHIR-REF-UNRESOLVED", codes)

    def test_proms_xml_and_soap_xml_validation(self) -> None:
        bad_proms = (
            "<PromsEventRequest>"
            "<eventCode>BOGUS</eventCode>"
            "<nhsNumber>9434765910</nhsNumber>"
            "<dateOfBirth>not-a-date</dateOfBirth>"
            "</PromsEventRequest>"
        )
        rep = validate_message(bad_proms, "xml", profile="proms_xml")
        codes = {i.code for i in rep.issues}
        self.assertIn("PROMS-EVENT-UNKNOWN", codes)
        self.assertIn("NHS-MOD11", codes)
        self.assertIn("PROMS-DATE-FORMAT", codes)

        bad_soap = '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Header/></soap:Envelope>'
        soap_rep = validate_message(bad_soap, "xml")
        self.assertIn("SOAP-BODY-MISSING", {i.code for i in soap_rep.issues})

    def test_validate_project_messages_and_report_text_export(self) -> None:
        msgs = [
            Message(name="Good", format="json", content='{"ok": true}', enabled=True),
            Message(name="Bad", format="json", content='{"broken": ', enabled=True),
            Message(name="Disabled", format="json", content='{"broken": ', enabled=False),
        ]
        results = validate_project_messages(msgs, enabled_only=True)
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0][2].is_valid)
        self.assertFalse(results[1][2].is_valid)
        exported = results[1][2].format_text("Bad")
        self.assertIn("JSON-SYNTAX", exported)
        self.assertIn("INVALID", exported)

    def test_validate_before_send_preference_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            prefs = AppPreferences(validate_before_send=True)
            save_preferences(prefs, path)
            self.assertTrue(load_preferences(path).validate_before_send)


@unittest.skipUnless(_tk_available(), "requires a Tk display")
class TestValidationUi(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self) -> None:
        self.root.destroy()
        gc.collect()

    def test_editor_pane_highlights_validation_errors_and_jumps_to_issue(self) -> None:
        clicked: list[bool] = []
        pane = EditorPane(self.root, on_change=lambda: None, on_validate=lambda: clicked.append(True))
        bad_msg = Message(
            name="Bad HL7",
            format="hl7",
            content="MSH|^~\\&|PHW|SITE|MPI|DHCW|20260115||ADT^A01|1|P|2.5\nPID|1||9434765910^^^NHS^NH",
        )
        good_msg = Message(name="Good JSON", format="json", content='{"ok": true}')
        pane.set_messages([good_msg, bad_msg])
        pane._refresh_listbox(select=1)

        # Live pill reflects error state and inline error tag is applied
        self.assertIn("✗", pane._validation_pill.cget("text"))
        self.assertTrue(bool(pane.text.tag_ranges(_VALIDATION_ERR_TAG)))

        # Clicking pill triggers callback
        pane._handle_validate_click()
        self.assertEqual(clicked, [True])

        # Jumping to issue on message 1 from message 0 switches message and sets cursor
        pane._refresh_listbox(select=0)
        issue = ValidationIssue(severity="error", code="NHS-MOD11", path="PID-3[1].1", message="Bad NHS", line=2)
        pane.jump_to_validation_issue(1, issue)
        self.assertEqual(pane._selected_index, 1)
        self.assertTrue(pane.text.index(tk.INSERT).startswith("2."))

    def test_validation_dialog_lists_issues_filters_and_validates_all(self) -> None:
        msgs = [
            Message(name="Bad JSON", format="json", content='{"broken": '),
            Message(name="Bad HL7", format="hl7", content="PID|1||12345"),
        ]
        jumped: list[tuple[int, str]] = []
        dlg = ValidationDialog(
            self.root,
            get_current_message=lambda: (0, msgs[0]),
            get_all_messages=lambda: msgs,
            get_endpoint=lambda: None,
            on_jump_to_issue=lambda idx, iss: jumped.append((idx, iss.code)),
            theme=get_theme("DHCW Light"),
        )
        try:
            self.assertEqual(len(dlg.tree.get_children()), 1)
            # Trigger double-click jump on first item
            first_id = dlg.tree.get_children()[0]
            dlg.tree.selection_set(first_id)
            dlg._on_double_click(None)  # type: ignore[arg-type]
            self.assertEqual(jumped, [(0, "JSON-SYNTAX")])

            # Filter out errors -> tree empties
            dlg._show_err_var.set(False)
            dlg._apply_filters()
            self.assertEqual(len(dlg.tree.get_children()), 0)

            # Re-enable errors and run Validate All -> both messages' errors appear
            dlg._show_err_var.set(True)
            dlg._validate_all()
            self.assertEqual(len(dlg.tree.get_children()), 2)
        finally:
            dlg.destroy()

    def test_validation_dialog_rejects_stale_jump_on_project_switch_and_tracks_reorder(self) -> None:
        m0 = Message(name="Bad JSON", format="json", content='{"broken": ')
        m1 = Message(name="Bad HL7", format="hl7", content="PID|1||12345")
        current_project = ["ProjA"]
        current_messages: list[Message] = [m0, m1]
        jumped: list[tuple[int, str]] = []

        dlg = ValidationDialog(
            self.root,
            get_current_message=lambda: (0, m0),
            get_all_messages=lambda: list(current_messages),
            get_endpoint=lambda: None,
            get_project_key=lambda: current_project[0],
            on_jump_to_issue=lambda idx, iss: jumped.append((idx, iss.code)),
            validate_all=True,
            theme=get_theme("DHCW Light"),
        )
        try:
            # Reorder messages so m0 moves from index 0 to index 1 -> jump resolves to live index 1
            current_messages[:] = [m1, m0]
            first_id = dlg.tree.get_children()[0]
            dlg.tree.selection_set(first_id)
            dlg._on_double_click(None)  # type: ignore[arg-type]
            self.assertEqual(jumped, [(1, "JSON-SYNTAX")])

            # Switch project -> double-clicking stale row refreshes instead of jumping
            jumped.clear()
            current_project[0] = "ProjB"
            current_messages[:] = [Message(name="Clean", format="json", content='{"ok": true}')]
            dlg._on_double_click(None)  # type: ignore[arg-type]
            self.assertEqual(jumped, [])
            self.assertEqual(len(dlg.tree.get_children()), 0)
        finally:
            dlg.destroy()

    def test_send_controls_batch_invokes_pre_send_guard(self) -> None:
        checked: list[str] = []

        def _block_batch(projs: list[Project]) -> bool:
            checked.extend(p.name for p in projs)
            return False

        controls = SendControls(
            self.root,
            get_endpoint=lambda: Endpoint(),
            get_messages=lambda: [],
            get_selected_messages=lambda: [],
            on_result=lambda _n, _r: None,
            on_info=lambda _t: None,
            on_before_batch_send=_block_batch,
        )
        proj = Project(
            name="BrokenProj",
            endpoint=Endpoint(kind="rest", url="http://127.0.0.1:8086/fhir"),
            messages=[Message(name="Bad", format="json", content='{"broken": ')],
        )
        started = controls.start_batch([proj])
        self.assertTrue(started)
        self.assertEqual(checked, ["BrokenProj"])
        # Worker thread must NOT have started because pre-send guard returned False
        self.assertIsNone(controls._worker)


if __name__ == "__main__":
    unittest.main()
