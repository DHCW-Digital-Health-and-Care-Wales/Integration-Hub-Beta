# PromsLens

An interactive Tkinter desktop tool for inspecting **PROMS FHIR R4 message Bundles** produced by `xml_fhir_proms_transformer`, reconstructing their originating **WPAS `<PromsEventRequest>` XML**, and visually tracing field-to-field relationships with live connecting lines.

## Features

- **Reverse Mode:** Paste minified or formatted FHIR JSON (e.g. straight from Azure Service Bus Explorer or Dead-Letter) to pretty-print it and reconstruct the originating `<PromsEventRequest>` XML.
- **Compare Mode:** Paste a real WPAS XML payload alongside a FHIR Bundle to verify field alignment and highlight matches, mismatches, and unmapped XML fields.
- **Interactive Visual Links:** Hover or click any FHIR JSON block or XML element to highlight its counterpart and draw a smooth Bézier connecting line across the centre gutter (colour-coded by **Exact**, **Inferred**, **Mismatch**, or **Transformer-Generated**).
- **At-a-Glance Summary Banner & Resource Jump Pills:** Instantly see event type, health board, patient details, pathway, and date — and jump straight to `MessageHeader`, `Patient`, `ServiceRequest`, `Procedure`, `Appointment`, `Encounter`, `Practitioner`, `Organization`, or `Location`.
- **`urn:uuid:` Cross-Reference Tooltips:** Hover over any `urn:uuid:` reference in the FHIR pane to see which resource it resolves to.
- **Direction switch (FHIR → XML / XML → FHIR):** A toggle at the top left of the toolbar; the input pane is highlighted. In XML → FHIR, **Run Transform** sends WPAS XML through the real `xml_fhir_proms_transformer` and opens the result in Compare mode for field lineage (Run Compare is hidden in this direction, since Run Transform already compares).
- **Round-Trip Verify:** Re-runs the reconstructed XML through the real `xml_fhir_proms_transformer` and diffs the result against the pasted FHIR Bundle (normalising random UUIDs).
- **Transformer drift test:** `tests/test_transformer_drift.py` pushes every WPAS fixture from the transformer's own tests through transformer → reverse mapper → transformer, so a transformer change that breaks PromsLens fails the unit tests.
- **Customisable UI:** DHCW Light & DHCW Dark themes (plus 13 extra themes from Ultra7), one-click Light/Dark toggle, UI & Code font/size pickers, custom text & syntax colour chooser, `Ctrl+F` find bar, right-click Cut/Copy/Paste/Select All menu in both panes, and a searchable built-in Help Guide (`F1`).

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
