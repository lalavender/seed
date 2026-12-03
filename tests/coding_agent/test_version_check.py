"""GitHub 发布解析与自更新命令构造。"""

import asyncio

from coding_agent.core import self_update
from coding_agent.core.self_update import (
    SelfUpdatePlan,
    detect_install_method,
    get_self_update_command,
)
from coding_agent.utils.version_check import release_from_payload, version_from_tag


def test_version_from_tag() -> None:
    assert version_from_tag("desktop-v0.2.0") == "0.2.0"
    assert version_from_tag("seed-v0.2.0") == "0.2.0"
    assert version_from_tag("v0.2.0") == "0.2.0"
    assert version_from_tag("0.2.0") == "0.2.0"


def test_release_from_payload() -> None:
    release = release_from_payload(
        {
            "tag_name": "desktop-v0.2.0",
            "html_url": "https://github.com/lalavender/seed/releases/tag/desktop-v0.2.0",
            "body": "changes",
        }
    )
    assert release == {
        "version": "0.2.0",
        "tag": "desktop-v0.2.0",
        "url": "https://github.com/lalavender/seed/releases/tag/desktop-v0.2.0",
        "note": "changes",
    }
    assert release_from_payload({"tag_name": "nightly"}) is None
    assert release_from_payload([]) is None


def test_detect_install_method_desktop(monkeypatch) -> None:
    monkeypatch.setenv("SEED_DESKTOP", "1")
    assert detect_install_method() == "desktop"


def test_git_update_command() -> None:
    plan: SelfUpdatePlan = {
        "version": "0.2.0",
        "tag": "desktop-v0.2.0",
        "shouldRun": True,
    }
    command = get_self_update_command("git", plan)
    assert command is not None
    first = command["steps"][0]
    assert first["command"] == "git"
    args = first["args"]
    assert args is not None
    assert "fetch" in args
    assert any("github.com/lalavender/seed" in arg for arg in args)


def test_self_update_plan(monkeypatch) -> None:
    async def fake_latest_release(current_version: str):
        return {
            "version": "9.9.9",
            "tag": "desktop-v9.9.9",
            "url": "https://github.com/lalavender/seed/releases/tag/desktop-v9.9.9",
        }

    monkeypatch.setattr(self_update, "get_latest_release", fake_latest_release)
    plan = asyncio.run(self_update.get_self_update_plan(False))
    assert plan["version"] == "9.9.9"
    assert plan["tag"] == "desktop-v9.9.9"
    assert plan["shouldRun"] is True


def test_pip_update_command_isolated() -> None:
    """pip 步骤必须隔离环境与工作目录：否则工作区的 pip/ 会顶替真正的 pip。"""
    plan: SelfUpdatePlan = {
        "version": "0.2.0",
        "tag": "v0.2.0",
        "shouldRun": True,
    }
    command = get_self_update_command("pip", plan)
    assert command is not None
    step = command["steps"][0]
    args = step["args"]
    assert args is not None
    assert args[:4] == ["-E", "-P", "-m", "pip"]


def test_desktop_update_has_no_command() -> None:
    plan: SelfUpdatePlan = {
        "version": "0.2.0",
        "tag": "desktop-v0.2.0",
        "shouldRun": True,
    }
    assert get_self_update_command("desktop", plan) is None
