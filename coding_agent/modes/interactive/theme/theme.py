"""主题加载、解析与终端颜色检测。"""

import json
import math
import os
import threading
from collections.abc import Callable
from typing import Any, Literal, NotRequired, Protocol, TypedDict

from jsonschema import Draft202012Validator

from agent.types import ThinkingLevel
from ui.tui import (
    EditorTheme,
    MarkdownTheme,
    RgbColor,
    SelectListTheme,
    SettingsListTheme,
    get_capabilities,
)

from ....config import get_custom_themes_dir, get_themes_dir
from ....core.source_info import SourceInfo

# ``coding_agent.utils`` 必须在 ``coding_agent.config`` 之前导入：utils 包会急切地
# 导入 ``changelog``，而 changelog 又导入 ``config``；先导入 utils 子模块
# 可让该循环在本模块作为入口时解析。
# ponytail: 待 utils/__init__ 懒加载 changelog 后，移除此顺序注释。
from ....utils.ansi import RESET_BG, RESET_FG, chalk
from ....utils.fs_watch import close_watcher, watch_with_error_handler
from ....utils.syntax_highlight import highlight, supports_language

# ============================================================================
# 类型与 Schema
# ============================================================================

ColorValue = (
    str | int
)  # 十六进制 "#ff0000"、变量引用 "primary"、空字符串 ""，或 256 色索引
ColorMode = Literal["truecolor", "256color"]

_COLOR_VALUE_SCHEMA: dict[str, Any] = {
    "oneOf": [
        {"type": "string"},  # 十六进制 "#ff0000"、变量引用 "primary" 或空字符串 ""
        {"type": "integer", "minimum": 0, "maximum": 255},  # 256 色索引
    ]
}

# ``colors`` 对象必须定义的全部颜色（typebox ``required`` 顺序）。
# 核心 UI（10），思考文本（1），背景与内容文本（11），Markdown（10），
# 工具差异（3），语法高亮（9），思考级别边框（6），Bash 模式（1）。
_THEME_COLOR_KEYS = [
    # 核心 UI（10 个颜色）
    "accent",
    "border",
    "borderAccent",
    "borderMuted",
    "success",
    "error",
    "warning",
    "muted",
    "dim",
    "text",
    # 思考块文本（1 个颜色）
    "thinkingText",
    # 背景与内容文本（11 个颜色）
    "selectedBg",
    "userMessageBg",
    "userMessageText",
    "customMessageBg",
    "customMessageText",
    "customMessageLabel",
    "toolPendingBg",
    "toolSuccessBg",
    "toolErrorBg",
    "toolTitle",
    "toolOutput",
    # Markdown（10 个颜色）
    "mdHeading",
    "mdLink",
    "mdLinkUrl",
    "mdCode",
    "mdCodeBlock",
    "mdCodeBlockBorder",
    "mdQuote",
    "mdQuoteBorder",
    "mdHr",
    "mdListBullet",
    # 工具差异（3 个颜色）
    "toolDiffAdded",
    "toolDiffRemoved",
    "toolDiffContext",
    # 语法高亮（9 个颜色）
    "syntaxComment",
    "syntaxKeyword",
    "syntaxFunction",
    "syntaxVariable",
    "syntaxString",
    "syntaxNumber",
    "syntaxType",
    "syntaxOperator",
    "syntaxPunctuation",
    # 思考级别边框（6 个颜色）
    "thinkingOff",
    "thinkingMinimal",
    "thinkingLow",
    "thinkingMedium",
    "thinkingHigh",
    "thinkingXhigh",
    # Bash 模式（1 个颜色）
    "bashMode",
]

_THEME_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["name", "colors"],
    "properties": {
        "$schema": {"type": "string"},
        "name": {"type": "string"},
        "vars": {"type": "object", "additionalProperties": _COLOR_VALUE_SCHEMA},
        "colors": {
            "type": "object",
            "required": _THEME_COLOR_KEYS,
            "properties": dict.fromkeys(_THEME_COLOR_KEYS, _COLOR_VALUE_SCHEMA),
        },
        "export": {
            "type": "object",
            "properties": {
                "pageBg": _COLOR_VALUE_SCHEMA,
                "cardBg": _COLOR_VALUE_SCHEMA,
                "infoBg": _COLOR_VALUE_SCHEMA,
            },
        },
    },
}

ThemeJson = TypedDict(
    "ThemeJson",
    {
        "$schema": NotRequired[str],
        "name": str,
        "vars": NotRequired[dict[str, ColorValue]],
        "colors": dict[str, ColorValue],
        "export": NotRequired[dict[str, ColorValue]],
    },
)

_validate_theme_json = Draft202012Validator(_THEME_JSON_SCHEMA)

ThemeColor = Literal[
    # 核心 UI
    "accent",
    "border",
    "borderAccent",
    "borderMuted",
    "success",
    "error",
    "warning",
    "muted",
    "dim",
    "text",
    # 思考文本
    "thinkingText",
    # 用户消息与工具文本
    "userMessageText",
    "customMessageText",
    "customMessageLabel",
    "toolTitle",
    "toolOutput",
    # Markdown
    "mdHeading",
    "mdLink",
    "mdLinkUrl",
    "mdCode",
    "mdCodeBlock",
    "mdCodeBlockBorder",
    "mdQuote",
    "mdQuoteBorder",
    "mdHr",
    "mdListBullet",
    # 工具差异
    "toolDiffAdded",
    "toolDiffRemoved",
    "toolDiffContext",
    # 语法高亮
    "syntaxComment",
    "syntaxKeyword",
    "syntaxFunction",
    "syntaxVariable",
    "syntaxString",
    "syntaxNumber",
    "syntaxType",
    "syntaxOperator",
    "syntaxPunctuation",
    # 思考级别边框
    "thinkingOff",
    "thinkingMinimal",
    "thinkingLow",
    "thinkingMedium",
    "thinkingHigh",
    "thinkingXhigh",
    # Bash 模式
    "bashMode",
]

ThemeBg = Literal[
    # 选中项背景
    "selectedBg",
    # 用户消息背景
    "userMessageBg",
    # 自定义消息背景
    "customMessageBg",
    # 工具执行框背景（待定/成功/错误）
    "toolPendingBg",
    "toolSuccessBg",
    "toolErrorBg",
]

# ============================================================================
# 颜色工具
# ============================================================================


def hex_to_rgb(hex: str) -> dict[str, Any]:
    cleaned = hex.replace("#", "")
    if len(cleaned) != 6:
        raise RuntimeError(f"Invalid hex color: {hex}")
    try:
        r = int(cleaned[0:2], 16)
        g = int(cleaned[2:4], 16)
        b = int(cleaned[4:6], 16)
    except ValueError as error:
        raise RuntimeError(f"Invalid hex color: {hex}") from error
    return {"r": r, "g": g, "b": b}


# 6x6x6 色立方体各通道取值（索引 0-5）
CUBE_VALUES = [0, 95, 135, 175, 215, 255]

# 灰阶渐变取值（索引 232-255，24 级灰度，从 8 到 238）
GRAY_VALUES = [8 + i * 10 for i in range(24)]


def find_closest_cube_index(value: int) -> int:
    min_dist = math.inf
    min_idx = 0
    for i, cube_value in enumerate(CUBE_VALUES):
        dist = abs(value - cube_value)
        if dist < min_dist:
            min_dist = dist
            min_idx = i
    return min_idx


def find_closest_gray_index(gray: int) -> int:
    min_dist = math.inf
    min_idx = 0
    for i, gray_value in enumerate(GRAY_VALUES):
        dist = abs(gray - gray_value)
        if dist < min_dist:
            min_dist = dist
            min_idx = i
    return min_idx


def color_distance(r1: int, g1: int, b1: int, r2: int, g2: int, b2: int) -> float:
    # 加权欧氏距离（人眼对绿色更敏感）
    dr = r1 - r2
    dg = g1 - g2
    db = b1 - b2
    return dr * dr * 0.299 + dg * dg * 0.587 + db * db * 0.114


def _round_half_up(value: float) -> int:
    """与 JavaScript ``Math.round`` 一致（0.5 向 +Infinity 取整）。"""
    return math.floor(value + 0.5)


def rgb_to256(r: int, g: int, b: int) -> int:
    # 在 6x6x6 色立方体中找最近颜色
    r_idx = find_closest_cube_index(r)
    g_idx = find_closest_cube_index(g)
    b_idx = find_closest_cube_index(b)
    cube_r = CUBE_VALUES[r_idx]
    cube_g = CUBE_VALUES[g_idx]
    cube_b = CUBE_VALUES[b_idx]
    cube_index = 16 + 36 * r_idx + 6 * g_idx + b_idx
    cube_dist = color_distance(r, g, b, cube_r, cube_g, cube_b)

    # 找最近的灰阶
    gray = _round_half_up(0.299 * r + 0.587 * g + 0.114 * b)
    gray_idx = find_closest_gray_index(gray)
    gray_value = GRAY_VALUES[gray_idx]
    gray_index = 232 + gray_idx
    gray_dist = color_distance(r, g, b, gray_value, gray_value, gray_value)

    # 检查颜色是否有明显饱和度（色相有意义）
    # 若最大-最小色差显著，优先色立方体以保留色调
    max_c = max(r, g, b)
    min_c = min(r, g, b)
    spread = max_c - min_c

    # 仅当颜色接近中性（色差 < 10）
    # 且灰阶确实更近时才考虑灰阶
    if spread < 10 and gray_dist < cube_dist:
        return gray_index

    return cube_index


def hex_to256(hex: str) -> int:
    rgb = hex_to_rgb(hex)
    return rgb_to256(rgb["r"], rgb["g"], rgb["b"])


def fg_ansi(color: ColorValue, mode: ColorMode) -> str:
    if color == "":
        return RESET_FG
    if isinstance(color, int):
        return f"\x1b[38;5;{color}m"
    if color.startswith("#"):
        if mode == "truecolor":
            rgb = hex_to_rgb(color)
            return f"\x1b[38;2;{rgb['r']};{rgb['g']};{rgb['b']}m"
        index = hex_to256(color)
        return f"\x1b[38;5;{index}m"
    raise RuntimeError(f"Invalid color value: {color}")


def bg_ansi(color: ColorValue, mode: ColorMode) -> str:
    if color == "":
        return RESET_BG
    if isinstance(color, int):
        return f"\x1b[48;5;{color}m"
    if color.startswith("#"):
        if mode == "truecolor":
            rgb = hex_to_rgb(color)
            return f"\x1b[48;2;{rgb['r']};{rgb['g']};{rgb['b']}m"
        index = hex_to256(color)
        return f"\x1b[48;5;{index}m"
    raise RuntimeError(f"Invalid color value: {color}")


def resolve_var_refs(
    value: ColorValue,
    vars: dict[str, ColorValue],
    visited: set[str] | None = None,
) -> ColorValue:
    if isinstance(value, int) or value == "" or value.startswith("#"):
        return value
    if visited is None:
        visited = set()
    if value in visited:
        raise RuntimeError(f"Circular variable reference detected: {value}")
    if value not in vars:
        raise RuntimeError(f"Variable reference not found: {value}")
    visited.add(value)
    return resolve_var_refs(vars[value], vars, visited)


def resolve_theme_colors(
    colors: dict[str, ColorValue], vars: dict[str, ColorValue] | None = None
) -> dict[str, ColorValue]:
    vars = vars or {}
    resolved: dict[str, ColorValue] = {}
    for key, value in colors.items():
        resolved[key] = resolve_var_refs(value, vars)
    return resolved


# ============================================================================
# 主题类
# ============================================================================


class ThemeOptions(TypedDict, total=False):
    name: str | None
    source_path: str | None
    source_info: SourceInfo | None


class Theme:
    name: str | None
    source_path: str | None
    source_info: SourceInfo | None
    _fg_colors: dict[str, str]
    _bg_colors: dict[str, str]
    _mode: ColorMode

    def __init__(
        self,
        fg_colors: dict[str, ColorValue],
        bg_colors: dict[str, ColorValue],
        mode: ColorMode,
        options: ThemeOptions | None = None,
    ) -> None:
        options = options or {}
        self.name = options.get("name")
        self.source_path = options.get("sourcePath")
        self.source_info = options.get("sourceInfo")
        self._mode = mode
        self._fg_colors = {}
        for key, value in fg_colors.items():
            self._fg_colors[key] = fg_ansi(value, mode)
        self._bg_colors = {}
        for key, value in bg_colors.items():
            self._bg_colors[key] = bg_ansi(value, mode)

    def fg(self, color: ThemeColor, text: str) -> str:
        ansi = self._fg_colors.get(color)
        if not ansi:
            raise RuntimeError(f"Unknown theme color: {color}")
        return f"{ansi}{text}{RESET_FG}"  # 仅重置前景色

    def bg(self, color: ThemeBg, text: str) -> str:
        ansi = self._bg_colors.get(color)
        if not ansi:
            raise RuntimeError(f"Unknown theme background color: {color}")
        return f"{ansi}{text}{RESET_BG}"  # 仅重置背景色

    def bold(self, text: str) -> str:
        return chalk.bold(text)

    def italic(self, text: str) -> str:
        return chalk.italic(text)

    def underline(self, text: str) -> str:
        return chalk.underline(text)

    def inverse(self, text: str) -> str:
        return chalk.inverse(text)

    def strikethrough(self, text: str) -> str:
        return chalk.strikethrough(text)

    def get_fg_ansi(self, color: ThemeColor) -> str:
        ansi = self._fg_colors.get(color)
        if not ansi:
            raise RuntimeError(f"Unknown theme color: {color}")
        return ansi

    def get_bg_ansi(self, color: ThemeBg) -> str:
        ansi = self._bg_colors.get(color)
        if not ansi:
            raise RuntimeError(f"Unknown theme background color: {color}")
        return ansi

    def get_color_mode(self) -> ColorMode:
        return self._mode

    def get_thinking_border_color(self, level: ThinkingLevel) -> Callable[[str], str]:
        # 将思考级别映射到专用主题颜色
        def style_off(str: str) -> str:
            return self.fg("thinkingOff", str)

        def style_minimal(str: str) -> str:
            return self.fg("thinkingMinimal", str)

        def style_low(str: str) -> str:
            return self.fg("thinkingLow", str)

        def style_medium(str: str) -> str:
            return self.fg("thinkingMedium", str)

        def style_high(str: str) -> str:
            return self.fg("thinkingHigh", str)

        def style_xhigh(str: str) -> str:
            return self.fg("thinkingXhigh", str)

        if level == "off":
            return style_off
        if level == "minimal":
            return style_minimal
        if level == "low":
            return style_low
        if level == "medium":
            return style_medium
        if level == "high":
            return style_high
        if level == "xhigh":
            return style_xhigh
        if level == "max":
            return style_xhigh
        return style_off

    def get_bash_mode_border_color(self) -> Callable[[str], str]:
        def style(str: str) -> str:
            return self.fg("bashMode", str)

        return style


# ============================================================================
# 主题加载
# ============================================================================

_BuiltinThemes: dict[str, ThemeJson] | None = None


def get_builtin_themes() -> dict[str, ThemeJson]:
    global _BuiltinThemes
    if _BuiltinThemes is None:
        themes_dir = get_themes_dir()
        dark_path = os.path.join(themes_dir, "dark.json")
        light_path = os.path.join(themes_dir, "light.json")
        with open(dark_path, encoding="utf-8") as file:
            dark = json.load(file)
        with open(light_path, encoding="utf-8") as file:
            light = json.load(file)
        _BuiltinThemes = {"dark": dark, "light": light}
    return _BuiltinThemes


class ThemeInfo(TypedDict, total=False):
    name: str
    path: str | None


def get_available_themes() -> list[str]:
    return [theme_info["name"] for theme_info in get_available_themes_with_paths()]


def get_available_themes_with_paths() -> list[dict[str, Any]]:
    themes_dir = get_themes_dir()
    result: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add_theme(theme_info: dict[str, Any]) -> None:
        if theme_info["name"] in seen:
            return
        seen.add(theme_info["name"])
        result.append(theme_info)

    # 内置主题
    for name in get_builtin_themes():
        add_theme({"name": name, "path": os.path.join(themes_dir, f"{name}.json")})

    # 自定义主题
    for theme_info in get_custom_theme_infos():
        add_theme(theme_info)

    for name, theme in registered_themes.items():
        add_theme({"name": name, "path": theme.source_path})

    return sorted(result, key=lambda item: item["name"])


def get_custom_theme_infos() -> list[dict[str, Any]]:
    custom_themes_dir = get_custom_themes_dir()
    result: list[dict[str, Any]] = []
    if not os.path.exists(custom_themes_dir):
        return result

    for file in os.listdir(custom_themes_dir):
        if not file.endswith(".json"):
            continue
        theme_path = os.path.join(custom_themes_dir, file)
        try:
            custom_theme = load_theme_from_path(theme_path)
            if custom_theme.name:
                result.append({"name": custom_theme.name, "path": theme_path})
        except Exception:  # noqa: BLE001, S110 - 无效主题在此忽略，由资源加载器上报
            # 无效主题在此忽略；资源加载器会在正常启动/重载时上报。
            pass
    return result


def assert_theme_name_is_valid(name: str) -> None:
    if "/" in name:
        raise RuntimeError(
            f'Invalid theme name "{name}": theme names cannot contain "/" because it is reserved for automatic light/dark theme settings.'
        )


def parse_theme_json(label: str, json_value: Any) -> ThemeJson:
    if not _validate_theme_json.is_valid(json_value):
        errors = list(_validate_theme_json.iter_errors(json_value))
        missing_colors: set[str] = set()
        other_errors: list[str] = []

        for error in errors:
            instance_path = (
                "/" + "/".join(str(segment) for segment in error.absolute_path)
                if error.absolute_path
                else "/"
            )
            if error.validator == "required" and instance_path == "/colors":
                # jsonschema 为每个属性报告一个错误；schema 的 required 列表
                # 对应 TypeBox 的 ``params.requiredProperties``。
                required_properties = error.validator_value
                colors = (
                    json_value.get("colors") if isinstance(json_value, dict) else None
                )
                present = colors if isinstance(colors, dict) else {}
                for required_property in required_properties or []:
                    if required_property not in present:
                        missing_colors.add(required_property)
                continue

            other_errors.append(f"  - {instance_path}: {error.message}")

        error_message = f'Invalid theme "{label}":\n'
        if missing_colors:
            error_message += "\nMissing required color tokens:\n"
            error_message += "\n".join(
                f"  - {color}" for color in sorted(missing_colors)
            )
            error_message += (
                '\n\nPlease add these colors to your theme\'s "colors" object.'
            )
            error_message += "\nSee the built-in themes (dark.json, light.json) for reference values."
        if other_errors:
            error_message += "\n\nOther errors:\n" + "\n".join(other_errors)

        raise RuntimeError(error_message)

    theme_json = json_value
    assert_theme_name_is_valid(theme_json["name"])
    return theme_json


def parse_theme_json_content(label: str, content: str) -> ThemeJson:
    try:
        json_value = json.loads(content)
    except ValueError as error:
        raise RuntimeError(f"Failed to parse theme {label}: {error}") from error
    return parse_theme_json(label, json_value)


def load_theme_json(name: str) -> ThemeJson:
    builtin_themes = get_builtin_themes()
    if name in builtin_themes:
        return builtin_themes[name]
    registered_theme = registered_themes.get(name)
    if registered_theme is not None and registered_theme.source_path:
        with open(registered_theme.source_path, encoding="utf-8") as file:
            content = file.read()
        return parse_theme_json_content(registered_theme.source_path, content)
    if registered_theme is not None:
        raise RuntimeError(f'Theme "{name}" does not have a source path for export')
    custom_themes_dir = get_custom_themes_dir()
    theme_path = os.path.join(custom_themes_dir, f"{name}.json")
    if not os.path.exists(theme_path):
        raise RuntimeError(f"Theme not found: {name}")
    with open(theme_path, encoding="utf-8") as file:
        content = file.read()
    return parse_theme_json_content(name, content)


# 背景色键集合：这些键归入背景色，其余归入前景色
_BG_COLOR_KEYS = {
    "selectedBg",
    "userMessageBg",
    "customMessageBg",
    "toolPendingBg",
    "toolSuccessBg",
    "toolErrorBg",
}


def create_theme(
    theme_json: ThemeJson, mode: ColorMode | None = None, source_path: str | None = None
) -> Theme:
    color_mode = (
        mode
        if mode is not None
        else ("truecolor" if get_capabilities().true_color else "256color")
    )
    resolved_colors = resolve_theme_colors(theme_json["colors"], theme_json.get("vars"))
    fg_colors: dict[str, ColorValue] = {}
    bg_colors: dict[str, ColorValue] = {}
    for key, value in resolved_colors.items():
        if key in _BG_COLOR_KEYS:
            bg_colors[key] = value
        else:
            fg_colors[key] = value
    return Theme(
        fg_colors,
        bg_colors,
        color_mode,
        ThemeOptions(name=theme_json["name"], source_path=source_path),
    )


def load_theme_from_path(theme_path: str, mode: ColorMode | None = None) -> Theme:
    with open(theme_path, encoding="utf-8") as file:
        content = file.read()
    theme_json = parse_theme_json_content(theme_path, content)
    return create_theme(theme_json, mode, theme_path)


def load_theme(name: str, mode: ColorMode | None = None) -> Theme:
    registered_theme = registered_themes.get(name)
    if registered_theme is not None:
        return registered_theme
    theme_json = load_theme_json(name)
    return create_theme(theme_json, mode)


def get_theme_by_name(name: str) -> Theme | None:
    try:
        return load_theme(name)
    except Exception:  # noqa: BLE001 - 主题加载失败返回 None
        return None


TerminalTheme = Literal["dark", "light"]


def parse_auto_theme_setting(theme_setting: str | None) -> dict[str, Any] | None:
    if not theme_setting:
        return None
    slash_index = theme_setting.find("/")
    if slash_index == -1 or theme_setting.find("/", slash_index + 1) != -1:
        return None

    light_theme = theme_setting[:slash_index].strip()
    dark_theme = theme_setting[slash_index + 1 :].strip()
    if not light_theme or not dark_theme:
        return None
    return {"lightTheme": light_theme, "darkTheme": dark_theme}


def resolve_theme_setting(
    theme_setting: str | None, terminal_theme: TerminalTheme
) -> str | None:
    auto_theme = parse_auto_theme_setting(theme_setting)
    if auto_theme is not None:
        return (
            auto_theme["lightTheme"]
            if terminal_theme == "light"
            else auto_theme["darkTheme"]
        )
    if theme_setting is not None and "/" in theme_setting:
        return None
    if isinstance(theme_setting, str):
        return theme_setting
    return None


class TerminalThemeDetection(TypedDict):
    theme: TerminalTheme
    source: Literal["terminal background", "COLORFGBG", "fallback"]
    detail: str
    confidence: Literal["high", "low"]


class TerminalThemeDetectionOptions(TypedDict, total=False):
    env: dict[str, str]


class TerminalBackgroundThemeDetector(Protocol):
    async def query_terminal_background_color(
        self, timeout_ms: int
    ) -> RgbColor | None: ...


class TerminalAutoThemeDetector(TerminalBackgroundThemeDetector, Protocol):
    async def query_terminal_color_scheme(
        self, timeout_ms: int
    ) -> TerminalTheme | None: ...


class TerminalBackgroundThemeDetectionOptions(
    TerminalThemeDetectionOptions, total=False
):
    ui: TerminalBackgroundThemeDetector
    timeout_ms: int


class TerminalAutoThemeDetectionOptions(TerminalThemeDetectionOptions, total=False):
    ui: TerminalAutoThemeDetector
    timeout_ms: int


def get_color_fg_bg_background_index(colorfgbg: str) -> int | None:
    parts = colorfgbg.split(";")
    for i in range(len(parts) - 1, -1, -1):
        try:
            bg = int(parts[i].strip(), 10)
        except ValueError:
            continue
        if 0 <= bg <= 255:
            return bg
    return None


def get_rgb_color_luminance(rgb: RgbColor) -> float:
    def to_linear(channel: int) -> float:
        value = channel / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * to_linear(rgb.r)
        + 0.7152 * to_linear(rgb.g)
        + 0.0722 * to_linear(rgb.b)
    )


def get_ansi_color_luminance(index: int) -> float:
    return get_rgb_color_luminance(RgbColor(**hex_to_rgb(ansi256_to_hex(index))))


def get_theme_for_rgb_color(rgb: RgbColor) -> TerminalTheme:
    return "light" if get_rgb_color_luminance(rgb) >= 0.5 else "dark"


def detect_terminal_background_from_env(
    options: TerminalThemeDetectionOptions | None = None,
) -> dict[str, Any]:
    env = (options or {}).get("env")
    if env is None:
        env = os.environ
    colorfgbg = env.get("COLORFGBG") or ""
    bg = get_color_fg_bg_background_index(colorfgbg)
    if bg is not None:
        return {
            "theme": "light" if get_ansi_color_luminance(bg) >= 0.5 else "dark",
            "source": "COLORFGBG",
            "detail": f"background color index {bg}",
            "confidence": "high",
        }

    return {
        "theme": "dark",
        "source": "fallback",
        "detail": "no terminal background hint found",
        "confidence": "low",
    }


async def detect_terminal_background_theme(
    *,
    ui: TerminalBackgroundThemeDetector,
    timeout_ms: int,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    try:
        rgb = await ui.query_terminal_background_color(timeout_ms)
        if rgb is not None:
            return {
                "theme": get_theme_for_rgb_color(rgb),
                "source": "terminal background",
                "detail": f"OSC 11 background rgb({rgb.r}, {rgb.g}, {rgb.b})",
                "confidence": "high",
            }
    except Exception:  # noqa: BLE001, S110 - 终端查询失败时回退到环境检测
        # 终端查询失败时回退到基于环境的检测。
        pass

    return detect_terminal_background_from_env(
        TerminalThemeDetectionOptions(env=env) if env is not None else None
    )


async def detect_terminal_theme_for_auto(
    *,
    ui: TerminalAutoThemeDetector,
    timeout_ms: int,
    env: dict[str, str] | None = None,
) -> TerminalTheme:
    try:
        color_scheme = await ui.query_terminal_color_scheme(timeout_ms)
        if color_scheme:
            return color_scheme
    except Exception:  # noqa: BLE001, S110 - DSR 查询不受支持时回退到其它检测
        # 颜色方案 DSR 不受支持时回退到 OSC 11 / COLORFGBG 检测。
        pass
    detection = await detect_terminal_background_theme(
        ui=ui, timeout_ms=timeout_ms, env=env
    )
    return detection["theme"]


def get_default_theme() -> str:
    return detect_terminal_background_from_env()["theme"]


# ============================================================================
# 全局主题实例
# ============================================================================

# 源码通过 ``globalThis``（tsx + jiti 模块实例）共享主题。
# Python 模块是单例，因此模块级注册表承担该角色；导出的代理保持相同的读透契约。
_THEME_KEY = "@earendil-works/pi-coding-agent:theme"
_THEME_KEY_OLD = "@mariozechner/pi-coding-agent:theme"
_GLOBAL_THEME: dict[str, Theme] = {}


class _ThemeProxy:
    """读透代理，对应源码的 ``new Proxy({} as Theme)``。"""

    def __getattr__(self, prop: str) -> Any:
        t = _GLOBAL_THEME.get(_THEME_KEY)
        if t is None:
            raise RuntimeError("Theme not initialized. Call init_theme() first.")
        return getattr(t, prop)


theme: Theme = _ThemeProxy()  # type: ignore[assignment]


def set_global_theme(t: Theme) -> None:
    _GLOBAL_THEME[_THEME_KEY] = t
    _GLOBAL_THEME[_THEME_KEY_OLD] = t


current_theme_name: str | None = None
theme_watcher: Any = None
theme_reload_timer: threading.Timer | None = None
on_theme_change_callback: Callable[[], None] | None = None
registered_themes: dict[str, Theme] = {}


def set_registered_themes(themes: list[Theme]) -> None:
    registered_themes.clear()
    for theme_instance in themes:
        if theme_instance.name:
            assert_theme_name_is_valid(theme_instance.name)
            registered_themes[theme_instance.name] = theme_instance


def init_theme(theme_name: str | None = None, enable_watcher: bool = False) -> None:
    global current_theme_name
    name = theme_name if theme_name is not None else get_default_theme()
    current_theme_name = name
    try:
        set_global_theme(load_theme(name))
        if enable_watcher:
            start_theme_watcher()
    except Exception:  # noqa: BLE001 - 主题无效时静默回退到 dark
        # 主题无效 - 静默回退到 dark 主题
        current_theme_name = "dark"
        set_global_theme(load_theme("dark"))
        # 回退主题不启动监听器


def set_theme(name: str, enable_watcher: bool = False) -> dict[str, Any]:
    global current_theme_name
    current_theme_name = name
    try:
        set_global_theme(load_theme(name))
        if enable_watcher:
            start_theme_watcher()
        if on_theme_change_callback is not None:
            on_theme_change_callback()
        return {"success": True}
    except Exception as error:  # noqa: BLE001 - 主题无效时回退到 dark
        # 主题无效 - 回退到 dark 主题
        current_theme_name = "dark"
        set_global_theme(load_theme("dark"))
        # 回退主题不启动监听器
        return {"success": False, "error": str(error)}


def set_theme_instance(theme_instance: Theme) -> None:
    global current_theme_name
    set_global_theme(theme_instance)
    current_theme_name = "<in-memory>"
    stop_theme_watcher()  # 无法监听直接实例
    if on_theme_change_callback is not None:
        on_theme_change_callback()


def on_theme_change(callback: Callable[[], None]) -> None:
    global on_theme_change_callback
    on_theme_change_callback = callback


def start_theme_watcher() -> None:
    global theme_watcher
    stop_theme_watcher()

    # 仅监听自定义主题（非内置）
    if not current_theme_name or current_theme_name in ("dark", "light"):
        return

    custom_themes_dir = get_custom_themes_dir()
    watched_theme_name = current_theme_name
    watched_file_name = f"{watched_theme_name}.json"
    theme_file = os.path.join(custom_themes_dir, watched_file_name)

    # 仅当文件存在时监听
    if not os.path.exists(theme_file):
        return

    def schedule_reload() -> None:
        global theme_reload_timer
        if theme_reload_timer is not None:
            theme_reload_timer.cancel()
        theme_reload_timer = threading.Timer(0.1, reload_theme)
        theme_reload_timer.daemon = True
        theme_reload_timer.start()

    def reload_theme() -> None:
        global theme_reload_timer
        theme_reload_timer = None

        # 切换主题或停止监听器后忽略过期定时器
        if current_theme_name != watched_theme_name:
            return

        # 文件暂时缺失时保留最后成功加载的主题
        if not os.path.exists(theme_file):
            return

        try:
            # 从磁盘重载主题并刷新注册表缓存
            reloaded_theme = load_theme_from_path(theme_file)
            registered_themes[watched_theme_name] = reloaded_theme
            set_global_theme(reloaded_theme)
            # 通知回调（使 UI 失效）
            if on_theme_change_callback is not None:
                on_theme_change_callback()
        except Exception:  # noqa: BLE001, S110 - 文件编辑中可能读到无效状态
            # 忽略错误（编辑中文件可能处于无效状态）
            pass

    def listener(_event_type: str, filename: str | None) -> None:
        if current_theme_name != watched_theme_name:
            return
        if not filename:
            schedule_reload()
            return
        if filename != watched_file_name:
            return
        schedule_reload()

    def on_error() -> None:
        global theme_watcher
        close_watcher(theme_watcher)
        theme_watcher = None

    theme_watcher = watch_with_error_handler(custom_themes_dir, listener, on_error)


def stop_theme_watcher() -> None:
    global theme_watcher, theme_reload_timer
    if theme_reload_timer is not None:
        theme_reload_timer.cancel()
        theme_reload_timer = None
    close_watcher(theme_watcher)
    theme_watcher = None


# ============================================================================
# HTML 导出辅助
# ============================================================================


def ansi256_to_hex(index: int) -> str:
    """将 256 色索引转换为十六进制字符串。

    索引 0-15：基本颜色（近似值）
    索引 16-231：6x6x6 色立方体
    索引 232-255：灰阶渐变
    """
    # 基本颜色（0-15）- 常见终端近似值
    basic_colors = [
        "#000000",  # 0: 黑色
        "#800000",  # 1: 栗色
        "#008000",  # 2: 绿色
        "#808000",  # 3: 橄榄色
        "#000080",  # 4: 藏青
        "#800080",  # 5: 紫色
        "#008080",  # 6: 青色
        "#c0c0c0",  # 7: 浅灰
        "#808080",  # 8: 灰色
        "#ff0000",  # 9: 红色
        "#00ff00",  # 10: 亮绿
        "#ffff00",  # 11: 黄色
        "#0000ff",  # 12: 蓝色
        "#ff00ff",  # 13: 洋红
        "#00ffff",  # 14: 亮青
        "#ffffff",  # 15: 白色
    ]
    if index < 16:
        return basic_colors[index]

    # 色立方体（16-231）：6x6x6 = 216 色
    if index < 232:
        cube_index = index - 16
        r = cube_index // 36
        g = (cube_index % 36) // 6
        b = cube_index % 6

        def to_hex(n: int) -> str:
            return "00" if n == 0 else format(55 + n * 40, "x").rjust(2, "0")

        return f"#{to_hex(r)}{to_hex(g)}{to_hex(b)}"

    # 灰阶（232-255）：24 级
    gray = 8 + (index - 232) * 10
    gray_hex = format(gray, "x").rjust(2, "0")
    return f"#{gray_hex}{gray_hex}{gray_hex}"


def get_resolved_theme_colors(theme_name: str | None = None) -> dict[str, str]:
    """获取解析后的主题颜色，作为 CSS 兼容的十六进制字符串。

    供 HTML 导出生成 CSS 自定义属性使用。
    """
    name = (
        theme_name
        if theme_name is not None
        else (
            current_theme_name
            if current_theme_name is not None
            else get_default_theme()
        )
    )
    is_light = name == "light"
    theme_json = load_theme_json(name)
    resolved = resolve_theme_colors(theme_json["colors"], theme_json.get("vars"))

    # 空值的默认文本颜色（终端使用默认前景色）
    default_text = "#000000" if is_light else "#e5e5e7"

    css_colors: dict[str, str] = {}
    for key, value in resolved.items():
        if isinstance(value, int):
            css_colors[key] = ansi256_to_hex(value)
        elif value == "":
            # 空值表示终端默认颜色 - 为 HTML 使用合理回退
            css_colors[key] = default_text
        else:
            css_colors[key] = value
    return css_colors


def get_theme_export_colors(theme_name: str | None = None) -> dict[str, Any]:
    """从主题 JSON 获取显式导出颜色（若指定）。

    未显式设置的颜色返回缺失值（``None``）。
    """
    name = (
        theme_name
        if theme_name is not None
        else (
            current_theme_name
            if current_theme_name is not None
            else get_default_theme()
        )
    )
    try:
        theme_json = load_theme_json(name)
        export_section = theme_json.get("export")
        if not export_section:
            return {}

        vars = theme_json.get("vars") or {}

        def resolve(value: ColorValue | None) -> str | None:
            if value is None:
                return None
            resolved = resolve_var_refs(value, vars)
            if isinstance(resolved, int):
                return ansi256_to_hex(resolved)
            if resolved == "":
                return None
            return resolved

        return {
            "pageBg": resolve(export_section.get("pageBg")),
            "cardBg": resolve(export_section.get("cardBg")),
            "infoBg": resolve(export_section.get("infoBg")),
        }
    except Exception:  # noqa: BLE001 - 导出颜色缺失时返回空映射
        return {}


# ============================================================================
# TUI 辅助
# ============================================================================

CliHighlightTheme = dict[str, Callable[[str], str]]

cached_highlight_theme_for: Theme | None = None
cached_cli_highlight_theme: CliHighlightTheme | None = None


def build_cli_highlight_theme(t: Theme) -> CliHighlightTheme:
    return {
        "keyword": lambda s: t.fg("syntaxKeyword", s),
        "built_in": lambda s: t.fg("syntaxType", s),
        "literal": lambda s: t.fg("syntaxNumber", s),
        "number": lambda s: t.fg("syntaxNumber", s),
        "regexp": lambda s: t.fg("syntaxString", s),
        "string": lambda s: t.fg("syntaxString", s),
        "comment": lambda s: t.fg("syntaxComment", s),
        "doctag": lambda s: t.fg("syntaxComment", s),
        "meta": lambda s: t.fg("muted", s),
        "function": lambda s: t.fg("syntaxFunction", s),
        "title": lambda s: t.fg("syntaxFunction", s),
        "class": lambda s: t.fg("syntaxType", s),
        "type": lambda s: t.fg("syntaxType", s),
        "tag": lambda s: t.fg("syntaxPunctuation", s),
        "name": lambda s: t.fg("syntaxKeyword", s),
        "attr": lambda s: t.fg("syntaxVariable", s),
        "variable": lambda s: t.fg("syntaxVariable", s),
        "params": lambda s: t.fg("syntaxVariable", s),
        "operator": lambda s: t.fg("syntaxOperator", s),
        "punctuation": lambda s: t.fg("syntaxPunctuation", s),
        "emphasis": lambda s: t.italic(s),
        "strong": lambda s: t.bold(s),
        "link": lambda s: t.underline(s),
        "addition": lambda s: t.fg("toolDiffAdded", s),
        "deletion": lambda s: t.fg("toolDiffRemoved", s),
    }


def get_cli_highlight_theme(t: Theme) -> CliHighlightTheme:
    global cached_highlight_theme_for, cached_cli_highlight_theme
    if cached_highlight_theme_for is not t or cached_cli_highlight_theme is None:
        cached_highlight_theme_for = t
        cached_cli_highlight_theme = build_cli_highlight_theme(t)
    return cached_cli_highlight_theme


def highlight_code(code: str, lang: str | None = None) -> list[str]:
    """按文件扩展名或语言对代码进行语法高亮。

    返回高亮后的行数组。
    """
    # 高亮前校验语言，避免 cli-highlight 向 stderr 输出噪声
    valid_lang = lang if lang and supports_language(lang) else None
    # 未指定有效语言时跳过高亮。cli-highlight 的
    # 自动检测不可靠，可能把散文误识别为 AppleScript、
    # LiveCodeServer 等，给随机英文单词着色。
    if not valid_lang:
        return [theme.fg("mdCodeBlock", line) for line in code.split("\n")]
    opts = {
        "language": valid_lang,
        "ignoreIllegals": True,
        "theme": get_cli_highlight_theme(theme),
    }
    try:
        return highlight(code, opts).split("\n")
    except Exception:  # noqa: BLE001 - highlight 失败时退回纯文本
        return code.split("\n")


def get_language_from_path(file_path: str) -> str | None:
    """从文件路径扩展名获取语言标识。"""
    ext = file_path.split(".")[-1].lower()
    if not ext:
        return None

    ext_to_lang: dict[str, str] = {
        "ts": "typescript",
        "tsx": "typescript",
        "js": "javascript",
        "jsx": "javascript",
        "mjs": "javascript",
        "cjs": "javascript",
        "py": "python",
        "rb": "ruby",
        "rs": "rust",
        "go": "go",
        "java": "java",
        "kt": "kotlin",
        "swift": "swift",
        "c": "c",
        "h": "c",
        "cpp": "cpp",
        "cc": "cpp",
        "cxx": "cpp",
        "hpp": "cpp",
        "cs": "csharp",
        "php": "php",
        "sh": "bash",
        "bash": "bash",
        "zsh": "bash",
        "fish": "fish",
        "ps1": "powershell",
        "sql": "sql",
        "html": "html",
        "htm": "html",
        "css": "css",
        "scss": "scss",
        "sass": "sass",
        "less": "less",
        "json": "json",
        "yaml": "yaml",
        "yml": "yaml",
        "toml": "toml",
        "xml": "xml",
        "md": "markdown",
        "markdown": "markdown",
        "dockerfile": "dockerfile",
        "makefile": "makefile",
        "cmake": "cmake",
        "lua": "lua",
        "perl": "perl",
        "r": "r",
        "scala": "scala",
        "clj": "clojure",
        "ex": "elixir",
        "exs": "elixir",
        "erl": "erlang",
        "hs": "haskell",
        "ml": "ocaml",
        "vim": "vim",
        "graphql": "graphql",
        "proto": "protobuf",
        "tf": "hcl",
        "hcl": "hcl",
    }

    return ext_to_lang.get(ext)


def get_markdown_theme() -> MarkdownTheme:
    def highlight_code_with_fallback(code: str, lang: str | None = None) -> list[str]:
        # 高亮前校验语言，避免 cli-highlight 向 stderr 输出噪声
        valid_lang = lang if lang and supports_language(lang) else None
        # 未指定有效语言时跳过高亮。cli-highlight 的
        # 自动检测不可靠，可能把散文误识别为 AppleScript、
        # LiveCodeServer 等，给随机英文单词着色。
        if not valid_lang:
            return [theme.fg("mdCodeBlock", line) for line in code.split("\n")]
        opts = {
            "language": valid_lang,
            "ignoreIllegals": True,
            "theme": get_cli_highlight_theme(theme),
        }
        try:
            return highlight(code, opts).split("\n")
        except Exception:  # noqa: BLE001 - highlight 失败时退回纯文本
            return [theme.fg("mdCodeBlock", line) for line in code.split("\n")]

    return MarkdownTheme(
        heading=lambda text: theme.fg("mdHeading", text),
        link=lambda text: theme.fg("mdLink", text),
        link_url=lambda text: theme.fg("mdLinkUrl", text),
        code=lambda text: theme.fg("mdCode", text),
        code_block=lambda text: theme.fg("mdCodeBlock", text),
        code_block_border=lambda text: theme.fg("mdCodeBlockBorder", text),
        quote=lambda text: theme.fg("mdQuote", text),
        quote_border=lambda text: theme.fg("mdQuoteBorder", text),
        hr=lambda text: theme.fg("mdHr", text),
        list_bullet=lambda text: theme.fg("mdListBullet", text),
        bold=lambda text: theme.bold(text),
        italic=lambda text: theme.italic(text),
        underline=lambda text: theme.underline(text),
        strikethrough=lambda text: chalk.strikethrough(text),
        highlight_code=highlight_code_with_fallback,
    )


class _SelectListTheme:
    """基于属性的 ``SelectListTheme``：``SelectList`` 将这些作为成员而非键读取。"""

    def selected_text(self, text: str) -> str:
        return theme.fg("accent", text)

    def description(self, text: str) -> str:
        return theme.fg("muted", text)

    def scroll_info(self, text: str) -> str:
        return theme.fg("muted", text)

    def no_match(self, text: str) -> str:
        return theme.fg("muted", text)


def get_select_list_theme() -> SelectListTheme:
    return _SelectListTheme()


def get_editor_theme() -> EditorTheme:
    return EditorTheme(
        border_color=lambda text: theme.fg("borderMuted", text),
        select_list=get_select_list_theme(),
    )


class _SettingsListTheme:
    """基于属性的 ``SettingsListTheme``：``SettingsList`` 将这些作为成员而非键读取。"""

    def label(self, text: str, selected: bool) -> str:
        return theme.fg("accent", text) if selected else text

    def value(self, text: str, selected: bool) -> str:
        return theme.fg("accent", text) if selected else theme.fg("muted", text)

    def description(self, text: str) -> str:
        return theme.fg("dim", text)

    @property
    def cursor(self) -> str:
        return theme.fg("accent", "→ ")

    def hint(self, text: str) -> str:
        return theme.fg("dim", text)


def get_settings_list_theme() -> SettingsListTheme:
    return _SettingsListTheme()
