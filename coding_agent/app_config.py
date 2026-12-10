"""应用配置与随包资源路径。"""

import importlib.metadata
import os
import tomllib
from importlib.resources import files
from pathlib import Path
from typing import Literal

from .env import share_viewer_url_base
from .path_utils import normalize_path

_PACKAGE_ROOT = files("coding_agent")
_PROJECT_ROOT = Path(str(_PACKAGE_ROOT)).parent


def _read_package_toml() -> dict[str, object]:
    """从 ``pyproject.toml`` 读取包名、版本与可选的 ``seedConfig``。"""
    path = get_package_json_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "rb") as file:
            data = tomllib.load(file)
    except OSError, ValueError:
        return {}
    project = data.get("project")
    if not isinstance(project, dict):
        return {}
    result: dict[str, object] = {}
    name = project.get("name")
    if isinstance(name, str):
        result["name"] = name
    version = project.get("version")
    if isinstance(version, str):
        result["version"] = version
    seed_config = project.get("seedConfig")
    if isinstance(seed_config, dict):
        result["seedConfig"] = seed_config
    return result


# =============================================================================
# 随包资源路径
# =============================================================================


def get_themes_dir() -> str:
    """返回内置主题目录。"""
    return str(_PACKAGE_ROOT / "modes" / "interactive" / "theme")


def get_export_template_dir() -> str:
    """返回 HTML 导出模板目录。"""
    return str(_PACKAGE_ROOT / "core" / "export_html")


def get_package_json_path() -> str:
    """返回项目清单 ``pyproject.toml`` 的路径。"""
    return str(_PROJECT_ROOT / "pyproject.toml")


def get_readme_path() -> str:
    """返回项目 README 的路径。"""
    return str(_PROJECT_ROOT / "README.md")


def get_docs_path() -> str:
    """返回文档目录。"""
    return str(_PROJECT_ROOT / "docs")


def get_examples_path() -> str:
    """返回示例目录。"""
    return str(_PROJECT_ROOT / "example")


def get_changelog_path() -> str:
    """返回 CHANGELOG 文件路径。"""
    return str(_PROJECT_ROOT / "CHANGELOG.md")


def get_interactive_assets_dir() -> str:
    """返回交互模式的内置资源目录。"""
    return str(_PACKAGE_ROOT / "modes" / "interactive" / "assets")


def get_bundled_interactive_asset_path(name: str) -> str:
    """返回交互模式内置资源的完整路径。"""
    return str(Path(get_interactive_assets_dir()) / name)


# =============================================================================
# 应用配置
# =============================================================================


def _package_version(project: dict[str, object]) -> str:
    """优先读取 pyproject.toml，安装包里退回包元数据。"""
    version = project.get("version")
    if isinstance(version, str):
        return version
    try:
        return importlib.metadata.version("seed")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.12"


_pkg = _read_package_toml()
_seed_config = _pkg.get("seedConfig")
seed_config: dict[str, object] = _seed_config if isinstance(_seed_config, dict) else {}

PACKAGE_NAME: str = str(_pkg.get("name") or "seed")
APP_NAME: str = str(seed_config.get("name") or "seed")
APP_TITLE: str = APP_NAME
CONFIG_DIR_NAME: str = str(seed_config.get("configDir") or ".seed")
VERSION: str = _package_version(_pkg)

DEFAULT_THINKING_LEVEL: Literal["medium"] = "medium"

# 例如 SEED_CODING_AGENT_DIR 或 TAU_CODING_AGENT_DIR
ENV_AGENT_DIR = f"{APP_NAME.upper()}_CODING_AGENT_DIR"
ENV_SESSION_DIR = f"{APP_NAME.upper()}_CODING_AGENT_SESSION_DIR"


def expand_tilde_path(path: str) -> str:
    """展开 ``~`` 并规范化路径。"""
    return normalize_path(path)


def get_share_viewer_url(gist_id: str) -> str:
    """返回分享会话的查看 URL。"""
    base_url = share_viewer_url_base()
    return f"{base_url}#{gist_id}"


# =============================================================================
# 用户配置路径（~/.seed/agent/*）
# =============================================================================


_agent_dir_override: str | None = None


def set_agent_dir_override(path: str | None) -> None:
    """设置进程级配置目录，优先于环境变量；``None`` 恢复默认解析。"""
    global _agent_dir_override
    _agent_dir_override = expand_tilde_path(path) if path else None


def get_agent_dir() -> str:
    """返回用户配置目录，优先命令行覆盖，其次环境变量。"""
    if _agent_dir_override is not None:
        return _agent_dir_override
    env_dir = os.environ.get(ENV_AGENT_DIR)
    if env_dir:
        return expand_tilde_path(env_dir)
    return str(Path.home() / CONFIG_DIR_NAME / "agent")


def get_custom_themes_dir() -> str:
    """返回用户自定义主题目录。"""
    return str(Path(get_agent_dir()) / "themes")


def get_auth_path() -> str:
    """返回认证凭据文件路径。"""
    return str(Path(get_agent_dir()) / "auth.json")


def get_settings_path() -> str:
    """返回设置文件路径。"""
    return str(Path(get_agent_dir()) / "settings.json")


def get_bin_dir() -> str:
    """返回托管二进制文件（fd、rg）目录。"""
    return str(Path(get_agent_dir()) / "bin")


def get_sessions_dir() -> str:
    """返回会话记录目录。"""
    return str(Path(get_agent_dir()) / "sessions")


def get_debug_log_path() -> str:
    """返回调试日志文件路径。"""
    return str(Path(get_agent_dir()) / f"{APP_NAME}-debug.log")
