"""加载 Python 扩展模块。

扩展通过 ``importlib`` 加载 —— 扩展文件是一个暴露 ``extension``（或 ``default``）
工厂的 ``.py`` 模块。扩展模块直接导入 ``agent``、``ai``、``ui.tui`` 和
``coding_agent``，因此不需要别名或虚拟模块机制。发现阶段因此接受 ``.py`` 文件
和 ``index.py`` 入口点；``package.json`` 的 "seed" 清单仍被支持。
"""

import hashlib
import importlib.util
import inspect
import json
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any, cast

from ...config import CONFIG_DIR_NAME, get_agent_dir

# ``coding_agent.utils.paths`` 先导入：utils 包会急切地重新导出 ``changelog``
# （changelog 又会导入包的 config），因此在 utils 包之前导入 config 模块会触发
# 那个既有的循环。
from ...utils.paths import resolve_path
from ..event_bus import EventBus, create_event_bus
from ..source_info import SourceInfoOptions, create_synthetic_source_info
from .types import (
    ExecOptions,
    Extension,
    ExtensionAPI,
    ExtensionFactory,
    ExtensionRuntime,
    FlagOptions,
    LoadExtensionsResult,
    MessageRenderer,
    ProviderConfig,
    RegisteredCommandOptions,
    ToolDefinition,
)

HandlerFn = Callable[..., Awaitable[Any]]

extension_cache_cwd: str | None = None
extension_cache_generation = 0
extension_cache: dict[str, ExtensionFactory] = {}


class ExtensionCacheToken(dict):
    """单个已解析 cwd 的缓存代际标记（``{cwd, generation}``）。"""


def clear_extension_cache() -> None:
    """丢弃所有已缓存的扩展工厂并开始新的缓存代际。"""
    global extension_cache_cwd, extension_cache_generation
    extension_cache.clear()
    extension_cache_cwd = None
    extension_cache_generation += 1


def use_extension_cache_cwd(cwd: str) -> ExtensionCacheToken:
    global extension_cache_cwd
    resolved_cwd = resolve_path(cwd)
    if extension_cache_cwd is not None and extension_cache_cwd != resolved_cwd:
        clear_extension_cache()
    extension_cache_cwd = resolved_cwd
    return ExtensionCacheToken(cwd=resolved_cwd, generation=extension_cache_generation)


def create_extension_runtime() -> ExtensionRuntime:
    """创建一个带有抛出式存根的运行时供动作方法使用。

    ``ExtensionRunner.bind_core()`` 会用真实实现替换这些存根。
    """
    return ExtensionRuntime()


class _ExtensionAPI:
    """交给扩展工厂的 ``ExtensionAPI``。

    注册方法写入 extension 对象；动作方法委托给共享运行时。
    """

    def __init__(
        self,
        extension: Extension,
        runtime: ExtensionRuntime,
        cwd: str,
        event_bus: EventBus,
    ) -> None:
        self._extension = extension
        self._runtime = runtime
        self._cwd = cwd
        self.events = event_bus

    # ---------------------------------------------------------------- registration

    def on(self, event: str, handler: HandlerFn) -> None:
        self._runtime.assertActive()
        self._extension["handlers"].setdefault(event, []).append(handler)

    def registerTool(self, tool: ToolDefinition | dict[str, Any]) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        definition = dict(tool)
        self._extension["tools"][definition["name"]] = {
            "definition": definition,
            "sourceInfo": self._extension["sourceInfo"],
        }
        self._runtime.refreshTools()

    def registerCommand(self, name: str, options: RegisteredCommandOptions) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._extension["commands"][name] = {
            "name": name,
            "sourceInfo": self._extension["sourceInfo"],
            **options,
        }

    def registerShortcut(self, shortcut: str, options: dict[str, Any]) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._extension["shortcuts"][shortcut] = {
            "shortcut": shortcut,
            "extensionPath": self._extension["path"],
            **options,
        }

    def registerFlag(self, name: str, options: FlagOptions) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._extension["flags"][name] = {
            "name": name,
            "extensionPath": self._extension["path"],
            **options,
        }
        default = options.get("default")
        if default is not None and name not in self._runtime.flagValues:
            self._runtime.flagValues[name] = default

    def registerMessageRenderer(  # noqa: N802 - 扩展 API/协议名
        self,
        customType: str,  # noqa: N803 - 扩展 API/协议名
        renderer: MessageRenderer,  # noqa: N803 - 扩展 API/协议名
    ) -> None:
        self._runtime.assertActive()
        self._extension["messageRenderers"][customType] = renderer

    # ---------------------------------------------------------------- flag access

    def getFlag(self, name: str) -> bool | str | None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        if name not in self._extension["flags"]:
            return None
        return self._runtime.flagValues.get(name)

    # ---------------------------------------------------------------- actions

    def sendMessage(self, message: Any, options: Any = None) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.sendMessage(message, options)

    def sendUserMessage(self, content: Any, options: Any = None) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.sendUserMessage(content, options)

    def appendEntry(self, customType: str, data: Any = None) -> None:  # noqa: N802, N803 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.appendEntry(customType, data)

    def setSessionName(self, name: str) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.setSessionName(name)

    def getSessionName(self) -> str | None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        return self._runtime.getSessionName()

    def setLabel(self, entryId: str, label: str | None) -> None:  # noqa: N802, N803 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.setLabel(entryId, label)

    def exec(
        self, command: str, args: list[str], options: Any = None
    ) -> Awaitable[Any]:
        self._runtime.assertActive()
        from ..exec import exec_command

        cwd_option = (
            options.get("cwd")
            if isinstance(options, dict)
            else getattr(options, "cwd", None)
        )
        return exec_command(
            command, args, cwd_option or self._cwd, cast("ExecOptions | None", options)
        )

    def getActiveTools(self) -> list[str]:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        return self._runtime.getActiveTools()

    def getAllTools(self) -> list[Any]:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        return self._runtime.getAllTools()

    def setActiveTools(self, toolNames: list[str]) -> None:  # noqa: N802, N803 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.setActiveTools(toolNames)

    def getCommands(self) -> list[Any]:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        return self._runtime.getCommands()

    def setModel(self, model: Any) -> Awaitable[bool]:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        return self._runtime.setModel(model)

    def getThinkingLevel(self) -> Any:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        return self._runtime.getThinkingLevel()

    def setThinkingLevel(self, level: Any) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.setThinkingLevel(level)

    def registerProvider(self, name: str, config: ProviderConfig) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.registerProvider(name, config, self._extension["path"])

    def unregisterProvider(self, name: str) -> None:  # noqa: N802 - 扩展 API/协议名
        self._runtime.assertActive()
        self._runtime.unregisterProvider(name, self._extension["path"])


def create_extension_api(
    extension: Extension,
    runtime: ExtensionRuntime,
    cwd: str,
    event_bus: EventBus,
) -> ExtensionAPI:
    """为扩展创建 ``ExtensionAPI``。"""
    return _ExtensionAPI(extension, runtime, cwd, event_bus)


def is_current_cache_token(cache_token: ExtensionCacheToken | None) -> bool:
    return (
        cache_token is not None
        and extension_cache_cwd == cache_token["cwd"]
        and extension_cache_generation == cache_token["generation"]
    )


def _import_extension_module(extension_path: str) -> Any:
    if not extension_path.endswith(".py"):
        raise RuntimeError(
            f"Unsupported extension module {extension_path}: "
            "this port runs Python extensions only (.py)"
        )
    module_name = (
        "seed_extension_" + hashlib.sha1(extension_path.encode()).hexdigest()[:16]
    )
    spec = importlib.util.spec_from_file_location(module_name, extension_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load extension module: {extension_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def _resolve_extension_factory(module: Any) -> ExtensionFactory | None:
    factory = getattr(module, "extension", None)
    if not callable(factory):
        factory = getattr(module, "default", None)
    return factory if callable(factory) else None


async def load_extension_module(
    extension_path: str, cache_token: ExtensionCacheToken | None = None
) -> ExtensionFactory | None:
    if is_current_cache_token(cache_token):
        cached_factory = extension_cache.get(extension_path)
        if cached_factory is not None:
            return cached_factory

    factory = _resolve_extension_factory(_import_extension_module(extension_path))
    if factory is None:
        return None
    if is_current_cache_token(cache_token):
        extension_cache[extension_path] = factory
    return factory


def create_extension(extension_path: str, resolved_path: str) -> Extension:
    """创建一个空集合的 Extension 对象。"""
    source = (
        extension_path[1:-1].split(":")[0] or "temporary"
        if extension_path.startswith("<") and extension_path.endswith(">")
        else "local"
    )
    base_dir = (
        None if extension_path.startswith("<") else os.path.dirname(resolved_path)
    )
    source_options: SourceInfoOptions = {"source": source}
    if base_dir is not None:
        source_options["baseDir"] = base_dir

    return {
        "path": extension_path,
        "resolvedPath": resolved_path,
        "sourceInfo": create_synthetic_source_info(extension_path, source_options),
        "handlers": {},
        "tools": {},
        "messageRenderers": {},
        "commands": {},
        "flags": {},
        "shortcuts": {},
    }


async def load_extension(
    extension_path: str,
    cwd: str,
    event_bus: EventBus,
    runtime: ExtensionRuntime,
    cache_token: ExtensionCacheToken | None = None,
) -> dict[str, Any]:
    resolved_path = resolve_path(extension_path, cwd, {"normalizeUnicodeSpaces": True})

    try:
        factory = await load_extension_module(resolved_path, cache_token)
        if factory is None:
            return {
                "extension": None,
                "error": f"Extension does not export a valid factory function: {extension_path}",
            }

        extension = create_extension(extension_path, resolved_path)
        api = create_extension_api(extension, runtime, cwd, event_bus)
        result = factory(api)
        if inspect.isawaitable(result):
            await result

        return {"extension": extension, "error": None}
    except Exception as err:  # noqa: BLE001 - 镜像上游的兜底捕获
        message = str(err) or type(err).__name__
        return {"extension": None, "error": f"Failed to load extension: {message}"}


async def load_extension_from_factory(
    factory: ExtensionFactory,
    cwd: str,
    event_bus: EventBus,
    runtime: ExtensionRuntime,
    extension_path: str = "<inline>",
) -> Extension:
    """从内联工厂函数创建 Extension。"""
    extension = create_extension(extension_path, extension_path)
    resolved_cwd = resolve_path(cwd)
    api = create_extension_api(extension, runtime, resolved_cwd, event_bus)
    result = factory(api)
    if inspect.isawaitable(result):
        await result
    return extension


async def load_extensions_internal(
    paths: list[str],
    cwd: str,
    event_bus: EventBus | None = None,
    runtime: ExtensionRuntime | None = None,
    use_cache: bool = False,
) -> LoadExtensionsResult:
    extensions: list[Extension] = []
    errors: list[dict[str, str]] = []
    cache_token = use_extension_cache_cwd(cwd) if use_cache else None
    resolved_cwd = cache_token["cwd"] if cache_token is not None else resolve_path(cwd)
    resolved_event_bus = event_bus if event_bus is not None else create_event_bus()
    resolved_runtime = runtime if runtime is not None else create_extension_runtime()

    for ext_path in paths:
        loaded = await load_extension(
            ext_path, resolved_cwd, resolved_event_bus, resolved_runtime, cache_token
        )

        if loaded["error"]:
            errors.append({"path": ext_path, "error": loaded["error"]})
            continue

        if loaded["extension"] is not None:
            extensions.append(loaded["extension"])

    return {"extensions": extensions, "errors": errors, "runtime": resolved_runtime}


async def load_extensions(
    paths: list[str],
    cwd: str,
    event_bus: EventBus | None = None,
    runtime: ExtensionRuntime | None = None,
) -> LoadExtensionsResult:
    """从路径加载扩展。"""
    return await load_extensions_internal(paths, cwd, event_bus, runtime)


async def load_extensions_cached(
    paths: list[str],
    cwd: str,
    event_bus: EventBus | None = None,
    runtime: ExtensionRuntime | None = None,
) -> LoadExtensionsResult:
    """从路径加载扩展，复用为此 cwd 缓存的工厂。"""
    return await load_extensions_internal(paths, cwd, event_bus, runtime, True)


class SeedManifest(dict):
    """``package.json`` 的 "seed" 清单：``{extensions?, themes?, skills?, prompts?}``。"""


def read_seed_manifest(package_json_path: str) -> SeedManifest | None:
    try:
        with open(package_json_path, encoding="utf-8") as file:
            content = file.read()
        pkg = json.loads(content)
        if isinstance(pkg.get("seed"), dict):
            return SeedManifest(pkg["seed"])
        return None
    except OSError, ValueError:
        return None


def is_extension_file(name: str) -> bool:
    return name.endswith(".py")


def resolve_extension_entries(dir: str) -> list[str] | None:
    """从目录解析扩展入口点。

    检查：

    1. 带 "seed.extensions" 字段的 ``package.json`` -> 返回声明的路径
    2. ``index.py`` -> 返回该 index 文件

    若未找到入口点则返回 None。
    """
    package_json_path = os.path.join(dir, "package.json")
    if os.path.exists(package_json_path):
        manifest = read_seed_manifest(package_json_path)
        manifest_extensions = (
            manifest.get("extensions") if manifest is not None else None
        )
        if manifest_extensions:
            entries: list[str] = []
            for ext_path in manifest_extensions:
                resolved_ext_path = os.path.abspath(os.path.join(dir, ext_path))
                if os.path.exists(resolved_ext_path):
                    entries.append(resolved_ext_path)
            if entries:
                return entries

    index_py = os.path.join(dir, "index.py")
    if os.path.exists(index_py):
        return [index_py]

    return None


def discover_extensions_in_dir(dir: str) -> list[str]:
    """在目录中发现扩展。

    发现规则：

    1. 直接文件：``extensions/*.py`` -> 加载
    2. 带 index 的子目录：``extensions/*/index.py`` -> 加载
    3. 带 package.json 的子目录：``extensions/*/package.json`` 含 "seed" 字段 -> 加载其声明内容

    不递归超过一级。复杂包必须使用 package.json 清单。
    """
    if not os.path.exists(dir):
        return []

    discovered: list[str] = []

    try:
        with os.scandir(dir) as iterator:
            entries = list(iterator)
    except OSError:
        return []

    for entry in entries:
        entry_path = os.path.join(dir, entry.name)

        # 1. 直接文件：*.py
        if (entry.is_file() or entry.is_symlink()) and is_extension_file(entry.name):
            discovered.append(entry_path)
            continue

        # 2 & 3. 子目录
        if entry.is_dir() or entry.is_symlink():
            entries_ = resolve_extension_entries(entry_path)
            if entries_:
                discovered.extend(entries_)

    return discovered


async def discover_and_load_extensions(
    configured_paths: list[str],
    cwd: str,
    agent_dir: str | None = None,
    event_bus: EventBus | None = None,
) -> LoadExtensionsResult:
    """从标准位置发现并加载扩展。"""
    resolved_cwd = resolve_path(cwd)
    resolved_agent_dir = resolve_path(
        agent_dir if agent_dir is not None else get_agent_dir()
    )
    all_paths: list[str] = []
    seen: set[str] = set()

    def add_paths(paths: list[str]) -> None:
        for p in paths:
            resolved = os.path.abspath(p)
            if resolved not in seen:
                seen.add(resolved)
                all_paths.append(p)

    # 1. 项目本地扩展：cwd/${CONFIG_DIR_NAME}/extensions/
    local_ext_dir = os.path.join(resolved_cwd, CONFIG_DIR_NAME, "extensions")
    add_paths(discover_extensions_in_dir(local_ext_dir))

    # 2. 全局扩展：agentDir/extensions/
    global_ext_dir = os.path.join(resolved_agent_dir, "extensions")
    add_paths(discover_extensions_in_dir(global_ext_dir))

    # 3. 显式配置的路径
    for p in configured_paths:
        resolved = resolve_path(p, resolved_cwd, {"normalizeUnicodeSpaces": True})
        if os.path.exists(resolved) and os.path.isdir(resolved):
            # 检查 package.json 的 seed 清单或 index.py
            entries = resolve_extension_entries(resolved)
            if entries:
                add_paths(entries)
                continue
            # 无显式入口 —— 发现目录中的单个文件
            add_paths(discover_extensions_in_dir(resolved))
            continue

        add_paths([resolved])

    return await load_extensions(all_paths, resolved_cwd, event_bus)
