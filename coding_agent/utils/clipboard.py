"""把文本复制到系统剪贴板。"""

import asyncio
import base64
import os
import shutil
import subprocess
import sys

from .ansi import BEL, OSC52_PREFIX
from .clipboard_image import is_wayland_session

_MAX_OSC52_ENCODED_LENGTH = 100_000


def _is_remote_session(env: dict[str, str] | None = None) -> bool:
    env = env if env is not None else dict(os.environ)
    return bool(
        env.get("SSH_CONNECTION") or env.get("SSH_CLIENT") or env.get("MOSH_CONNECTION")
    )


def _emit_osc52(text: str) -> bool:
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    if len(encoded) > _MAX_OSC52_ENCODED_LENGTH:
        return False
    sys.stdout.write(f"{OSC52_PREFIX}{encoded}{BEL}")
    sys.stdout.flush()
    return True


def _run_clipboard_tool(
    command: str, args: list[str] | None = None, input: str | None = None
) -> bool:
    try:
        subprocess.run(
            [command, *(args or [])],
            input=input,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=True,
        )
        return True
    except OSError, subprocess.SubprocessError:
        return False


def _copy_via_wl_copy(text: str) -> bool:
    try:
        proc = subprocess.Popen(
            ["wl-copy"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc.communicate(text.encode("utf-8"), timeout=5)
        return proc.returncode == 0
    except OSError:
        return False


def _copy_to_x11_clipboard(text: str) -> bool:
    return _run_clipboard_tool(
        "xclip", ["-selection", "clipboard"], text
    ) or _run_clipboard_tool("xsel", ["--clipboard", "--input"], text)


async def copy_to_clipboard(text: str) -> None:
    """按平台工具链复制文本；远程会话或工具失败时回退到 OSC 52。"""
    copied = False
    remote = _is_remote_session()

    if copied and not remote:
        return

    if not copied:
        if sys.platform == "darwin":
            copied = _run_clipboard_tool("pbcopy", input=text)
        elif sys.platform == "win32":
            copied = _run_clipboard_tool("clip", input=text)
        else:
            if os.environ.get("TERMUX_VERSION"):
                copied = _run_clipboard_tool("termux-clipboard-set", input=text)
            if not copied:
                has_wayland_display = bool(os.environ.get("WAYLAND_DISPLAY"))
                has_x11_display = bool(os.environ.get("DISPLAY"))
                if (
                    is_wayland_session()
                    and has_wayland_display
                    and shutil.which("wl-copy")
                ):
                    copied = await asyncio.to_thread(_copy_via_wl_copy, text)
                    if not copied and has_x11_display:
                        copied = _copy_to_x11_clipboard(text)
                elif has_x11_display:
                    copied = _copy_to_x11_clipboard(text)

    if remote or not copied:
        copied = _emit_osc52(text) or copied

    if not copied:
        raise RuntimeError("Failed to copy to clipboard")
