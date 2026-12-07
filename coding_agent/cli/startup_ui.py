"""启动阶段的 TUI 对话框（信任、首次设置、恢复会话）。

- ``void promise`` 形式的 fire-and-forget 调用改为 ``asyncio.create_task``。
- ``setTimeout(resolve, 25)`` 改为 ``asyncio.sleep(0.025)``。
- ``existsSync`` 改为 :func:`os.path.exists`。
"""

import asyncio
import os
from typing import TypedDict

from coding_agent.theme import (
    Theme,
    detect_terminal_background_from_env,
    detect_terminal_theme_for_auto,
    init_theme,
    load_theme_from_path,
    parse_auto_theme_setting,
    resolve_theme_setting,
    set_registered_themes,
    set_theme,
)
from ui.tui import TUI, ProcessTerminal, set_keybindings

from ..app_config import (
    APP_NAME,
    CONFIG_DIR_NAME,
    ENV_AGENT_DIR,
    PACKAGE_NAME,
    get_agent_dir,
    get_settings_path,
)
from ..core.package_manager import DefaultPackageManager, ResolvedResource
from ..core.package_sources import MissingSourceAction
from ..core.settings import SettingsManager
from ..core.workspace import KeybindingsManager
from ..env import experimental_features_enabled
from ..modes.interactive.components.editors.extension_input import (
    ExtensionInputComponent,
)
from ..modes.interactive.components.selectors.extension_selector import (
    ExtensionSelectorComponent,
)
from ..modes.interactive.components.selectors.first_time_setup import (
    FirstTimeSetupComponent,
    FirstTimeSetupResult,
)

OFFICIAL_PACKAGE_NAME = "seed"
OFFICIAL_APP_NAME = "seed"
OFFICIAL_CONFIG_DIR_NAME = ".seed"


type StartupSelectValue = str | bool | None


class StartupSelectOption(TypedDict):
    """启动选择器中的一个选项。"""

    label: str
    value: StartupSelectValue


class DistributionMetadata(TypedDict):
    """用于判断是否为官方发行版的元数据。"""

    packageName: str
    appName: str
    configDirName: str


def is_official_distribution(metadata: DistributionMetadata) -> bool:
    """判断当前发行版是否为官方 seed 发行版。"""
    return (
        metadata["packageName"] == OFFICIAL_PACKAGE_NAME
        and metadata["appName"] == OFFICIAL_APP_NAME
        and metadata["configDirName"] == OFFICIAL_CONFIG_DIR_NAME
    )


def load_themes(resources: list[ResolvedResource]) -> list[Theme]:
    """加载启动阶段可用的主题，忽略损坏的主题。"""
    themes: list[Theme] = []
    seen: set[str] = set()
    for resource in resources:
        if not resource["enabled"]:
            continue
        try:
            loaded_theme = load_theme_from_path(resource["path"])
            if loaded_theme.name:
                if loaded_theme.name in seen:
                    continue
                seen.add(loaded_theme.name)
            themes.append(loaded_theme)
        except Exception:  # noqa: BLE001, S110 - 与源码一致地跳过损坏主题
            # 启动提示不因主题损坏而失败；正常的资源加载器稍后会报告诊断。
            pass
    return themes


async def load_startup_themes(settings_manager: SettingsManager) -> list[Theme]:
    """使用全局设置为启动阶段解析内置与用户主题。"""
    global_settings_manager = SettingsManager.in_memory(
        settings_manager.get_global_settings(), {"projectTrusted": False}
    )
    package_manager = DefaultPackageManager(
        {
            "cwd": os.getcwd(),
            "agentDir": get_agent_dir(),
            "settingsManager": global_settings_manager,
        }
    )

    async def _skip(_source: str) -> MissingSourceAction:
        return "skip"

    resolved_paths = await package_manager.resolve(_skip)
    return load_themes(resolved_paths["themes"])


async def create_startup_tui(settings_manager: SettingsManager) -> TUI:
    """创建启动对话框使用的 TUI 实例。"""
    set_registered_themes(await load_startup_themes(settings_manager))
    terminal_theme = detect_terminal_background_from_env()["theme"]
    init_theme(
        resolve_theme_setting(settings_manager.get_theme_setting(), terminal_theme)
        or terminal_theme
    )
    set_keybindings(KeybindingsManager.create())
    ui = TUI(ProcessTerminal(), settings_manager.get_show_hardware_cursor())
    ui.set_clear_on_shrink(settings_manager.get_clear_on_shrink())
    return ui


def start_startup_tui(ui: TUI, settings_manager: SettingsManager) -> None:
    """启动 TUI，并异步应用终端主题检测结果。"""
    ui.start()
    asyncio.ensure_future(apply_detected_startup_theme(ui, settings_manager))


async def apply_detected_startup_theme(
    ui: TUI, settings_manager: SettingsManager
) -> None:
    """当主题设置为自动时，应用检测到的终端主题。"""
    theme_setting = settings_manager.get_theme_setting()
    if theme_setting and not parse_auto_theme_setting(theme_setting):
        return

    terminal_theme = await detect_terminal_theme_for_auto(ui=ui, timeout_ms=100)
    set_theme(resolve_theme_setting(theme_setting, terminal_theme) or terminal_theme)
    ui.invalidate()
    ui.request_render()


async def clear_startup_tui(ui: TUI) -> None:
    """清空启动 TUI 并等待一次短延迟。"""
    ui.clear()
    ui.request_render()
    await asyncio.sleep(0.025)


def should_run_first_time_setup(settings_path: str | None = None) -> bool:
    """以下条件全部满足时运行首次设置：

    - 当前是官方 seed 发行版（不是 fork 或重命名版本）
    - 实验性功能已启用（``SEED_EXPERIMENTAL=1``）
    - 使用默认 agent 目录（没有自定义目录覆盖）
    - 之前未完成设置（``settings.json`` 不存在）
    """
    if settings_path is None:
        settings_path = get_settings_path()

    if not is_official_distribution(
        DistributionMetadata(
            packageName=PACKAGE_NAME,
            appName=APP_NAME,
            configDirName=CONFIG_DIR_NAME,
        )
    ):
        return False
    if not experimental_features_enabled():
        return False
    if os.environ.get(ENV_AGENT_DIR):
        return False
    return not os.path.exists(settings_path)


async def show_startup_selector(
    settings_manager: SettingsManager,
    title: str,
    options: list[StartupSelectOption],
) -> StartupSelectValue:
    """显示启动选择器，并返回所选条目的 ``value``。"""
    ui = await create_startup_tui(settings_manager)
    future: asyncio.Future[StartupSelectValue] = (
        asyncio.get_running_loop().create_future()
    )
    settled = False

    async def finish(result: StartupSelectValue) -> None:
        nonlocal settled
        if settled:
            return
        settled = True
        await clear_startup_tui(ui)
        ui.stop()
        if not future.done():
            future.set_result(result)

    def on_select(option: str) -> None:
        asyncio.ensure_future(
            finish(
                next(
                    (
                        entry.get("value")
                        for entry in options
                        if entry["label"] == option
                    ),
                    None,
                )
            )
        )

    def on_cancel() -> None:
        asyncio.ensure_future(finish(None))

    selector = ExtensionSelectorComponent(
        title,
        [entry["label"] for entry in options],
        on_select,
        on_cancel,
        {"tui": ui},
    )
    ui.add_child(selector)
    ui.set_focus(selector)
    start_startup_tui(ui, settings_manager)
    return await future


async def show_first_time_setup(settings_manager: SettingsManager) -> None:
    """显示首次设置对话框并持久化结果。"""
    ui = await create_startup_tui(settings_manager)
    future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    settled = False

    async def finish(result: FirstTimeSetupResult | None) -> None:
        nonlocal settled
        if settled:
            return
        settled = True
        if result is not None:
            settings_manager.set_theme(result["theme"])
            settings_manager.set_enable_analytics(result["shareAnalytics"])
            await settings_manager.flush()
        await clear_startup_tui(ui)
        ui.stop()
        if not future.done():
            future.set_result(None)

    async def show_setup() -> None:
        ui.start()
        detected_theme = await detect_terminal_theme_for_auto(ui=ui, timeout_ms=100)
        set_theme(detected_theme)

        def on_theme_preview(theme_name: str) -> None:
            set_theme(theme_name)
            ui.request_render()

        def on_submit(result: FirstTimeSetupResult) -> None:
            asyncio.ensure_future(finish(result))

        def on_cancel() -> None:
            asyncio.ensure_future(finish(None))

        component = FirstTimeSetupComponent(
            {
                "detected_theme": detected_theme,
                "on_theme_preview": on_theme_preview,
                "onSubmit": on_submit,
                "onCancel": on_cancel,
            }
        )
        ui.add_child(component)
        ui.set_focus(component)
        ui.request_render()

    asyncio.ensure_future(show_setup())
    return await future


async def show_startup_input(
    settings_manager: SettingsManager,
    title: str,
    placeholder: str | None = None,
) -> str | None:
    ui = await create_startup_tui(settings_manager)
    future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
    settled = False
    input: ExtensionInputComponent

    async def finish(result: str | None) -> None:
        nonlocal settled
        if settled:
            return
        settled = True
        input.dispose()
        await clear_startup_tui(ui)
        ui.stop()
        if not future.done():
            future.set_result(result)

    def on_submit(value: str) -> None:
        asyncio.ensure_future(finish(value))

    def on_cancel() -> None:
        asyncio.ensure_future(finish(None))

    input = ExtensionInputComponent(
        title,
        placeholder,
        on_submit,
        on_cancel,
        {"tui": ui},
    )
    ui.add_child(input)
    ui.set_focus(input)
    start_startup_tui(ui, settings_manager)
    return await future
