"""Structured built-in Help Guide topics for PromsLens."""
# ruff: noqa: E501
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HelpTopic:
    """A single topic in the searchable Help Guide."""

    topic_id: str
    title: str
    body: str


def build_help_topics() -> tuple[HelpTopic, ...]:
    return (
        HelpTopic(
            "getting-started",
            "Getting Started",
            """**Welcome to PromsLens**

PromsLens helps developers and testers inspect **PROMS FHIR R4 message Bundles** produced by `xml_fhir_proms_transformer` and trace every FHIR field back to its originating **WPAS `<PromsEventRequest>` XML**.

**Quick Start (30 seconds)**
1. Copy a minified FHIR JSON message body from **Azure Service Bus Explorer** (Queue or Dead-letter).
2. Click the **paste icon** at the top of the FHIR pane (or press `Ctrl+Shift+V` / paste into the right-hand pane).
3. PromsLens immediately:
   - Formats and syntax-highlights the FHIR JSON on the **right**
   - Reconstructs the originating `<PromsEventRequest>` XML on the **left**
   - Displays an at-a-glance **Summary Banner** and **Resource Jump Pills** at the top
4. **Hover** over any FHIR JSON field (or XML tag) to highlight its counterpart and draw a connecting line across the centre gutter.
5. **Click** a line to lock the selection, scroll the opposite pane into view, and inspect the exact mapping rule at the bottom.
""",
        ),
        HelpTopic(
            "service-bus",
            "Azure Service Bus Workflow",
            """**Copying Messages from Azure Portal**

Azure Service Bus Explorer shows message bodies as a single minified line of JSON. PromsLens is built specifically for this workflow:

- **Direct Paste:** Select the message in Service Bus Explorer, copy the Message Body text, and click the **paste icon** on the FHIR pane.
- **Downloaded Files:** If you used *Download selected message body* in Azure Portal, click the **open icon** on the FHIR pane to open the `.json` file directly.
- **Escaped Log JSON:** If you copied a FHIR payload from Application Insights logs with escaped quotes (`\\"`), PromsLens automatically unescapes and formats it for you.
- **Dead-Letter Triage:** Use the **Summary Banner** at the top to immediately identify the Event Type, Health Board (`system_id`), Patient Name / NHS Number / CRN, Pathway, and Event Date without reading raw JSON.
""",
        ),
        HelpTopic(
            "modes",
            "Reverse Mode vs Compare Mode",
            """**Reverse Mode (Default)**
- Paste **FHIR JSON only** into the right pane.
- PromsLens reconstructs the originating `<PromsEventRequest>` XML on the left (read-only) and links every mapped field.
- Use the **copy icon** on the XML pane (or right-click → Copy) or **File → Save Reconstructed XML…** to grab the reconstructed XML for replay in `Ultra7` or `integration_hub_tester`.
- Right-click either pane for Cut / Copy / Paste / Select All.

**Compare Mode**
- Switch the toolbar toggle to **Compare** when you already have the *real* originating WPAS XML (e.g. from a test fixture or ingress log).
- Paste or load the real XML into the left pane and the FHIR JSON into the right pane, then click **Compare** (or paste automatically triggers alignment).
- PromsLens matches tags dialect-tolerantly (e.g. `nhsNumber` / `NHS_NUMBER`, `gender` `M` / `1`) and flags:
  - **Matched fields** (solid/dashed blue or amber line)
  - **Mismatches** (red line, showing Real XML value vs FHIR-derived value in the Mapping Inspector)
  - **Unmapped XML fields** (fields present in XML that the transformer did not emit in this bundle type)
""",
        ),
        HelpTopic(
            "connectors",
            "Connecting Lines & Confidence Badges",
            """**Understanding the Visual Links**

Hover or click any line in either pane to see its relationship:

- **Exact (Solid DHCW Blue line):** 1:1 lossless mapping between XML and FHIR (e.g. `<nhsNumber>`, `<crn>`, `<dob>`, `<postCode>`, `<pathway>`, `<consultant_code>`).
- **Inferred (Dashed Amber/Yellow line):** The forward transformer combines, splits, or looks up the value, so the reverse value is a best-effort reconstruction. Examples:
  - `Patient.name[0].given[0]` joins `<patientFirstname>` + `<patientMiddlename>` with a space.
  - `Patient.address[0].line[0]` joins `<buildingName>` + `<streetRoadName>` with `, `.
  - `Patient.gender` (`male`/`female`) could have originated from `M`/`F` or `1`/`2`.
  - `Location.address.text` concatenates `<referrer_location>` and `<referrer_postcode>`.
- **Transformer-Generated / Synthetic (Grey badge, no XML line):** Fields created by `xml_fhir_proms_transformer` with no XML source (e.g. `id` UUIDs, `urn:uuid:` references, `meta.profile`, `MessageHeader.destination`, `Patient.active`, `ServiceRequest.status/intent`).
- **Mismatch (Solid Red line — Compare Mode only):** The real XML value differs from what the FHIR bundle contains.

**`urn:uuid:` Hover Tooltips**
Hover over any `"reference": "urn:uuid:..."` line in the FHIR pane to see a quick summary of the target resource (e.g. `-> Practitioner: Jones, Hannah (HANJO)`).
""",
        ),
        HelpTopic(
            "event-types",
            "PROMS Event Types & Bundles",
            """**Supported WPAS PROMS Bundle Types**

PromsLens supports all 10 bundle types emitted by `xml_fhir_proms_transformer`:

- `REFERRAL` -> `MessageHeader`, `Patient`, `ServiceRequest`, `Practitioner` (Referrer), `PractitionerRole` (Consultant), `Practitioner` (Consultant), `Organization`
- `SURGERY-PROC` / `SURGERY` -> `MessageHeader`, `Patient`, `Procedure`, `Practitioner`, `Organization`, `Location`
- `SURGERY-PERF` -> Same shape as `SURGERY-PROC`
- `SURGERY-DN` -> `MessageHeader`, `Patient`, `Encounter` (discharge), `Practitioner`, `Organization`, `Location`
- `PREOP-AS` / `PREOP` -> `MessageHeader`, `Patient`, `Appointment` (booked), `Practitioner`, `Organization`, `Location`
- `PREOP-AR` -> `MessageHeader`, `Patient`, `Appointment` (rescheduled), `Practitioner`, `Organization`, `Location`
- `PREOP-VIS` -> `MessageHeader`, `Patient`, `Encounter` (outpatient), `Practitioner`, `Organization`, `Location`
- `INPATIENT` -> `MessageHeader`, `Patient`, `Encounter` (inpatient), `Practitioner`, `Organization`, `Location`
- `CANCELLED` -> `MessageHeader`, `Patient`, `Appointment` (cancelled), `Practitioner`, `Organization`, `Location`
- `PREREAD` -> `MessageHeader`, `Patient`, `Encounter` (pre-admission), `Practitioner`, `Organization`, `Location`

**WPAS Health Boards (`system_id`)**
`108` Swansea Bay (`7A3`) · `109` Betsi Cadwaladr (`7A1`) · `126` Cwm Taf Morgannwg (`7A5`) · `139` Aneurin Bevan (`7A6`) · `149` Hywel Dda (`7A2`) · `170` Powys (`7A7`) · `310` Velindre (`RQF`)
""",
        ),
        HelpTopic(
            "xml-to-fhir",
            "XML → FHIR",
            """**Forward Transform (WPAS XML → FHIR)**

Click the **direction button** at the top left of the toolbar to switch to **XML → FHIR** (or use **Tools → Transform XML → FHIR**). The XML pane gets a highlighted border to show it is the input.

- Paste or load WPAS XML into the left pane and click **Run Transform** (or click **Sample** for a ready-made example).
- The XML is run through the real `xml_fhir_proms_transformer`, so the output always matches the current transformer code.
- The FHIR Bundle appears on the right and is compared against the XML so you can trace each field back to its XML tag. In this direction PromsLens stays in **Compare** mode, so the Reverse / Compare switch is disabled.
- If the XML is empty, invalid, or the transformer rejects it (e.g. an unknown event type), a message explains why.
- Clearing the XML pane also clears the FHIR pane.

Click the direction button again to return to **FHIR → XML**, where the FHIR pane is highlighted as the input.
""",
        ),
        HelpTopic(
            "round-trip",
            "Round-Trip Verify",
            """**Proving the Reverse Mapping**

Click **Round-Trip Verify** in the toolbar to run the XML in the left pane back through the real `xml_fhir_proms_transformer.transform_proms_xml_to_fhir_bundle()` function.

- Random UUIDs (`id`, `fullUrl`, `urn:uuid:...`) are normalised in order of appearance (`UUID-001`, `UUID-002`, ...) so they don't cause false diffs.
- If the re-transformed FHIR bundle matches the pasted FHIR bundle, you get a green **100% Match** confirmation.
- If anything differs (for example a transformer version difference, custom destination URL, or a spec gap), PromsLens displays a clean colour-coded unified diff.
""",
        ),
        HelpTopic(
            "appearance",
            "Themes, Fonts & Colours",
            """**Customising PromsLens**

Open **Preferences** (`Ctrl+,`) or click the **Light / Dark** button in the toolbar:

- **15 Built-in Themes:** Starts with **DHCW Light** and **DHCW Dark**, plus GitHub Light, Catppuccin, Tokyo Night, One Dark, Dracula, Nord, Solarized, Monokai, Gruvbox, and High Contrast.
- **Font Pickers:** Choose separate font families and sizes for the UI and the XML/JSON code panes.
- **Custom Text & Syntax Colour Chooser:** Click any colour swatch in Preferences to pick your own colour for code text, background, XML tags/JSON keys, string values, numbers, highlight fill, and connector lines — with a live preview and a **Reset Colours to Theme** button.
- **Persistence:** All settings are saved automatically to `~/.promslens/settings.json`.
""",
        ),
        HelpTopic(
            "shortcuts",
            "Keyboard Shortcuts",
            """**Keyboard Shortcuts**

- `Ctrl+Shift+V` — Paste FHIR JSON from clipboard and inspect immediately
- `Ctrl+O` — Load FHIR JSON file from disk
- `Ctrl+F` — Open/focus the Find bar (searches both XML and FHIR panes)
- `Ctrl+=` / `Ctrl+-` — Increase / decrease code font size
- `Escape` — Unlock current pinned link / close Find bar
- `Ctrl+,` — Open Preferences (Themes, Fonts & Colours)
- `F1` — Open this Help Guide
""",
        ),
    )


def search_help_topics(topics: tuple[HelpTopic, ...], query: str) -> list[HelpTopic]:
    q = query.strip().lower()
    if not q:
        return list(topics)
    return [t for t in topics if q in t.title.lower() or q in t.body.lower()]
