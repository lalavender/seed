"""凭据存储接口与默认内存存储。"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from ..utils.abort import operation_signal, race_with_abort_signal
from .types import (
    AuthOperationOptions,
    Credential,
    CredentialInfo,
    CredentialModifier,
    CredentialStore,
)


async def _settle(awaitable: Awaitable[Any]) -> None:
    # 该链只负责排序；失败在等待点上报。
    with suppress(BaseException):
        await awaitable


class InMemoryCredentialStore(CredentialStore):
    """Default in-memory credential store. Apps inject persistent stores.

    Keyed by ``Provider.id``, one credential per provider. Writes are serialized
    per provider through a task chain.
    """

    def __init__(self) -> None:
        self._credentials: dict[str, Credential] = {}
        self._chains: dict[str, asyncio.Future[None]] = {}

    async def _enqueue[T](
        self,
        provider_id: str,
        task: Callable[[], Awaitable[T]],
        options: AuthOperationOptions | None = None,
    ) -> T:
        """Serialize tasks per provider id without releasing the chain before active work settles."""
        signal = operation_signal(options.get("signal") if options else None)
        previous = self._chains.get(provider_id)

        async def queued() -> T:
            if previous is not None:
                await previous
            signal.throw_if_aborted()
            return await task()

        current = asyncio.ensure_future(queued())
        tail = asyncio.ensure_future(_settle(current))
        self._chains[provider_id] = tail

        def cleanup(_future: asyncio.Future[None]) -> None:
            if self._chains.get(provider_id) is tail:
                self._chains.pop(provider_id, None)

        tail.add_done_callback(cleanup)
        return await race_with_abort_signal(current, signal)

    async def read(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> Credential | None:
        _throw_if_aborted(options)
        return self._credentials.get(provider_id)

    async def list(
        self, options: AuthOperationOptions | None = None
    ) -> list[CredentialInfo]:
        _throw_if_aborted(options)
        return [
            {"providerId": provider_id, "type": credential["type"]}
            for provider_id, credential in self._credentials.items()
        ]

    async def modify(
        self,
        provider_id: str,
        fn: CredentialModifier,
        options: AuthOperationOptions | None = None,
    ) -> Credential | None:
        async def apply() -> Credential | None:
            current = self._credentials.get(provider_id)
            next_credential = await fn(current)
            _throw_if_aborted(options)
            if next_credential is not None:
                self._credentials[provider_id] = next_credential
            return next_credential if next_credential is not None else current

        return await self._enqueue(provider_id, apply, options)

    async def delete(
        self, provider_id: str, options: AuthOperationOptions | None = None
    ) -> None:
        async def remove() -> None:
            self._credentials.pop(provider_id, None)

        await self._enqueue(provider_id, remove, options)


def _throw_if_aborted(options: AuthOperationOptions | None) -> None:
    if options is not None:
        signal = options.get("signal")
        if signal is not None:
            signal.throw_if_aborted()
