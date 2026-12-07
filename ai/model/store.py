"""模型目录持久化."""

import copy
from typing import Any, NotRequired, Protocol, TypedDict

from ..utils.abort import AbortSignal


class ModelsStoreEntry(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    # 持久化的所有类型模型。
    models: list[Any]
    # 远程目录 Last-Modified 头的 Unix 时间戳。
    lastModified: NotRequired[int]
    # 上次完成远程检查的 Unix 时间戳。
    checkedAt: NotRequired[int]
    # 远程目录 ETag 头的不透明验证器，原样存储
    # （包含引号）并作为 If-None-Match 回传。
    etag: NotRequired[str]


class ModelsStoreOperationOptions(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    signal: AbortSignal


class ModelsStore(Protocol):
    """按 provider ID 键控的持久化模型目录."""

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
    """进程本地存储；读取和写入时复制条目."""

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
