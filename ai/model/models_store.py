"""模型目录持久化。"""

import copy
from typing import Any, NotRequired, Protocol, TypedDict

from ..utils.abort_signal import AbortSignal


class ModelsStoreEntry(TypedDict):
    # Persisted models of every type.
    models: list[Any]
    # Unix timestamp from the remote catalog's Last-Modified header.
    lastModified: NotRequired[int]
    # Unix timestamp of the last completed remote check.
    checkedAt: NotRequired[int]
    # Opaque validator from the remote catalog's ETag header, stored verbatim
    # (quotes included) and echoed back as If-None-Match.
    etag: NotRequired[str]


class ModelsStoreOperationOptions(TypedDict, total=False):
    signal: AbortSignal


class ModelsStore(Protocol):
    """Persistent model catalogs keyed by provider ID."""

    async def read(
        self, provider_id: str, options: ModelsStoreOperationOptions | None = None
    ) -> ModelsStoreEntry | None: ...

    async def write(
        self,
        provider_id: str,
        entry: ModelsStoreEntry,
        options: ModelsStoreOperationOptions | None = None,
    ) -> None: ...

    async def delete(
        self, provider_id: str, options: ModelsStoreOperationOptions | None = None
    ) -> None: ...


class InMemoryModelsStore(ModelsStore):
    """A process-local store; entries are copied on read and write."""

    def __init__(self) -> None:
        self._entries: dict[str, ModelsStoreEntry] = {}

    async def read(
        self, provider_id: str, options: ModelsStoreOperationOptions | None = None
    ) -> ModelsStoreEntry | None:
        _throw_if_aborted(options)
        entry = self._entries.get(provider_id)
        return copy.deepcopy(entry) if entry is not None else None

    async def write(
        self,
        provider_id: str,
        entry: ModelsStoreEntry,
        options: ModelsStoreOperationOptions | None = None,
    ) -> None:
        _throw_if_aborted(options)
        self._entries[provider_id] = copy.deepcopy(entry)

    async def delete(
        self, provider_id: str, options: ModelsStoreOperationOptions | None = None
    ) -> None:
        _throw_if_aborted(options)
        self._entries.pop(provider_id, None)


def _throw_if_aborted(options: ModelsStoreOperationOptions | None) -> None:
    if options is not None:
        signal = options.get("signal")
        if signal is not None:
            signal.throw_if_aborted()
