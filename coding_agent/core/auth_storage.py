"""API key / OAuth credential storage.

``proper-lockfile`` has no Python twin; this module creates an adjacent
``<auth.json>.lock`` file with ``O_EXCL``, retries ten times like ``lockSync``,
and drops a lock older than 30s (the source's ``stale`` timeout). Lock
acquisition in the async path sleeps with ``asyncio.sleep`` so it does not block
the loop; the sync path sleeps in place.
"""

import asyncio
import builtins
import json
import os
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol, TypedDict, cast

from ai.auth.extension_oauth_types import OAuthLoginCallbacks
from ai.auth.types import OAuthCredentials
from ai.env_api_keys import find_env_keys, get_env_api_key
from ai.oauth import (
    OAuthProviderId,
    get_o_auth_api_key,
    get_o_auth_provider,
    get_o_auth_providers,
)

from ..config import get_agent_dir
from ..utils.paths import normalize_path


class ApiKeyCredential(TypedDict, total=False):
    type: str  # "api_key"
    key: str
    env: dict[str, str]


class OAuthCredential(OAuthCredentials, total=False):
    type: str  # "oauth"


AuthCredential = dict[str, Any]

AuthStorageData = dict[str, AuthCredential]

AuthSource = str  # "stored" | "runtime" | "environment" | "fallback" | "models_json_key" | "models_json_command"


class AuthStatus(TypedDict, total=False):
    configured: bool
    source: AuthSource
    label: str


class GetApiKeyOptions(TypedDict, total=False):
    includeFallback: bool


class LockResult(TypedDict, total=False):
    result: Any
    next: str


AUTH_FILE_WRITE_OPTIONS: dict[str, Any] = {"encoding": "utf-8", "mode": 0o600}

_LOCK_STALE_MS = 30000


def _lock_path(path: str) -> str:
    return f"{path}.lock"


def _lock_is_stale(lock_path: str) -> bool:
    try:
        return (time.time() - os.stat(lock_path).st_mtime) * 1000 > _LOCK_STALE_MS
    except OSError:
        return False


def acquire_lock_sync_with_retry(
    path: str, max_attempts: int = 10, delay_ms: float = 20
) -> Callable[[], None]:
    lock_path = _lock_path(path)
    dir_name = os.path.dirname(lock_path)
    if dir_name and not os.path.exists(dir_name):
        os.makedirs(dir_name, exist_ok=True)

    last_error: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            return lambda: release_lock(lock_path)
        except FileExistsError as error:
            last_error = error
            if _lock_is_stale(lock_path):
                release_lock(lock_path)
            if attempt == max_attempts:
                raise
            time.sleep(delay_ms / 1000)
    raise RuntimeError("Failed to acquire auth storage lock") from last_error


async def acquire_lock_async_with_retry(
    path: str,
    max_attempts: int = 10,
    delay_ms: float = 100,
) -> Callable[[], Awaitable[None]]:
    """``lockfile.lock`` with retries, exponential backoff and 30s staleness."""
    lock_path = _lock_path(path)
    dir_name = os.path.dirname(lock_path)
    if dir_name and not os.path.exists(dir_name):
        os.makedirs(dir_name, exist_ok=True)

    for attempt in range(1, max_attempts + 1):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)

            async def release() -> None:
                release_lock(lock_path)

            return release
        except FileExistsError:
            if _lock_is_stale(lock_path):
                release_lock(lock_path)
            if attempt == max_attempts:
                raise
            await asyncio.sleep(min(delay_ms * 2 ** (attempt - 1), 10000) / 1000)
    raise RuntimeError("Failed to acquire auth storage lock")


def release_lock(lock_path: str) -> None:
    with suppress(OSError):
        os.remove(lock_path)


class AuthStorageBackend(Protocol):
    def withLock(self, fn: Callable[[str | None], LockResult]) -> Any: ...  # noqa: N802 - AuthStorageBackend 协议方法名

    async def withLockAsync(  # noqa: N802 - AuthStorageBackend 协议方法名
        self, fn: Callable[[str | None], Awaitable[LockResult]]
    ) -> Any: ...


class FileAuthStorageBackend:
    def __init__(self, auth_path: str | None = None) -> None:
        self.auth_path = normalize_path(
            auth_path or os.path.join(get_agent_dir(), "auth.json")
        )

    def ensure_parent_dir(self) -> None:
        dir_name = os.path.dirname(self.auth_path)
        if dir_name and not os.path.exists(dir_name):
            os.makedirs(dir_name, mode=0o700, exist_ok=True)

    def ensure_file_exists(self) -> None:
        if not os.path.exists(self.auth_path):
            with open(
                self.auth_path, "w", encoding=AUTH_FILE_WRITE_OPTIONS["encoding"]
            ) as file:
                file.write("{}")
            os.chmod(self.auth_path, 0o600)

    def acquire_lock_sync_with_retry(self, path: str) -> Callable[[], None]:
        return acquire_lock_sync_with_retry(path)

    def withLock(self, fn: Callable[[str | None], LockResult]) -> Any:  # noqa: N802 - AuthStorageBackend 协议方法名
        self.ensure_parent_dir()
        self.ensure_file_exists()

        release: Callable[[], None] | None = None
        try:
            release = self.acquire_lock_sync_with_retry(self.auth_path)
            current = None
            if os.path.exists(self.auth_path):
                with open(
                    self.auth_path, encoding=AUTH_FILE_WRITE_OPTIONS["encoding"]
                ) as file:
                    current = file.read()
            locked = fn(current)
            next = locked.get("next")
            if next is not None:
                with open(
                    self.auth_path, "w", encoding=AUTH_FILE_WRITE_OPTIONS["encoding"]
                ) as file:
                    file.write(next)
                os.chmod(self.auth_path, 0o600)
            return locked.get("result")
        finally:
            if release is not None:
                release()

    async def withLockAsync(  # noqa: N802 - AuthStorageBackend 协议方法名
        self, fn: Callable[[str | None], Awaitable[LockResult]]
    ) -> Any:
        self.ensure_parent_dir()
        self.ensure_file_exists()

        release: Callable[[], Awaitable[None]] | None = None
        try:
            release = await acquire_lock_async_with_retry(self.auth_path)
            current = None
            if os.path.exists(self.auth_path):
                current = await asyncio.to_thread(
                    Path(self.auth_path).read_text,
                    encoding=AUTH_FILE_WRITE_OPTIONS["encoding"],
                )
            locked = await fn(current)
            next = locked.get("next")
            if next is not None:
                await asyncio.to_thread(
                    Path(self.auth_path).write_text,
                    next,
                    encoding=AUTH_FILE_WRITE_OPTIONS["encoding"],
                )
                os.chmod(self.auth_path, 0o600)
            return locked.get("result")
        finally:
            if release is not None:
                with suppress(Exception):  # 解锁失败不得覆盖主路径结果
                    await release()


class InMemoryAuthStorageBackend:
    def __init__(self) -> None:
        self.value: str | None = None

    def withLock(self, fn: Callable[[str | None], LockResult]) -> Any:  # noqa: N802 - AuthStorageBackend 协议方法名
        locked = fn(self.value)
        next = locked.get("next")
        if next is not None:
            self.value = next
        return locked.get("result")

    async def withLockAsync(  # noqa: N802 - AuthStorageBackend 协议方法名
        self, fn: Callable[[str | None], Awaitable[LockResult]]
    ) -> Any:
        locked = await fn(self.value)
        next = locked.get("next")
        if next is not None:
            self.value = next
        return locked.get("result")


class AuthStorage:
    """Credential storage backed by a JSON file (``auth.json``)."""

    def __init__(self, storage: AuthStorageBackend) -> None:
        self.data: AuthStorageData = {}
        self.runtimeOverrides: dict[str, str] = {}
        self.loadError: BaseException | None = None
        self.errors: list[BaseException] = []
        self.storage = storage
        self.reload()

    @staticmethod
    def create(auth_path: str | None = None) -> AuthStorage:
        return AuthStorage(
            FileAuthStorageBackend(
                auth_path or os.path.join(get_agent_dir(), "auth.json")
            )
        )

    @staticmethod
    def from_storage(storage: AuthStorageBackend) -> AuthStorage:
        return AuthStorage(storage)

    @staticmethod
    def in_memory(data: AuthStorageData | None = None) -> AuthStorage:
        storage = InMemoryAuthStorageBackend()
        storage.withLock(
            lambda _current: {
                "result": None,
                "next": json.dumps(data or {}, indent=2, ensure_ascii=False),
            }
        )
        return AuthStorage.from_storage(storage)

    def set_runtime_api_key(self, provider: str, api_key: str) -> None:
        """Set a runtime API key override (not persisted to disk)."""
        self.runtimeOverrides[provider] = api_key

    def remove_runtime_api_key(self, provider: str) -> None:
        """Remove a runtime API key override."""
        self.runtimeOverrides.pop(provider, None)

    def record_error(self, error: Any) -> None:
        normalized_error = (
            error if isinstance(error, BaseException) else RuntimeError(str(error))
        )
        self.errors.append(normalized_error)

    def parse_storage_data(self, content: str | None) -> AuthStorageData:
        if not content:
            return {}
        return json.loads(content)

    def reload(self) -> None:
        """Reload credentials from storage."""
        content: list[str | None] = [None]

        def read(current: str | None) -> LockResult:
            content[0] = current
            return {"result": None}

        try:
            self.storage.withLock(read)
            self.data = self.parse_storage_data(content[0])
            self.loadError = None
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            self.loadError = error
            self.record_error(error)

    def persist_provider_change(
        self, provider: str, credential: AuthCredential | None
    ) -> None:
        if self.loadError:
            return

        def persist(current: str | None) -> LockResult:
            current_data = self.parse_storage_data(current)
            merged: AuthStorageData = {**current_data}
            if credential is not None:
                merged[provider] = credential
            else:
                merged.pop(provider, None)
            return {
                "result": None,
                "next": json.dumps(merged, indent=2, ensure_ascii=False),
            }

        try:
            self.storage.withLock(persist)
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            self.record_error(error)

    def get(self, provider: str) -> AuthCredential | None:
        """Get credential for a provider."""
        return self.data.get(provider)

    def get_provider_env(self, provider: str) -> dict[str, str] | None:
        """Get provider-scoped environment values for an API key credential."""
        cred = self.data.get(provider)
        if cred is not None and cred.get("type") == "api_key" and cred.get("env"):
            return dict(cred["env"])
        return None

    def set(self, provider: str, credential: AuthCredential) -> None:
        """Set credential for a provider."""
        self.data[provider] = credential
        self.persist_provider_change(provider, credential)

    def remove(self, provider: str) -> None:
        """Remove credential for a provider."""
        self.data.pop(provider, None)
        self.persist_provider_change(provider, None)

    def list(self) -> builtins.list[str]:
        """List all providers with credentials."""
        return builtins.list(self.data.keys())

    def has(self, provider: str) -> bool:
        """Check if credentials exist for a provider in auth.json."""
        return provider in self.data

    def has_auth(self, provider: str) -> bool:
        """Any form of auth configured for a provider; does not refresh OAuth."""
        if provider in self.runtimeOverrides:
            return True
        if self.data.get(provider):
            return True
        return bool(get_env_api_key(provider))

    def get_auth_status(self, provider: str) -> AuthStatus:
        """Auth status without exposing credential values or refreshing tokens."""
        if self.data.get(provider):
            return {"configured": True, "source": "stored"}

        if provider in self.runtimeOverrides:
            return {"configured": False, "source": "runtime", "label": "--api-key"}

        env_keys = find_env_keys(provider)
        if env_keys and env_keys[0]:
            return {"configured": False, "source": "environment", "label": env_keys[0]}

        return {"configured": False}

    def get_all(self) -> AuthStorageData:
        """Get all credentials (for passing to getOAuthApiKey)."""
        return {**self.data}

    def drain_errors(self) -> builtins.list[BaseException]:
        drained = list(self.errors)
        self.errors = []
        return drained

    async def login(
        self, provider_id: OAuthProviderId, callbacks: OAuthLoginCallbacks
    ) -> None:
        """Login to an OAuth provider."""
        provider = get_o_auth_provider(provider_id)
        if provider is None:
            raise RuntimeError(f"Unknown OAuth provider: {provider_id}")

        credentials = await provider.login(callbacks)
        self.set(provider_id, {"type": "oauth", **credentials})

    def logout(self, provider: str) -> None:
        """Logout from a provider."""
        self.remove(provider)

    async def refresh_oauth_token_with_lock(
        self,
        provider_id: OAuthProviderId,
    ) -> dict[str, Any] | None:
        """Refresh OAuth token with backend locking to prevent race conditions."""
        provider = get_o_auth_provider(provider_id)
        if provider is None:
            return None

        async def refresh(current: str | None) -> LockResult:
            current_data = self.parse_storage_data(current)
            self.data = current_data
            self.loadError = None

            cred = current_data.get(provider_id)
            if cred is None or cred.get("type") != "oauth":
                return {"result": None}

            if time.time() * 1000 < cred["expires"]:
                return {
                    "result": {
                        "apiKey": provider.get_api_key(cast(OAuthCredentials, cred)),
                        "newCredentials": cred,
                    }
                }

            oauth_creds: dict[str, OAuthCredentials] = {}
            for key, value in current_data.items():
                if value.get("type") == "oauth":
                    # 已按 type 判别为 oauth 凭据，TypedDict 联合无法表达该收窄。
                    oauth_creds[key] = cast(OAuthCredentials, value)

            refreshed = await get_o_auth_api_key(provider_id, oauth_creds)
            if not refreshed:
                return {"result": None}

            merged: AuthStorageData = {
                **current_data,
                provider_id: {"type": "oauth", **refreshed["newCredentials"]},
            }
            self.data = merged
            self.loadError = None
            return {
                "result": refreshed,
                "next": json.dumps(merged, indent=2, ensure_ascii=False),
            }

        return await self.storage.withLockAsync(refresh)

    async def get_api_key(
        self, provider_id: str, options: GetApiKeyOptions | None = None
    ) -> str | None:
        """Get API key for a provider.

        Priority:
        1. Runtime override (CLI --api-key)
        2. API key from auth.json
        3. OAuth token from auth.json (auto-refreshed with locking)
        4. Environment variable
        """
        # Runtime override takes highest priority
        runtime_key = self.runtimeOverrides.get(provider_id)
        if runtime_key:
            return runtime_key

        cred = self.data.get(provider_id)

        if cred is not None and cred.get("type") == "api_key":
            from .resolve_config_value import resolve_config_value

            return resolve_config_value(cred["key"], cred.get("env"))

        if cred is not None and cred.get("type") == "oauth":
            provider = get_o_auth_provider(provider_id)
            if provider is None:
                # Unknown OAuth provider, can't get API key
                return None

            # Check if token needs refresh
            needs_refresh = time.time() * 1000 >= cred["expires"]

            if needs_refresh:
                # Use locked refresh to prevent race conditions
                try:
                    result = await self.refresh_oauth_token_with_lock(provider_id)
                    if result:
                        return result["apiKey"]
                except Exception as error:  # noqa: BLE001 - mirrors the source's catch
                    self.record_error(error)
                    # Refresh failed - re-read file to check if another instance succeeded
                    self.reload()
                    updated_cred = self.data.get(provider_id)

                    if (
                        updated_cred is not None
                        and updated_cred.get("type") == "oauth"
                        and time.time() * 1000 < updated_cred["expires"]
                    ):
                        # Another instance refreshed successfully, use those credentials
                        return provider.get_api_key(
                            cast(OAuthCredentials, updated_cred)
                        )

                    # Refresh truly failed - return None so model discovery skips this provider
                    return None
            else:
                # Token not expired, use current access token
                return provider.get_api_key(cast(OAuthCredentials, cred))

        if options is not None and options.get("includeFallback") is False:
            return None

        # Fall back to environment variable
        env_key = get_env_api_key(provider_id)
        if env_key:
            return env_key

        return None

    def get_o_auth_providers(self) -> builtins.list[Any]:
        """Get all registered OAuth providers."""
        return get_o_auth_providers()
