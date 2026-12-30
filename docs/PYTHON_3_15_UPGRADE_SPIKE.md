# Spike: Upgrading all Python projects to Python 3.15

| | |
|---|---|
| **Date** | 2026-12-30 |
| **Status** | Research complete. No code changed. |
| **Scope** | All 39 `pyproject.toml` projects, 24 Python Dockerfiles, 39 `uv.lock` files, `pipeline-ado/`, docs and agent instructions. Companion repos `Integration-Hub-tests` and `Integration-Hub-Terraform` are covered in §7. |
| **Current baseline** | Python 3.13 (`requires-python = ">=3.13"`, `python:3.13-slim-bookworm`, ADO `pythonVersion: '3.13'`). `dashboard`, `promslens` and `ultra7` use 3.14 locally through `.python-version`. |

## TL;DR

- **Python 3.15 is GA and stable.** 3.15.0 shipped on 2026-10-09 and the current patch is **3.15.3** (2026-12-08). It gets bugfixes until about Oct 2028 and security fixes until **Oct 2031**. `python:3.15-slim-bookworm` **is still published** next to `-trixie`. Note that the bare `3.15-slim` tag now points at trixie.
- **Python 3.13 is already security-only** (its last regular bugfix release was 3.13.16 on 2026-10-01), with EOL in Oct 2029. Staying on 3.13 is not urgent, but it is now the "old" line.
- **Code changes needed: close to none.** No repo code uses any API that 3.15 removed. UTF-8-by-default (PEP 686) changes nothing inside our containers, because the images already set `LANG=C.UTF-8`. It only affects Windows dev machines, and there it fixes more than it breaks.
- **The real work is dependencies and lockfiles.** An empirical smoke test (`uv sync --locked` on CPython 3.15.3, then every test suite) found:
  - 🔴 **Blocker: `xmlschema==3.4.3` (hard pin) → `elementpath 4.8.0` fails to import on 3.15** with `TypeError: can't get version 17.0.0 from module` (Unicode 17 data). This breaks **hl7_validation, hl7_message_processor, hl7_server, hl7_sender, soap_sender and rest_server**, which are the core HL7 ingest path. Fix: **xmlschema ≥ 4.3 / elementpath ≥ 5.1**. When tested, all affected suites passed.
  - 🔴 **Blocker in the slim Docker images: required compiled runtime deps locked at versions with no `cp315` wheels** (`cffi 2.0.0`, `pyodbc 5.3.0`, `pydantic-core 2.41–2.46`). These have no pure-Python fallback, and the slim images have no gcc or Rust, so the builds would fail. Newer releases of each ship `cp315` wheels, so a `uv lock --upgrade` fixes this. `pydantic-core 2.41.5` (buswatch) cannot be built for 3.15 at all (PyO3 0.26 caps at 3.14). `markupsafe 3.0.3` is **not** a blocker (it falls back to pure Python without its optional C speedup), and `pyyaml`/`librt` are dev-only, so the Dockerfiles' `--no-dev` installs never include them. See §4.3.
  - 🟠 **Tooling pins are too old for py315 targets:** ruff `0.14.9`/`0.15.x` (py315 needs ≥ 0.17.0) and mypy `1.18.2`/`1.19.1` (official 3.15 support needs ≥ 2.4). Both still *run* on 3.15.
- **No hard external blocker.** Every third-party dependency now either has `cp315`/abi3 wheels or is pure Python. **Estimate: about 6–9 dev-days**, plus a DEV/TEST soak.
- **Companion repos (§7): no blockers.** `Integration-Hub-tests` installs and collects all 320 tests on 3.15. However, its E2E pipeline and lint CI still run on **Python 3.10, which is already EOL (2026-10-01)**, so fix that regardless. `Integration-Hub-Terraform` references Beta images by environment tag only, so it needs **no change** for the service upgrade. Its two helper scripts pass their tests on 3.15. These add about 1–1.5 days, for **7–10.5 dev-days total**.

---

## 1. Python 3.15 status and container images

| Fact | Value | Source |
|---|---|---|
| 3.15.0 final | Fri 2026-10-09 | [PEP 790](https://peps.python.org/pep-0790/), [What's New 3.15](https://docs.python.org/3.15/whatsnew/3.15.html) |
| Bugfix releases so far | 3.15.1 (2026-10-21), 3.15.2 (2026-10-26), **3.15.3 (2026-12-08)** | [PEP 790](https://peps.python.org/pep-0790/), [python.org releases API](https://www.python.org/api/v2/downloads/release/?is_published=true) |
| Next bugfix | 3.15.4 expected 2027-02-02, then roughly every 2 months | [PEP 790](https://peps.python.org/pep-0790/) |
| Last bugfix with binaries | 3.15.14, about 2028-10-03 | [PEP 790](https://peps.python.org/pep-0790/) |
| Security-only until | about Oct 2031 | [PEP 790](https://peps.python.org/pep-0790/), [devguide versions](https://devguide.python.org/versions/) |
| 3.13 status (current) | **security** phase, EOL 2029-10 (last regular bugfix 3.13.16, 2026-10-01) | [PEP 719](https://peps.python.org/pep-0719/), [devguide versions](https://devguide.python.org/versions/) |
| 3.14 status | bugfix, EOL 2030-10 | [devguide versions](https://devguide.python.org/versions/) |

**Docker Hub `library/python`** (queried through the [Docker Hub tags API](https://hub.docker.com/v2/repositories/library/python/tags?name=3.15&page_size=100) on 2026-12-30):

| Tag | Exists | Last updated |
|---|---|---|
| `3.15-slim-bookworm` / `3.15.3-slim-bookworm` | ✅ | 2026-12-19 |
| `3.15-slim-trixie` / `3.15.3-slim-trixie` | ✅ | 2026-12-23 |
| `3.15-slim` | ✅ (default variant is **trixie**) | 2026-12-23 |
| `3.15-alpine3.25`, `3.15-windowsservercore-*` | ✅ | Dec 2026 |

Bookworm variants are **still being built** for 3.15, so a like-for-like swap `python:3.13-slim-bookworm` → `python:3.15-slim-bookworm` is possible. The upstream [3.15/slim-bookworm Dockerfile](https://raw.githubusercontent.com/docker-library/python/master/3.15/slim-bookworm/Dockerfile) still sets `ENV LANG C.UTF-8` and builds 3.15.3 from source. Moving to trixie is optional and can be done separately. Microsoft's apt repo does publish `msodbcsql18` (18.6.x–18.7.1.1) for Debian 13 at `https://packages.microsoft.com/debian/13/prod` (checked through the repo's `Packages.gz`).

---

## 2. Inventory: where the Python version is pinned

### 2.1 Summary counts

| Location | Count | Current value | Change needed for 3.15 |
|---|---|---|---|
| `requires-python` in `pyproject.toml` | **39** | `>=3.13` (e.g. `servers/hl7_server/pyproject.toml:5`, `dashboard/pyproject.toml:9`) | Optional. `>=3.13` already admits 3.15. Raise the floor only after cutover. |
| `[tool.mypy] python_version` | **30** | `"3.13"` (e.g. `servers/hl7_server/pyproject.toml:54`, `dashboard/pyproject.toml:51`) | Bump to `"3.15"`. Needs mypy ≥ 2.4. |
| Root `mypy.ini` | 1 | no `python_version` (`mypy.ini:1-2`) | None |
| ruff `target-version` | **0** | not set. Ruff infers it from `requires-python` (→ py313) | Leave inferred, or set `py315` (needs ruff ≥ 0.17.0) |
| `.python-version` | **4** | `3.14`: `dashboard/.python-version`, `dev_tools/promslens/.python-version`, `dev_tools/ultra7/.python-version`; `3.13`: `senders/db_sender/.python-version` | Set to `3.15` |
| Dockerfile `FROM python:3.13-slim-bookworm` | **24** | e.g. `servers/hl7_server/Dockerfile:2`, `dashboard/Dockerfile:2`, `lookup_service/Dockerfile:1` | `python:3.15-slim-bookworm` |
| Non-Python Dockerfiles | 2 | `mock_receivers/db_mock_receiver/Dockerfile:4` (mssql), `network_test_app/Dockerfile:2` (alpine) | None |
| `uv.lock` `requires-python` | **39** | `>=3.13` (line 3 of every lock) | Regenerate all locks (`uv lock --upgrade`) |
| ADO `pythonVersion: '3.13'` | **44** + 1 template default | `pipeline-ado/build-apps.yml:55…266` (20), 21 per-component `*-build.yml:35`, `dashboard-build.yml:37`, `pr-validation.yml:38`, `code-coverage.yml:22`, `templates/code-quality-template.yml:14` (default) | `'3.15'` |
| `local/` compose | 0 | Builds from each Dockerfile. Healthchecks only call `python -c` (e.g. `local/docker-compose.yml:5`). | None |
| Scripts pinning `--python 3.13` | 2 | `dev_tools/scripts/run-all-mypy.sh:35-42`, `.agents/skills/pr-quality-gate/SKILL.md:68` | `3.15` |
| Docs and agent instructions mentioning 3.13 | ~15 | see §2.3 | Update text |

### 2.2 By component

| Component group | pyproject | mypy `python_version` | Dockerfile | `.python-version` | ADO build yml |
|---|---|---|---|---|---|
| `shared_libs/*` (12 libs) | 12 | 6 (hl7_message_processor, hl7_validation, lookup_client_lib, message_bus_lib, otel_lib, wrds_service) | – | – | via `code-quality-template.yml` |
| `servers/` (hl7_server, rest_server) | 2 | 2 | 2 | – | 2 + build-apps |
| `senders/` (7) | 7 | 7 | 7 | db_sender (3.13) | 6 + build-apps |
| `transformers/` (7) | 7 | 7 | 7 | – | 7 + build-apps |
| `mock_receivers/` (3 Python) | 3 | 3 | 3 | – | 3 + build-apps |
| `message_processing/` (2) | 2 | 2 | 2 | – | 2 + build-apps |
| `lookup_service`, `dashboard` | 2 | 2 | 2 | dashboard (3.14) | 2 |
| `dev_tools/` (buswatch, integration_hub_tester, promslens, ultra7) | 4 | 1 (buswatch) | 1 (buswatch) | promslens, ultra7 (3.14) | – |

The shared libs without `[tool.mypy] python_version` are event_logger_lib, field_utils_lib, health_check_lib, metric_sender_lib, processor_manager_lib and transformer_base_lib. Together with integration_hub_tester, promslens and ultra7, that makes the 9 projects missing from the 30 total.

### 2.3 Docs and instructions that state "3.13"

- `.github/copilot-instructions.md:11`, `:46`
- `AGENTS.md:97`, `:119`, `:150`, `:249`
- `CLAUDE.md:44`, `README.md:234`
- `docs/TRAINING.md:858`, `:862`
- `docs/SOAP_SERVER_SPIKE.md:99`, `docs/REFERENCE_DATA_LOOKUP_API_PROMPT.md:69`, `:72`, `docs/PODMAN_CORPORATE_CA_FIX.md:9-11,45,140,145,221` (historic examples, low priority)
- `.agents/skills/security-review/SKILL.md:97` (Dockerfile convention check), `.agents/skills/feature-challenge/SKILL.md:71`, `.agents/skills/pr-quality-gate/SKILL.md:68`
- `shared_libs/hl7_validation/README.md:208`, `dev_tools/integration_hub_tester/README.md:31`, `dev_tools/ultra7/README.md:33-39`, `dev_tools/ultra7_plan.md:18`, `dev_tools/scripts/quality_fix.md:233,594-596`

---

## 3. Language and stdlib changes relevant to this repo

Source for everything in this section: [What's New in Python 3.15](https://docs.python.org/3.15/whatsnew/3.15.html) (sections *Removed*, *Deprecated*, *Porting to Python 3.15*, *Other language changes*, *Improved modules*). Repo grep covered all tracked `*.py` files.

### 3.1 Removals: **no repo hits**

Searched for every 3.15 removal: `sre_compile/sre_parse/sre_constants`, `glob.glob0/glob1`, `PurePath.is_reserved`, `Loader.load_module`, `importlib.resources.files(package=…)`, `co_lnotab`, `CGIHTTPRequestHandler`, `platform.java_ver`, `typing.no_type_check_decorator`, `NamedTuple("X", a=int)`, `TypedDict("TD")`, `ctypes.SetPointerType`, `ByteString`. All 0 hits.

- `datetime.strptime()` now **raises** when `%d` appears without a year. All 6 call sites include `%Y`: `servers/hl7_server/hl7_server/custom_validation/phw_validation.py:22`, `transformers/hl7_phw_transformer/hl7_phw_transformer/datetime_transformer.py:5-11`, `transformers/xml_fhir_proms_transformer/xml_fhir_proms_transformer/mappers/mapping_utils.py:17-23`. ✅ Safe.
- `importlib.resources.files()` is used without the removed `package=` kwarg (`shared_libs/hl7_validation/hl7_validation/schemas.py:4`). ✅
- `threading.RLock()` is called with no args (`shared_libs/health_check_lib/health_check_lib/health_check_server.py:32`). ✅

### 3.2 UTF-8 default encoding (PEP 686)

3.15 makes UTF-8 the default for `open()` and similar calls when no `encoding` is given, regardless of locale. `PYTHONUTF8=0` / `-X utf8=0` restores the old behaviour ([What's New: Other language changes](https://docs.python.org/3.15/whatsnew/3.15.html#other-language-changes), [PEP 686](https://peps.python.org/pep-0686/)).

- **Containers:** no change. The images already set `LANG=C.UTF-8` ([docker-library Dockerfile](https://raw.githubusercontent.com/docker-library/python/master/3.15/slim-bookworm/Dockerfile)), so the locale encoding is already UTF-8.
- **HL7/XML parsing:** no impact. HL7 is decoded from MLLP bytes and XML goes through xmlschema/defusedxml/lxml with explicit encodings.
- **Windows dev machines (cp1252 → UTF-8):** the only behavioural change. Affected `open()` / `write_text()` calls without `encoding=`:
  - `local/generate_secrets.py:2`
  - `shared_libs/event_logger_lib/setup.py:8`, `shared_libs/message_bus_lib/setup.py:12`, `shared_libs/metric_sender_lib/setup.py:8` (README `long_description`)
  - several tests (`dashboard/tests/test_http_performance.py:20`, `dev_tools/scripts/tests/test_quality_report.py:51…476`, `servers/rest_server/tests/test_app_config.py:222`)
  - All of these write or read ASCII/UTF-8 content, so the change is a **fix** rather than a regression. Recommendation: add explicit `encoding="utf-8"` (ruff `PLW1514`) so behaviour stays identical on 3.13 and 3.15 during the transition.

### 3.3 Other changes checked against repo usage

| Area | 3.15 change | Repo usage | Impact |
|---|---|---|---|
| `socketserver` / MLLP | Only `__version__` deprecated | `hl7apy.mllp.MLLPServer` (`servers/hl7_server/hl7_server/size_limited_mllp_server.py:7-15`, mock receivers), `dev_tools/ultra7/ultra7/mock_receiver.py:5,45` | None. hl7_server and mock receiver suites pass on 3.15. |
| `ssl` | New group/sigalg APIs. 3.15.2 rejects compromised eMudhra intermediates. | `dashboard/dashboard/app.py:9,53,98,105` (cert export) | None expected. Corporate CA chains should be checked once in DEV. |
| `asyncio` | Policy APIs and `asyncio.iscoroutinefunction` pending removal in **3.16** | 0 hits | None |
| `sqlite3` | `connect()` kwargs-only | 0 hits | None |
| `typing` | `ByteString` warns on import; Protocol param checks | 0 hits | None |
| `unittest` | `assertWarns*` no longer swallows unrelated warnings | 0 hits | None |
| `contextlib` | `@contextmanager` used *as a decorator* on generators/coroutines now stays open | 5 `@asynccontextmanager` are FastAPI lifespans, not decorators (`lookup_service/lookup_service/app.py:139`, `servers/rest_server/rest_server/rest_server_application.py:124,153`) | None |
| `base64` | `urlsafe_b64decode` padding no longer required | Only `b64decode(..., validate=True)` (`lookup_service/lookup_service/security.py:152`, `mock_receivers/http_mock_receiver/http_mock_receiver/cdr_handler.py:98`) | None |
| `argparse` | `-f/-foo` dest inference | No single-dash long options | None |
| `xml.etree.iterparse` | ResourceWarning if not closed | 0 hits | None |
| `unicodedata` | Unicode **17.0** data | Indirect, via `elementpath` | 🔴 See §4. Breaks elementpath 4.8.0. |
| `re.match` | Soft-deprecated (no removal planned) | Widely used | None (optional `prefixmatch` later) |

A DeprecationWarning sweep (`PYTHONWARNINGS=always::DeprecationWarning`) over 11 core suites on 3.15.3 found **no new 3.15 warnings from repo code**. The only warnings came from starlette/anyio test clients, and those are not version-specific.

---

## 4. Third-party dependency compatibility

### 4.1 Method

1. PyPI JSON API (`https://pypi.org/pypi/<pkg>/json`, queried 2026-12-30): latest version, `requires_python`, classifiers, and wheel tags.
2. Lockfile wheel analysis: for each of the 39 `uv.lock` files, find locked packages with native wheels and **no `cp315` or `abi3` wheel**.
3. **Empirical smoke test** on Windows with CPython 3.15.3: `uv sync --locked --python 3.15 --all-groups` into isolated venvs (repo untouched), then each component's tests (pytest where installed, otherwise `unittest discover`). Failing suites were re-run on 3.13 to separate pre-existing failures.

### 4.2 Smoke-test results (current locks, unchanged)

| Result | Components |
|---|---|
| ✅ sync + tests pass | message_replay_job, message_store_service, hl7_mock_receiver, hl7_topic_mock_receiver, http_mock_receiver, db_sender, db_sender_trrr, hl7_subscription_sender, rest_sender, soap_subscription_sender, lookup_service, all 7 transformers, event_logger_lib, field_utils_lib, lookup_client_lib, message_bus_lib, metric_sender_lib, otel_lib, processor_manager_lib, transformer_base_lib, wrds_service |
| 🔴 tests fail **because of 3.15** (elementpath/Unicode 17) | hl7_validation (11 errors), hl7_message_processor (2), hl7_server (4), hl7_sender (1), rest_server (11), soap_sender (2), ultra7 (3). **All pass after `xmlschema==4.3.2` + `elementpath==5.1.4`.** |
| 🔴 sync fails | buswatch: `pydantic-core 2.41.5` sdist build fails (PyO3 0.26 "newer than maximum supported 3.14") |
| ⚪ pre-existing, not 3.15 | integration_hub_tester (`uv.lock` out of date vs `pyproject.toml`, fails `--locked` on any Python); dashboard (2 fails), promslens (5 fails), health_check_lib (2 Windows socket timeouts), ultra7 `test_endpoint_connection` (missing fixture). All reproduce identically on 3.13. |

⚠️ On the dev machine (MSVC + Rust installed) `cffi 2.0.0`, `markupsafe 3.0.3`, `pyodbc 5.3.0`, `pydantic-core 2.46.x`, `pyyaml 6.0.x` and `librt 0.8.1` **compiled from sdist**. In `python:*-slim-bookworm`, none of our Dockerfiles install gcc, Rust or `libffi-dev` (verified by grep). The impact differs by package:

- **Required native runtime extensions** (`cffi`, `pyodbc`, `pydantic-core`): no pure-Python fallback, so **`docker build` would fail**. These must be upgraded to versions with `cp315` wheels.
- **Optional speedups** (`markupsafe 3.0.3`): its `setup.py` catches the failed C build and retries without the extension ([markupsafe 3.0.3 setup.py](https://github.com/pallets/markupsafe/blob/3.0.3/setup.py)). The build succeeds, just without the speedup. Upgrade to 3.0.4 for the faster wheel, but it is not a blocker.
- **Dev-only** (`pyyaml` via bandit, `librt` via mypy): all 24 Dockerfiles run `uv sync --locked --no-dev`, so images never install these. They only affect CI and dev machines, which install dev groups.

### 4.3 Locked packages without cp315 wheels, by impact

| Package (locked) | Fixed in (has cp315 wheels) | Runtime in | Notes / source |
|---|---|---|---|
| **xmlschema 3.4.3 → elementpath 4.8.0** | xmlschema **4.3.0+** (latest 4.3.2) + elementpath **5.1.0+** (latest 5.1.4) | hl7_validation, hl7_message_processor, hl7_server, hl7_sender, soap_sender, rest_server, ultra7, integration_hub_tester | Pure Python, but fails on import on 3.15. Hard pin `"xmlschema==3.4.3"` at `shared_libs/hl7_validation/pyproject.toml:21` and `shared_libs/hl7_message_processor/pyproject.toml:20`. xmlschema 3.x requires `elementpath<5`. [elementpath changelog v5.1.0](https://github.com/sissaschool/elementpath/blob/master/CHANGELOG.rst): "add Python 3.15 support". [xmlschema changelog v4.3.0](https://github.com/sissaschool/xmlschema/blob/master/CHANGELOG.rst): "add development support for Python 3.15". v4.0.0 reworked the internal decode/encode API, so a **major bump**; our tests pass. |
| **cffi 2.0.0** | 2.1.0+ (latest 2.1.1) | 17 locks (via `cryptography`/`azure-identity`), e.g. hl7_server, hl7_sender, transformers, message_store | [PyPI cffi](https://pypi.org/project/cffi/) |
| **pyodbc 5.3.0** | 5.4.0+ (latest 5.5.0) | db_sender, message_store_service, message_replay_job | [PyPI pyodbc](https://pypi.org/project/pyodbc/). The constraint `pyodbc>=5.2.0` already allows it. |
| **pydantic-core 2.41.5 / 2.46.4 / 2.46.5** | 2.50.x via **pydantic 2.14.0+** | lookup_service, rest_server, http_mock_receiver, xml_fhir_proms_transformer, buswatch | [pydantic HISTORY v2.14.0](https://github.com/pydantic/pydantic/blob/main/HISTORY.md): "adds support for Python 3.15". [PyO3 0.29/0.30 changelog](https://github.com/PyO3/pyo3/blob/main/CHANGELOG.md): 3.15 support. buswatch also pins `fastapi==0.136.3` and the others pin `fastapi==0.136.3`/`starlette==1.3.1`/`uvicorn==0.37.0`, which may need to move with pydantic. |
| markupsafe 3.0.3 *(not a blocker)* | 3.0.4 | dashboard, buswatch | Optional C speedup; falls back to pure Python if the build fails ([setup.py](https://github.com/pallets/markupsafe/blob/3.0.3/setup.py)). Upgrade recommended for performance only. [PyPI markupsafe](https://pypi.org/project/MarkupSafe/) |
| pyyaml 6.0.2/6.0.3 *(not a Docker blocker)* | 6.0.4+ (latest 6.0.5) | dev only (bandit) | Excluded from images by `--no-dev`. Affects CI/dev installs only. [PyPI PyYAML](https://pypi.org/project/PyYAML/) |
| librt 0.8.1 *(not a Docker blocker)* | 0.15+ | dev only (mypy 1.19) | Excluded from images by `--no-dev`. Goes away with the mypy bump in Phase 1. [PyPI librt](https://pypi.org/project/librt/) |
| wrapt 1.17.3, charset-normalizer ≤3.4.9, frozenlist 1.8.0, mypy 1.18/1.19, coverage 7.13.5 | – | various | Have a `py3-none-any` pure-Python fallback, so they install fine (slower). Upgrade anyway. |
| backports-zstd 1.8.0 | n/a | dashboard | Marker `<3.14`, so not installed on 3.15. |

### 4.4 Latest-version support for direct dependencies (PyPI, 2026-12-30)

✅ = cp315 wheel or 3.15 classifier; ◻ = pure Python with no 3.15 classifier yet (works in smoke test).

| Package | Latest | 3.15 | | Package | Latest | 3.15 |
|---|---|---|---|---|---|---|
| azure-servicebus | 7.15.0 | ◻ (pure) | | cryptography | 51.0.1 | ✅ cp315 + abi3 |
| azure-identity | 1.27.1 | ✅ classifier | | cffi | 2.1.1 | ✅ cp315 |
| azure-core | 1.41.0 | ◻ | | pyodbc | 5.5.0 | ✅ cp315 |
| azure-cosmos | 4.17.2 | ◻ | | pydantic / pydantic-core | 2.14.4 / 2.50.5 | ✅ |
| azure-monitor-opentelemetry | 1.8.13 | ◻ | | lxml *(transitive only)* | 6.2.1 | ✅ cp315 |
| azure-monitor-query / -querymetrics | 2.0.0 / 1.0.0 | ◻ | | msgpack | 1.2.4 | ✅ cp315 |
| azure-keyvault-secrets, azure-mgmt-* | 4.12 / 5.1 / 10.0 | ◻ | | aiohttp | 3.14.5 | ✅ cp315 |
| azure-communication-email | 1.1.0 | ◻ | | psutil | 7.2.2 | ✅ abi3 |
| opentelemetry-api/sdk | 1.46.2 | ✅ | | markupsafe / pyyaml | 3.0.4 / 6.0.5 | ✅ cp315 |
| hl7apy | 1.3.5 (2024-03) | ◻ classifiers ≤3.12 | | hl7 | 0.6.1 | ✅ |
| xmlschema / elementpath | 4.3.2 / 5.1.4 | ✅ | | defusedxml | 0.7.1 | ◻ (pure) |
| fhir.resources | 8.4.0 | ✅ | | flask / werkzeug / jinja2 | 3.1.3 / 3.1.9 / 3.1.6 | ◻ (pure) |
| fastapi / starlette | 0.170.4 / 1.11.2 | ✅ | | flask-babel / flask-compress | 5.1.0 / 1.26 | ◻ / ✅ |
| uvicorn | 0.58.0 | ✅ | | gunicorn | 27.0.1 | ◻ (pure) |
| requests / urllib3 / idna / certifi | 2.34.2 / 2.8.1 / 3.22 / 2026.11.20 | ✅ | | hishel / websocket-client | 2.1.0 / 1.9.2 | ◻ |
| ruff | 0.17.8 | ✅ | | mypy | 2.5.0 | ✅ cp315 |
| bandit | 1.9.4 | ◻ (runs on 3.15) | | pytest / pytest-cov / coverage | 9.2.0 / 7.1.0 / 7.18.1 | ✅ / ◻ / ✅ |
| pyinstaller (ultra7) | 6.22.3 | ✅ (`<3.16`) | | uv | 0.14.0 | ✅ |

All data comes from `https://pypi.org/pypi/<name>/json`. **pymssql is not used** in the repo; it was checked anyway (2.6.0 has cp315). **hl7apy** has had no release since 2024-03 and declares nothing past 3.12. It is pure Python and passes our MLLP/parse tests on 3.15, but it is an **unmaintained-dependency risk** to track.

**ODBC driver:** `msodbcsql18` is installed from `packages.microsoft.com/debian/12/prod bookworm` in `senders/db_sender/Dockerfile:22`, `senders/db_sender_trrr/Dockerfile:13`, `message_processing/message_store_service/Dockerfile:24` and `message_processing/message_replay_job/Dockerfile:24`. This is independent of the Python version, so nothing changes if we stay on bookworm. A trixie move needs the repo line switched to `debian/13/prod trixie`, where `msodbcsql18` 18.7.1.1 is published.

---

## 5. Tooling

| Tool | Repo pin | 3.15 status | Action |
|---|---|---|---|
| **uv** | Docker `ghcr.io/astral-sh/uv:latest`; local dev had 0.12.17 | Latest 0.14.0 ([PyPI](https://pypi.org/project/uv/)). Local 0.12.17 only offered `3.15.0rc2` for download (observed via `uv python list`), so older uv can't fetch 3.15.x final. | Devs: `uv self update`. Docker unaffected (uses the image's interpreter). |
| **ruff** | 0.14.8–0.15.1 | Runs on 3.15, but `--target-version py315` is **rejected** by 0.14.9 (observed). py315 support and Unicode 17 landed in **0.17.0** ([ruff CHANGELOG](https://github.com/astral-sh/ruff/blob/main/CHANGELOG.md)). | Bump to ≥ 0.17.x. Expect new findings from rule changes between 0.14 and 0.17 (e.g. `UP035`). |
| **mypy** | 1.18.2 / 1.19.1 | 1.18.2 runs on 3.15 through its pure-Python wheel and passed on hl7_server (observed). Official 3.15 support is **mypy 2.4** ([mypy CHANGELOG](https://github.com/python/mypy/blob/master/CHANGELOG.md)). Latest is 2.5.0 with cp315 wheels. | Bump to ≥ 2.4. mypy 2.x is a major version, so budget for new type errors. |
| **bandit** | 1.9.2–1.9.3 | Runs on 3.15 (observed, same findings as 3.13). Latest 1.9.4 ([PyPI](https://pypi.org/project/bandit/)). | Optional bump |
| **pytest / unittest** | pytest ≥ 8.3 | pytest 9.2.0 declares 3.15 ([PyPI](https://pypi.org/project/pytest/)) | None required |
| **ADO agents** | ⚠️ **Unverified.** Our pipelines don't use Microsoft-hosted agents. `pr-validation.yml:39,48` and `code-coverage.yml:23,32` select the managed pool `UKS-DHCW-IH-DEV-ADOManagedPool`, and every component build pipeline (e.g. `hl7server-build.yml:25,52`) passes `POOL_NAME`, so the template's `vmImage: 'ubuntu-latest'` branch (`pipeline-ado/templates/code-quality-template.yml:33-36`) is never taken. Python runs through `UsePythonVersion@0`. | Microsoft-hosted Ubuntu 24.04 preinstalls **3.15.2** ([runner-images Ubuntu2404-Readme](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md)), and the tool-cache manifest has **3.15.3** ([actions/python-versions manifest](https://github.com/actions/python-versions/blob/main/versions-manifest.json)). **This does not establish availability in our managed pool**, which depends on the pool's configured image and tool cache. | Before Phase 4, run a throwaway pipeline on the managed pool with `UsePythonVersion@0` / `versionSpec: '3.15'`. If it fails, either update the pool image or install the interpreter with `uv python install 3.15`. The uv cache key includes the version, so the first run is a cold cache. |

---

## 6. Impacts, risks and recommended plan

### 6.1 Risks

| # | Risk | Severity | Mitigation |
|---|---|---|---|
| R1 | xmlschema 3 → 4 major bump on the HL7 validation path (hl7_server, rest_server, senders) | **High** | Upgrade first, on 3.13 (xmlschema 4.3.x still supports 3.10+). Run the full hl7_validation XSD suite and replay real DEV traffic. `shared_libs/hl7_message_processor/hl7_message_processor/validator.py:3-5` deliberately surfaces only the xmlschema error `reason`/`path` so that PII stays out of NACKs. Re-verify that this **PII-safety guarantee** and the NACK text are unchanged under xmlschema 4. |
| R2 | Docker build fails on required native runtime deps without `cp315` wheels (no compiler in slim images) | High (but certain to be found by CI) | `uv lock --upgrade` per project. Add a wheel-availability check (see §6.4). Note that `uv sync` has no `--only-binary` option (that is a `uv pip` option), so the check uses `uv export` + `uv pip compile`. |
| R2a | Managed ADO pool may not have Python 3.15 in its tool cache | Medium | Verify on `UKS-DHCW-IH-DEV-ADOManagedPool` before Phase 4 (see §5). |
| R3 | pydantic 2.14 / fastapi 0.17x / starlette / uvicorn bumps (rest_server, lookup_service, http_mock_receiver, proms transformer, buswatch) | Medium | Bump together. FastAPI/Starlette changes can alter error responses, so re-run API contract tests. |
| R4 | mypy 2.x and ruff 0.17 produce new findings in 39 projects | Medium (effort) | Bump tools in a separate PR from the runtime bump. Use `dev_tools/scripts/run-all-*.sh`. |
| R5 | hl7apy unmaintained, no declared 3.15 support | Medium (long-term) | Works today. Add to the dependency watch list and consider vendoring or an alternative before 3.16. |
| R6 | Windows dev encoding change (PEP 686) | Low | Add explicit `encoding=` on the ~10 call sites in §3.2 |
| R7 | Stale `dev_tools/integration_hub_tester/uv.lock` | Low (pre-existing) | Re-lock as part of the sweep |
| R8 | New ssl eMudhra blocklist (3.15.2) | Low | Verify outbound TLS to MPI/WRRS/SOAP endpoints in DEV |
| R9 | Azure SDKs don't yet declare 3.15 (servicebus, cosmos, monitor) | Low | Pure Python, and the smoke test passed. Watch release notes. |

### 6.2 Phased plan

1. **Phase 0 – de-risk on 3.13 (no Python bump), ~2–3 days**
   - Unpin and upgrade `xmlschema` → 4.3.x (elementpath 5.1.x) in `hl7_validation` and `hl7_message_processor`. Re-lock their dependants.
   - `uv lock --upgrade-package` for `cffi`, `pyodbc`, `pydantic`/`pydantic-core` (+ fastapi/starlette/uvicorn where pinned), `markupsafe`, `pyyaml`, `librt`. Fix the stale integration_hub_tester lock.
   - Ship through the normal pipeline on 3.13. Every one of these versions still supports 3.13, so this phase is independently releasable.
2. **Phase 1 – tooling, ~1–2 days**: ruff ≥ 0.17, mypy ≥ 2.4, bandit 1.9.4 across all `pyproject.toml` dev groups. Fix new findings. Add `encoding="utf-8"` where §3.2 lists it.
3. **Phase 2 – shared_libs on 3.15, ~1 day**: set `[tool.mypy] python_version = "3.15"`, run each lib's `check.sh` / `uv run python -m unittest discover tests` under `uv run --python 3.15`, and regenerate locks.
4. **Phase 3 – services and images, ~1–2 days**: 24 Dockerfiles → `python:3.15-slim-bookworm` (pin the digest or `3.15.3-…` for reproducibility). Update `.python-version` ×4. `uv lock` every project. Build every image locally and run the `local/` compose profiles end-to-end (phw/paris/chemo/pims-to-mpi, risp-to-wrrs, replay).
5. **Phase 4 – pipelines, ~0.5 day**: first confirm Python 3.15 is available on the managed pool `UKS-DHCW-IH-DEV-ADOManagedPool` (§5). Then set the 44 `pythonVersion: '3.15'` entries + the template default. Update `run-all-mypy.sh` and the pr-quality-gate skill.
6. **Phase 5 – deploy and soak**: DEV → TEST with replayed real traffic for MLLP ingress, SQL senders (pyodbc + msodbcsql18) and outbound TLS, then PROD. Container image tags make rollback straightforward.
7. **Phase 6 – docs and cleanup, ~0.5 day**: the §2.3 files. Optionally raise `requires-python` to `>=3.15` once all environments run 3.15. Optional later: move bookworm → trixie (change the msodbcsql18 apt line to `debian/13`).

**Effort: about 6–9 dev-days** across the team plus environment soak time. Most of it is dependency bumps, tool-finding fixes and image regression testing, not Python-language changes.

### 6.3 Open questions

1. Do we bump `requires-python` to `>=3.15` (a single supported version, smaller locks) or keep `>=3.13` during transition? Recommendation: keep `>=3.13` until PROD is on 3.15.
2. Bookworm vs trixie: do it in the same change or separately? Recommendation: separately. Bookworm 3.15 images are still published, and trixie changes the msodbcsql18 apt source.
3. Is any SoW or assurance (DSPT/CAB) needed for a runtime change on clinical-message services?
4. Do we want a long-term replacement or ownership plan for **hl7apy** (unmaintained since 2024)?
5. Should CI enforce wheel-only third-party runtime deps (the §6.4 check) to catch future sdist regressions early?
6. ~~Is there a Terraform-side image or tag pin in `Integration-Hub-Terraform` that also needs updating?~~ **Answered in §7.2:** no. Images are referenced by environment tag only.

### 6.4 Proposed wheel-availability check (CI or local)

`--only-binary` is a `uv pip` option, not a `uv sync` option, and `uv sync --no-build` would also refuse to build our own local projects and `shared_libs` path dependencies. Instead, export only the **third-party runtime** requirements and resolve them wheel-only against the Linux image's platform. This runs on any OS, with no Docker or Linux needed:

```bash
cd <component>
uv export --locked --no-dev --no-emit-project --no-emit-local --no-hashes -o /tmp/req.txt
uv pip compile /tmp/req.txt --no-deps \
  --python-version 3.15 --python-platform x86_64-manylinux_2_36 \
  --only-binary :all: -o /dev/null
```

`manylinux_2_36` matches bookworm's glibc 2.36. Verified 2026-12-30 on `servers/hl7_server` with uv 0.12.17. With the current lock it fails as expected: *"cffi==2.0.0 has no usable wheels … building from source is disabled"*. With `cffi==2.1.1` substituted, it passes.

Caveat: this flags **all** sdist-only packages, including optional-speedup ones such as `markupsafe 3.0.3` (§4.2), which would actually still install. Treat those as warnings, or upgrade them anyway.

---

## 7. Companion repositories

Neither repo blocks the Beta upgrade. Both were checked on 2026-12-30 with CPython 3.15.3 (Windows) plus a wheel-only resolve for Linux, using the §6.4 method.

### 7.1 Integration-Hub-tests

| Item | Finding |
|---|---|
| Python pins | **Inconsistent.** `3.10` in `ado-pipelines/templates/run-e2e-flow-tests.yml:18` (E2E default) and `.github/workflows/lint.yml:15`. `3.13` in `integration-hub-load-tests-pipeline.yml:63` and `integration-hub-performance-tests-pipeline.yml:51`. Floating `3.x` in `integration-hub-test-plan-sync-pipeline.yml:25`. |
| ⚠️ Python 3.10 | **Already end-of-life (2026-10-01)** per the [devguide versions](https://devguide.python.org/versions/) page. The E2E suite and lint CI run on an unsupported interpreter today, regardless of 3.15. |
| Dependencies | `requirements.txt:1-12`: mostly unpinned (`>=` or none), **no lockfile**. Includes compiled transitive deps through `locust` (`gevent`, `greenlet`, `pyzmq`, `psutil`, `msgpack`, `brotli`) and `pandas` (`numpy`). |
| Wheel availability | ✅ `uv pip compile --only-binary :all: --python-version 3.15` resolves for **both** `x86_64-manylinux_2_36` and `x86_64-pc-windows-msvc`, e.g. locust 2.49.0, gevent 26.9.0, greenlet 3.5.6, pandas 3.1.2, numpy 2.6.0, pyzmq 27.3.0, hl7apy 1.3.5, azure-servicebus 7.15.0. |
| Smoke test | ✅ Installed into a fresh 3.15.3 venv. `import locust, gevent, pandas, hl7apy, azure.servicebus` succeeded, and `pytest --collect-only` collected **320 tests**, with no errors. The tests were not *executed*, because they need deployed DEV/TEST endpoints. |
| Coupling to Beta | None at the interpreter level. The tests talk to deployed services over MLLP/HTTP/Service Bus, so their Python version is independent. They are the tooling for the Phase 5 DEV/TEST soak, though, so they must stay runnable. |

**Recommended actions (~0.5–1 day):**
1. Replace `3.10` with the target version in the E2E template and lint workflow. This is worth doing now, separately from 3.15, because 3.10 is EOL.
2. Align all pipelines on one version, and replace floating `3.x` with an explicit version.
3. Pin or lock dependencies (e.g. migrate to `pyproject.toml` + `uv.lock` like Beta). Unpinned `>=` means the resolved set changes over time. That is why it resolves cleanly on 3.15 today, but it is also not reproducible.
4. Run a full E2E pass on 3.15 against DEV during Phase 5.

### 7.2 Integration-Hub-Terraform

| Item | Finding |
|---|---|
| Service images | **No Python coupling.** `.tf` files reference Beta images by **environment tag** only, e.g. `flow_chemocare_to_mpi.tf:9` → `${local.image_name_hl7_server}:chemo-${local.image_environment}`. No Python version or base-image pin exists in `.tf`/`.tfvars`. Beta's 3.15 images roll out through the normal release pipeline with **no Terraform change**. This answers open question 6. |
| Helper scripts | `scripts/generate-flows` (stdlib + optional `watchdog`), Dockerfile `FROM python:3.12-slim` (line 1). `scripts/terraform-explorer` (`python-hcl2==8.1.4` → `lark`, `regex`), Dockerfile `FROM python:3.13-slim` (line 1). |
| Pipeline pins | Explicit `3.13`: `pipeline-ado/pr-validation.yml:240`, `pipeline-ado/generate-flows-diagram.yml:19`. Floating `3.x`: `pr-validation.yml:130,211`, `templates/terraform-job-template.yml:100`, `templates/terraform-plan-template.yml:100`. These will silently move to 3.15 once the agent image provides it. |
| Agent skills/docs | `uv run --python 3.13` in `.agents/skills/terraform-flow-audit/SKILL.md:22,71` and in Beta's `.agents/skills/pr-quality-gate/SKILL.md:68` |
| Wheel availability | ✅ `terraform-explorer` deps resolve wheel-only for 3.15 on Linux (`python-hcl2` 8.1.4, `lark` 1.3.1, `regex` 2026.12.32). `python-hcl2` declares classifiers only up to 3.13 but is pure Python. |
| Smoke test | ✅ On 3.15.3: `generate-flows` unittest **25/25 OK**, `terraform-explorer` unittest **28/28 OK**. |

**Recommended actions (~0.5 day, optional):**
1. Bump both helper Dockerfiles and the explicit `3.13` pipeline pins to the agreed version. `generate-flows` on 3.12 is also inconsistent with the rest.
2. Decide whether floating `3.x` is acceptable. Pinning it avoids an unplanned interpreter change when the managed pool image updates.
3. Update the `uv run --python 3.13` references in both repos' agent skills.

**Revised total effort (all three repos): about 7–10.5 dev-days** plus DEV/TEST soak.

---

## Appendix: How the smoke test was run (reproducible, repo untouched)

```powershell
# per project, isolated venv outside the repo
$env:UV_PROJECT_ENVIRONMENT = "<scratch>\venvs\<project>"
$env:UV_PYTHON_DOWNLOADS = "never"
uv sync --locked --python 3.15 --all-groups
<venv>\Scripts\python.exe -m pytest -q tests        # or: -m unittest discover tests
# xmlschema fix verification
uv pip install --python <venv>\Scripts\python.exe --no-deps xmlschema==4.3.2 elementpath==5.1.4
```

Environment: Windows, CPython 3.15.3, uv 0.12.17, 2026-12-30. Caveat: Windows wheels differ from manylinux. The Docker build result for sdist-only packages is inferred from the absence of a compiler in our Dockerfiles, not from an actual Linux build (Docker/Podman were not available on this machine).
