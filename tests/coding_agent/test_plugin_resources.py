"""插件资源清单、禁用、删除与添加的测试。"""

import asyncio
from pathlib import Path

import pytest

from coding_agent.core.plugin_resources import (
    add_skill_resource,
    delete_plugin_resource,
    list_plugin_resources,
    set_plugin_resource_enabled,
)
from coding_agent.core.resource_loader import DefaultResourceLoader
from coding_agent.core.settings_manager import SettingsManager


def make_loader(
    tmp_path: Path,
) -> tuple[DefaultResourceLoader, SettingsManager, Path, Path]:
    cwd = tmp_path / "project"
    agent_dir = tmp_path / "agent"
    cwd.mkdir()
    agent_dir.mkdir()
    settings = SettingsManager.create(str(cwd), str(agent_dir))
    loader = DefaultResourceLoader(
        {"cwd": str(cwd), "agentDir": str(agent_dir), "settingsManager": settings}
    )
    return loader, settings, cwd, agent_dir


def write_skill(root: Path, name: str, description: str = "测试技能") -> Path:
    skill_dir = root / "skills" / name
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n正文\n",
        encoding="utf-8",
    )
    return skill_file


def skills_by_name(listing: dict) -> dict[str, dict]:
    return {item["name"]: item for item in listing["skills"]}


def test_list_distinguishes_global_and_project_skills(tmp_path: Path) -> None:
    loader, _settings, cwd, agent_dir = make_loader(tmp_path)
    write_skill(agent_dir, "global-skill")
    write_skill(cwd / ".seed", "project-skill")

    listing = asyncio.run(list_plugin_resources(loader))
    skills = skills_by_name(listing)

    assert skills["global-skill"]["scope"] == "global"
    assert skills["project-skill"]["scope"] == "project"
    assert skills["global-skill"]["enabled"] is True
    assert skills["global-skill"]["removable"] is True


def test_disable_and_enable_skill_writes_override(tmp_path: Path) -> None:
    loader, settings, _cwd, agent_dir = make_loader(tmp_path)
    skill_file = write_skill(agent_dir, "toggle-skill")

    asyncio.run(
        set_plugin_resource_enabled(loader, settings, "skill", str(skill_file), False)
    )
    entries = settings.get_global_settings()["skills"]
    assert f"-{skill_file}" in entries
    listing = asyncio.run(list_plugin_resources(loader))
    assert skills_by_name(listing)["toggle-skill"]["enabled"] is False

    asyncio.run(
        set_plugin_resource_enabled(loader, settings, "skill", str(skill_file), True)
    )
    entries = settings.get_global_settings()["skills"]
    assert f"-{skill_file}" not in entries
    assert f"+{skill_file}" in entries
    listing = asyncio.run(list_plugin_resources(loader))
    assert skills_by_name(listing)["toggle-skill"]["enabled"] is True


def test_delete_auto_skill_removes_directory(tmp_path: Path) -> None:
    loader, settings, _cwd, agent_dir = make_loader(tmp_path)
    skill_file = write_skill(agent_dir, "delete-skill")

    asyncio.run(delete_plugin_resource(loader, settings, "skill", str(skill_file)))

    assert not skill_file.parent.exists()
    listing = asyncio.run(list_plugin_resources(loader))
    assert "delete-skill" not in skills_by_name(listing)


def test_delete_custom_skill_only_detaches_settings(tmp_path: Path) -> None:
    loader, settings, _cwd, _agent_dir = make_loader(tmp_path)
    external = write_skill(tmp_path / "external", "custom-skill")
    settings.set_skill_paths([str(external)])

    listing = asyncio.run(list_plugin_resources(loader))
    assert skills_by_name(listing)["custom-skill"]["source"] == "custom"

    asyncio.run(delete_plugin_resource(loader, settings, "skill", str(external)))

    assert external.exists()
    assert settings.get_global_settings()["skills"] == []
    listing = asyncio.run(list_plugin_resources(loader))
    assert "custom-skill" not in skills_by_name(listing)


def test_add_skill_copies_folder(tmp_path: Path) -> None:
    loader, _settings, _cwd, agent_dir = make_loader(tmp_path)
    source = tmp_path / "source-skill"
    source.mkdir()
    (source / "SKILL.md").write_text(
        "---\nname: added-skill\ndescription: 添加测试\n---\n\n正文\n",
        encoding="utf-8",
    )

    asyncio.run(add_skill_resource(loader, "global", str(source)))

    target = agent_dir / "skills" / "added-skill" / "SKILL.md"
    assert target.is_file()
    listing = asyncio.run(list_plugin_resources(loader))
    assert skills_by_name(listing)["added-skill"]["scope"] == "global"


def test_add_skill_rejects_missing_description(tmp_path: Path) -> None:
    loader, _settings, _cwd, _agent_dir = make_loader(tmp_path)
    source = tmp_path / "broken-skill"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: broken-skill\n---\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="description"):
        asyncio.run(add_skill_resource(loader, "global", str(source)))
