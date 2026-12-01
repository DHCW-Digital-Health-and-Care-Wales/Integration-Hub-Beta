# Ultra7 — User Operating Manual

**Ultra7** is the NHS Wales Integration Hub desktop GUI for composing, inspecting,
anonymising, and sending **HL7 v2.x**, **FHIR R4 / R4B**, **XML**, and **JSON** test
messages over **MLLP**, **REST / FHIR**, and **SOAP**.

---

## Table of Contents

1. [Installation & Launching](#1-installation--launching)
2. [First Launch & Window Layout](#2-first-launch--window-layout)
3. [Managing Projects & Multi-Project Batch Runs](#3-managing-projects--multi-project-batch-runs)
4. [Configuring Endpoints & Integration Hub Presets](#4-configuring-endpoints--integration-hub-presets)
5. [Working with Messages, Templates & the Structure Tree](#5-working-with-messages-templates--the-structure-tree)
6. [Working with FHIR R4 / R4B & Promptly PROMS](#6-working-with-fhir-r4--r4b--promptly-proms)
7. [Dynamic Iteration Fields (Varying Values Across Repeats)](#7-dynamic-iteration-fields-varying-values-across-repeats)
8. [Sending Messages & MLLP Streaming Modes](#8-sending-messages--mllp-streaming-modes)
9. [Activity Log & Response Inspector](#9-activity-log--response-inspector)
10. [Anonymising Clinical PII (Scrub PII)](#10-anonymising-clinical-pii-scrub-pii)
11. [Comparing Messages (Side-by-Side Diff)](#11-comparing-messages-side-by-side-diff)
12. [Message Validation (HL7 XSD, FHIR, WPAS & RISP)](#12-message-validation-hl7-xsd-fhir-wpas--risp)
13. [Built-in Mock MLLP / HTTP / FHIR Receiver](#13-built-in-mock-mllp--http--fhir-receiver)
14. [Themes, Preferences & Built-in Help](#14-themes-preferences--built-in-help)
15. [Keyboard & Mouse Shortcuts](#15-keyboard--mouse-shortcuts)
16. [Data Storage, Troubleshooting & Quality Checks](#16-data-storage-troubleshooting--quality-checks)

---

## 1. Installation & Launching

### Requirements
- **Python 3.13+** (3.14 supported) with **tkinter / Tk** support.
- **`uv`** for dependency management.

> **macOS + Homebrew note:** Homebrew's `python@3.13`/`python@3.14` formulas do not
> bundle `_tkinter`. The committed `.python-version` file pins `uv` to a standalone
> Python build that includes Tk. If you see `ModuleNotFoundError: No module named '_tkinter'`,
> run `uv python install 3.14` and verify with:
> `uv run python -c "import tkinter; print(tkinter.TkVersion)"`.

### Launch Ultra7

```bash
cd dev_tools/ultra7
uv sync
uv run python app.py
```

---

## 2. First Launch & Window Layout

When no project is open, Ultra7 displays a **Welcome Screen** with:
- **+ Create New Project** — start a blank project.
- **Quick-Start Flows** — one-click buttons (**PHW → MPI**, **WPAS → PROMS**, **Promptly FHIR :8086**,
  **RISP → WRRS**) that create a pre-configured project loaded with a matching synthetic
  NHS Wales sample message.
- **Mock Receiver…** and **Help Guide (F1)** shortcuts.

![Ultra7 Welcome Screen with Quick-Start Flows](docs/screenshots/welcome-screen.svg)

Once a project is open, the workspace is organised into four resizable areas:

```
┌───────────────────────────────────────────────────────────────────────────────┐
│ File   View   Tools   Theme   Help                                            │
├───────────────────┬───────────────────────────────────────────────────────────┤
│ Ultra7            │ ☰  Project Name  [MLLP · Stream]  [Configure…] [Save] [?] │
│ HL7·FHIR·REST·SOAP│    MLLP (Stream) · 127.0.0.1:2575                         │
├───────────────────┼───────────────────────────────────────────────────────────┤
│ PROJECTS          │ [Messages | Structure] │ Name [____] Format [json▾]       │
│  [x] PHW Flow     │                        │ [Pretty Print] [Scrub PII]       │
│  [ ] PROMS FHIR   │  Message 1             │ [✓ FHIR · Bundle]         [Find] │
│  [ ] RISP WRRS    │  [off] Message 2       │ [+ Mark Field][Edit…][Manage…]   │
│                   │                        │ [Clear][Preview…]                │
│                   │  [+ New]    [Delete]   │ ┌───┬──────────────────────────┐ │
│                   │  [  ▲  ]    [  ▼   ]   │ │ 1 │ { "resourceType": ...    │ │
│                   │  [    Disable      ]   │ │ 2 │   "type": "message",     │ │
│                   │  [+ From Template…]    │ │ 3 │   ...                    │ │
│                   │  [Load from disk…  ]   │ └───┴──────────────────────────┘ │
│                   │                        │ $.entry[1] · Patient   Ln 12, C4 │
│                   ├────────────────────────┴──────────────────────────────────┤
│                   │ Repeat [1] Delay [0] MLLP [Stream (1 TCP)▾]               │
│                   │ [▶ Send] [Send Selected Once] [■ Cancel]                  │
│                   ├───────────────────────────────────────────────────────────┤
│                   │ ACTIVITY LOG  [5 sent] [5 OK]  avg 12.1 ms · p95 18.4 ms  │
│ [+New][Del][▶Run] │ [10:30:01.120] PROMS [1/1] — OK (14.2 ms) — HTTP 202 ...  │
└───────────────────┴───────────────────────────────────────────────────────────┘
```

- Drag the vertical or horizontal dividers to resize the sidebar, message/structure panel,
  and activity log. Window size, panel visibility, sash positions, and your last opened
  project are remembered automatically on exit.
- Hover over any toolbar or icon button for a tooltip showing its action and shortcut.

---

## 3. Managing Projects & Multi-Project Batch Runs

### Creating, Switching, Renaming & Duplicating
- **Create:** Click **+ New** in the sidebar (or press `Cmd/Ctrl+Shift+N`), or use a
  **Quick-Start Flow** button on the Welcome Screen.
- **Open:** Click any project name in the sidebar. Unsaved changes are saved automatically
  before switching projects or closing Ultra7.
- **Unsaved indicator:** A dot (`•`) appears in the window title and on the **Save •**
  button whenever edits are pending. Clicking **Save** (`Cmd/Ctrl+S`) flashes **Saved ✓**.
- **Rename / Duplicate / Remove:** Right-click any project row in the sidebar to **Open**,
  **Rename…**, **Duplicate**, or **Remove** it.
- **Collapse Sidebar:** Click **☰** (or press `Cmd/Ctrl+B`) to hide the sidebar completely
  for maximum editing space.

### Running Multiple Projects in Sequence
1. Tick the checkboxes next to the projects you want to run (ticking a checkbox does not
   interrupt your active editor).
2. Click **▶ Run** at the bottom of the sidebar.
3. Ultra7 runs each checked project in order using its own endpoint, enabled messages,
   repeat count, and delay. Projects without a configured endpoint are cleanly skipped
   with a notice in the Activity Log.
4. Click **■ Cancel** in Send Controls to abort a batch immediately (even during a delay).

---

## 4. Configuring Endpoints & Integration Hub Presets

Click **Configure Endpoint…** in the header (or click the **Endpoint Status Pill** beside
the project title, or press `Cmd/Ctrl+E`).

> **Unconfigured flows:** Projects without an endpoint highlight **Configure Endpoint…**
> and show an amber **Unconfigured** pill. Clicking **▶ Send** or **Send Selected Once**
> automatically prompts you to configure the endpoint first.

### Built-in Local Integration Hub Presets
Choose a preset from the **Preset** dropdown at the top of the dialog to auto-populate
protocol, host/port or URL, timeout, and required headers:

| Preset | Protocol | Local Address | Notes |
|---|---|---|---|
| **PHW → MPI** | MLLP | `127.0.0.1:2575` | HL7 v2.x over TCP |
| **CAV Paris → MPI** | MLLP | `127.0.0.1:2577` | HL7 v2.x over TCP |
| **ChemoCare → MPI** | MLLP | `127.0.0.1:2578` | HL7 v2.x over TCP |
| **PIMS → MPI** | MLLP | `127.0.0.1:2579` | HL7 v2.x over TCP |
| **WDS → WIS** | MLLP | `127.0.0.1:2582` | HL7 v2.x over TCP |
| **Mosaiq → MPI** | MLLP | `127.0.0.1:2583` | HL7 v2.x over TCP |
| **CAV PMS → WCRS/WRRS** | MLLP | `127.0.0.1:2585` | HL7 v2.x ADT merges/updates |
| **RISP → WRRS** | REST | `http://127.0.0.1:8085/hl7MessageReceiver` | Expects JSON `{"messageContent": "..."}` |
| **WPAS → PROMS** | REST | `http://127.0.0.1:8084/ingest` | Expects raw WPAS `<PromsEventRequest>` XML |
| **Promptly FHIR Mock** | REST | `http://127.0.0.1:8086/fhir/r4/$process-message` | Pre-fills `application/fhir+json` + `X-API-Key` |
| **LIMS → MPI** | SOAP | `http://127.0.0.1:8082/soap` | Wraps XML in SOAP 1.1 Envelope if needed |
| **Ultra7 Mock MLLP** | MLLP | `127.0.0.1:2599` | Built-in Mock Receiver default |
| **Ultra7 Mock HTTP** | REST | `http://127.0.0.1:8090/ingest` | Built-in Mock Receiver default |

### Manual Configuration & Connectivity Test
- Only fields relevant to the selected protocol are shown (**Host / Port / MLLP Mode** for
  MLLP; **URL / Headers** for REST; **URL / SOAPAction / Headers** for SOAP).
- URLs must start with `http://` or `https://` (case-insensitive).
- Click **Test Connection** to check TCP reachability (MLLP) or HTTP reachability
  (REST/SOAP) with live latency before saving.

---

## 5. Working with Messages, Templates & the Structure Tree

### Adding & Managing Messages
- **+ New:** Adds a blank message.
- **+ From Template…:** Inserts a synthetic NHS Wales message (all using valid Mod-11
  `999…` test NHS numbers):
  - *PROMS FHIR R4B Referral Bundle (JSON)*
  - *WPAS → PROMS Referral (XML)*
  - *HL7 v2.5 ADT^A01 (PHW → MPI)*
  - *HL7 v2.5 ADT^A40 Merge (PMS → WCRS/WRRS)*
  - *RISP → WRRS REST Envelope (JSON)*
  - *SOAP 1.1 Envelope (XML)*
- **Load from disk…:** Imports one or more files at once with automatic format detection
  (JSON → XML → HL7).
- **Multi-select:** Shift-click or Cmd/Ctrl-click multiple messages to bulk **Disable/Enable**,
  reorder (**▲ / ▼**), **Delete**, **Export** (**File > Export Selected Message(s)…**),
  **Compare**, or **Send Selected Once**. Disabled messages show `[off]` and are skipped by
  batch **▶ Send** (but still sent by **Send Selected Once**).
- **Right-click** the message list to create, duplicate, enable/disable, or delete messages.

### Editor Toolbar, Validation Pill & Find / Replace
- **Format (`hl7` / `xml` / `json`):** Controls syntax highlighting, pretty-printing, and
  Structure tree parsing.
- **Live Validation Pill:** Updates automatically as you edit — e.g. `✓ FHIR · Bundle (message · 5 entries)`,
  `✓ HL7 · ADT^A01`, `✓ XML · PromsEventRequest`, or `✗ JSON Ln 14`.
- **Pretty Print (`Cmd/Ctrl+Shift+F`):** Re-indents XML and JSON and preserves marked
  iteration fields where possible.
- **Find & Replace (`Cmd/Ctrl+F`):** Inline bar with case-sensitivity (`Aa`), match count
  (`1/4`), **▲ / ▼** navigation, **Replace**, and **All**.
- **Status Bar:** Displays the exact path under the cursor (HL7 field name like
  `PID-5.2 · Given Name`, XPath, or JSONPath), `Ln/Col`, and byte size. Click the path to
  copy it to the clipboard.

### Structure Tree & Inline Editing (`Cmd/Ctrl+T`)
Toggle the left panel from **Messages** to **Structure** to navigate payloads visually:
- **Two-way sync:** Clicking a tree node highlights its span in the editor; clicking in the
  editor expands and selects the matching tree node.
- **Inline editing:** Double-click any leaf node's **Value** cell, type the new value, and
  press `Enter` to update that exact span in place.
- **Filter / Expand / Collapse:** Type into **Filter** to search by field code, HL7/FHIR
  description, XML tag, or value.

---

## 6. Working with FHIR R4 / R4B & Promptly PROMS

![Ultra7 PROMS FHIR R4B Referral Bundle in Structure Tree View](docs/screenshots/fhir-bundle-structure.svg)

Ultra7 understands NHS Wales FHIR R4 / R4B payloads end-to-end:

1. **Automatic Media Types:** When sending FHIR JSON or FHIR XML over REST, Ultra7
   automatically adds `Content-Type: application/fhir+json` and `Accept: application/fhir+json`
   (or `application/fhir+xml` for XML) unless you override them in Endpoint Headers.
2. **Annotated Bundle Tree:** In **Structure** view, `Bundle.entry[]` items show human
   summaries (`MessageHeader (referral)`, `Patient · TEST, Carys · NHS 9990000018`,
   `ServiceRequest · active/order`, `Practitioner`, `Organization · Swansea Bay (7A3)`),
   NHS Wales system URIs are labelled (`NHS Number`, `ODS Org Code`, `PAS / CRN`), and
   `urn:uuid:` references are resolved inline (unresolved references show `⚠`).
3. **`OperationOutcome` Error Detection:** Matching `senders/fhir_sender`, an HTTP `200 OK`
   whose `OperationOutcome` contains any issue with severity `error` or `fatal` is flagged
   as **ERROR** in the Activity Log and highlighted with a red **OperationOutcome Issue Banner**
   in the Response Inspector.
4. **Async `202 Accepted` Status Polling:** When Promptly (or `http_mock_receiver`) replies
   `202 Accepted` with a `Content-Location` header, double-click the log row to open the
   Response Inspector and click **⟳ Poll Status** to execute the follow-up `GET` (reusing
   your endpoint's auth/API-key headers) and inspect the final `OperationOutcome`.

---

## 7. Dynamic Iteration Fields (Varying Values Across Repeats)

Use iteration fields to vary one or more values automatically whenever **Repeat > 1**.

### Step-by-Step
1. Highlight the substring you want to vary in the editor (e.g. `MSH-10` control ID,
   an NHS number, or a FHIR UUID) — **or** select a leaf node in the **Structure** tree
   (XML tags and JSON keys are excluded automatically so only the value is marked).
2. Click **+ Mark Field**.
3. Choose a generation mode and inspect the live **`#1 | #2 | #3`** example output:
   - **Increment integer:** Adds `step × repeat_index` (`Pad width = 0` keeps existing
     zero-padding such as `000001` → `000002`).
   - **Cycle through a list:** Cycles one value per line, wrapping around.
   - **Current timestamp (`strftime`):** Includes one-click presets for **HL7** (`%Y%m%d%H%M%S`),
     **FHIR UTC** (`%Y-%m-%dT%H:%M:%SZ`), **ISO**, and **FHIR Date** (`%Y-%m-%d`).
   - **Generate valid Mod-11 NHS Number:** Produces synthetic 10-digit UK test NHS numbers
     (`999…`) passing Modulus 11 validation, preserving spaces if present.
   - **Generate UUID v4 (FHIR resource IDs):** Generates a fresh UUID v4 each repeat.
4. *(Optional — auto-enabled for UUIDs)* Tick **Sync all identical occurrences in message**
   so changing a FHIR `Patient.id` simultaneously updates its `fullUrl`, `MessageHeader.focus`,
   and `ServiceRequest.subject` `urn:uuid:` references without breaking Bundle integrity.
5. Click **Save**, then set **Repeat > 1** in Send Controls.

### Managing & Previewing Marked Fields
- **Edit Field…** — edits the field at the cursor (or opens **Manage All…** if multiple exist).
- **Manage All…** — opens a table of every marked field on the message with `#1 → #2`
  examples, **Edit…**, **Jump to Text**, **Remove**, and **Clear All**.
- **Clear** — removes all iteration fields from the current message.
- **Preview…** — renders Sends `#1..5` with every replaced value highlighted in gold before
  sending anything over the network.

---

## 8. Sending Messages & MLLP Streaming Modes

![Ultra7 HL7 ADT A01 with Iteration Fields and MLLP Persistent Stream in DHCW Dark Theme](docs/screenshots/hl7-stream-dark.svg)

In the **Send Controls** bar:
- **Repeat** — number of passes over all enabled messages (triggers iteration fields).
- **Delay (ms)** — pause between sends.
- **MLLP** *(enabled for MLLP endpoints; synced with Configure Endpoint…)*:
  - **Per message:** Opens and closes a fresh TCP connection per message (default).
  - **Stream (1 TCP):** Keeps one persistent TCP connection open across all messages and
    repeats in the run, waiting for each ACK before sending the next frame and closing
    cleanly with EOF — directly matching `servers/hl7_server`.
  - **Pipelined burst:** Writes every MLLP frame back-to-back onto one TCP stream before
    draining all ACKs in order — directly exercises multi-frame stream buffering on
    `servers/hl7_server`.
- **▶ Send** — sends every enabled message for `Repeat` rounds.
- **Send Selected Once (`Cmd/Ctrl+Return`)** — fires every highlighted message once
  immediately, ignoring `Repeat`, `Delay`, and `[off]` state.
- **■ Cancel** — stops an active single send or multi-project batch immediately.

> **MLLP framing & ACK rules:** Ultra7 strips leading/trailing blank lines, normalises
> `\n`/`\r\n` segment separators to `\r`, wraps each message in `0x0B ... 0x1C 0x0D`, and
> treats `MSA-1` codes `AA` / `CA` as **OK** (`AE`, `AR`, `CE`, `CR`, or missing ACK are
> reported as **ERROR**).

---

## 9. Activity Log & Response Inspector

![Ultra7 Response Inspector showing HTTP 202 Accepted, FHIR OperationOutcome Banner, Headers, and Poll Status](docs/screenshots/response-inspector-fhir.svg)

- The Activity Log header shows live colour-coded pills (**`N sent`**, **`N OK`**,
  **`N ERR`**) alongside **average** and **P95 latency**.
- Error rows surface both the status code/NAK and an excerpt of the response body or
  `OperationOutcome` directly in the log line.
- **Double-click** any result row (or right-click → **Inspect Response…**) to open the
  **Response Inspector**, featuring:
  - Status pill (`HTTP 200`, `HTTP 202`, `HTTP 400`, `OK`, `ERROR`).
  - **FHIR OperationOutcome Issue Banner** when applicable.
  - **⟳ Poll Status** button on async `202 Accepted` responses with `Content-Location`.
  - Collapsible **Response Headers** viewer.
  - Pretty-printed, syntax-highlighted payload with horizontal/vertical scrollbars and
    **Copy** (`Copied ✓`).
- Toggle log visibility with **View > Toggle Log Panel** (`Cmd/Ctrl+L`). Click **Save Log…**
  to write the log to disk, or **Clear** to reset the log and latency counters.

---

## 10. Anonymising Clinical PII (Scrub PII)

Click **Scrub PII** in the editor toolbar (or **Tools > Scrub PII (Anonymise)**) to
replace patient and clinician PII with realistic synthetic values while preserving message
structure and valid Mod-11 `999…` NHS numbers:

- **HL7 v2.x:** `PID-2`/`3`/`19` (NHS numbers & local IDs, preserving assigning authority),
  `PID-5`/`6`/`9` (names), `PID-7` (DOB), `PID-11` (addresses), `PID-13`/`14` (phones),
  plus `NK1` and `MRG` repetitions.
- **FHIR JSON & XML:** `Patient` NHS numbers and PAS/CRN identifiers, `HumanName` (`family`,
  `given`, and `text`), `Practitioner.name[].text`, `Reference.display` (for person
  references), `birthDate`, `deceasedDateTime`, `Address` (`line`, `city`, `district`,
  `postalCode`, `text`), `telecom` (`phone`, `email`), and `text.div` narratives.
- **WPAS XML (`<PromsEventRequest>`):** `nhsNumber`, `crn`, `patientFirstname`,
  `patientMiddlename`, `patientSurname`, `dob`, `buildingName`, `streetRoadName`,
  `postTown`, `postalCounty`, `postCode`, `home_phone`, `work_phone`, `mobile_phone`,
  `email`, `referrer_name`, and `clinicianName`.

---

## 11. Comparing Messages (Side-by-Side Diff)

Open **Tools > Compare Messages…** to inspect differences between any two messages in the
current project:
- Multi-select two messages before opening to pre-populate both sides automatically.
- Use the **Left** / **Right** dropdowns or **⇄ Swap** to change comparison sides.
- Both panes scroll together (with horizontal scrollbars for wide HL7/JSON lines), colour-code
  added/removed/changed lines, and display a live `+N / -M line(s)` (or `Identical`) pill.

---

## 12. Message Validation (HL7 XSD, FHIR, WPAS & RISP)

Ultra7 provides both **live inline validation** while editing and a deep **Message Validation
Inspector** (**Tools > Validate Message…**, `Cmd/Ctrl+Shift+V`, or click the live status pill
in the editor toolbar):

- **Live Feedback:** As you type, the toolbar pill shows error/warning counts (`✓`, `⚠`, `✗`)
  and highlights offending fields/lines directly in the editor.
- **Integration Hub Flow XSD Schemas (`shared_libs/hl7_validation`):** Run official DHCW XSD
  flow schemas (`phw`, `chemo`, `mosaiq`, `paris`, `pims`, `wds`) or standard HL7 v2.4–v2.6
  validation (`hl7apy`). Under the **Auto** profile, Ultra7 automatically infers the matching
  Integration Hub flow from your configured endpoint port/URL (e.g. `:2575` → PHW, `:8085` →
  RISP, `:8086` → FHIR).
- **RISP Rules + XSD:** Validates both raw HL7 and JSON-wrapped `{"messageContent": "..."}`
  payloads against RISP's HL7 v2.5.1 and permitted MSH-3 sender rules (`349` for ADT
  `A28`/`A31`/`A40`; `350–358` for `ORU_R01`/`OMG_O19`) plus `2_5_1` structure XSDs.
- **FHIR R4 / R4B (JSON & XML):** Checks official R4/R4B resource types, `Bundle` structure
  (`MessageHeader` first on `message` Bundles), `urn:uuid:` reference integrity, required
  clinical fields, ISO date formats, and Mod-11 NHS number check digits.
- **WPAS / PROMS XML:** Checks `<eventCode>`, patient identifiers, Mod-11 NHS number check
  digits, and ISO/UK date formats.
- **Jump-to-Issue & Project-Wide Validation:** Double-click any issue row to jump straight to
  the exact message and field in the editor, click **Validate All Messages** to check every
  message in the project at once, or click **Copy Report** to copy a Markdown summary.
- **Opt-in Pre-Send Guard:** Tick **Warn before sending invalid messages** in **Preferences**
  (`Cmd/Ctrl+,`) to get a confirmation prompt before sending payloads that fail validation
  (off by default so negative-test payloads can be sent unimpeded).

---

## 13. Built-in Mock MLLP / HTTP / FHIR Receiver

Open **Tools > Mock Receiver…** to launch a local test listener directly inside Ultra7
without starting Docker:
- **MLLP mode** (default `127.0.0.1:2599`): Accepts single messages, persistent streams,
  and pipelined bursts on one socket; reads `MSH-10` and responds with a valid HL7 ACK
  using your chosen `MSA-1` code (`AA`, `CA`, `AE`, `AR`).
- **HTTP / FHIR mode** (default `127.0.0.1:8090`): Includes one-click **HTTP Presets**
  (*JSON OK (200)*, *FHIR Outcome OK (200)*, *FHIR Error (400)*, *FHIR Outcome Error (200)*)
  plus editable Status Code and Body.
- **Delay (ms):** Simulate slow downstream responses and test sender timeouts.
- **Live Capture & Import:** Click any captured row to inspect the pretty-printed,
  syntax-highlighted payload, or click **Import to Project** to copy it straight into your
  active project.

---

## 14. Themes, Preferences & Built-in Help

- **15 Themes:** Switch via the **Theme** menu or **Preferences…** (`Cmd/Ctrl+,`) with live
  swatches and preview (including DHCW Light, DHCW Dark, GitHub Light/Dark, Catppuccin,
  Tokyo Night, Solarized, Dracula, Monokai, Nord, Gruvbox, One Dark, and High Contrast).
- **Preferences (`Cmd/Ctrl+,`):** Customise UI font & size, editor monospace font & size,
  log font size, tree row height, word wrap, default left panel (`messages` / `structure`),
  auto-expand structure, and pre-send validation warnings. Clicking **Apply** previews changes
  live; clicking **Cancel** cleanly reverts them.
- **Built-in Help (`F1`):** Searchable in-app documentation covering every feature plus
  **HL7 v2.x Quick Reference**, **FHIR R4 / R4B Quick Reference**, and **Message Validation**.

---

## 15. Keyboard & Mouse Shortcuts

| Shortcut | Action |
|---|---|
| `Cmd/Ctrl+S` | Save current project |
| `Cmd/Ctrl+Shift+N` | Create new project |
| `Cmd/Ctrl+E` | Configure project endpoint |
| `Cmd/Ctrl+Return` | Send Selected Once |
| `Cmd/Ctrl+F` | Open Find & Replace bar |
| `Cmd/Ctrl+Shift+F` | Pretty Print XML / JSON |
| `Cmd/Ctrl+Shift+V` | Open Message Validation Inspector |
| `Cmd/Ctrl+B` | Toggle Projects sidebar |
| `Cmd/Ctrl+T` | Toggle Messages / Structure tree view |
| `Cmd/Ctrl+L` | Toggle Activity Log panel |
| `Cmd/Ctrl++` / `Cmd/Ctrl+-` | Increase / decrease editor font size |
| `Cmd/Ctrl+0` | Reset editor font size to default |
| `Cmd/Ctrl+,` | Open Preferences |
| `F1` | Open Built-in Help Guide |
| `Escape` | Close Find bar, dialogs, or cancel inline tree edit |
| Double-click Structure leaf | Edit value inline |
| Double-click Log row | Open Response Inspector |
| Click Validation pill | Open Message Validation Inspector |
| Click Status Bar path | Copy HL7 path / XPath / JSONPath to clipboard |
| Right-click Sidebar / List / Editor / Log | Context menu (Rename, Duplicate, Mark, Inspect, Copy) |

---

## 16. Data Storage, Troubleshooting & Quality Checks

### Persistence
- **Projects:** `~/.ultra7/projects/<project>.json` — stores endpoint settings (including
  MLLP mode and headers), ordered messages (format, enabled state, iteration specs), repeat
  count, and delay.
- **Preferences & Workspace State:** `~/.ultra7/settings.json` — stores theme, fonts,
  editor options, window geometry, sidebar/log visibility and sash positions, and last
  opened project.

### Troubleshooting
- **Connection refused on local presets:** Ensure the matching Docker Compose profile in
  `local/` is running (e.g. `docker compose --profile wpas-to-proms up`) or start Ultra7's
  **Tools > Mock Receiver…** on `:2599` / `:8090`.
- **Port 8090 clash:** If `local/`'s `lookup-service` is running on `:8090`, change the
  Mock Receiver port (e.g. `8091`) before clicking **▶ Start**.
- **Promptly FHIR `200 OK` shown as `ERROR`:** Inspect the row — Promptly returned a FHIR
  `OperationOutcome` with `severity: "error"` or `"fatal"`.

### Developer Quality Checks

```bash
cd dev_tools/ultra7
bash check.sh
```

Runs `ruff check`, `bandit`, `mypy`, and the full `unittest` suite (`191` tests).
