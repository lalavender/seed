"""工具使用的路径变体探测。"""

import asyncio
import os
import re
import unicodedata

from ....utils.paths import PathInputOptions, resolve_path

NARROW_NO_BREAK_SPACE = "\u202f"
RIGHT_SINGLE_QUOTE = "\u2019"


def try_macos_screenshot_path(file_path: str) -> str:
    """使用 macOS 在 AM/PM 前插入的窄不换行空格。"""
    return re.sub(
        r" (AM|PM)\.", f"{NARROW_NO_BREAK_SPACE}\\1.", file_path, flags=re.IGNORECASE
    )


def try_nfd_variant(file_path: str) -> str:
    """macOS 以 NFD（分解）形式存储文件名。"""
    return unicodedata.normalize("NFD", file_path)


def try_curly_quote_variant(file_path: str) -> str:
    """macOS 截图名（如 ``Capture d'écran``）使用 U+2019。"""
    return file_path.replace("'", RIGHT_SINGLE_QUOTE)


def file_exists(file_path: str) -> bool:
    """判断路径是否存在。"""
    return os.path.exists(file_path)


def resolve_to_cwd(file_path: str, cwd: str) -> str:
    """相对 ``cwd`` 解析路径，同时处理 ``~`` 与绝对路径。"""
    return resolve_path(
        file_path,
        cwd,
        PathInputOptions(normalizeUnicodeSpaces=True, stripAtPrefix=True),
    )


def resolve_read_path(file_path: str, cwd: str) -> str:
    resolved = resolve_to_cwd(file_path, cwd)

    if file_exists(resolved):
        return resolved

    # macOS AM/PM 变体：窄不换行空格
    am_pm_variant = try_macos_screenshot_path(resolved)
    if am_pm_variant != resolved and file_exists(am_pm_variant):
        return am_pm_variant

    # NFD 变体：macOS 以分解形式存储文件名
    nfd_variant = try_nfd_variant(resolved)
    if nfd_variant != resolved and file_exists(nfd_variant):
        return nfd_variant

    # 弯引号变体：macOS 截图名使用 U+2019
    curly_variant = try_curly_quote_variant(resolved)
    if curly_variant != resolved and file_exists(curly_variant):
        return curly_variant

    # 组合变体：NFD 加弯引号（如 "Capture d'écran"）
    nfd_curly_variant = try_curly_quote_variant(nfd_variant)
    if nfd_curly_variant != resolved and file_exists(nfd_curly_variant):
        return nfd_curly_variant

    return resolved


async def resolve_read_path_async(file_path: str, cwd: str) -> str:
    return await asyncio.to_thread(resolve_read_path, file_path, cwd)
