"""按需安装 fd/rg。"""

import asyncio
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from contextlib import suppress
from pathlib import Path
from typing import NotRequired, TypedDict

import httpx

from ..app_config import APP_NAME, get_bin_dir
from ..env import offline_mode_enabled
from .text import chalk

TOOLS_DIR = get_bin_dir()
NETWORK_TIMEOUT_MS = 10_000
DOWNLOAD_TIMEOUT_MS = 120_000


class ToolConfig(TypedDict):
    """托管工具配置；系统二进制名称为可选。"""

    name: str
    repo: str
    binary_name: str
    tag_prefix: str
    system_binary_names: NotRequired[list[str]]


def _asset_name(tool: str, version: str, plat: str, architecture: str) -> str | None:
    arch = "aarch64" if architecture in ("arm64", "aarch64") else "x86_64"
    if plat == "darwin":
        if tool == "fd":
            return f"fd-v{version}-{arch}-apple-darwin.tar.gz"
        return f"ripgrep-{version}-{arch}-apple-darwin.tar.gz"
    if plat.startswith("linux"):
        if tool == "fd":
            return f"fd-v{version}-{arch}-unknown-linux-gnu.tar.gz"
        if arch == "aarch64":
            return f"ripgrep-{version}-aarch64-unknown-linux-gnu.tar.gz"
        return f"ripgrep-{version}-x86_64-unknown-linux-musl.tar.gz"
    if plat == "win32":
        if tool == "fd":
            return f"fd-v{version}-{arch}-pc-windows-msvc.zip"
        return f"ripgrep-{version}-{arch}-pc-windows-msvc.zip"
    return None


TOOLS: dict[str, ToolConfig] = {
    "fd": {
        "name": "fd",
        "repo": "sharkdp/fd",
        "binary_name": "fd",
        "system_binary_names": ["fd", "fdfind"],
        "tag_prefix": "v",
    },
    "rg": {
        "name": "ripgrep",
        "repo": "BurntSushi/ripgrep",
        "binary_name": "rg",
        "tag_prefix": "",
    },
}

_TERMUX_PACKAGES = {"fd": "fd", "rg": "ripgrep"}


def _command_exists(cmd: str) -> bool:
    try:
        subprocess.run(
            [cmd, "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return True
    except OSError:
        return False


def get_tool_path(tool: str) -> str | None:
    """返回系统或托管目录中的 ``fd``/``rg`` 路径，找不到时返回 ``None``。"""
    config = TOOLS.get(tool)
    if not config:
        return None
    binary_name = config["binary_name"] + (
        ".exe" if platform.system() == "Windows" else ""
    )
    local_path = os.path.join(TOOLS_DIR, binary_name)
    if os.path.exists(local_path):
        return local_path
    for system_binary_name in config.get("system_binary_names") or [
        config["binary_name"]
    ]:
        if _command_exists(system_binary_name):
            return system_binary_name
    return None


async def _get_latest_version(repo: str) -> str:
    async with httpx.AsyncClient(timeout=NETWORK_TIMEOUT_MS / 1000) as client:
        response = await client.get(
            f"https://api.github.com/repos/{repo}/releases/latest",
            headers={"User-Agent": f"{APP_NAME}-coding-agent"},
        )
    if response.status_code != 200:
        raise RuntimeError(f"GitHub API error: {response.status_code}")
    data = response.json()
    tag = data.get("tag_name", "") if isinstance(data, dict) else ""
    return re.sub(r"^v", "", str(tag))


async def _download_file(url: str, dest: str) -> None:
    async with httpx.AsyncClient(
        timeout=DOWNLOAD_TIMEOUT_MS / 1000, follow_redirects=True
    ) as client:
        response = await client.get(url)
    if response.status_code != 200:
        raise RuntimeError(f"Failed to download: {response.status_code}")
    await asyncio.to_thread(Path(dest).write_bytes, response.content)


def _find_binary_recursively(root_dir: str, binary_file_name: str) -> str | None:
    match = next(Path(root_dir).rglob(binary_file_name), None)
    return os.fspath(match) if match else None


def _extract_archive(archive_path: str, extract_dir: str, asset_name: str) -> None:
    try:
        if asset_name.endswith(".tar.gz"):
            with tarfile.open(archive_path, "r:gz") as archive:
                archive.extractall(extract_dir, filter="data")
        elif asset_name.endswith(".zip"):
            with zipfile.ZipFile(archive_path) as archive:
                archive.extractall(extract_dir)
        else:
            raise RuntimeError(f"Unsupported archive format: {asset_name}")
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as error:
        raise RuntimeError(f"Failed to extract {asset_name}: {error}") from error


async def _download_tool(tool: str) -> str:
    config = TOOLS.get(tool)
    if not config:
        raise RuntimeError(f"Unknown tool: {tool}")

    plat = (
        "win32"
        if platform.system() == "Windows"
        else ("darwin" if platform.system() == "Darwin" else "linux")
    )
    architecture = platform.machine()

    version = await _get_latest_version(config["repo"])
    if tool == "fd" and plat == "darwin" and architecture == "x86_64":
        version = "10.3.0"

    asset_name = _asset_name(tool, version, plat, architecture)
    if not asset_name:
        raise RuntimeError(f"Unsupported platform: {plat}/{architecture}")

    os.makedirs(TOOLS_DIR, exist_ok=True)
    download_url = f"https://github.com/{config['repo']}/releases/download/{config['tag_prefix']}{version}/{asset_name}"
    archive_path = os.path.join(TOOLS_DIR, asset_name)
    binary_ext = ".exe" if plat == "win32" else ""
    binary_path = os.path.join(TOOLS_DIR, config["binary_name"] + binary_ext)

    await _download_file(download_url, archive_path)

    extract_dir = os.path.join(
        TOOLS_DIR,
        f"extract_tmp_{config['binary_name']}_{os.getpid()}_{int(time.time() * 1000)}_{random.randrange(36**8):08x}",
    )
    os.makedirs(extract_dir, exist_ok=True)

    try:
        _extract_archive(archive_path, extract_dir, asset_name)
        binary_file_name = config["binary_name"] + binary_ext
        extracted_dir = os.path.join(
            extract_dir, re.sub(r"\.(tar\.gz|zip)$", "", asset_name)
        )
        candidates = [
            os.path.join(extracted_dir, binary_file_name),
            os.path.join(extract_dir, binary_file_name),
        ]
        extracted_binary = next(
            (path for path in candidates if os.path.exists(path)), None
        )
        if not extracted_binary:
            extracted_binary = _find_binary_recursively(extract_dir, binary_file_name)
        if not extracted_binary:
            raise RuntimeError(
                f"Binary not found in archive: expected {binary_file_name} under {extract_dir}"
            )
        os.replace(extracted_binary, binary_path)
        if plat != "win32":
            os.chmod(binary_path, 0o755)
        return binary_path
    finally:
        with suppress(OSError):
            os.remove(archive_path)
        shutil.rmtree(extract_dir, ignore_errors=True)


async def ensure_tool(tool: str, silent: bool = False) -> str | None:
    """返回可用的 ``fd``/``rg`` 路径；缺失时尝试下载。"""
    existing_path = get_tool_path(tool)
    if existing_path:
        return existing_path

    config = TOOLS.get(tool)
    if not config:
        return None

    if offline_mode_enabled():
        if not silent:
            print(
                chalk.yellow(
                    f"{config['name']} not found. Offline mode enabled, skipping download."
                )
            )
        return None

    if sys.platform == "android":
        pkg_name = _TERMUX_PACKAGES.get(tool, tool)
        if not silent:
            print(
                chalk.yellow(
                    f"{config['name']} not found. Install with: pkg install {pkg_name}"
                )
            )
        return None

    if not silent:
        print(chalk.dim(f"{config['name']} not found. Downloading..."))

    try:
        path = await _download_tool(tool)
        if not silent:
            print(chalk.dim(f"{config['name']} installed to {path}"))
        return path
    except Exception as error:  # noqa: BLE001 - 下载失败时告警并返回 None
        if not silent:
            print(chalk.yellow(f"Failed to download {config['name']}: {error}"))
        return None
