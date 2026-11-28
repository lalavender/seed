"""Checks for the lazy OAuth wrapper in :mod:`ai.auth.helpers`.

The wrapper stands in for a dynamically imported ``OAuthAuth``: providers need a
synchronous attribute, but the real flow only exists behind an async loader.

These tests pin the caching contract, which is easy to get subtly wrong:

* a successful load is reused,
* a failed or cancelled load is *not* cached, so the next call retries,
* the cache survives across event loops, because providers are module-level
  singletons and outlive any single ``asyncio.run()``.
"""

import asyncio
from typing import Any

import pytest

from ai.auth.helpers import lazy_o_auth
from ai.auth.types import OAuthAuth

CREDENTIAL: dict[str, Any] = {
    "type": "oauth",
    "access": "access-token",
    "refresh": "refresh-token",
    "expires": 1,
}


def fakeFlow(marker: str = "flow") -> OAuthAuth:
    """An ``OAuthAuth`` whose three entry points identify themselves."""

    async def login(interaction: Any, options: Any = None) -> Any:
        return {**CREDENTIAL, "marker": f"{marker}:login"}

    async def refresh(credential: Any, signal: Any) -> Any:
        return {**credential, "marker": f"{marker}:refresh"}

    async def to_auth(credential: Any) -> Any:
        return {"apiKey": f"{marker}:toAuth"}

    return OAuthAuth(name=marker, login=login, refresh=refresh, to_auth=to_auth)


class Loader:
    """Counts calls and can be told to fail or hang on the first attempt."""

    def __init__(self, marker: str = "flow") -> None:
        self.marker = marker
        self.calls = 0

    async def __call__(self) -> OAuthAuth:
        self.calls += 1
        return fakeFlow(self.marker)


def test_loader_runs_once_and_is_reused() -> None:
    loader = Loader()
    auth = lazy_o_auth({"name": "Provider", "load": loader})

    async def run() -> None:
        first = await auth.to_auth(CREDENTIAL)
        second = await auth.to_auth(CREDENTIAL)
        assert first == second == {"apiKey": "flow:toAuth"}
        assert loader.calls == 1

    asyncio.run(run())


def test_all_entry_points_route_through_the_loader() -> None:
    loader = Loader()
    auth = lazy_o_auth({"name": "Provider", "load": loader})

    async def run() -> None:
        assert (await auth.login(None))["marker"] == "flow:login"
        assert (await auth.refresh(CREDENTIAL, None))["marker"] == "flow:refresh"
        assert await auth.to_auth(CREDENTIAL) == {"apiKey": "flow:toAuth"}
        assert loader.calls == 1

    asyncio.run(run())


def test_failed_load_is_not_cached() -> None:
    """A transient loader failure must not poison every later call."""

    calls = 0

    async def failOnce() -> OAuthAuth:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient import failure")
        return fakeFlow()

    auth = lazy_o_auth({"name": "Provider", "load": failOnce})

    async def to_auth() -> Any:
        return await auth.to_auth(CREDENTIAL)

    with pytest.raises(RuntimeError, match="transient import failure"):
        asyncio.run(to_auth())
    assert asyncio.run(to_auth()) == {"apiKey": "flow:toAuth"}
    assert calls == 2


def test_cancelled_load_is_not_cached() -> None:
    """Cancelling the first call (Ctrl-C during login) must not wedge OAuth."""

    calls = 0

    async def slowThenFast() -> OAuthAuth:
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(30)
        return fakeFlow()

    auth = lazy_o_auth({"name": "Provider", "load": slowThenFast})

    async def cancelledFirstCall() -> None:
        task = asyncio.create_task(auth.to_auth(CREDENTIAL))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelledFirstCall())
    assert asyncio.run(auth.to_auth(CREDENTIAL)) == {"apiKey": "flow:toAuth"}
    assert calls == 2


def test_load_is_reusable_across_event_loops() -> None:
    """Providers are module-level singletons; the cache must be loop-agnostic.

    Caching the loading coroutine's task instead would tie it to whichever loop
    ran first.
    """

    loader = Loader()
    auth = lazy_o_auth({"name": "Provider", "load": loader})

    async def to_auth() -> Any:
        return await auth.to_auth(CREDENTIAL)

    assert asyncio.run(to_auth()) == {"apiKey": "flow:toAuth"}
    assert asyncio.run(to_auth()) == {"apiKey": "flow:toAuth"}
    assert loader.calls == 1


def test_optional_fields_are_passed_through() -> None:
    loader = Loader()
    auth = lazy_o_auth(
        {
            "name": "Provider",
            "load": loader,
            "isSubscription": True,
            "loginLabel": "Sign in with Provider",
        }
    )

    assert auth.name == "Provider"
    assert auth.is_subscription is True
    assert auth.login_label == "Sign in with Provider"


def test_optional_fields_default_to_none() -> None:
    auth = lazy_o_auth({"name": "Provider", "load": Loader()})

    assert auth.is_subscription is None
    assert auth.login_label is None
