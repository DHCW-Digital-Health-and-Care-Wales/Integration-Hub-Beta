# PromsLens

An interactive Tkinter desktop tool for inspecting **PROMS FHIR R4B message Bundles** produced by `xml_fhir_proms_transformer`, reconstructing their originating **WPAS `<PromsEventRequest>` XML**, and visually tracing field-to-field relationships with live connecting lines.

## Features

- **Reverse Mode:** Paste minified or formatted FHIR JSON (e.g. straight from Azure Service Bus Explorer or Dead-Letter) to pretty-print it and reconstruct the originating `<PromsEventRequest>` XML.
- **Compare Mode:** Paste a real WPAS XML payload alongside a FHIR Bundle to verify field alignment and highlight matches, mismatches, and unmapped XML fields.
- **Interactive Visual Links:** Hover or click any FHIR JSON block or XML element to highlight its counterpart and draw a smooth Bézier connecting line across the centre gutter (colour-coded by **Exact**, **Inferred**, **Mismatch**, or **Transformer-Generated**).
- **At-a-Glance Summary Banner & Resource Jump Pills:** Instantly see event type, health board, patient details, pathway, and date — and jump straight to `MessageHeader`, `Patient`, `ServiceRequest`, `Procedure`, `Appointment`, `Encounter`, `Practitioner`, `Organization`, or `Location`.
- **`urn:uuid:` Cross-Reference Tooltips:** Hover over any `urn:uuid:` reference in the FHIR pane to see which resource it resolves to.
- **XML → FHIR:** Runs WPAS XML through the real `xml_fhir_proms_transformer`, shows the FHIR Bundle and opens it in Compare mode for field lineage.
- **Round-Trip Verify:** Re-runs the reconstructed XML through the real `xml_fhir_proms_transformer` and diffs the result against the pasted FHIR Bundle (normalising random UUIDs).
- **Transformer drift test:** `tests/test_transformer_drift.py` pushes every WPAS fixture from the transformer's own tests through transformer → reverse mapper → transformer, so a transformer change that breaks PromsLens fails the unit tests.
- **Customisable UI:** DHCW Light & DHCW Dark themes (plus 13 extra themes from Ultra7), one-click Light/Dark toggle, UI & Code font/size pickers, custom text & syntax colour chooser, `Ctrl+F` find bar, and a searchable built-in Help Guide (`F1`).

## Run Locally (Developers)

```bash
cd dev_tools/promslens
uv sync
uv run python app.py
```

## Build Standalone `.exe` (Testers)

```powershell
cd dev_tools\promslens
.\build_exe.ps1
```

This produces a single `dist\PromsLens.exe` that testers can double-click without installing Python or `uv`.

## Quality Checks & Tests

```bash
bash check.sh
```
