"""Tests for Ultra7's NHS Wales FHIR R4/R4B support and desktop UX polish."""
from __future__ import annotations

import gc
import http.server
import json
import random
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from defusedxml import ElementTree as ET

import app as ultra7_app_module
from ultra7.anonymise import anonymise_message
from ultra7.formats.detect import validate_payload
from ultra7.formats.fhir_dictionary import inspect_fhir, parse_operation_outcome
from ultra7.formats.highlighting import configure_tags, highlight
from ultra7.formats.structure import parse_json_structure
from ultra7.help_content import build_help_topics, search_help_topics
from ultra7.iteration import apply_iteration, apply_iterations
from ultra7.models import Endpoint, IterationSpec, Message, Project
from ultra7.nhs_number import is_valid_nhs_number
from ultra7.senders.base import SendResult
from ultra7.senders.connectivity import INTEGRATION_HUB_PRESETS
from ultra7.senders.http_sender import poll_status_url
from ultra7.senders.rest_sender import RestSender
from ultra7.settings import AppPreferences, load_preferences, save_preferences
from ultra7.storage import ProjectStore
from ultra7.templates import BUILTIN_TEMPLATES, create_message_from_template
from ultra7.ui.editor_pane import EditorPane
from ultra7.ui.endpoint_dialog import EndpointDialog
from ultra7.ui.iteration_dialog import IterationDialog
from ultra7.ui.log_panel import LoggedEntry, LogPanel, ResponseInspectorDialog, _format_log_detail
from ultra7.ui.mock_receiver_dialog import MockReceiverDialog
from ultra7.ui.sidebar import Sidebar
from ultra7.ui.themes import get_theme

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


class TestFhirDetectionAndDictionary(unittest.TestCase):
    def test_detects_proms_fhir_bundle_and_event_code(self) -> None:
        proms_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "proms-fhir-bundle")
        info = inspect_fhir(proms_tmpl.content, "json")
        self.assertTrue(info.is_fhir)
        self.assertEqual(info.resource_type, "Bundle")
        self.assertEqual(info.bundle_type, "message")
        self.assertEqual(info.event_code, "referral")
        self.assertEqual(info.entry_count, 5)
        self.assertIn("FHIR · Bundle", info.badge_label)

        is_valid, pill = validate_payload(proms_tmpl.content, "json")
        self.assertTrue(is_valid)
        self.assertIn("✓ FHIR · Bundle", pill)

    def test_detects_fhir_xml_and_invalid_payloads(self) -> None:
        fhir_xml = '<Patient xmlns="http://hl7.org/fhir"><id value="123"/></Patient>'
        info = inspect_fhir(fhir_xml, "xml")
        self.assertTrue(info.is_fhir)
        self.assertEqual(info.resource_type, "Patient")

        ok_json, bad_json_label = validate_payload('{"broken": ', "json")
        self.assertFalse(ok_json)
        self.assertIn("✗ JSON", bad_json_label)

        ok_hl7, hl7_label = validate_payload("MSH|^~\\&|PHW|SITE|MPI|DHCW|2026||ADT^A01|1|P|2.5", "hl7")
        self.assertTrue(ok_hl7)
        self.assertEqual(hl7_label, "✓ HL7 · ADT^A01")

    def test_parses_json_and_xml_operation_outcome(self) -> None:
        outcome_json = json.dumps({
            "resourceType": "OperationOutcome",
            "issue": [
                {"severity": "error", "code": "invalid", "diagnostics": "Missing Patient.birthDate"},
                {"severity": "warning", "code": "incomplete", "diagnostics": "No postcode"},
            ],
        })
        parsed = parse_operation_outcome(outcome_json)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertTrue(parsed.has_error)
        self.assertIn("error/invalid", parsed.primary_text)
        self.assertIn("+1 more", parsed.primary_text)

        outcome_xml = (
            '<OperationOutcome xmlns="http://hl7.org/fhir">'
            '<issue><severity value="information"/><code value="informational"/>'
            '<diagnostics value="Accepted"/></issue></OperationOutcome>'
        )
        parsed_xml = parse_operation_outcome(outcome_xml)
        self.assertIsNotNone(parsed_xml)
        assert parsed_xml is not None
        self.assertFalse(parsed_xml.has_error)
        self.assertIn("Accepted", parsed_xml.primary_text)

    def test_detects_full_r4_r4b_resource_types(self) -> None:
        for res_type in ("AllergyIntolerance", "Immunization", "Medication", "Coverage", "SupplyDelivery"):
            info_json = inspect_fhir(json.dumps({"resourceType": res_type, "id": "1"}), "json")
            self.assertTrue(info_json.is_fhir, f"JSON {res_type} should be detected as FHIR")
            self.assertEqual(info_json.resource_type, res_type)

            info_xml = inspect_fhir(f'<{res_type} xmlns="http://hl7.org/fhir"><id value="1"/></{res_type}>', "xml")
            self.assertTrue(info_xml.is_fhir, f"XML {res_type} should be detected as FHIR")
            self.assertEqual(info_xml.resource_type, res_type)

    def test_non_fhir_namespace_xml_is_not_classified_as_fhir(self) -> None:
        custom_xml = '<Patient xmlns="urn:custom"><id value="123"/></Patient>'
        info = inspect_fhir(custom_xml, "xml")
        self.assertFalse(info.is_fhir)

    def test_risp_template_uses_allowed_oru_sender_code(self) -> None:
        risp_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "risp-rest-json")
        hl7_content = json.loads(risp_tmpl.content)["messageContent"]
        msh_fields = hl7_content.split("\r", 1)[0].split("|")
        self.assertIn(msh_fields[2], {str(c) for c in range(350, 359)})

    def test_all_builtin_templates_are_valid_and_use_synthetic_nhs_numbers(self) -> None:
        self.assertGreaterEqual(len(BUILTIN_TEMPLATES), 5)
        for tmpl in BUILTIN_TEMPLATES:
            msg = create_message_from_template(tmpl)
            ok, label = validate_payload(msg.content, msg.format)
            self.assertTrue(ok, f"Template {tmpl.id} failed validation: {label}")
            self.assertIn("9990000018", msg.content)
            self.assertTrue(is_valid_nhs_number("9990000018"))


class TestFhirStructureTreeAnnotations(unittest.TestCase):
    def test_annotates_bundle_entries_systems_and_resolves_urn_uuid_references(self) -> None:
        proms_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "proms-fhir-bundle")
        roots, err = parse_json_structure(proms_tmpl.content)
        self.assertIsNone(err)
        self.assertEqual(len(roots), 1)
        root = roots[0]
        self.assertIn("Bundle", root.description)

        entry_node = next(c for c in root.children if c.label == "entry")
        descriptions = [child.description for child in entry_node.children]
        self.assertTrue(any("MessageHeader (referral)" in d for d in descriptions))
        self.assertTrue(any("Patient · TEST, Carys · NHS 9990000018" in d for d in descriptions))
        self.assertTrue(any("ServiceRequest" in d for d in descriptions))
        self.assertTrue(any("Practitioner · Clinician, Alex" in d for d in descriptions))
        self.assertTrue(any("Organization · Swansea Bay" in d for d in descriptions))

        # Verify urn:uuid reference resolution inside MessageHeader.focus[0].reference
        mh_res = next(c for c in entry_node.children[0].children if c.label == "resource")
        focus_node = next(c for c in mh_res.children if c.label == "focus")
        ref_node = next(c for c in focus_node.children[0].children if c.label == "reference")
        self.assertIn("→ Patient", ref_node.description)

    def test_flags_unresolved_urn_uuid_reference(self) -> None:
        broken = json.dumps({
            "resourceType": "Bundle",
            "type": "message",
            "entry": [{
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111111",
                "resource": {
                    "resourceType": "ServiceRequest",
                    "subject": {"reference": "urn:uuid:99999999-9999-4999-8999-999999999999"},
                },
            }],
        })
        roots, err = parse_json_structure(broken)
        self.assertIsNone(err)
        entry_node = next(c for c in roots[0].children if c.label == "entry")
        sr_res = next(c for c in entry_node.children[0].children if c.label == "resource")
        subj = next(c for c in sr_res.children if c.label == "subject")
        ref = next(c for c in subj.children if c.label == "reference")
        self.assertIn("unresolved", ref.description)

    def test_urn_uuid_ref_does_not_resolve_via_fabricated_resource_id_alias(self) -> None:
        mismatched = json.dumps({
            "resourceType": "Bundle",
            "type": "message",
            "entry": [
                {
                    "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111111",
                    "resource": {
                        "resourceType": "Patient",
                        "id": "22222222-2222-4222-8222-222222222222",
                        "name": [{"family": "TEST", "given": ["Carys"]}],
                    },
                },
                {
                    "fullUrl": "urn:uuid:33333333-3333-4333-8333-333333333333",
                    "resource": {
                        "resourceType": "ServiceRequest",
                        "subject": {"reference": "urn:uuid:22222222-2222-4222-8222-222222222222"},
                    },
                },
            ],
        })
        roots, err = parse_json_structure(mismatched)
        self.assertIsNone(err)
        entry_node = next(c for c in roots[0].children if c.label == "entry")
        sr_res = next(c for c in entry_node.children[1].children if c.label == "resource")
        subj = next(c for c in sr_res.children if c.label == "subject")
        ref = next(c for c in subj.children if c.label == "reference")
        self.assertIn("unresolved", ref.description)


class TestFhirHttpDeliveryAndPolling(unittest.TestCase):
    def test_rest_sender_sets_fhir_headers_and_detects_200_operation_outcome_error(self) -> None:
        captured: dict[str, Any] = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                captured["content_type"] = self.headers.get("Content-Type")
                captured["accept"] = self.headers.get("Accept")
                body = json.dumps({
                    "resourceType": "OperationOutcome",
                    "issue": [{"severity": "error", "code": "invalid", "diagnostics": "Bad bundle"}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/fhir+json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            endpoint = Endpoint(kind="rest", url=f"http://127.0.0.1:{port}/fhir/r4/$process-message")
            proms_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "proms-fhir-bundle")
            result = RestSender().send(endpoint, create_message_from_template(proms_tmpl))

            self.assertEqual(captured["content_type"], "application/fhir+json")
            self.assertEqual(captured["accept"], "application/fhir+json")
            self.assertFalse(result.ok)
            self.assertEqual(result.status_code, 200)
            self.assertIn("OperationOutcome", result.error or "")
            self.assertIn("Bad bundle", result.error or "")
        finally:
            server.shutdown()
            server.server_close()

    def test_async_202_content_location_polling(self) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                self.send_response(202)
                self.send_header("Content-Location", "/fhir/r4/status/job-42")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                body = json.dumps({
                    "resourceType": "OperationOutcome",
                    "issue": [{"severity": "information", "code": "informational", "diagnostics": "Processed"}],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/fhir+json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            url = f"http://127.0.0.1:{port}/fhir/r4/$process-message"
            endpoint = Endpoint(kind="rest", url=url)
            proms_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "proms-fhir-bundle")
            post_res = RestSender().send(endpoint, create_message_from_template(proms_tmpl))
            self.assertTrue(post_res.ok)
            self.assertEqual(post_res.status_code, 202)
            self.assertEqual(post_res.response_headers.get("Content-Location"), "/fhir/r4/status/job-42")

            poll_res = poll_status_url(url, "/fhir/r4/status/job-42")
            self.assertTrue(poll_res.ok)
            self.assertEqual(poll_res.status_code, 200)
            self.assertIn("Processed", poll_res.response_summary)
        finally:
            server.shutdown()
            server.server_close()

    def test_poll_blocks_cross_origin_and_redirects_and_snapshots_headers(self) -> None:
        foreign_hits: list[dict[str, str]] = []

        class ForeignHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                foreign_hits.append(dict(self.headers.items()))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        foreign_server = http.server.HTTPServer(("127.0.0.1", 0), ForeignHandler)
        foreign_port = foreign_server.server_address[1]
        threading.Thread(target=foreign_server.serve_forever, daemon=True).start()

        class PrimaryHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                self.send_response(202)
                self.send_header("Content-Location", "/status/redirect")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{foreign_port}/steal")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        primary_server = http.server.HTTPServer(("127.0.0.1", 0), PrimaryHandler)
        primary_port = primary_server.server_address[1]
        threading.Thread(target=primary_server.serve_forever, daemon=True).start()

        try:
            url = f"http://127.0.0.1:{primary_port}/fhir/r4/$process-message"
            endpoint = Endpoint(kind="rest", url=url, headers={"X-API-Key": "secret-token"})
            proms_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "proms-fhir-bundle")
            post_res = RestSender().send(endpoint, create_message_from_template(proms_tmpl))
            self.assertEqual(post_res.request_headers.get("X-API-Key"), "secret-token")

            # Cross-origin Content-Location is refused immediately
            blocked_direct = poll_status_url(
                url,
                f"http://127.0.0.1:{foreign_port}/steal",
                headers=post_res.request_headers,
            )
            self.assertFalse(blocked_direct.ok)
            self.assertIn("origin differs", blocked_direct.error or "")

            # Cross-origin 302 redirect is refused before hitting the foreign server
            blocked_redirect = poll_status_url(
                url,
                "/status/redirect",
                headers=post_res.request_headers,
            )
            self.assertFalse(blocked_redirect.ok)
            self.assertIn("cross-origin", blocked_redirect.error or "")
            self.assertEqual(foreign_hits, [])
        finally:
            primary_server.shutdown()
            primary_server.server_close()
            foreign_server.shutdown()
            foreign_server.server_close()

    def test_redirected_post_uses_effective_url_for_relative_poll_location(self) -> None:
        polled_paths: list[str] = []

        class RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                if self.path == "/v1/submit":
                    self.send_response(303)
                    self.send_header("Location", "/v2/fhir/submit")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                polled_paths.append(self.path)
                if self.path == "/v2/fhir/submit":
                    self.send_response(202)
                    self.send_header("Content-Location", "status/job-99")
                    self.end_headers()
                    return
                if self.path == "/v2/fhir/status/job-99":
                    self.send_response(302)
                    self.send_header("Location", "/v3/jobs/job-99")
                    self.end_headers()
                    return
                body = b'{"status":"done"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), RedirectHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            orig_url = f"http://127.0.0.1:{port}/v1/submit"
            endpoint = Endpoint(kind="rest", url=orig_url)
            proms_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "proms-fhir-bundle")
            post_res = RestSender().send(endpoint, create_message_from_template(proms_tmpl))
            self.assertTrue(post_res.ok)
            self.assertEqual(post_res.status_code, 202)
            self.assertEqual(post_res.request_url, f"http://127.0.0.1:{port}/v2/fhir/submit")
            self.assertEqual(post_res.origin_url, orig_url)

            poll_res = poll_status_url(
                post_res.request_url,
                post_res.response_headers["Content-Location"],
                origin_url=post_res.origin_url,
            )
            self.assertTrue(poll_res.ok)
            self.assertEqual(poll_res.request_url, f"http://127.0.0.1:{port}/v3/jobs/job-99")
            self.assertEqual(poll_res.origin_url, orig_url)
            self.assertEqual(polled_paths, ["/v2/fhir/submit", "/v2/fhir/status/job-99", "/v3/jobs/job-99"])
        finally:
            server.shutdown()
            server.server_close()


class TestFhirAndWpasAnonymiserAndUuidIteration(unittest.TestCase):
    def test_scrubs_fhir_bundle_human_name_text_reference_display_and_pas_crn(self) -> None:
        bundle = json.dumps({
            "resourceType": "Bundle",
            "type": "message",
            "entry": [
                {
                    "resource": {
                        "resourceType": "MessageHeader",
                        "focus": [{"reference": "urn:uuid:pat-1", "display": "RealPatient Display"}],
                    }
                },
                {
                    "resource": {
                        "resourceType": "Patient",
                        "text": {"div": "<div>Real Narrative Name</div>"},
                        "identifier": [
                            {"system": "https://fhir.nhs.uk/Id/nhs-number", "value": "9434765919"},
                            {"system": "https://fhir.sbuhb.nhs.wales/Id/central-pas-identifier", "value": "SB998877"},
                        ],
                        "name": [{"family": "RealFam", "given": ["RealGiv"], "text": "RealFam, RealGiv"}],
                        "address": [{"line": ["99 Secret Rd"], "district": "RealCounty", "text": "99 Secret Rd"}],
                        "deceasedDateTime": "2024-05-01T12:00:00Z",
                    }
                },
                {
                    "resource": {
                        "resourceType": "Practitioner",
                        "name": [{"text": "Doctor, RealClinician"}],
                    }
                },
            ],
        })
        scrubbed = anonymise_message(bundle, "json", seed=11)
        for leaked in (
            "RealPatient Display",
            "Real Narrative Name",
            "9434765919",
            "SB998877",
            "RealFam",
            "RealGiv",
            "99 Secret Rd",
            "RealCounty",
            "Doctor, RealClinician",
        ):
            self.assertNotIn(leaked, scrubbed)

    def test_scrubs_wpas_xml_and_fhir_xml(self) -> None:
        wpas_xml = (
            "<PromsEventRequest>"
            "<nhsNumber>9434765919</nhsNumber><crn>SB123456</crn>"
            "<patientFirstname>Jane</patientFirstname><patientSurname>Real</patientSurname>"
            "<streetRoadName>10 Real St</streetRoadName><postTown>Cardiff</postTown>"
            "<mobile_phone>07111222333</mobile_phone><clinicianName>Dr Real</clinicianName>"
            "</PromsEventRequest>"
        )
        scrubbed_wpas = anonymise_message(wpas_xml, "xml", seed=12)
        for leaked in ("9434765919", "SB123456", "Jane", "Real", "10 Real St", "07111222333", "Dr Real"):
            self.assertNotIn(leaked, scrubbed_wpas)

        fhir_xml = (
            '<fhir:Patient xmlns:fhir="http://hl7.org/fhir">'
            '<fhir:text><fhir:status value="generated"/>'
            '<div xmlns="http://www.w3.org/1999/xhtml"><p>Real Narrative Jane</p></div></fhir:text>'
            '<fhir:identifier><fhir:system value="https://fhir.nhs.uk/Id/nhs-number"/>'
            '<fhir:value value="9434765919"/></fhir:identifier>'
            '<fhir:identifier><fhir:system value="https://fhir.sbuhb.nhs.wales/Id/central-pas-identifier"/>'
            '<fhir:value value="SB889900"/></fhir:identifier>'
            '<fhir:name><fhir:text value="RealFam, RealGiv"/><fhir:family value="RealFam"/></fhir:name>'
            '<fhir:telecom><fhir:system value="email"/><fhir:value value="real@nhs.wales"/></fhir:telecom>'
            '<fhir:telecom><fhir:system value="phone"/><fhir:value value="07111222333"/></fhir:telecom>'
            '<fhir:address><fhir:text value="99 Secret Rd, RealTown"/>'
            '<fhir:line value="99 Secret Rd"/></fhir:address>'
            '<fhir:subject><fhir:reference value="Patient/1"/>'
            '<fhir:display value="RealRef Display"/></fhir:display></fhir:subject>'
            "</fhir:Patient>"
        )
        scrubbed_fhir = anonymise_message(fhir_xml, "xml", seed=13)
        for leaked in (
            "Real Narrative Jane",
            "9434765919",
            "SB889900",
            "RealFam",
            "RealGiv",
            "real@nhs.wales",
            "07111222333",
            "99 Secret Rd",
            "RealTown",
            "RealRef Display",
        ):
            self.assertNotIn(leaked, scrubbed_fhir)
        self.assertIn("Scrubbed narrative", scrubbed_fhir)

    def test_anonymiser_handles_wpas_dod_nested_divs_patient_ids_and_all_references(self) -> None:
        wpas_dod = (
            "<PromsEventRequest><DOD>2024-03-10</DOD><deathDate>2024-03-11</deathDate></PromsEventRequest>"
        )
        scrubbed_wpas = anonymise_message(wpas_dod, "xml", seed=20)
        self.assertNotIn("2024-03-10", scrubbed_wpas)
        self.assertNotIn("2024-03-11", scrubbed_wpas)

        fhir_xml = (
            '<fhir:Patient xmlns:fhir="http://hl7.org/fhir">'
            '<fhir:text><fhir:status value="generated"/>'
            '<div xmlns="http://www.w3.org/1999/xhtml"><div>Inner box</div><p>Secret Trailing Name</p></div>'
            "</fhir:text>"
            '<fhir:identifier><fhir:value value="HOSP-SECRET-99"/></fhir:identifier>'
            '<fhir:maritalStatus><fhir:coding><fhir:code value="M"/>'
            '<fhir:display value="Married"/></fhir:coding></fhir:maritalStatus>'
            '<fhir:generalPractitioner>'
            '<fhir:identifier><fhir:system value="urn:gp"/><fhir:value value="GP1"/></fhir:identifier>'
            '<fhir:display value="Dr Secret GP"/></fhir:generalPractitioner>'
            '<fhir:participant><fhir:actor><fhir:reference value="Practitioner/1"/>'
            '<fhir:display value="Dr Actor Real"/></fhir:actor></fhir:participant>'
            "</fhir:Patient>"
        )
        scrubbed_xml = anonymise_message(fhir_xml, "xml", seed=21)
        # Must remain well-formed XML after scrubbing nested narrative divs
        ET.fromstring(scrubbed_xml)
        for leaked in ("Secret Trailing Name", "HOSP-SECRET-99", "Dr Secret GP", "Dr Actor Real"):
            self.assertNotIn(leaked, scrubbed_xml)
        # Clinical Coding display must NOT be overwritten
        self.assertIn('value="Married"', scrubbed_xml)

        fhir_json = json.dumps({
            "resourceType": "Patient",
            "maritalStatus": {"coding": [{"code": "M", "display": "Married"}]},
            "generalPractitioner": [
                {"identifier": {"system": "urn:gp", "value": "GP1"}, "display": "Dr Logical GP"}
            ],
            "participant": [{"actor": {"reference": "Practitioner/1", "display": "Dr Actor JSON"}}],
        })
        scrubbed_json = anonymise_message(fhir_json, "json", seed=22)
        self.assertNotIn("Dr Logical GP", scrubbed_json)
        self.assertNotIn("Dr Actor JSON", scrubbed_json)
        self.assertIn("Married", scrubbed_json)

    def test_sync_identical_does_not_cascade_across_specs(self) -> None:
        content = "1|2"
        specs = [
            IterationSpec(start=0, end=1, mode="increment", step=1, sync_identical=True),
            IterationSpec(start=2, end=3, mode="increment", step=1, sync_identical=True),
        ]
        rendered = apply_iterations(content, specs, iteration_index=1)
        self.assertEqual(rendered, "2|3")

    def test_uuid_iteration_with_sync_identical_rotates_all_bundle_references(self) -> None:
        proms_tmpl = next(t for t in BUILTIN_TEMPLATES if t.id == "proms-fhir-bundle")
        pat_uuid = "bbbbbbbb-2222-4222-8222-222222222222"
        self.assertGreaterEqual(proms_tmpl.content.count(pat_uuid), 4)
        start = proms_tmpl.content.index(pat_uuid)
        spec = IterationSpec(start=start, end=start + len(pat_uuid), mode="uuid", sync_identical=True)

        # Round-trip sync_identical serialization
        self.assertTrue(IterationSpec.from_dict(spec.to_dict()).sync_identical)

        rendered = apply_iterations(proms_tmpl.content, [spec], iteration_index=1, rng=random.Random(7))  # nosec B311
        self.assertNotIn(pat_uuid, rendered)
        # Re-parse with FHIR tree to verify zero unresolved references after UUID rotation!
        roots, err = parse_json_structure(rendered)
        self.assertIsNone(err)
        entry_node = next(c for c in roots[0].children if c.label == "entry")
        mh_res = next(c for c in entry_node.children[0].children if c.label == "resource")
        focus_node = next(c for c in mh_res.children if c.label == "focus")
        ref_node = next(c for c in focus_node.children[0].children if c.label == "reference")
        self.assertIn("→ Patient", ref_node.description)

        # FHIR UTC timestamp format produces ISO-8601 Z timestamp
        utc_ts = IterationSpec(start=0, end=20, mode="timestamp", timestamp_format="%Y-%m-%dT%H:%M:%SZ")
        out_ts = apply_iteration("2026-01-01T00:00:00Z|rest", utc_ts, 0)
        self.assertRegex(out_ts, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\|rest$")


class TestHelpAndSettingsPersistence(unittest.TestCase):
    def test_fhir_help_topic_is_searchable(self) -> None:
        topics = build_help_topics()
        matches = search_help_topics("OperationOutcome", topics)
        self.assertTrue(any(t.id == "fhir-reference" for t in matches))

    def test_workspace_preferences_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            prefs = AppPreferences(
                show_line_numbers=False,
                window_geometry="1400x900+50+40",
                sidebar_visible=False,
                sidebar_width=280,
                log_visible=False,
                editor_log_sash=540,
                last_project="PROMS Flow",
            )
            save_preferences(prefs, path)
            loaded = load_preferences(path)
            self.assertEqual(loaded.show_line_numbers, False)
            self.assertEqual(loaded.window_geometry, "1400x900+50+40")
            self.assertEqual(loaded.sidebar_visible, False)
            self.assertEqual(loaded.sidebar_width, 280)
            self.assertEqual(loaded.log_visible, False)
            self.assertEqual(loaded.editor_log_sash, 540)
            self.assertEqual(loaded.last_project, "PROMS Flow")


@unittest.skipUnless(_tk_available(), "requires a Tk display")
class TestDesktopPolishUi(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self) -> None:
        self.root.destroy()
        gc.collect()

    def test_json_highlighting_covers_array_strings_and_protects_quoted_numbers(self) -> None:
        text = tk.Text(self.root)
        configure_tags(text, get_theme("DHCW Light"))
        sample = '{"given": ["Carys", "true", "9990000018"], "count": 42, "active": true}'
        text.insert("1.0", sample)
        highlight(text, "json")

        # "Carys" inside array gets json-string
        carys_idx = f"1.0+{sample.index('Carys')}c"
        self.assertIn("json-string", text.tag_names(carys_idx))
        # "9990000018" inside string is json-string, NOT json-number
        nhs_idx = f"1.0+{sample.index('9990000018')}c"
        self.assertIn("json-string", text.tag_names(nhs_idx))
        self.assertNotIn("json-number", text.tag_names(nhs_idx))
        # Real number 42 gets json-number
        num_idx = f"1.0+{sample.index('42')}c"
        self.assertIn("json-number", text.tag_names(num_idx))

    def test_sidebar_checkbox_does_not_switch_project_and_preserves_checks(self) -> None:
        selected: list[str] = []
        sb = Sidebar(
            self.root,
            on_select=selected.append,
            on_new=lambda: None,
            on_remove=lambda _n: None,
            on_run_selected=lambda _ns: None,
        )
        sb.set_projects(["Alpha", "Beta"], select="Alpha")
        sb.check_project("Beta")
        sb._on_checkbox_toggle("Beta")
        self.assertEqual(selected, [])
        # Refreshing list preserves checkmarks
        sb.set_projects(["Alpha", "Beta", "Gamma"], select="Alpha")
        self.assertEqual(sb.get_selected_projects(), ["Beta"])

    def test_editor_pane_disables_controls_when_no_project_active(self) -> None:
        pane = EditorPane(self.root, on_change=lambda: None)
        pane.set_project_enabled(False)
        self.assertEqual(str(pane._new_msg_btn.cget("state")), "disabled")
        self.assertEqual(str(pane._template_btn.cget("state")), "disabled")
        self.assertEqual(str(pane._load_disk_btn.cget("state")), "disabled")
        pane.set_project_enabled(True)
        self.assertEqual(str(pane._new_msg_btn.cget("state")), "normal")
        self.assertEqual(str(pane._template_btn.cget("state")), "normal")

    def test_endpoint_preset_populates_fhir_headers(self) -> None:
        presets = dict(INTEGRATION_HUB_PRESETS)
        self.assertIn("Promptly FHIR Mock (REST :8086)", presets)
        dlg = EndpointDialog(self.root, Endpoint(kind="mllp"))
        dlg._apply_preset("Promptly FHIR Mock (REST :8086)")
        headers_text = dlg._headers_box.get("1.0", tk.END)
        self.assertIn("application/fhir+json", headers_text)
        self.assertIn("X-API-Key: local-dev-key", headers_text)
        dlg.destroy()

    def test_iteration_dialog_auto_selects_uuid_mode_and_sync_checkbox(self) -> None:
        dlg = IterationDialog(self.root, 0, 36, "bbbbbbbb-2222-4222-8222-222222222222")
        self.assertEqual(dlg._current_mode(), "uuid")
        self.assertTrue(dlg._sync_identical.get())
        dlg._save()
        self.assertIsNotNone(dlg.result)
        assert dlg.result is not None
        self.assertEqual(dlg.result.mode, "uuid")
        self.assertTrue(dlg.result.sync_identical)

    def test_log_panel_surfaces_http_error_body_and_pills(self) -> None:
        detail = _format_log_detail(
            SendResult(ok=False, latency_ms=12.0, response_summary="Bad field", error="HTTP 400")
        )
        self.assertEqual(detail, "HTTP 400: Bad field")
        panel = LogPanel(self.root)
        panel.append("PROMS", SendResult(ok=True, latency_ms=15.0, response_summary="HTTP 200: ok", status_code=200))
        panel.append(
            "PROMS",
            SendResult(ok=False, latency_ms=25.0, response_summary="Bad", error="HTTP 400", status_code=400),
        )
        self.assertEqual(panel._sent_pill.cget("text"), "2 sent")
        self.assertEqual(panel._ok_pill.cget("text"), "1 OK")
        self.assertEqual(panel._err_pill.cget("text"), "1 ERR")

    def test_response_inspector_retains_poll_on_202_and_uses_snapshotted_headers(self) -> None:
        initial = SendResult(
            ok=True,
            latency_ms=10.0,
            response_summary="HTTP 202",
            status_code=202,
            response_headers={"Content-Location": "/fhir/status/job-1"},
            request_url="http://127.0.0.1:8086/fhir",
            request_headers={"X-API-Key": "proj-a-key"},
        )
        entry = LoggedEntry(timestamp="12:00:00.000", label="PROMS", result=initial)
        dlg = ResponseInspectorDialog(self.root, entry, get_theme("DHCW Light"))
        try:
            self.assertEqual(dlg._poll_btn.winfo_manager(), "pack")
            self.assertEqual(dlg._content_location, "/fhir/status/job-1")

            # Pending 202 response without Content-Location must keep the Poll button visible
            pending_202 = SendResult(
                ok=True,
                latency_ms=12.0,
                response_summary="HTTP 202",
                status_code=202,
                response_headers={"Content-Type": "application/fhir+json"},
                request_url="http://127.0.0.1:8086/fhir/status/job-1",
                request_headers={"X-API-Key": "proj-a-key"},
            )
            dlg._entry = LoggedEntry(timestamp="12:00:01.000", label="PROMS [poll]", result=pending_202)
            dlg._render_result(pending_202, "12:00:01.000")
            self.assertEqual(dlg._poll_btn.winfo_manager(), "pack")
            self.assertEqual(dlg._content_location, "http://127.0.0.1:8086/fhir/status/job-1")

            # Polling uses snapshotted request_headers and preserves origin_url
            captured: list[tuple[dict[str, str], str | None]] = []

            def _fake_poll(
                base_url: str,
                location: str,
                headers: dict[str, str] | None = None,
                origin_url: str | None = None,
            ) -> SendResult:
                captured.append((dict(headers or {}), origin_url))
                return SendResult(
                    ok=True,
                    latency_ms=5.0,
                    status_code=200,
                    response_summary="Done",
                    response_headers={"Content-Location": "/fhir/Patient/123"},
                    request_url=location,
                    origin_url=origin_url or base_url,
                    request_headers=dict(headers or {}),
                )

            with mock.patch("ultra7.ui.log_panel.poll_status_url", side_effect=_fake_poll):
                dlg._start_poll()
                res = dlg._poll_queue.get(timeout=2.0)
                dlg._render_result(res, "12:00:02.000")

            self.assertEqual(captured, [({"X-API-Key": "proj-a-key"}, "http://127.0.0.1:8086/fhir/status/job-1")])
            # Completed HTTP 200 with Content-Location must NOT keep Poll Status visible
            self.assertEqual(dlg._poll_btn.winfo_manager(), "")
        finally:
            dlg.destroy()

    def test_response_inspector_ignores_content_location_on_http_200(self) -> None:
        ok_200 = SendResult(
            ok=True,
            latency_ms=8.0,
            response_summary="HTTP 200: ok",
            status_code=200,
            response_headers={"Content-Location": "/fhir/Patient/123"},
            request_url="http://127.0.0.1:8086/fhir/Patient",
        )
        entry = LoggedEntry(timestamp="12:00:00.000", label="Patient", result=ok_200)
        dlg = ResponseInspectorDialog(self.root, entry, get_theme("DHCW Light"))
        try:
            self.assertEqual(dlg._poll_btn.winfo_manager(), "")
        finally:
            dlg.destroy()

    def test_mock_receiver_preserves_custom_port_after_stop(self) -> None:
        dlg = MockReceiverDialog(self.root, on_import_message=lambda _m: None, theme=get_theme("DHCW Light"))
        try:
            dlg._port_var.set("2699")
            dlg._set_config_locked(True)
            dlg._set_config_locked(False)
            self.assertEqual(dlg._port_var.get(), "2699")
        finally:
            dlg._on_close()


@unittest.skipUnless(_tk_available(), "requires a Tk display")
class TestUltra7AppStartupAndDuplicate(unittest.TestCase):
    def test_startup_restores_last_project_hides_log_and_duplicates_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProjectStore(Path(tmp))
            store.save(Project(name="Alpha", messages=[Message(name="M1", format="hl7", content="MSH|^~\\&|A")]))
            store.save(Project(name="Beta", messages=[Message(name="M2", format="hl7", content="MSH|^~\\&|B")]))
            prefs = AppPreferences(last_project="Alpha", log_visible=False)

            with (
                mock.patch.object(ultra7_app_module, "load_preferences", return_value=prefs),
                mock.patch.object(ultra7_app_module, "ProjectStore", return_value=store),
            ):
                app = ultra7_app_module.Ultra7App()
                app.withdraw()
                try:
                    # Restoring last_project unpacks welcome panel cleanly before mapping
                    self.assertEqual(app._welcome_panel.winfo_manager(), "")
                    self.assertEqual(app._body_pane.winfo_manager(), "pack")
                    # log_visible=False keeps log_panel hidden at startup
                    self.assertEqual(app.log_panel.winfo_manager(), "")

                    # Edit Alpha (dirty), then duplicate inactive Beta -> Alpha edits must be saved
                    app.editor_pane._refresh_listbox(select=0)
                    app.editor_pane.text.delete("1.0", tk.END)
                    app.editor_pane.text.insert("1.0", "MSH|^~\\&|UPDATED_ALPHA")
                    app._mark_dirty()
                    app._duplicate_project("Beta")

                    reloaded_alpha = store.load("Alpha")
                    self.assertEqual(reloaded_alpha.messages[0].content, "MSH|^~\\&|UPDATED_ALPHA")
                    self.assertIsNotNone(app.current_project)
                    assert app.current_project is not None
                    self.assertEqual(app.current_project.name, "Beta copy")
                    self.assertIn("Beta copy", store.list_projects())
                finally:
                    app.destroy()
                    gc.collect()

    def test_hidden_sidebar_startup_and_sanitized_project_rename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProjectStore(Path(tmp))
            store.save(Project(name="Alpha.Test", messages=[Message(name="M1", format="hl7", content="MSH|^~\\&|A")]))
            store.save(Project(name="Other", messages=[Message(name="M2", format="hl7", content="MSH|^~\\&|B")]))
            prefs = AppPreferences(last_project="Alpha.Test", sidebar_visible=False, sidebar_width=280)

            with (
                mock.patch.object(ultra7_app_module, "load_preferences", return_value=prefs),
                mock.patch.object(ultra7_app_module, "ProjectStore", return_value=store),
            ):
                app = ultra7_app_module.Ultra7App()
                app.withdraw()
                try:
                    # Persisted hidden sidebar preserves saved width and idle sash restore does not error
                    self.assertFalse(app._sidebar_visible)
                    self.assertEqual(app._sidebar_expanded_width, 280)
                    app._restore_initial_sidebar_sash()

                    # Rename active project via its sanitized sidebar key ("Alpha_Test")
                    with mock.patch.object(ultra7_app_module.simpledialog, "askstring", return_value="Alpha Renamed"):
                        app._rename_project("Alpha_Test")

                    self.assertIsNotNone(app.current_project)
                    assert app.current_project is not None
                    self.assertEqual(app.current_project.name, "Alpha Renamed")
                    self.assertFalse(store.exists("Alpha_Test"))
                    self.assertTrue(store.exists("Alpha Renamed"))

                    # Rename inactive project -> active project stays selected in sidebar
                    with mock.patch.object(ultra7_app_module.simpledialog, "askstring", return_value="Other Renamed"):
                        app._rename_project("Other")

                    self.assertEqual(app.current_project.name, "Alpha Renamed")
                    self.assertEqual(app.sidebar._selected_name, "Alpha Renamed")
                finally:
                    app.destroy()
                    gc.collect()


if __name__ == "__main__":
    unittest.main()
