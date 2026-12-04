"""系统剪贴板读写。"""

import asyncio
import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import suppress
from io import BytesIO
from typing import TypedDict

from .text import BEL, OSC52_PREFIX

try:  # pragma: no cover - 可选依赖是否可用
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - 可选依赖缺失
    _PILImage = None

SUPPORTED_IMAGE_MIME_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_DEFAULT_LIST_TIMEOUT_MS = 1000
_DEFAULT_READ_TIMEOUT_MS = 3000
_DEFAULT_POWERSHELL_TIMEOUT_MS = 5000
_DEFAULT_MAX_BUFFER_BYTES = 50 * 1024 * 1024


class ClipboardImage(TypedDict):
    """从剪贴板读取到的图片字节与 MIME 类型。"""

    bytes: bytes
    mimeType: str


class ClipboardCommandOptions(TypedDict, total=False):
    """剪贴板命令的超时、缓冲区与环境变量。"""

    timeoutMs: int
    max_bufferBytes: int
    env: dict[str, str]


class ClipboardImageOptions(TypedDict, total=False):
    """``read_clipboard_image`` 的环境与平台覆盖项。"""

    env: dict[str, str]
    platform: str


def is_wayland_session(env: dict[str, str] | None = None) -> bool:
    """判断当前会话是否为 Wayland。"""
    env = env if env is not None else dict(os.environ)
    return bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE") == "wayland"


def _base_mime_type(mime_type: str) -> str:
    return (
        mime_type.split(";")[0].strip().lower()
        if ";" in mime_type
        else mime_type.lower()
    )


def extension_for_image_mime_type(mime_type: str) -> str | None:
    """返回图片 MIME 类型对应的文件扩展名。"""
    return {
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/webp": "webp",
        "image/gif": "gif",
    }.get(_base_mime_type(mime_type))


def _select_preferred_image_mime_type(mime_types: list[str]) -> str | None:
    normalized = [
        (value, _base_mime_type(value))
        for value in (entry.strip() for entry in mime_types)
        if value
    ]
    for preferred in SUPPORTED_IMAGE_MIME_TYPES:
        for raw, base in normalized:
            if base == preferred:
                return raw
    for raw, base in normalized:
        if base.startswith("image/"):
            return raw
    return None


def _is_supported_image_mime_type(mime_type: str) -> bool:
    return _base_mime_type(mime_type) in SUPPORTED_IMAGE_MIME_TYPES


def _run_command(
    command: str,
    args: list[str],
    options: ClipboardCommandOptions | None = None,
) -> tuple[bool, bytes]:
    options = options or ClipboardCommandOptions()
    timeout_ms = options.get("timeoutMs") or _DEFAULT_READ_TIMEOUT_MS
    try:
        completed = subprocess.run(
            [command, *args],
            capture_output=True,
            timeout=timeout_ms / 1000,
            env=options.get("env"),
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return False, b""
    if completed.returncode != 0:
        return False, b""
    output = completed.stdout or b""
    max_buffer = options.get("max_bufferBytes") or _DEFAULT_MAX_BUFFER_BYTES
    if len(output) > max_buffer:
        return False, b""
    return True, output


def _read_clipboard_image_via_wl_paste() -> ClipboardImage | None:
    ok, output = _run_command(
        "wl-paste", ["--list-types"], {"timeoutMs": _DEFAULT_LIST_TIMEOUT_MS}
    )
    if not ok:
        return None
    mime_types = [
        value.strip()
        for value in output.decode("utf-8", "replace").splitlines()
        if value.strip()
    ]
    selected_type = _select_preferred_image_mime_type(mime_types)
    if not selected_type:
        return None
    ok, data = _run_command("wl-paste", ["--type", selected_type, "--no-newline"])
    if not ok or not data:
        return None
    return {"bytes": data, "mimeType": _base_mime_type(selected_type)}


def _is_wsl(env: dict[str, str] | None = None) -> bool:
    env = env if env is not None else dict(os.environ)
    if env.get("WSL_DISTRO_NAME") or env.get("WSLENV"):
        return True
    try:
        with open("/proc/version", encoding="utf-8") as file:
            return re.search("microsoft|wsl", file.read(), re.IGNORECASE) is not None
    except OSError:
        return False


def _read_clipboard_image_via_powershell() -> ClipboardImage | None:
    tmp_file = os.path.join(tempfile.gettempdir(), f"seed-wsl-clip-{uuid.uuid4()}.png")
    try:
        ok, output = _run_command(
            "wslpath", ["-w", tmp_file], {"timeoutMs": _DEFAULT_LIST_TIMEOUT_MS}
        )
        if not ok:
            return None
        win_path = output.decode("utf-8", "replace").strip()
        if not win_path:
            return None
        quoted = win_path.replace("'", "''")
        ps_script = "; ".join(
            [
                "Add-Type -AssemblyName System.Windows.Forms",
                "Add-Type -AssemblyName System.Drawing",
                f"$path = '{quoted}'",
                "$img = [System.Windows.Forms.Clipboard]::GetImage()",
                "if ($img) { $img.Save($path, [System.Drawing.Imaging.ImageFormat]::Png); Write-Output 'ok' } else { Write-Output 'empty' }",
            ]
        )
        ok, result = _run_command(
            "powershell.exe",
            ["-NoProfile", "-Command", ps_script],
            {"timeoutMs": _DEFAULT_POWERSHELL_TIMEOUT_MS},
        )
        if not ok or result.decode("utf-8", "replace").strip() != "ok":
            return None
        with open(tmp_file, "rb") as file:
            data = file.read()
        if not data:
            return None
        return {"bytes": data, "mimeType": "image/png"}
    except OSError:
        return None
    finally:
        with suppress(OSError):
            os.unlink(tmp_file)


def _read_clipboard_image_via_xclip() -> ClipboardImage | None:
    ok, output = _run_command(
        "xclip",
        ["-selection", "clipboard", "-t", "TARGETS", "-o"],
        {"timeoutMs": _DEFAULT_LIST_TIMEOUT_MS},
    )
    candidate_types = (
        [
            value.strip()
            for value in output.decode("utf-8", "replace").splitlines()
            if value.strip()
        ]
        if ok
        else []
    )
    preferred = (
        _select_preferred_image_mime_type(candidate_types) if candidate_types else None
    )
    try_types = (
        [preferred, *SUPPORTED_IMAGE_MIME_TYPES]
        if preferred
        else list(SUPPORTED_IMAGE_MIME_TYPES)
    )
    for mime_type in try_types:
        ok, data = _run_command(
            "xclip", ["-selection", "clipboard", "-t", mime_type, "-o"]
        )
        if ok and data:
            return {"bytes": data, "mimeType": _base_mime_type(mime_type)}
    return None


async def _convert_to_png(image_bytes: bytes) -> bytes | None:
    if _PILImage is None:
        return None
    try:
        image = _PILImage.open(BytesIO(image_bytes))
        try:
            output = BytesIO()
            image.save(output, format="PNG")
            return output.getvalue()
        finally:
            image.close()
    except Exception:  # noqa: BLE001 - 图像解码失败返回 None
        return None


async def read_clipboard_image(
    options: ClipboardImageOptions | None = None,
) -> ClipboardImage | None:
    """从剪贴板读取图片；没有可用图片时返回 ``None``。"""
    options = options or ClipboardImageOptions()
    env_option = options.get("env")
    env = dict(env_option) if env_option is not None else dict(os.environ)
    platform = options.get("platform") or sys.platform

    if env.get("TERMUX_VERSION"):
        return None

    image: ClipboardImage | None = None

    if platform == "linux":
        wsl = _is_wsl(env)
        wayland = is_wayland_session(env)
        if wayland or wsl:
            image = (
                _read_clipboard_image_via_wl_paste()
                or _read_clipboard_image_via_xclip()
            )
        if not image and wsl:
            image = _read_clipboard_image_via_powershell()
        if not image and not wayland:
            pass

    if not image:
        return None

    if not _is_supported_image_mime_type(image["mimeType"]):
        png_bytes = await _convert_to_png(image["bytes"])
        if not png_bytes:
            return None
        return {"bytes": png_bytes, "mimeType": "image/png"}

    return image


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
