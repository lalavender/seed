"""全局与项目设置管理、锁与变更监听。"""

import copy
import json
import math
import os
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from typing import Any, Literal, Protocol, TypedDict, cast

from ai.types import ThinkingBudgets, Transport

from ..config import CONFIG_DIR_NAME, get_agent_dir
from ..env import clear_on_shrink_enabled, hardware_cursor_enabled
from ..utils.paths import normalize_path, resolve_path
from .http_dispatcher import DEFAULT_HTTP_IDLE_TIMEOUT_MS, parse_http_idle_timeout_ms


class CompactionSettings(TypedDict, total=False):
    enabled: bool
    reserveTokens: int
    keepRecentTokens: int


class BranchSummarySettings(TypedDict, total=False):
    reserveTokens: int
    skipPrompt: bool


class ProviderRetrySettings(TypedDict, total=False):
    timeoutMs: int
    maxRetries: int
    maxRetryDelayMs: int


class RetrySettings(TypedDict, total=False):
    enabled: bool
    maxRetries: int
    baseDelayMs: int
    provider: ProviderRetrySettings


class TerminalSettings(TypedDict, total=False):
    showImages: bool
    imageWidthCells: int
    clearOnShrink: bool
    showTerminalProgress: bool


class ImageSettings(TypedDict, total=False):
    autoResize: bool
    blockImages: bool


class MarkdownSettings(TypedDict, total=False):
    codeBlockIndent: str


class WarningSettings(TypedDict, total=False):
    anthropicExtraUsage: bool


DefaultProjectTrust = Literal["ask", "always", "never"]
TransportSetting = Transport


TreeFilterMode = Literal["default", "no-tools", "user-only", "labeled-only", "all"]


class Settings(TypedDict, total=False):
    lastChangelogVersion: str
    defaultProvider: str
    defaultModel: str
    defaultThinkingLevel: str
    transport: TransportSetting
    steeringMode: Literal["all", "one-at-a-time"]
    followUpMode: Literal["all", "one-at-a-time"]
    theme: str
    compaction: CompactionSettings
    branchSummary: BranchSummarySettings
    retry: RetrySettings
    hideThinkingBlock: bool
    shellPath: str | None
    quietStartup: bool
    defaultProjectTrust: DefaultProjectTrust
    shellCommandPrefix: str | None
    npmCommand: list[str] | None
    collapseChangelog: bool
    enableInstallTelemetry: bool
    enableAnalytics: bool
    trackingId: str
    packages: list[Any]
    extensions: list[str]
    skills: list[str]
    prompts: list[str]
    themes: list[str]
    enableSkillCommands: bool
    terminal: TerminalSettings
    images: ImageSettings
    enabledModels: list[str] | None
    doubleEscapeAction: Literal["fork", "tree", "none"]
    treeFilterMode: TreeFilterMode
    thinkingBudgets: ThinkingBudgets
    editorPaddingX: int
    autocompleteMaxVisible: int
    showHardwareCursor: bool
    markdown: MarkdownSettings
    warnings: WarningSettings
    sessionDir: str
    httpProxy: str
    httpIdleTimeoutMs: int
    websocketConnectTimeoutMs: int


PackageSource = str | dict[str, Any]


def _strip_undefined(value: Any) -> Any:
    """``JSON.stringify`` drops ``undefined`` object keys; ``None`` here."""
    if isinstance(value, dict):
        return {
            key: _strip_undefined(item)
            for key, item in value.items()
            if item is not None
        }
    if isinstance(value, list):
        return [_strip_undefined(item) for item in value]
    return value


def _json_stringify(value: Any) -> str:
    return json.dumps(_strip_undefined(value), indent=2, ensure_ascii=False)


def deep_merge_settings(base: Settings, overrides: Settings) -> Settings:
    """Deep merge settings: project/overrides take precedence, nested objects merge."""
    result: dict[str, Any] = {**base}

    for key, override_value in overrides.items():
        base_value = base.get(key)

        if override_value is None:
            continue

        # For nested objects, merge one level (same as the source's spread)
        if (
            isinstance(override_value, dict)
            and not isinstance(override_value, list)
            and isinstance(base_value, dict)
            and not isinstance(base_value, list)
        ):
            result[key] = {**base_value, **override_value}
        else:
            # For primitives and arrays, override value wins
            result[key] = override_value

    return cast("Settings", result)


def parse_timeout_setting(value: Any, setting_name: str) -> int | None:
    timeout_ms = parse_http_idle_timeout_ms(value)
    if timeout_ms is not None:
        return timeout_ms
    if value is not None:
        raise RuntimeError(f"Invalid {setting_name} setting: {value}")
    return None


SettingsScope = Literal["global", "project"]


class SettingsManagerCreateOptions(TypedDict, total=False):
    projectTrusted: bool


class SettingsError(TypedDict):
    scope: SettingsScope
    error: BaseException


SettingsLockFn = Callable[[str | None], "str | None"]


class SettingsStorage(Protocol):
    def withLock(self, scope: SettingsScope, fn: SettingsLockFn) -> None: ...  # noqa: N802 - SettingsStorage 协议方法名


def _acquire_lock_file(
    lock_path: str, max_attempts: int = 10, delay_ms: int = 20
) -> Callable[[], None]:
    last_error: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            return lambda: _release_lock_file(lock_path)
        except FileExistsError as error:
            last_error = error
            if attempt == max_attempts:
                raise
            time.sleep(delay_ms / 1000)
    raise RuntimeError("Failed to acquire settings lock") from last_error


def _release_lock_file(lock_path: str) -> None:
    with suppress(OSError):
        os.remove(lock_path)


class FileSettingsStorage:
    def __init__(self, cwd: str, agent_dir: str) -> None:
        resolved_cwd = resolve_path(cwd)
        resolved_agent_dir = resolve_path(agent_dir)
        self.globalSettingsPath = os.path.join(resolved_agent_dir, "settings.json")
        self.projectSettingsPath = os.path.join(
            resolved_cwd, CONFIG_DIR_NAME, "settings.json"
        )

    def acquire_lock_sync_with_retry(self, path: str) -> Callable[[], None]:
        dir_name = os.path.dirname(path)
        if dir_name and not os.path.exists(dir_name):
            os.makedirs(dir_name, exist_ok=True)
        return _acquire_lock_file(f"{path}.lock")

    def withLock(self, scope: SettingsScope, fn: SettingsLockFn) -> None:  # noqa: N802 - SettingsStorage 协议方法名
        path = (
            self.globalSettingsPath if scope == "global" else self.projectSettingsPath
        )
        dir = os.path.dirname(path)

        release: Callable[[], None] | None = None
        try:
            # Only create directory and lock if file exists or we need to write
            file_exists = os.path.exists(path)
            if file_exists:
                release = self.acquire_lock_sync_with_retry(path)
            current: str | None = None
            if file_exists:
                with open(path, encoding="utf-8") as file:
                    current = file.read()
            next = fn(current)
            if next is not None:
                if not os.path.exists(dir):
                    os.makedirs(dir, exist_ok=True)
                if not release:
                    release = self.acquire_lock_sync_with_retry(path)
                with open(path, "w", encoding="utf-8") as file:
                    file.write(next)
        finally:
            if release:
                release()


class InMemorySettingsStorage:
    def __init__(self) -> None:
        self.globalSettings: str | None = None
        self.project_settings: str | None = None

    def withLock(self, scope: SettingsScope, fn: SettingsLockFn) -> None:  # noqa: N802 - SettingsStorage 协议方法名
        current = self.globalSettings if scope == "global" else self.project_settings
        next = fn(current)
        if next is not None:
            if scope == "global":
                self.globalSettings = next
            else:
                self.project_settings = next


class SettingsManager:
    settings: Settings

    def __init__(
        self,
        storage: SettingsStorage,
        initial_global: Settings,
        initial_project: Settings,
        global_load_error: BaseException | None = None,
        project_load_error: BaseException | None = None,
        initial_errors: list[SettingsError] | None = None,
        project_trusted: bool = True,
    ) -> None:
        self.storage = storage
        self.globalSettings: Settings = initial_global
        self.project_settings: Settings = initial_project
        self.project_trusted: bool = project_trusted
        self.globalSettingsLoadError = global_load_error
        self.projectSettingsLoadError = project_load_error
        self.errors: list[SettingsError] = list(initial_errors or [])
        self.modified_fields: set[str] = set()
        self.modified_nested_fields: dict[str, set[str]] = {}
        self.modifiedProjectFields: set[str] = set()
        self.modifiedProjectNestedFields: dict[str, set[str]] = {}
        self.writeQueue: list[Callable[[], None]] = []
        self.settings = deep_merge_settings(self.globalSettings, self.project_settings)

    # -- factories ------------------------------------------------------------

    @staticmethod
    def create(
        cwd: str,
        agent_dir: str | None = None,
        options: SettingsManagerCreateOptions | None = None,
    ) -> SettingsManager:
        """Create a SettingsManager that loads from files."""
        storage = FileSettingsStorage(cwd, agent_dir or get_agent_dir())
        return SettingsManager.from_storage(storage, options)

    @staticmethod
    def from_storage(
        storage: SettingsStorage,
        options: SettingsManagerCreateOptions | None = None,
    ) -> SettingsManager:
        """Create a SettingsManager from an arbitrary storage backend."""
        project_trusted = (options or {}).get("projectTrusted")
        if project_trusted is None:
            project_trusted = True
        global_load = SettingsManager.try_load_from_storage(storage, "global")
        project_load = SettingsManager.try_load_from_storage(
            storage, "project", project_trusted
        )
        initial_errors: list[SettingsError] = []
        if global_load["error"] is not None:
            initial_errors.append({"scope": "global", "error": global_load["error"]})
        if project_load["error"] is not None:
            initial_errors.append({"scope": "project", "error": project_load["error"]})

        return SettingsManager(
            storage,
            global_load["settings"],
            project_load["settings"],
            global_load["error"],
            project_load["error"],
            initial_errors,
            project_trusted,
        )

    @staticmethod
    def in_memory(
        settings: Settings | None = None,
        options: SettingsManagerCreateOptions | None = None,
    ) -> SettingsManager:
        """Create an in-memory SettingsManager (no file I/O)."""
        storage = InMemorySettingsStorage()
        initial_settings = SettingsManager.migrate_settings(
            copy.deepcopy(dict(settings or {}))
        )
        storage.withLock("global", lambda _current: _json_stringify(initial_settings))
        return SettingsManager.from_storage(storage, options)

    @staticmethod
    def load_from_storage(
        storage: SettingsStorage, scope: SettingsScope, project_trusted: bool = True
    ) -> Settings:
        if scope == "project" and not project_trusted:
            return {}

        content: list[str | None] = [None]
        storage.withLock(scope, lambda current: content.__setitem__(0, current))
        if not content[0]:
            return {}
        settings = json.loads(content[0])
        return SettingsManager.migrate_settings(settings)

    @staticmethod
    def try_load_from_storage(
        storage: SettingsStorage, scope: SettingsScope, project_trusted: bool = True
    ) -> dict[str, Any]:
        try:
            return {
                "settings": SettingsManager.load_from_storage(
                    storage, scope, project_trusted
                ),
                "error": None,
            }
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            return {"settings": {}, "error": error}

    @staticmethod
    def migrate_settings(settings: dict[str, Any]) -> Settings:
        """Migrate old settings format to new format."""
        # Migrate queueMode -> steeringMode
        if "queueMode" in settings and "steeringMode" not in settings:
            settings["steeringMode"] = settings["queueMode"]
            del settings["queueMode"]

        # Migrate legacy websockets boolean -> transport enum
        if "transport" not in settings and isinstance(settings.get("websockets"), bool):
            settings["transport"] = "websocket" if settings["websockets"] else "sse"
            del settings["websockets"]

        # Migrate old skills object format to new array format
        skills_value = settings.get("skills")
        if isinstance(skills_value, dict) and not isinstance(skills_value, list):
            skills_settings = skills_value
            if (
                skills_settings.get("enableSkillCommands") is not None
                and settings.get("enableSkillCommands") is None
            ):
                settings["enableSkillCommands"] = skills_settings["enableSkillCommands"]
            if (
                isinstance(skills_settings.get("customDirectories"), list)
                and skills_settings["customDirectories"]
            ):
                settings["skills"] = skills_settings["customDirectories"]
            else:
                del settings["skills"]

        # Migrate retry.maxDelayMs -> retry.provider.maxRetryDelayMs
        retry_value = settings.get("retry")
        if isinstance(retry_value, dict) and not isinstance(retry_value, list):
            provider_value = retry_value.get("provider")
            provider_settings = (
                provider_value if isinstance(provider_value, dict) else None
            )
            if isinstance(retry_value.get("maxDelayMs"), (int, float)) and (
                provider_settings is None
                or provider_settings.get("maxRetryDelayMs") is None
            ):
                retry_value["provider"] = {
                    **(provider_settings or {}),
                    "maxRetryDelayMs": retry_value["maxDelayMs"],
                }
            retry_value.pop("maxDelayMs", None)

        return cast("Settings", settings)

    # -- accessors ------------------------------------------------------------

    def get_global_settings(self) -> Settings:
        return copy.deepcopy(self.globalSettings)

    def get_project_settings(self) -> Settings:
        return copy.deepcopy(self.project_settings)

    def is_project_trusted(self) -> bool:
        return self.project_trusted

    def set_project_trusted(self, trusted: bool) -> None:
        if self.project_trusted == trusted:
            return

        self.project_trusted = trusted
        self.modifiedProjectFields.clear()
        self.modifiedProjectNestedFields.clear()

        if not trusted:
            self.project_settings = {}
            self.projectSettingsLoadError = None
            self.settings = deep_merge_settings(
                self.globalSettings, self.project_settings
            )
            return

        project_load = SettingsManager.try_load_from_storage(
            self.storage, "project", trusted
        )
        self.project_settings = project_load["settings"]
        self.projectSettingsLoadError = project_load["error"]
        if project_load["error"] is not None:
            self.record_error("project", project_load["error"])
        self.settings = deep_merge_settings(self.globalSettings, self.project_settings)

    async def reload(self) -> None:
        await self.flush()
        global_load = SettingsManager.try_load_from_storage(self.storage, "global")
        if global_load["error"] is None:
            self.globalSettings = global_load["settings"]
            self.globalSettingsLoadError = None
        else:
            self.globalSettingsLoadError = global_load["error"]
            self.record_error("global", global_load["error"])

        self.modified_fields.clear()
        self.modified_nested_fields.clear()
        self.modifiedProjectFields.clear()
        self.modifiedProjectNestedFields.clear()

        project_load = SettingsManager.try_load_from_storage(
            self.storage, "project", self.project_trusted
        )
        if project_load["error"] is None:
            self.project_settings = project_load["settings"]
            self.projectSettingsLoadError = None
        else:
            self.projectSettingsLoadError = project_load["error"]
            self.record_error("project", project_load["error"])

        self.settings = deep_merge_settings(self.globalSettings, self.project_settings)

    def apply_overrides(self, overrides: Settings) -> None:
        """Apply additional overrides on top of current settings."""
        self.settings = deep_merge_settings(self.settings, overrides)

    # -- write plumbing -------------------------------------------------------

    def mark_modified(self, field: str, nested_key: str | None = None) -> None:
        self.modified_fields.add(field)
        if nested_key:
            self.modified_nested_fields.setdefault(field, set()).add(nested_key)

    def mark_project_modified(self, field: str, nested_key: str | None = None) -> None:
        self.modifiedProjectFields.add(field)
        if nested_key:
            self.modifiedProjectNestedFields.setdefault(field, set()).add(nested_key)

    def assert_project_trusted_for_write(self) -> None:
        if not self.project_trusted:
            raise RuntimeError(
                "Project is not trusted; refusing to write project settings"
            )

    def record_error(self, scope: SettingsScope, error: Any) -> None:
        normalized_error = (
            error if isinstance(error, BaseException) else RuntimeError(str(error))
        )
        self.errors.append({"scope": scope, "error": normalized_error})

    def clear_modified_scope(self, scope: SettingsScope) -> None:
        if scope == "global":
            self.modified_fields.clear()
            self.modified_nested_fields.clear()
            return

        self.modifiedProjectFields.clear()
        self.modifiedProjectNestedFields.clear()

    def enqueue_write(self, scope: SettingsScope, task: Callable[[], None]) -> None:
        self.writeQueue.append(task)
        try:
            if scope == "project":
                self.assert_project_trusted_for_write()
            task()
            self.clear_modified_scope(scope)
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            self.record_error(scope, error)
        finally:
            self.writeQueue.remove(task)

    def clone_modified_nested_fields(
        self, source: dict[str, set[str]]
    ) -> dict[str, set[str]]:
        return {key: set(value) for key, value in source.items()}

    def persist_scoped_settings(
        self,
        scope: SettingsScope,
        snapshot_settings: Settings,
        modified_fields: set[str],
        modified_nested_fields: dict[str, set[str]],
    ) -> None:
        def persist(current: str | None) -> str:
            current_file_settings = (
                SettingsManager.migrate_settings(json.loads(current)) if current else {}
            )
            merged_settings: dict[str, Any] = {**current_file_settings}
            for field in modified_fields:
                value = snapshot_settings.get(field)
                if field in modified_nested_fields and isinstance(value, dict):
                    nested_modified = modified_nested_fields[field]
                    base_nested = current_file_settings.get(field) or {}
                    merged_nested = {**base_nested}
                    for nested_key in nested_modified:
                        merged_nested[nested_key] = value.get(nested_key)
                    merged_settings[field] = merged_nested
                else:
                    merged_settings[field] = value

            return _json_stringify(merged_settings)

        self.storage.withLock(scope, persist)

    def save(self) -> None:
        self.settings = deep_merge_settings(self.globalSettings, self.project_settings)

        if self.globalSettingsLoadError:
            return

        snapshot_global_settings = copy.deepcopy(self.globalSettings)
        modified_fields = set(self.modified_fields)
        modified_nested_fields = self.clone_modified_nested_fields(
            self.modified_nested_fields
        )

        def task() -> None:
            self.persist_scoped_settings(
                "global",
                snapshot_global_settings,
                modified_fields,
                modified_nested_fields,
            )

        self.enqueue_write("global", task)

    def save_project_settings(self, settings: Settings) -> None:
        self.assert_project_trusted_for_write()
        self.project_settings = copy.deepcopy(settings)
        self.settings = deep_merge_settings(self.globalSettings, self.project_settings)

        if self.projectSettingsLoadError:
            return

        snapshot_project_settings = copy.deepcopy(self.project_settings)
        modified_fields = set(self.modifiedProjectFields)
        modified_nested_fields = self.clone_modified_nested_fields(
            self.modifiedProjectNestedFields
        )

        def task() -> None:
            self.persist_scoped_settings(
                "project",
                snapshot_project_settings,
                modified_fields,
                modified_nested_fields,
            )

        self.enqueue_write("project", task)

    def update_project_settings(
        self, field: str, update: Callable[[Settings], None]
    ) -> None:
        self.assert_project_trusted_for_write()
        project_settings = copy.deepcopy(self.project_settings)
        update(project_settings)
        self.mark_project_modified(field)
        self.save_project_settings(project_settings)

    async def flush(self) -> None:
        pending = list(self.writeQueue)
        self.writeQueue.clear()
        for task in pending:
            task()

    def drain_errors(self) -> list[SettingsError]:
        drained = list(self.errors)
        self.errors = []
        return drained

    # -- changelog / session --------------------------------------------------

    def get_last_changelog_version(self) -> str | None:
        return self.settings.get("lastChangelogVersion")

    def set_last_changelog_version(self, version: str) -> None:
        self.globalSettings["lastChangelogVersion"] = version
        self.mark_modified("lastChangelogVersion")
        self.save()

    def get_session_dir(self) -> str | None:
        session_dir = self.settings.get("sessionDir")
        return normalize_path(session_dir) if session_dir else session_dir

    # -- models ---------------------------------------------------------------

    def get_default_provider(self) -> str | None:
        return self.settings.get("defaultProvider")

    def get_default_model(self) -> str | None:
        return self.settings.get("defaultModel")

    def set_default_provider(self, provider: str) -> None:
        self.globalSettings["defaultProvider"] = provider
        self.mark_modified("defaultProvider")
        self.save()

    def set_default_model(self, model_id: str) -> None:
        self.globalSettings["defaultModel"] = model_id
        self.mark_modified("defaultModel")
        self.save()

    def set_default_model_and_provider(self, provider: str, model_id: str) -> None:
        self.globalSettings["defaultProvider"] = provider
        self.globalSettings["defaultModel"] = model_id
        self.mark_modified("defaultProvider")
        self.mark_modified("defaultModel")
        self.save()

    # -- steering / follow-up -------------------------------------------------

    def get_steering_mode(self) -> Literal["all", "one-at-a-time"]:
        return self.settings.get("steeringMode") or "one-at-a-time"

    def set_steering_mode(self, mode: Literal["all", "one-at-a-time"]) -> None:
        self.globalSettings["steeringMode"] = mode
        self.mark_modified("steeringMode")
        self.save()

    def get_follow_up_mode(self) -> Literal["all", "one-at-a-time"]:
        return self.settings.get("followUpMode") or "one-at-a-time"

    def set_follow_up_mode(self, mode: Literal["all", "one-at-a-time"]) -> None:
        self.globalSettings["followUpMode"] = mode
        self.mark_modified("followUpMode")
        self.save()

    # -- theme ---------------------------------------------------------------

    def get_theme_setting(self) -> str | None:
        value = self.settings.get("theme")
        if isinstance(value, str):
            return value
        return None

    def get_theme(self) -> str | None:
        theme = self.get_theme_setting()
        return None if theme and "/" in theme else theme

    def set_theme(self, theme: str) -> None:
        self.globalSettings["theme"] = theme
        self.mark_modified("theme")
        self.save()

    # -- thinking -------------------------------------------------------------

    def get_default_thinking_level(self) -> str | None:
        return self.settings.get("defaultThinkingLevel")

    def set_default_thinking_level(self, level: str) -> None:
        self.globalSettings["defaultThinkingLevel"] = level
        self.mark_modified("defaultThinkingLevel")
        self.save()

    # -- transport ------------------------------------------------------------

    def get_transport(self) -> Transport:
        return self.settings.get("transport") or "auto"

    def set_transport(self, transport: TransportSetting) -> None:
        self.globalSettings["transport"] = transport
        self.mark_modified("transport")
        self.save()

    # -- compaction -----------------------------------------------------------

    def get_compaction_enabled(self) -> bool:
        return (self.settings.get("compaction") or {}).get("enabled") is not False

    def set_compaction_enabled(self, enabled: bool) -> None:
        self.globalSettings.setdefault("compaction", {})["enabled"] = enabled
        self.mark_modified("compaction", "enabled")
        self.save()

    def get_compaction_reserve_tokens(self) -> int:
        value = (self.settings.get("compaction") or {}).get("reserveTokens")
        return value if value is not None else 16384

    def get_compaction_keep_recent_tokens(self) -> int:
        value = (self.settings.get("compaction") or {}).get("keepRecentTokens")
        return value if value is not None else 20000

    def get_compaction_settings(self) -> dict[str, Any]:
        return {
            "enabled": self.get_compaction_enabled(),
            "reserveTokens": self.get_compaction_reserve_tokens(),
            "keepRecentTokens": self.get_compaction_keep_recent_tokens(),
        }

    def get_branch_summary_settings(self) -> dict[str, Any]:
        branch_summary = self.settings.get("branchSummary") or {}
        reserve = branch_summary.get("reserveTokens")
        return {
            "reserveTokens": reserve if reserve is not None else 16384,
            "skipPrompt": branch_summary.get("skipPrompt") is True,
        }

    def get_branch_summary_skip_prompt(self) -> bool:
        return (self.settings.get("branchSummary") or {}).get("skipPrompt") is True

    # -- retry ----------------------------------------------------------------

    def get_retry_enabled(self) -> bool:
        return (self.settings.get("retry") or {}).get("enabled") is not False

    def set_retry_enabled(self, enabled: bool) -> None:
        self.globalSettings.setdefault("retry", {})["enabled"] = enabled
        self.mark_modified("retry", "enabled")
        self.save()

    def get_retry_settings(self) -> dict[str, Any]:
        retry = self.settings.get("retry") or {}
        max_retries = retry.get("maxRetries")
        base_delay_ms = retry.get("baseDelayMs")
        return {
            "enabled": self.get_retry_enabled(),
            "maxRetries": max_retries if max_retries is not None else 3,
            "baseDelayMs": base_delay_ms if base_delay_ms is not None else 2000,
        }

    def get_http_idle_timeout_ms(self) -> int:
        value = parse_timeout_setting(
            self.settings.get("httpIdleTimeoutMs"), "httpIdleTimeoutMs"
        )
        return value if value is not None else DEFAULT_HTTP_IDLE_TIMEOUT_MS

    def set_http_idle_timeout_ms(self, timeout_ms: float) -> None:
        if not math.isfinite(timeout_ms) or timeout_ms < 0:
            raise RuntimeError(f"Invalid httpIdleTimeoutMs setting: {timeout_ms}")
        self.globalSettings["httpIdleTimeoutMs"] = math.floor(timeout_ms)
        self.mark_modified("httpIdleTimeoutMs")
        self.save()

    def get_provider_retry_settings(self) -> dict[str, Any]:
        provider = (self.settings.get("retry") or {}).get("provider") or {}
        max_retry_delay_ms = provider.get("maxRetryDelayMs")
        return {
            "timeoutMs": provider.get("timeoutMs"),
            "maxRetries": provider.get("maxRetries"),
            "maxRetryDelayMs": max_retry_delay_ms
            if max_retry_delay_ms is not None
            else 60000,
        }

    def get_web_socket_connect_timeout_ms(self) -> int | None:
        return parse_timeout_setting(
            self.settings.get("websocketConnectTimeoutMs"), "websocketConnectTimeoutMs"
        )

    # -- misc flags -----------------------------------------------------------

    def get_hide_thinking_block(self) -> bool:
        return self.settings.get("hideThinkingBlock") is True

    def set_hide_thinking_block(self, hide: bool) -> None:
        self.globalSettings["hideThinkingBlock"] = hide
        self.mark_modified("hideThinkingBlock")
        self.save()

    def get_shell_path(self) -> str | None:
        return self.settings.get("shellPath")

    def set_shell_path(self, path: str | None) -> None:
        self.globalSettings["shellPath"] = path
        self.mark_modified("shellPath")
        self.save()

    def get_quiet_startup(self) -> bool:
        return self.settings.get("quietStartup") is True

    def set_quiet_startup(self, quiet: bool) -> None:
        self.globalSettings["quietStartup"] = quiet
        self.mark_modified("quietStartup")
        self.save()

    def get_default_project_trust(self) -> DefaultProjectTrust:
        value = self.globalSettings.get("defaultProjectTrust")
        return value if value in ("always", "never") else "ask"

    def set_default_project_trust(
        self, default_project_trust: DefaultProjectTrust
    ) -> None:
        self.globalSettings["defaultProjectTrust"] = default_project_trust
        self.mark_modified("defaultProjectTrust")
        self.save()

    def get_shell_command_prefix(self) -> str | None:
        return self.settings.get("shellCommandPrefix")

    def set_shell_command_prefix(self, prefix: str | None) -> None:
        self.globalSettings["shellCommandPrefix"] = prefix
        self.mark_modified("shellCommandPrefix")
        self.save()

    def get_npm_command(self) -> list[str] | None:
        npm_command = self.settings.get("npmCommand")
        return list(npm_command) if npm_command else None

    def set_npm_command(self, command: list[str] | None) -> None:
        self.globalSettings["npmCommand"] = list(command) if command else None
        self.mark_modified("npmCommand")
        self.save()

    def get_collapse_changelog(self) -> bool:
        return self.settings.get("collapseChangelog") is True

    def set_collapse_changelog(self, collapse: bool) -> None:
        self.globalSettings["collapseChangelog"] = collapse
        self.mark_modified("collapseChangelog")
        self.save()

    def get_enable_install_telemetry(self) -> bool:
        return self.settings.get("enableInstallTelemetry") is not False

    def set_enable_install_telemetry(self, enabled: bool) -> None:
        self.globalSettings["enableInstallTelemetry"] = enabled
        self.mark_modified("enableInstallTelemetry")
        self.save()

    # -- analytics ------------------------------------------------------------

    def get_enable_analytics(self) -> bool:
        return self.settings.get("enableAnalytics") is True

    def get_tracking_id(self) -> str | None:
        return self.settings.get("trackingId")

    def set_enable_analytics(self, enabled: bool) -> None:
        """Set the analytics opt-in preference; generates a tracking id on first opt-in."""
        self.globalSettings["enableAnalytics"] = enabled
        self.mark_modified("enableAnalytics")
        if enabled and not self.globalSettings.get("trackingId"):
            self.globalSettings["trackingId"] = str(uuid.uuid4())
            self.mark_modified("trackingId")
        self.save()

    # -- resource paths -------------------------------------------------------

    def get_packages(self) -> list[PackageSource]:
        return list(self.settings.get("packages") or [])

    def set_packages(self, packages: list[PackageSource]) -> None:
        self.globalSettings["packages"] = packages
        self.mark_modified("packages")
        self.save()

    def set_project_packages(self, packages: list[PackageSource]) -> None:
        self.update_project_settings(
            "packages", lambda settings: settings.__setitem__("packages", packages)
        )

    def get_extension_paths(self) -> list[str]:
        return list(self.settings.get("extensions") or [])

    def set_extension_paths(self, paths: list[str]) -> None:
        self.globalSettings["extensions"] = paths
        self.mark_modified("extensions")
        self.save()

    def set_project_extension_paths(self, paths: list[str]) -> None:
        self.update_project_settings(
            "extensions", lambda settings: settings.__setitem__("extensions", paths)
        )

    def get_skill_paths(self) -> list[str]:
        return list(self.settings.get("skills") or [])

    def set_skill_paths(self, paths: list[str]) -> None:
        self.globalSettings["skills"] = paths
        self.mark_modified("skills")
        self.save()

    def set_project_skill_paths(self, paths: list[str]) -> None:
        self.update_project_settings(
            "skills", lambda settings: settings.__setitem__("skills", paths)
        )

    def get_prompt_template_paths(self) -> list[str]:
        return list(self.settings.get("prompts") or [])

    def set_prompt_template_paths(self, paths: list[str]) -> None:
        self.globalSettings["prompts"] = paths
        self.mark_modified("prompts")
        self.save()

    def set_project_prompt_template_paths(self, paths: list[str]) -> None:
        self.update_project_settings(
            "prompts", lambda settings: settings.__setitem__("prompts", paths)
        )

    def get_theme_paths(self) -> list[str]:
        return list(self.settings.get("themes") or [])

    def set_theme_paths(self, paths: list[str]) -> None:
        self.globalSettings["themes"] = paths
        self.mark_modified("themes")
        self.save()

    def set_project_theme_paths(self, paths: list[str]) -> None:
        self.update_project_settings(
            "themes", lambda settings: settings.__setitem__("themes", paths)
        )

    def get_enable_skill_commands(self) -> bool:
        return self.settings.get("enableSkillCommands") is not False

    def set_enable_skill_commands(self, enabled: bool) -> None:
        self.globalSettings["enableSkillCommands"] = enabled
        self.mark_modified("enableSkillCommands")
        self.save()

    def get_thinking_budgets(self) -> ThinkingBudgets | None:
        return self.settings.get("thinkingBudgets")

    # -- terminal / images ----------------------------------------------------

    def get_show_images(self) -> bool:
        return (self.settings.get("terminal") or {}).get("showImages") is not False

    def set_show_images(self, show: bool) -> None:
        self.globalSettings.setdefault("terminal", {})["showImages"] = show
        self.mark_modified("terminal", "showImages")
        self.save()

    def get_image_width_cells(self) -> int:
        width = (self.settings.get("terminal") or {}).get("imageWidthCells")
        if not isinstance(width, (int, float)) or not math.isfinite(width):
            return 60
        return max(1, math.floor(width))

    def set_image_width_cells(self, width: float) -> None:
        self.globalSettings.setdefault("terminal", {})["imageWidthCells"] = max(
            1, math.floor(width)
        )
        self.mark_modified("terminal", "imageWidthCells")
        self.save()

    def get_clear_on_shrink(self) -> bool:
        # Settings takes precedence, then env var, then default false
        clear_on_shrink = (self.settings.get("terminal") or {}).get("clearOnShrink")
        if clear_on_shrink is not None:
            return clear_on_shrink
        return clear_on_shrink_enabled()

    def set_clear_on_shrink(self, enabled: bool) -> None:
        self.globalSettings.setdefault("terminal", {})["clearOnShrink"] = enabled
        self.mark_modified("terminal", "clearOnShrink")
        self.save()

    def get_show_terminal_progress(self) -> bool:
        return (self.settings.get("terminal") or {}).get("showTerminalProgress") is True

    def set_show_terminal_progress(self, enabled: bool) -> None:
        self.globalSettings.setdefault("terminal", {})["showTerminalProgress"] = enabled
        self.mark_modified("terminal", "showTerminalProgress")
        self.save()

    def get_image_auto_resize(self) -> bool:
        return (self.settings.get("images") or {}).get("autoResize") is not False

    def set_image_auto_resize(self, enabled: bool) -> None:
        self.globalSettings.setdefault("images", {})["autoResize"] = enabled
        self.mark_modified("images", "autoResize")
        self.save()

    def get_block_images(self) -> bool:
        return (self.settings.get("images") or {}).get("blockImages") is True

    def set_block_images(self, blocked: bool) -> None:
        self.globalSettings.setdefault("images", {})["blockImages"] = blocked
        self.mark_modified("images", "blockImages")
        self.save()

    # -- model cycling --------------------------------------------------------

    def get_enabled_models(self) -> list[str] | None:
        return self.settings.get("enabledModels")

    def set_enabled_models(self, patterns: list[str] | None) -> None:
        self.globalSettings["enabledModels"] = patterns
        self.mark_modified("enabledModels")
        self.save()

    # -- UI preferences -------------------------------------------------------

    def get_double_escape_action(self) -> Literal["fork", "tree", "none"]:
        return self.settings.get("doubleEscapeAction") or "tree"

    def set_double_escape_action(self, action: Literal["fork", "tree", "none"]) -> None:
        self.globalSettings["doubleEscapeAction"] = action
        self.mark_modified("doubleEscapeAction")
        self.save()

    def get_tree_filter_mode(self) -> TreeFilterMode:
        mode = self.settings.get("treeFilterMode")
        valid = ("default", "no-tools", "user-only", "labeled-only", "all")
        return mode if mode in valid else "default"

    def set_tree_filter_mode(self, mode: TreeFilterMode) -> None:
        self.globalSettings["treeFilterMode"] = mode
        self.mark_modified("treeFilterMode")
        self.save()

    def get_show_hardware_cursor(self) -> bool:
        value = self.settings.get("showHardwareCursor")
        if value is not None:
            return value
        return hardware_cursor_enabled()

    def set_show_hardware_cursor(self, enabled: bool) -> None:
        self.globalSettings["showHardwareCursor"] = enabled
        self.mark_modified("showHardwareCursor")
        self.save()

    def get_editor_padding_x(self) -> int:
        value = self.settings.get("editorPaddingX")
        return value if value is not None else 0

    def set_editor_padding_x(self, padding: float) -> None:
        self.globalSettings["editorPaddingX"] = max(0, min(3, math.floor(padding)))
        self.mark_modified("editorPaddingX")
        self.save()

    def get_autocomplete_max_visible(self) -> int:
        value = self.settings.get("autocompleteMaxVisible")
        return value if value is not None else 5

    def set_autocomplete_max_visible(self, max_visible: float) -> None:
        self.globalSettings["autocompleteMaxVisible"] = max(
            3, min(20, math.floor(max_visible))
        )
        self.mark_modified("autocompleteMaxVisible")
        self.save()

    def get_code_block_indent(self) -> str:
        value = (self.settings.get("markdown") or {}).get("codeBlockIndent")
        return value if value is not None else "  "

    def get_warnings(self) -> WarningSettings:
        return cast("WarningSettings", dict(self.settings.get("warnings") or {}))

    def set_warnings(self, warnings: WarningSettings) -> None:
        self.globalSettings["warnings"] = cast("WarningSettings", dict(warnings))
        self.mark_modified("warnings")
        self.save()
