from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from azure.core.exceptions import AzureError

from lookup_service.errors import BackendUnavailableError
from lookup_service.models import UploadInfo
from lookup_service.store.cosmos_store import MAX_BATCH_BYTES, MAX_BATCH_OPERATIONS, CosmosTableStore, _batches
from tests.helpers import codes_definition, make_row, make_settings


class BatchingTests(unittest.TestCase):
    def test_splits_at_operation_limit(self) -> None:
        operations = [("upsert", ({"id": str(i)},)) for i in range(250)]
        sizes = [len(batch) for batch in _batches(operations)]
        self.assertEqual(sizes, [MAX_BATCH_OPERATIONS, MAX_BATCH_OPERATIONS, 50])

    def test_splits_at_byte_limit(self) -> None:
        big = "x" * (MAX_BATCH_BYTES // 3)
        operations = [("upsert", ({"id": str(i), "v": big},)) for i in range(5)]
        batches = _batches(operations)
        self.assertEqual([len(batch) for batch in batches], [2, 2, 1])

    def test_empty(self) -> None:
        self.assertEqual(_batches([]), [])


class _EmptyAsyncIterator:
    def __aiter__(self) -> _EmptyAsyncIterator:
        return self

    async def __anext__(self) -> Any:
        raise StopAsyncIteration


class CosmosStoreUnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_replace_table_maps_taskgroup_azure_error_to_backend_unavailable(self) -> None:
        settings = make_settings(cosmos_endpoint="https://localhost:8081", cosmos_key="k",
                                 cosmos_disable_ssl_verify=True)
        store = CosmosTableStore(settings)
        rows_container = MagicMock()
        rows_container.query_items.return_value = _EmptyAsyncIterator()
        rows_container.execute_item_batch = AsyncMock(side_effect=AzureError("throttled"))
        config_container = MagicMock()
        store._rows = rows_container
        store._config = config_container

        with self.assertRaises(BackendUnavailableError) as ctx:
            await store.replace_table(codes_definition(), [make_row("A", label="1")], UploadInfo("tester", "a.csv"))
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.table, "codes")

    async def test_open_with_managed_identity_verifies_both_containers(self) -> None:
        settings = make_settings(environment="DEV", cosmos_endpoint="https://acct.documents.azure.com:443/")
        rows_container = MagicMock()
        rows_container.read = AsyncMock(side_effect=AzureError("rows container missing"))
        config_container = MagicMock()
        config_container.read = AsyncMock(return_value={})
        database = MagicMock()
        database.get_container_client.side_effect = [rows_container, config_container]
        client = MagicMock()
        client.get_database_client.return_value = database
        client.close = AsyncMock()
        credential = MagicMock()
        credential.close = AsyncMock()

        with (
            patch("lookup_service.store.cosmos_store.CosmosClient", return_value=client),
            patch("lookup_service.store.cosmos_store.DefaultAzureCredential", return_value=credential),
        ):
            store = CosmosTableStore(settings)
            with self.assertRaises(BackendUnavailableError):
                await store.open()

        config_container.read.assert_awaited_once()
        rows_container.read.assert_awaited_once()
        client.close.assert_awaited_once()
        credential.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
