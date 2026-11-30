"""FHIR R4 / R4B resource detection, OperationOutcome parsing, and NHS Wales dictionary."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from ultra7.models import MessageFormat

FHIR_XML_NAMESPACE = "http://hl7.org/fhir"

# Complete FHIR R4 / R4B concrete resource type set (HL7 FHIR R4.0.1 + R4.3.0).
KNOWN_FHIR_RESOURCES: frozenset[str] = frozenset({
    "Account",
    "ActivityDefinition",
    "AdministrableProductDefinition",
    "AdverseEvent",
    "AllergyIntolerance",
    "Appointment",
    "AppointmentResponse",
    "AuditEvent",
    "Basic",
    "Binary",
    "BiologicallyDerivedProduct",
    "BodyStructure",
    "Bundle",
    "CapabilityStatement",
    "CarePlan",
    "CareTeam",
    "CatalogEntry",
    "ChargeItem",
    "ChargeItemDefinition",
    "Citation",
    "Claim",
    "ClaimResponse",
    "ClinicalImpression",
    "ClinicalUseDefinition",
    "CodeSystem",
    "Communication",
    "CommunicationRequest",
    "CompartmentDefinition",
    "Composition",
    "ConceptMap",
    "Condition",
    "Consent",
    "Contract",
    "Coverage",
    "CoverageEligibilityRequest",
    "CoverageEligibilityResponse",
    "DetectedIssue",
    "Device",
    "DeviceDefinition",
    "DeviceMetric",
    "DeviceRequest",
    "DeviceUseStatement",
    "DiagnosticReport",
    "DocumentManifest",
    "DocumentReference",
    "EffectEvidenceSynthesis",
    "Encounter",
    "Endpoint",
    "EnrollmentRequest",
    "EnrollmentResponse",
    "EpisodeOfCare",
    "EventDefinition",
    "Evidence",
    "EvidenceReport",
    "EvidenceVariable",
    "ExampleScenario",
    "ExplanationOfBenefit",
    "FamilyMemberHistory",
    "Flag",
    "Goal",
    "GraphDefinition",
    "Group",
    "GuidanceResponse",
    "HealthcareService",
    "ImagingStudy",
    "Immunization",
    "ImmunizationEvaluation",
    "ImmunizationRecommendation",
    "ImplementationGuide",
    "Ingredient",
    "InsurancePlan",
    "Invoice",
    "Library",
    "Linkage",
    "List",
    "Location",
    "ManufacturedItemDefinition",
    "Measure",
    "MeasureReport",
    "Media",
    "Medication",
    "MedicationAdministration",
    "MedicationDispense",
    "MedicationKnowledge",
    "MedicationRequest",
    "MedicationStatement",
    "MedicinalProduct",
    "MedicinalProductAuthorization",
    "MedicinalProductContraindication",
    "MedicinalProductDefinition",
    "MedicinalProductIndication",
    "MedicinalProductIngredient",
    "MedicinalProductInteraction",
    "MedicinalProductManufactured",
    "MedicinalProductPackaged",
    "MedicinalProductPharmaceutical",
    "MedicinalProductUndesirableEffect",
    "MessageDefinition",
    "MessageHeader",
    "MolecularSequence",
    "NamingSystem",
    "NutritionOrder",
    "NutritionProduct",
    "Observation",
    "ObservationDefinition",
    "OperationDefinition",
    "OperationOutcome",
    "Organization",
    "OrganizationAffiliation",
    "PackagedProductDefinition",
    "Parameters",
    "Patient",
    "PaymentNotice",
    "PaymentReconciliation",
    "Person",
    "PlanDefinition",
    "Practitioner",
    "PractitionerRole",
    "Procedure",
    "Provenance",
    "Questionnaire",
    "QuestionnaireResponse",
    "RegulatedAuthorization",
    "RelatedPerson",
    "RequestGroup",
    "ResearchDefinition",
    "ResearchElementDefinition",
    "ResearchStudy",
    "ResearchSubject",
    "RiskAssessment",
    "RiskEvidenceSynthesis",
    "Schedule",
    "SearchParameter",
    "ServiceRequest",
    "Slot",
    "Specimen",
    "SpecimenDefinition",
    "StructureDefinition",
    "StructureMap",
    "Subscription",
    "SubscriptionStatus",
    "SubscriptionTopic",
    "Substance",
    "SubstanceDefinition",
    "SubstanceNucleicAcid",
    "SubstancePolymer",
    "SubstanceProtein",
    "SubstanceReferenceInformation",
    "SubstanceSourceMaterial",
    "SubstanceSpecification",
    "SupplyDelivery",
    "SupplyRequest",
    "Task",
    "TerminologyCapabilities",
    "TestReport",
    "TestScript",
    "ValueSet",
    "VerificationResult",
    "VisionPrescription",
})

# NHS Wales, UK Core, and Promptly PROMS identifier/coding system labels.
FHIR_SYSTEM_LABELS: dict[str, str] = {
    "https://fhir.nhs.uk/Id/nhs-number": "NHS Number",
    "https://fhir.nhs.uk/Id/ods-organization-code": "ODS Org Code",
    "https://fhir.nhs.uk/Id/ods-site-code": "ODS Site Code",
    "https://fhir.hl7.org.uk/Id/gmc-number": "GMC Number",
    "https://fhir.hl7.org.uk/Id/gmp-number": "GMP Number",
    "https://fhir.nhs.wales/Id/wpas-practitioner": "WPAS Practitioner",
    "https://fhir.nhs.wales/Id/wpas-servicerequest": "WPAS Referral ID",
    "https://fhir.nhs.wales/Id/central-pas-identifier": "Central PAS / CRN",
    "http://snomed.info/sct": "SNOMED CT",
    "http://terminology.hl7.org/CodeSystem/v3-ActCode": "HL7 v3 ActCode",
}

FHIR_ELEMENT_DESCRIPTIONS: dict[str, str] = {
    "resourceType": "FHIR Resource Type",
    "fullUrl": "Bundle Entry URI",
    "eventCoding": "Message Event Code",
    "source": "Sending System",
    "destination": "Target Endpoint",
    "sender": "Sending Organisation",
    "focus": "Primary Focus Reference(s)",
    "identifier": "Business Identifier(s)",
    "birthDate": "Date of Birth",
    "deceasedDateTime": "Date/Time of Death",
    "deceasedBoolean": "Deceased Indicator",
    "telecom": "Contact Points",
    "postalCode": "Postcode",
    "subject": "Patient Reference",
    "requester": "Referring Clinician",
    "performer": "Assigned Clinician / Role",
    "occurrenceDateTime": "Event Date/Time",
    "authoredOn": "Authored Timestamp",
    "issue": "OperationOutcome Issue(s)",
    "severity": "Issue Severity",
    "diagnostics": "Diagnostic Detail",
}


@dataclass(frozen=True)
class FhirInfo:
    """Metadata detected from a FHIR JSON or XML payload."""

    is_fhir: bool = False
    resource_type: str = ""
    bundle_type: str = ""
    event_code: str = ""
    entry_count: int = 0

    @property
    def badge_label(self) -> str:
        if not self.is_fhir:
            return ""
        if self.resource_type == "Bundle":
            parts = [p for p in (self.bundle_type, self.event_code) if p]
            if self.entry_count:
                parts.append(f"{self.entry_count} entries")
            detail = f" ({' · '.join(parts)})" if parts else ""
            return f"FHIR · Bundle{detail}"
        return f"FHIR · {self.resource_type}"


@dataclass(frozen=True)
class OperationOutcomeIssue:
    severity: str
    code: str
    diagnostics: str


@dataclass(frozen=True)
class OperationOutcomeSummary:
    issues: tuple[OperationOutcomeIssue, ...]

    @property
    def has_error(self) -> bool:
        return any(issue.severity in ("error", "fatal") for issue in self.issues)

    @property
    def primary_text(self) -> str:
        if not self.issues:
            return "OperationOutcome (no issues)"
        first = next((i for i in self.issues if i.severity in ("fatal", "error")), self.issues[0])
        prefix = f"{first.severity}/{first.code}" if first.code else first.severity
        extra = f" (+{len(self.issues) - 1} more)" if len(self.issues) > 1 else ""
        if first.diagnostics:
            return f"{prefix}: {first.diagnostics}{extra}"
        return f"{prefix}{extra}"


def label_for_fhir_system(system: str) -> str:
    """Return a short human label for an NHS Wales / UK Core / FHIR system URI."""
    if not system:
        return ""
    if system in FHIR_SYSTEM_LABELS:
        return FHIR_SYSTEM_LABELS[system]
    lower = system.lower()
    if "nhs-number" in lower:
        return "NHS Number"
    if "central-pas-identifier" in lower or "/pas" in lower or "/crn" in lower:
        return "PAS / CRN"
    if "ods-" in lower:
        return "ODS Code"
    if "wpas-servicerequest" in lower or "referral" in lower:
        return "Referral ID"
    if "pathway" in lower:
        return "Pathway"
    if "practitioner" in lower or "clinician" in lower or "referrer" in lower:
        return "Clinician ID"
    # Fall back to the trailing path segment.
    tail = system.rstrip("/").rsplit("/", 1)[-1]
    return tail if len(tail) <= 28 else ""


def inspect_fhir(content: str, fmt: MessageFormat) -> FhirInfo:
    """Detect whether *content* is a FHIR R4/R4B JSON or XML resource."""
    stripped = content.strip()
    if not stripped:
        return FhirInfo()

    if fmt == "json" and stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            return FhirInfo()
        if not isinstance(parsed, dict):
            return FhirInfo()
        rtype = parsed.get("resourceType")
        if not isinstance(rtype, str) or rtype not in KNOWN_FHIR_RESOURCES:
            return FhirInfo()
        if rtype == "Bundle":
            btype = str(parsed.get("type", "") or "")
            entries = parsed.get("entry")
            entry_list = entries if isinstance(entries, list) else []
            event_code = _extract_bundle_event_code(entry_list)
            return FhirInfo(
                is_fhir=True,
                resource_type=rtype,
                bundle_type=btype,
                event_code=event_code,
                entry_count=len(entry_list),
            )
        return FhirInfo(is_fhir=True, resource_type=rtype)

    if fmt == "xml" and stripped.startswith("<"):
        try:
            root = ET.fromstring(stripped)
        except (ET.ParseError, DefusedXmlException):
            return FhirInfo()
        tag = root.tag
        ns = ""
        if tag.startswith("{") and "}" in tag:
            ns, local = tag[1:].split("}", 1)
        else:
            local = tag
        if local in KNOWN_FHIR_RESOURCES and (ns == FHIR_XML_NAMESPACE or (not ns and _looks_like_fhir_xml(root))):
            if local == "Bundle":
                btype = ""
                entry_count = 0
                for child in root:
                    cname = child.tag.rsplit("}", 1)[-1]
                    if cname == "type":
                        btype = child.attrib.get("value", "")
                    elif cname == "entry":
                        entry_count += 1
                return FhirInfo(is_fhir=True, resource_type="Bundle", bundle_type=btype, entry_count=entry_count)
            return FhirInfo(is_fhir=True, resource_type=local)

    return FhirInfo()


def _looks_like_fhir_xml(root: Any) -> bool:
    """Check whether an un-namespaced XML root uses FHIR's `value="..."` child convention."""
    for child in list(root)[:6]:
        if "value" in child.attrib:
            return True
    return False


def _extract_bundle_event_code(entries: list[Any]) -> str:
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        res = entry.get("resource")
        if not isinstance(res, dict) or res.get("resourceType") != "MessageHeader":
            continue
        ev = res.get("eventCoding")
        if isinstance(ev, dict) and ev.get("code"):
            return str(ev["code"])
        if res.get("eventUri"):
            return str(res["eventUri"]).rsplit("/", 1)[-1]
    return ""


def parse_operation_outcome(body: str) -> OperationOutcomeSummary | None:
    """Parse a FHIR OperationOutcome from JSON or XML response body, or return None."""
    stripped = body.strip()
    if not stripped:
        return None

    # Strip optional Ultra7 "HTTP 200: " prefix if already formatted.
    if stripped.startswith("HTTP ") and ": " in stripped[:16]:
        stripped = stripped.split(": ", 1)[1].strip()

    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            return None
        if not isinstance(parsed, dict) or parsed.get("resourceType") != "OperationOutcome":
            return None
        raw_issues = parsed.get("issue")
        if not isinstance(raw_issues, list):
            return OperationOutcomeSummary(issues=())
        issues: list[OperationOutcomeIssue] = []
        for item in raw_issues:
            if not isinstance(item, dict):
                continue
            severity = str(item.get("severity", "information")).lower()
            code = str(item.get("code", ""))
            details = item.get("details")
            detail_text = details.get("text", "") if isinstance(details, dict) else ""
            diag = str(item.get("diagnostics") or detail_text or "")
            issues.append(OperationOutcomeIssue(severity=severity, code=code, diagnostics=diag))
        return OperationOutcomeSummary(issues=tuple(issues))

    if stripped.startswith("<"):
        try:
            root = ET.fromstring(stripped)
        except (ET.ParseError, DefusedXmlException):
            return None
        if root.tag.rsplit("}", 1)[-1] != "OperationOutcome":
            return None
        xml_issues: list[OperationOutcomeIssue] = []
        for child in root:
            if child.tag.rsplit("}", 1)[-1] != "issue":
                continue
            sev = "information"
            code = ""
            diag = ""
            for sub in child:
                sname = sub.tag.rsplit("}", 1)[-1]
                if sname == "severity":
                    sev = sub.attrib.get("value", sev).lower()
                elif sname == "code":
                    code = sub.attrib.get("value", code)
                elif sname == "diagnostics":
                    diag = sub.attrib.get("value", diag)
                elif sname == "details" and not diag:
                    for det in sub:
                        if det.tag.rsplit("}", 1)[-1] == "text":
                            diag = det.attrib.get("value", "")
            xml_issues.append(OperationOutcomeIssue(severity=sev, code=code, diagnostics=diag))
        return OperationOutcomeSummary(issues=tuple(xml_issues))

    return None


def summarize_fhir_resource(resource: dict[str, Any]) -> str:
    """Return a concise, human-friendly summary label for a FHIR resource dict."""
    rtype = str(resource.get("resourceType", "") or "")
    if not rtype:
        return ""

    if rtype == "MessageHeader":
        ev = resource.get("eventCoding")
        code = ev.get("code") if isinstance(ev, dict) else None
        return f"MessageHeader ({code})" if code else "MessageHeader"

    if rtype == "Patient":
        name_str = _format_human_name(resource.get("name"))
        nhs = _find_identifier_value(resource.get("identifier"), "nhs-number")
        parts = [p for p in (name_str, f"NHS {nhs}" if nhs else "") if p]
        return f"Patient · {' · '.join(parts)}" if parts else "Patient"

    if rtype == "Practitioner":
        name_str = _format_human_name(resource.get("name"))
        return f"Practitioner · {name_str}" if name_str else "Practitioner"

    if rtype == "Organization":
        org_name = str(resource.get("name", "") or "")
        ods = _find_identifier_value(resource.get("identifier"), "ods")
        if org_name and ods:
            return f"Organization · {org_name} ({ods})"
        return f"Organization · {org_name or ods}" if (org_name or ods) else "Organization"

    if rtype == "ServiceRequest":
        status = str(resource.get("status", "") or "")
        intent = str(resource.get("intent", "") or "")
        code_text = _extract_codeable_text(resource.get("code"))
        meta = "/".join(p for p in (status, intent) if p)
        detail = " · ".join(p for p in (meta, code_text) if p)
        return f"ServiceRequest · {detail}" if detail else "ServiceRequest"

    if rtype in ("Procedure", "Appointment", "Encounter"):
        status = str(resource.get("status", "") or "")
        return f"{rtype} · {status}" if status else rtype

    if rtype == "Location":
        loc = str(resource.get("name", "") or "")
        return f"Location · {loc}" if loc else "Location"

    if rtype == "OperationOutcome":
        issues = resource.get("issue")
        count = len(issues) if isinstance(issues, list) else 0
        return f"OperationOutcome ({count} issue{'s' if count != 1 else ''})"

    return rtype


def _format_human_name(names: Any) -> str:
    if not isinstance(names, list) or not names:
        return ""
    first = names[0]
    if not isinstance(first, dict):
        return ""
    if first.get("text"):
        return str(first["text"])
    family = str(first.get("family", "") or "")
    given = first.get("given")
    given_str = " ".join(str(g) for g in given if g) if isinstance(given, list) else ""
    if family and given_str:
        return f"{family}, {given_str}"
    return family or given_str


def _find_identifier_value(identifiers: Any, needle: str) -> str:
    if not isinstance(identifiers, list):
        return ""
    for ident in identifiers:
        if not isinstance(ident, dict):
            continue
        sys_uri = str(ident.get("system", "") or "").lower()
        val = str(ident.get("value", "") or "")
        if needle in sys_uri and val:
            return val
    return ""


def _extract_codeable_text(concept: Any) -> str:
    if not isinstance(concept, dict):
        return ""
    if concept.get("text"):
        return str(concept["text"])
    coding = concept.get("coding")
    if isinstance(coding, list) and coding and isinstance(coding[0], dict):
        return str(coding[0].get("display") or coding[0].get("code") or "")
    return ""


def extract_hl7_message_type(content: str) -> str:
    """Return e.g. 'ADT^A01' from MSH-9 of an HL7 ER7 message, or empty string."""
    for line in re.split(r"\r\n|\r|\n", content):
        if line.startswith("MSH") and len(line) > 3:
            sep = line[3]
            fields = line.split(sep)
            if len(fields) > 8 and fields[8]:
                parts = fields[8].split("^")
                return "^".join(p for p in parts[:2] if p)
    return ""
