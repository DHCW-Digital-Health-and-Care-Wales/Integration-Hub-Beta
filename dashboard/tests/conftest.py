"""Shared pytest fixtures for the dashboard test suite.

Unit tests must be hermetic — they must never reach a live Azure Cosmos account or
the local emulator. Because ``dashboard/.env`` configures ``COSMOS_ENDPOINT`` for local
development, an autouse fixture disables Cosmos persistence for every test by default so
alarm config/state reads simply return empty (mirroring the previous "missing JSON file"
behaviour). Tests that specifically exercise :mod:`dashboard.services.cosmos_store` opt
back in by patching the endpoint explicitly within the test.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

from dashboard.services import (
    alarm_base,
    alarm_pauses,
    arm,
    azure_monitor,
    cache,
    contacts_store,
    cosmos_store,
    email_service,
    flows,
    service_bus,
)


def _reset_caches() -> None:
    cosmos_store._reset_client_for_tests()
    service_bus._reset_client_for_tests()
    flows._reset_flows_for_tests()
    azure_monitor._reset_clients_for_tests()
    arm._reset_client_for_tests()
    email_service._reset_clients_for_tests()
    cache.reset_for_tests()
    alarm_base.invalidate_config_cache()
    alarm_base.reset_local_state_for_tests()
    alarm_pauses.invalidate_pauses_cache()
    contacts_store.invalidate_contacts_cache()


@pytest.fixture(scope="session", autouse=True)
def _compile_translations() -> None:
    """Compile gitignored ``.mo`` catalogs from ``.po`` sources so i18n tests pass on fresh CI checkouts."""
    translations_dir = Path(__file__).resolve().parent.parent / "translations"
    for po_path in translations_dir.glob("*/LC_MESSAGES/*.po"):
        mo_path = po_path.with_suffix(".mo")
        if mo_path.exists() and mo_path.stat().st_mtime >= po_path.stat().st_mtime:
            continue
        with po_path.open("rb") as po_file:
            catalog = read_po(po_file, locale=po_path.parents[1].name)
        with mo_path.open("wb") as mo_file:
            write_mo(mo_file, catalog)


@pytest.fixture(autouse=True)
def _disable_cosmos() -> Generator[None, None, None]:
    """Keep tests hermetic regardless of local ``dashboard/.env`` settings."""
    _reset_caches()
    with (
        patch.object(cosmos_store.config, "COSMOS_ENDPOINT", ""),
        patch.object(cosmos_store.config, "DEMO_MODE", False),
    ):
        yield
    _reset_caches()
