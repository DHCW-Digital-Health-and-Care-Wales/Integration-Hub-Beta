"""HTTP client for the PIMS -> MPI code translation served by ``lookup_service``.

The SBU PIMS ADT Mapping Document requires that certain PID fields are *enriched* before the
message is forwarded to the eMPI - the source code carried by PIMS (HL7 v2.3.1) is replaced with
the code the eMPI expects:

    | eMPI field | PID path       | Dataset       |
    |------------|----------------|---------------|
    | Gender     | PID.8          | gender        |
    | Marital    | PID.16.CE.1    | marital-status|
    | Ethnicity  | PID.22.CE.1    | ethnic-group  |
    | NHS status | PID.32         | nhs-status    |

The mapping data lives in the ``pims_to_mpi_codes`` table of ``lookup_service``, keyed on
(``code_type``, ``pims_code``). This module wraps the shared :class:`lookup_client_lib.LookupClient`
with PIMS-specific dataset definitions and target-code format validation. A mapping whose target is
blank resolves to ``""`` (leave the field unset).

Failure handling (see the user story's "Scenario 2 - Format unexpected and invalid"): any failure
to resolve a code - the API being unreachable, an auth failure, a non-2xx response, a missing
mapping, or a target code returned in an unexpected format - raises :class:`ReferenceDataLookupError`,
which is a ``ValueError`` subclass. The transformer pipeline (``transformer_base_lib.message_processor``)
catches ``ValueError``, logs the failure *with the message content* to the monitoring solution, and
does **not** acknowledge the message, so it (and every subsequent message on the FIFO session) stays
queued until the problem is resolved.
"""

from __future__ import annotations

import os
import re
from enum import Enum
from typing import Optional, Protocol, runtime_checkable

from lookup_client_lib import (
    HttpRequester,
    LookupBackendError,
    LookupClient,
    LookupNotFoundError,
    TokenCredential,
)

# Default client tuning. Kept small because the lookup is on the synchronous message-processing
# path - a slow reference-data API must not stall the FIFO session indefinitely.
_DEFAULT_TIMEOUT_SECONDS = 5.0
_DEFAULT_MAX_RETRIES = 3
_DEFAULT_RETRY_BACKOFF_SECONDS = 0.5

# lookup_service table holding every PIMS -> eMPI translation, keyed on (code_type, pims_code).
_LOOKUP_TABLE = "pims_to_mpi_codes"


class ReferenceDataLookupError(ValueError):
    """Raised when a reference-data code cannot be resolved to a valid target code.

    Subclasses ``ValueError`` so that ``transformer_base_lib.message_processor.process_message``
    treats it as a transformation failure: the message content is logged to the monitoring
    solution and the message is left on the queue (not acknowledged).
    """


class ReferenceDataset(Enum):
    """A reference-data table exposed by the lookup API.

    Each member carries:

    * ``path`` - the ``code_type`` key part identifying the dataset in the lookup table.
    * ``pattern`` - the format the resolved *target* code must match. The eMPI rejects malformed
      codes, so a value that does not match is treated as "returned in the incorrect format"
      (user story Scenario 2) and raises :class:`ReferenceDataLookupError`.

    The patterns below reflect the NHS/HL7 code systems the eMPI expects: short, delimiter-free
    tokens. They intentionally reject HL7 delimiter characters (``| ^ ~ \\ &``), whitespace and
    over-long values - the kinds of malformed output Scenario 2 guards against.
    """

    GENDER = ("gender", re.compile(r"^[A-Za-z0-9]{1,3}$"))
    MARITAL_STATUS = ("marital-status", re.compile(r"^[A-Za-z0-9]{1,4}$"))
    ETHNIC_GROUP = ("ethnic-group", re.compile(r"^[A-Za-z0-9]{1,4}$"))
    NHS_STATUS = ("nhs-status", re.compile(r"^[0-9]{1,2}$"))

    def __init__(self, path: str, pattern: re.Pattern[str]) -> None:
        self.path = path
        self.pattern = pattern


@runtime_checkable
class ReferenceDataLookup(Protocol):
    """Structural type for anything that can resolve a reference-data source code.

    The concrete :class:`ReferenceDataLookupClient` satisfies this protocol, as do the lightweight
    in-memory test doubles. Annotating the transformer and mappers with the protocol (rather than
    the concrete HTTP client) keeps them decoupled from the transport implementation and lets tests
    pass doubles that type-check under mypy without subclassing the real client.
    """

    def lookup(self, dataset: "ReferenceDataset", source_code: str) -> str: ...


class ReferenceDataLookupClient:
    """Resolves PIMS source codes to eMPI target codes via ``lookup_client_lib.LookupClient``.

    The client is thread-safe and is intended to be created once per process and reused for every
    message.

    REST contract (``lookup_service`` composite-key lookup):

        GET {base_url}/api/v1/lookup/pims_to_mpi_codes?key.code_type={dataset}&key.pims_code={source_code}
            200 -> {"value": "<target code, may be blank>", ...}
            404 -> mapping not found
            5xx -> transient server error (retried)
    """

    def __init__(
        self,
        base_url: Optional[str],
        *,
        audience: Optional[str] = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = _DEFAULT_MAX_RETRIES,
        retry_backoff_seconds: float = _DEFAULT_RETRY_BACKOFF_SECONDS,
        api_key: Optional[str] = None,
        http: Optional[HttpRequester] = None,
        credential: Optional[TokenCredential] = None,
        lookup_client: Optional[LookupClient] = None,
    ) -> None:
        if lookup_client is not None:
            self._client = lookup_client
        else:
            extra_headers = {"X-API-Key": api_key} if api_key else None
            self._client = LookupClient(
                base_url,
                audience=audience,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
                retry_backoff_seconds=retry_backoff_seconds,
                extra_headers=extra_headers,
                http=http,
                credential=credential,
            )

    @classmethod
    def from_env(cls) -> "ReferenceDataLookupClient":
        """Build a client from environment variables.

        Prefers the standard ``LOOKUP_SERVICE_*`` variables and falls back to the legacy
        ``REFERENCE_DATA_API_*`` names during transition:

        * ``LOOKUP_SERVICE_URL`` (fallback ``REFERENCE_DATA_API_BASE_URL``) - base URL of
          ``lookup_service`` (empty is tolerated at construction but fails fast on first lookup).
        * ``LOOKUP_SERVICE_AUDIENCE`` - optional Entra App ID URI for Managed Identity bearer auth.
        * ``LOOKUP_SERVICE_TIMEOUT_SECONDS`` (fallback ``REFERENCE_DATA_API_TIMEOUT_SECONDS``, default ``5``).
        * ``LOOKUP_SERVICE_MAX_RETRIES`` (fallback ``REFERENCE_DATA_API_MAX_RETRIES``, default ``3``).
        * ``LOOKUP_SERVICE_RETRY_BACKOFF_SECONDS`` (fallback ``REFERENCE_DATA_API_RETRY_BACKOFF_SECONDS``,
          default ``0.5``).
        * ``LOOKUP_CLIENT_CACHE_TTL_SECONDS`` / ``LOOKUP_CLIENT_CACHE_MAX_ENTRIES`` - optional micro-cache.
        * ``REFERENCE_DATA_API_KEY`` - optional legacy API key sent as ``X-API-Key``.
        """
        api_key = os.getenv("REFERENCE_DATA_API_KEY")
        extra_headers = {"X-API-Key": api_key} if api_key else None
        client = LookupClient.from_env(
            fallback_url_env="REFERENCE_DATA_API_BASE_URL",
            default_timeout_seconds=_DEFAULT_TIMEOUT_SECONDS,
            fallback_timeout_env="REFERENCE_DATA_API_TIMEOUT_SECONDS",
            fallback_max_retries_env="REFERENCE_DATA_API_MAX_RETRIES",
            fallback_retry_backoff_env="REFERENCE_DATA_API_RETRY_BACKOFF_SECONDS",
            extra_headers=extra_headers,
        )
        return cls(client.config.base_url, lookup_client=client)

    def lookup(self, dataset: ReferenceDataset, source_code: str) -> str:
        """Resolve ``source_code`` within ``dataset`` to the eMPI target code.

        Returns ``""`` when the mapping deliberately has no target code. Raises
        :class:`ReferenceDataLookupError` if the client is not configured, the source code is blank,
        the API call fails, no mapping exists, or the returned target code is in an unexpected format.
        """
        code = (source_code or "").strip()
        if not code:
            # Callers guard against empty/HL7-null source values, so reaching here is a bug.
            raise ReferenceDataLookupError(
                f"Cannot look up an empty source code for dataset '{dataset.path}'."
            )

        try:
            raw_target = self._client.get(
                _LOOKUP_TABLE,
                {"code_type": dataset.path, "pims_code": code},
            )
        except LookupNotFoundError as exc:
            raise ReferenceDataLookupError(
                f"No reference-data mapping found for dataset '{dataset.path}' (source '{code}')."
            ) from exc
        except LookupBackendError as exc:
            raise ReferenceDataLookupError(
                f"Reference-data API lookup failed for dataset '{dataset.path}' (source '{code}'): {exc}"
            ) from exc

        target_code = raw_target.strip()
        if target_code and not dataset.pattern.match(target_code):
            raise ReferenceDataLookupError(
                f"Reference-data API returned target code '{target_code}' for dataset "
                f"'{dataset.path}' (source '{code}') in an unexpected format."
            )

        return target_code
