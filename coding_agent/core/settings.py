"""设置、项目信任与配置值解析。"""

import copy
import json
import math
import os
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import suppress
from typing import Any, Literal, Protocol, TypedDict, cast

from ai.types import ThinkingBudgets, Transport

from ..app_config import CONFIG_DIR_NAME, get_agent_dir
from ..env import (
    clear_on_shrink_enabled,
    hardware_cursor_enabled,
)
from ..utils.paths import canonicalize_path, normalize_path, resolve_path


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


class NoticesSettings(TypedDict, total=False):
    cacheMisses: bool
    cacheWarming: bool
    compactionCosts: bool
    reasoningDrops: bool


NOTICE_KEYS = ("cacheMisses", "cacheWarming", "compactionCosts", "reasoningDrops")


DefaultProjectTrust = Literal["ask", "always", "never"]
TransportSetting = Transport

TreeFilterMode = Literal["default", "no-tools", "user-only", "labeled-only", "all"]
QuietStartupMode = Literal["off", "header", "all"]
CacheWarmingMode = Literal["off", "streaming", "idle"]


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
    notices: NoticesSettings
    shellPath: str | None
    quietStartup: bool | Literal["header"]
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
    defaultTools: list[str] | None
    sessionShareDestination: Literal["auto", "gist", "radius"]
    doubleEscapeAction: Literal["fork", "tree", "none"]
    treeFilterMode: TreeFilterMode
    thinkingBudgets: ThinkingBudgets
    editorPaddingX: int
    outputPad: int
    cacheWarming: CacheWarmingMode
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
    lock_path: str,
    error_message: str,
    max_attempts: int = 10,
    delay_ms: int = 20,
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
    raise RuntimeError(error_message) from last_error


def _release_lock_file(lock_path: str) -> None:
    with suppress(OSError):
        os.remove(lock_path)


class FileSettingsStorage:
    def __init__(self, cwd: str, agent_dir: str) -> None:
        resolved_cwd = resolve_path(cwd)
        resolved_agent_dir = resolve_path(agent_dir)
        self.globalSettingsPath = os.path.join(resolved_agent_dir, "settings.json")
        self.project_settingsPath = os.path.join(
            resolved_cwd, CONFIG_DIR_NAME, "settings.json"
        )

    def acquire_lock_sync_with_retry(self, path: str) -> Callable[[], None]:
        dir_name = os.path.dirname(path)
        if dir_name and not os.path.exists(dir_name):
            os.makedirs(dir_name, exist_ok=True)
        return _acquire_lock_file(f"{path}.lock", "Failed to acquire settings lock")

    def withLock(self, scope: SettingsScope, fn: SettingsLockFn) -> None:  # noqa: N802 - SettingsStorage 协议方法名
        path = (
            self.globalSettingsPath if scope == "global" else self.project_settingsPath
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
        self.project_settingsLoadError = project_load_error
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
            self.project_settingsLoadError = None
            self.settings = deep_merge_settings(
                self.globalSettings, self.project_settings
            )
            return

        project_load = SettingsManager.try_load_from_storage(
            self.storage, "project", trusted
        )
        self.project_settings = project_load["settings"]
        self.project_settingsLoadError = project_load["error"]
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
            self.project_settingsLoadError = None
        else:
            self.project_settingsLoadError = project_load["error"]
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

        if self.project_settingsLoadError:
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

    def get_quiet_startup_mode(self) -> QuietStartupMode:
        value = self.settings.get("quietStartup")
        if value == "header":
            return "header"
        return "all" if value is True else "off"

    def get_quiet_startup(self) -> bool:
        return self.get_quiet_startup_mode() != "off"

    def set_quiet_startup(self, quiet: bool | Literal["header"]) -> None:
        self.globalSettings["quietStartup"] = quiet
        self.settings["quietStartup"] = quiet
        self.mark_modified("quietStartup")

    def get_session_share_destination(self) -> Literal["auto", "gist", "radius"]:
        value = self.settings.get("sessionShareDestination")
        if value in ("gist", "radius"):
            return value
        return "auto"

    def set_session_share_destination(
        self, destination: Literal["auto", "gist", "radius"]
    ) -> None:
        self.globalSettings["sessionShareDestination"] = destination
        self.settings["sessionShareDestination"] = destination
        self.mark_modified("sessionShareDestination")

    def get_schema_errors(self) -> list[str]:
        from .config_schemas import validate_settings_schema

        return validate_settings_schema(cast("dict[str, Any]", self.settings))

    def get_default_tools(self) -> list[str] | None:
        global_tools = self._string_list(self.globalSettings.get("defaultTools"))
        project_tools = self._string_list(self.project_settings.get("defaultTools"))
        if project_tools is None:
            return global_tools
        if not project_tools:
            return []
        if all(entry.startswith(("+", "-")) for entry in project_tools):
            from .tool_selection import resolve_tool_selection

            base = resolve_tool_selection(global_tools) if global_tools else None
            return resolve_tool_selection(project_tools, base)
        return project_tools

    @staticmethod
    def _string_list(value: object) -> list[str] | None:
        if not isinstance(value, list):
            return None
        return [item for item in value if isinstance(item, str)]

    def set_default_tools(self, tools: list[str] | None) -> None:
        self.globalSettings["defaultTools"] = tools
        self.settings["defaultTools"] = tools
        self.mark_modified("defaultTools")

    def get_cache_warming(self) -> CacheWarmingMode:
        value = self.settings.get("cacheWarming")
        return value if value in ("off", "streaming", "idle") else "idle"

    def set_cache_warming(self, mode: CacheWarmingMode) -> None:
        self.globalSettings["cacheWarming"] = mode
        self.settings["cacheWarming"] = mode
        self.mark_modified("cacheWarming")

    def get_output_pad(self) -> int:
        value = self.settings.get("outputPad")
        if isinstance(value, int) and 0 <= value <= 2:
            return value
        return 1

    def set_output_pad(self, pad: int) -> None:
        self.globalSettings["outputPad"] = min(2, max(0, pad))
        self.settings["outputPad"] = min(2, max(0, pad))
        self.mark_modified("outputPad")

    def get_notices(self) -> dict[str, bool]:
        """返回 4 个通知开关的当前值；缺省为关闭。"""
        notices = self.settings.get("notices") or {}
        return {key: bool(notices.get(key, False)) for key in NOTICE_KEYS}

    def get_notice(self, key: str) -> bool:
        return self.get_notices().get(key, False)

    def set_notice(self, key: str, enabled: bool) -> None:
        if key not in NOTICE_KEYS:
            raise ValueError(f"Unknown notice: {key}")
        self.globalSettings.setdefault("notices", {})[key] = enabled
        self.settings.setdefault("notices", {})[key] = enabled
        self.mark_modified("notices", key)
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


AppMode = Literal["interactive", "print", "json", "rpc"]


class ResolveProjectTrustedOptions(TypedDict, total=False):
    cwd: str
    trustStore: ProjectTrustStore
    trustOverride: bool | None
    defaultProjectTrust: DefaultProjectTrust
    extensionsResult: Any  # LoadExtensionsResult
    projectTrustContext: Any  # ProjectTrustContext
    onExtensionError: Callable[[str], None]


def format_project_trust_prompt(cwd: str) -> str:
    return (
        "Trust project folder?\n"
        f"{cwd}\n\n"
        f"This allows seed to load {CONFIG_DIR_NAME} settings and resources, install missing "
        "project packages, and execute project extensions."
    )


def _field(target: Any, name: str, default: Any = None) -> Any:
    """Read a property from an object or a mapping (the port mixes both shapes)."""
    if isinstance(target, Mapping):
        return target.get(name, default)
    return getattr(target, name, default)


async def select_project_trust_option(
    cwd: str,
    ctx: Any,
) -> ProjectTrustOption | None:
    options = get_project_trust_options(cwd, {"includeSessionOnly": True})
    ui = _field(ctx, "ui")
    select = _field(ui, "select")
    selected = await select(
        format_project_trust_prompt(cwd),
        [option.get("label") or "" for option in options],
    )
    return next((option for option in options if option.get("label") == selected), None)


def save_project_trust_prompt_result(
    trust_store: ProjectTrustStore, result: ProjectTrustOption
) -> None:
    updates = result.get("updates")
    if updates:
        trust_store.set_many(updates)


async def resolve_project_trusted(options: ResolveProjectTrustedOptions) -> bool:
    trust_override = options.get("trustOverride")
    if trust_override is not None:
        return trust_override
    if not has_trust_requiring_project_resources(options.get("cwd") or ""):
        return True

    extensions_result = options.get("extensionsResult")
    if extensions_result is not None:
        # 延迟导入：runner 依赖 settings，顶层导入会成环
        from .extensions.runner import emit_project_trust_event

        emitted = await emit_project_trust_event(
            extensions_result,
            {"type": "project_trust", "cwd": options["cwd"]},
            options["projectTrustContext"],
        )
        on_extension_error = options.get("onExtensionError")
        for error in emitted["errors"]:
            if on_extension_error is not None:
                on_extension_error(
                    f'Extension "{error["extensionPath"]}" project_trust error: {error["error"]}'
                )
        result = emitted.get("result")
        if result is not None:
            trusted = result["trusted"] == "yes"
            if result.get("remember") is True:
                options["trustStore"].set(options["cwd"], trusted)
            return trusted

    decision = options["trustStore"].get(options["cwd"])
    if decision is not None:
        return decision

    default_project_trust = options.get("defaultProjectTrust") or "ask"
    if default_project_trust == "always":
        return True
    if default_project_trust == "never":
        return False

    if not _field(options["projectTrustContext"], "hasUI"):
        return False

    selected = await select_project_trust_option(
        options["cwd"], options["projectTrustContext"]
    )
    trust_store = options.get("trustStore")
    if selected is not None and trust_store is not None:
        save_project_trust_prompt_result(trust_store, selected)
        return bool(selected.get("trusted"))
    return False


ProjectTrustDecision = bool | None


class ProjectTrustStoreEntry(TypedDict):
    path: str
    decision: bool


class ProjectTrustUpdate(TypedDict):
    path: str
    decision: ProjectTrustDecision


class ProjectTrustOption(TypedDict, total=False):
    label: str
    trusted: bool
    updates: list[ProjectTrustUpdate]
    savedPath: str  # optional like the TS property


TrustFile = dict[str, bool | None]

TRUST_REQUIRING_PROJECT_CONFIG_RESOURCES: tuple[str, ...] = (
    "settings.json",
    "extensions",
    "skills",
    "prompts",
    "themes",
    "SYSTEM.md",
    "APPEND_SYSTEM.md",
)


def normalize_cwd(cwd: str) -> str:
    return canonicalize_path(resolve_path(cwd))


def _exists(path: str) -> bool:
    return os.path.exists(path)


def find_nearest_trust_entry(
    data: TrustFile, cwd: str
) -> ProjectTrustStoreEntry | None:
    current_dir = normalize_cwd(cwd)
    while True:
        value = data.get(current_dir)
        if value is True or value is False:
            return {"path": current_dir, "decision": value}

        parent_dir = os.path.dirname(current_dir)
        if parent_dir == current_dir:
            return None
        current_dir = parent_dir


def get_project_trust_parent_path(cwd: str) -> str | None:
    trust_path = normalize_cwd(cwd)
    parent_dir = os.path.dirname(trust_path)
    return None if parent_dir == trust_path else parent_dir


def get_project_trust_options(
    cwd: str, options: dict[str, bool] | None = None
) -> list[ProjectTrustOption]:
    trust_path = normalize_cwd(cwd)
    include_session_only = bool(options and options.get("includeSessionOnly"))
    trust_options: list[ProjectTrustOption] = [
        {
            "label": "Trust",
            "trusted": True,
            "updates": [{"path": trust_path, "decision": True}],
            "savedPath": trust_path,
        }
    ]
    parent_path = get_project_trust_parent_path(cwd)
    if parent_path is not None:
        trust_options.append(
            {
                "label": f"Trust parent folder ({parent_path})",
                "trusted": True,
                "updates": [
                    {"path": parent_path, "decision": True},
                    {"path": trust_path, "decision": None},
                ],
                "savedPath": parent_path,
            }
        )
    if include_session_only:
        trust_options.append(
            {"label": "Trust (this session only)", "trusted": True, "updates": []}
        )
    trust_options.append(
        {
            "label": "Do not trust",
            "trusted": False,
            "updates": [{"path": trust_path, "decision": False}],
            "savedPath": trust_path,
        }
    )
    if include_session_only:
        trust_options.append(
            {
                "label": "Do not trust (this session only)",
                "trusted": False,
                "updates": [],
            }
        )
    return trust_options


def read_trust_file(path: str) -> TrustFile:
    if not _exists(path):
        return {}

    try:
        with open(path, encoding="utf-8") as file:
            parsed = json.load(file)
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Failed to read trust store {path}: {error}") from error

    if not isinstance(parsed, dict):
        raise TypeError(f"Invalid trust store {path}: expected an object")

    data: TrustFile = {}
    for key, value in parsed.items():
        if value is not True and value is not False and value is not None:
            raise RuntimeError(
                f"Invalid trust store {path}: value for {json.dumps(key)} must be true, false, or null"
            )
        data[key] = value
    return data


def write_trust_file(path: str, data: TrustFile) -> None:
    sorted_data: TrustFile = {}
    for key in sorted(data.keys()):
        value = data[key]
        if value is True or value is False or value is None:
            sorted_data[key] = value
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        file.write(f"{json.dumps(sorted_data, indent=2, ensure_ascii=False)}\n")


def acquire_trust_lock_sync(path: str) -> Callable[[], None]:
    trust_dir = os.path.dirname(path)
    os.makedirs(trust_dir, exist_ok=True)
    return _acquire_lock_file(f"{path}.lock", "Failed to acquire trust store lock")


def with_trust_file_lock[T](path: str, fn: Callable[[], T]) -> T:
    release = acquire_trust_lock_sync(path)
    try:
        return fn()
    finally:
        release()


def has_trust_requiring_project_resources(cwd: str) -> bool:
    """True when cwd has project-local resources gated by project trust."""
    home_dir = canonicalize_path(
        resolve_path(os.environ.get("HOME") or os.path.expanduser("~"))
    )
    user_agents_skills_dir = os.path.join(home_dir, ".agents", "skills")
    current_dir = canonicalize_path(resolve_path(cwd))

    config_dir = os.path.join(current_dir, CONFIG_DIR_NAME)
    if any(
        _exists(os.path.join(config_dir, entry))
        for entry in TRUST_REQUIRING_PROJECT_CONFIG_RESOURCES
    ):
        return True

    while True:
        agents_skills_dir = os.path.join(current_dir, ".agents", "skills")
        if agents_skills_dir != user_agents_skills_dir and _exists(agents_skills_dir):
            return True

        parent_dir = os.path.dirname(current_dir)
        if parent_dir == current_dir:
            return False
        current_dir = parent_dir


class ProjectTrustStore:
    def __init__(self, agent_dir: str) -> None:
        self.trust_path = os.path.join(resolve_path(agent_dir), "trust.json")

    def get(self, cwd: str) -> ProjectTrustDecision:
        entry = self.get_entry(cwd)
        return entry["decision"] if entry else None

    def get_entry(self, cwd: str) -> ProjectTrustStoreEntry | None:
        def read() -> ProjectTrustStoreEntry | None:
            return find_nearest_trust_entry(read_trust_file(self.trust_path), cwd)

        return with_trust_file_lock(self.trust_path, read)

    def set(self, cwd: str, decision: ProjectTrustDecision) -> None:
        self.set_many([{"path": cwd, "decision": decision}])

    def set_many(self, decisions: list[ProjectTrustUpdate]) -> None:
        def update() -> None:
            data = read_trust_file(self.trust_path)
            for decision in decisions:
                key = normalize_cwd(decision["path"])
                if decision["decision"] is None:
                    data.pop(key, None)
                else:
                    data[key] = decision["decision"]
            write_trust_file(self.trust_path, data)

        with_trust_file_lock(self.trust_path, update)


# Cache for shell command results (persists for process lifetime)

DEFAULT_HTTP_IDLE_TIMEOUT_MS = 300_000


class HttpIdleTimeoutChoice(TypedDict):
    """设置界面中的一个超时选项。"""

    label: str
    timeoutMs: int


HTTP_IDLE_TIMEOUT_CHOICES: list[HttpIdleTimeoutChoice] = [
    {"label": "30 sec", "timeoutMs": 30_000},
    {"label": "1 min", "timeoutMs": 60_000},
    {"label": "2 min", "timeoutMs": 120_000},
    {"label": "5 min", "timeoutMs": 300_000},
    {"label": "disabled", "timeoutMs": 0},
]


def parse_http_idle_timeout_ms(value: object) -> int | None:
    """解析用户输入的超时值；非法输入返回 ``None``，``disabled`` 返回 0。"""
    if isinstance(value, str):
        trimmed = value.strip()
        if trimmed.lower() == "disabled":
            return 0
        if len(trimmed) == 0:
            return None
        try:
            return parse_http_idle_timeout_ms(float(trimmed))
        except ValueError:
            return None

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if math.isnan(value) or value < 0:
        return None
    return int(value // 1)


def format_http_idle_timeout_ms(timeout_ms: int) -> str:
    """把毫秒值格式化为设置界面标签。"""
    for choice in HTTP_IDLE_TIMEOUT_CHOICES:
        if choice["timeoutMs"] == timeout_ms:
            return choice["label"]
    return f"{timeout_ms / 1000:g} sec"


def apply_http_proxy_settings(http_proxy: str | None) -> None:
    """把代理地址写入 ``HTTP_PROXY``/``HTTPS_PROXY``（不覆盖已有值）。"""
    proxy = http_proxy.strip() if http_proxy else ""
    if not proxy:
        return
    os.environ.setdefault("HTTP_PROXY", proxy)
    os.environ.setdefault("HTTPS_PROXY", proxy)
