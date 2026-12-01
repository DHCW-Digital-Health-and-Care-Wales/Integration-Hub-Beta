"""Built-in synthetic NHS Wales message templates for quick testing in Ultra7.

All clinical identifiers use synthetic UK test NHS Numbers (999... Mod-11 valid)
and fictitious patient/clinician details.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from ultra7.models import Message, MessageFormat


@dataclass(frozen=True)
class MessageTemplate:
    """A ready-to-send synthetic message template."""

    id: str
    label: str
    default_name: str
    format: MessageFormat
    content: str


_PROMS_FHIR_BUNDLE = json.dumps(
    {
        "resourceType": "Bundle",
        "id": "11111111-2222-4333-8444-555555555555",
        "type": "message",
        "timestamp": "2026-01-15T09:30:00Z",
        "entry": [
            {
                "fullUrl": "urn:uuid:aaaaaaaa-1111-4111-8111-111111111111",
                "resource": {
                    "resourceType": "MessageHeader",
                    "id": "aaaaaaaa-1111-4111-8111-111111111111",
                    "eventCoding": {
                        "system": "https://wpas-integration-ig.tools.labs.promptly.health/CodeSystem/wpas-event-codes",
                        "code": "referral",
                        "display": "Referral",
                    },
                    "destination": [
                        {
                            "name": "Promptly PROMS",
                            "endpoint": "http://127.0.0.1:8086/fhir/r4/$process-message",
                        }
                    ],
                    "sender": {
                        "reference": "urn:uuid:eeeeeeee-5555-4555-8555-555555555555",
                        "display": "Swansea Bay University Health Board",
                    },
                    "source": {
                        "name": "WPAS (Swansea Bay)",
                        "endpoint": "https://fhir.nhs.uk/source-system/wpas/149",
                    },
                    "focus": [
                        {
                            "reference": "urn:uuid:bbbbbbbb-2222-4222-8222-222222222222",
                            "display": "Test, Carys",
                        },
                        {
                            "reference": "urn:uuid:cccccccc-3333-4333-8333-333333333333",
                        },
                    ],
                },
            },
            {
                "fullUrl": "urn:uuid:bbbbbbbb-2222-4222-8222-222222222222",
                "resource": {
                    "resourceType": "Patient",
                    "id": "bbbbbbbb-2222-4222-8222-222222222222",
                    "identifier": [
                        {
                            "system": "https://fhir.nhs.uk/Id/nhs-number",
                            "value": "9990000018",
                        },
                        {
                            "system": "https://fhir.sbuhb.nhs.wales/Id/central-pas-identifier",
                            "value": "SB000001",
                        },
                    ],
                    "name": [{"family": "TEST", "given": ["Carys"]}],
                    "telecom": [
                        {"system": "phone", "value": "07700900123", "use": "mobile"},
                        {"system": "email", "value": "carys.test@example.test"},
                    ],
                    "gender": "female",
                    "birthDate": "1985-06-14",
                    "address": [
                        {
                            "line": ["10 Example Road"],
                            "city": "Swansea",
                            "postalCode": "SA1 1AA",
                        }
                    ],
                },
            },
            {
                "fullUrl": "urn:uuid:cccccccc-3333-4333-8333-333333333333",
                "resource": {
                    "resourceType": "ServiceRequest",
                    "id": "cccccccc-3333-4333-8333-333333333333",
                    "identifier": [
                        {
                            "system": "https://fhir.nhs.wales/Id/wpas-servicerequest",
                            "value": "REF-2026-0001",
                        }
                    ],
                    "status": "active",
                    "intent": "order",
                    "code": {"text": "Orthopaedics Referral"},
                    "subject": {"reference": "urn:uuid:bbbbbbbb-2222-4222-8222-222222222222"},
                    "authoredOn": "2026-01-15",
                    "requester": {"reference": "urn:uuid:dddddddd-4444-4444-8444-444444444444"},
                },
            },
            {
                "fullUrl": "urn:uuid:dddddddd-4444-4444-8444-444444444444",
                "resource": {
                    "resourceType": "Practitioner",
                    "id": "dddddddd-4444-4444-8444-444444444444",
                    "identifier": [
                        {
                            "system": "https://fhir.nhs.wales/Id/wpas-practitioner",
                            "value": "C9999999",
                        }
                    ],
                    "name": [{"text": "Clinician, Alex"}],
                },
            },
            {
                "fullUrl": "urn:uuid:eeeeeeee-5555-4555-8555-555555555555",
                "resource": {
                    "resourceType": "Organization",
                    "id": "eeeeeeee-5555-4555-8555-555555555555",
                    "identifier": [
                        {
                            "system": "https://fhir.nhs.uk/Id/ods-organization-code",
                            "value": "7A3",
                        }
                    ],
                    "name": "Swansea Bay University Health Board",
                },
            },
        ],
    },
    indent=2,
)

_WPAS_PROMS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PromsEventRequest>
  <system_id>149</system_id>
  <hbCode>7A3</hbCode>
  <eventCode>REFERRAL</eventCode>
  <pathway>REF-2026-0001</pathway>
  <nhsNumber>9990000018</nhsNumber>
  <crn>SB000001</crn>
  <patientTitle>MS</patientTitle>
  <patientFirstname>Carys</patientFirstname>
  <patientSurname>Test</patientSurname>
  <dob>1985-06-14</dob>
  <gender>2</gender>
  <streetRoadName>10 Example Road</streetRoadName>
  <postTown>Swansea</postTown>
  <postCode>SA1 1AA</postCode>
  <mobile_phone>07700900123</mobile_phone>
  <email>carys.test@example.test</email>
  <referrer_name>Clinician, Alex</referrer_name>
  <clinicianName>Consultant, Morgan</clinicianName>
  <eventDate>2026-01-15</eventDate>
</PromsEventRequest>"""

_HL7_ADT_A01 = (
    "MSH|^~\\&|PHW|SITE|MPI|DHCW|20260115093000||ADT^A01|000001|P|2.5\n"
    "EVN|A01|20260115093000\n"
    "PID|1||9990000018^^^NHS^NH||TEST^CARYS||19850614|F|||10 EXAMPLE RD^^SWANSEA^^SA1 1AA||07700900123\n"
    "PV1|1|O|OPD^01^01"
)

_HL7_ADT_A40 = (
    "MSH|^~\\&|PMS|140|WCRS|DHCW|20260115093000||ADT^A40|000001|P|2.5\n"
    "EVN|A40|20260115093000\n"
    "PID|1||9990000018^^^NHS^NH~NEW12345^^^140^PI||TEST^CARYS||19850614|F\n"
    "MRG|OLD98765^^^140^PI"
)

_RISP_REST_JSON = json.dumps(
    {
        "messageContent": (
            "MSH|^~\\&|350|7A3|WRRS|DHCW|20260115093000||ORU^R01|000001|P|2.5.1\r"
            "PID|1||9990000018^^^NHS^NH||TEST^CARYS||19850614|F\r"
            "OBR|1||RAD0001|CHEST^Chest X-Ray\r"
            "OBX|1|TX|IMP^Impression||No acute abnormality detected.||||||F"
        )
    },
    indent=2,
)

_SOAP_HL7_XML = """<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <SubmitMessage xmlns="http://dhcw.nhs.wales/integration">
      <ControlId>000001</ControlId>
      <NhsNumber>9990000018</NhsNumber>
      <Payload>MSH|^~\\&amp;|APP|SITE|MPI|DHCW|20260115093000||ADT^A01|000001|P|2.5
EVN|A01|20260115093000
PID|1||9990000018^^^NHS^NH||TEST^CARYS||19850614|F</Payload>
    </SubmitMessage>
  </soap:Body>
</soap:Envelope>"""


BUILTIN_TEMPLATES: tuple[MessageTemplate, ...] = (
    MessageTemplate(
        id="proms-fhir-bundle",
        label="PROMS FHIR R4B Referral Bundle (JSON)",
        default_name="PROMS Referral (FHIR)",
        format="json",
        content=_PROMS_FHIR_BUNDLE,
    ),
    MessageTemplate(
        id="wpas-proms-xml",
        label="WPAS → PROMS Referral (XML)",
        default_name="WPAS Referral (XML)",
        format="xml",
        content=_WPAS_PROMS_XML,
    ),
    MessageTemplate(
        id="hl7-adt-a01",
        label="HL7 v2.5 ADT^A01 (PHW → MPI)",
        default_name="ADT A01 (HL7)",
        format="hl7",
        content=_HL7_ADT_A01,
    ),
    MessageTemplate(
        id="hl7-adt-a40",
        label="HL7 v2.5 ADT^A40 Merge (PMS → WCRS/WRRS)",
        default_name="ADT A40 Merge (HL7)",
        format="hl7",
        content=_HL7_ADT_A40,
    ),
    MessageTemplate(
        id="risp-rest-json",
        label="RISP → WRRS REST Envelope (JSON)",
        default_name="RISP ORU R01 (REST)",
        format="json",
        content=_RISP_REST_JSON,
    ),
    MessageTemplate(
        id="soap-hl7-xml",
        label="SOAP 1.1 Envelope (XML)",
        default_name="SOAP Request (XML)",
        format="xml",
        content=_SOAP_HL7_XML,
    ),
)


def create_message_from_template(template: MessageTemplate) -> Message:
    """Instantiate a fresh Message copy from *template*."""
    return Message(name=template.default_name, format=template.format, content=template.content)
