"""``/plan`` 扩展的只读计划模式测试。"""

import asyncio
import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import get_type_hints

from agent.harness.session import SessionManager
from ai.providers.faux import (
    FauxProviderHandle,
    faux_assistant_message,
    faux_provider,
    faux_tool_call,
)
from ai.types import Model
from coding_agent.core.agent_session import AgentSession
from coding_agent.core.extensions.types import ExtensionAPI
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.resources import DefaultResourceLoader
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_EXTENSION = REPO_ROOT / "example" / "extensions" / "plan.py"


class _FakeUI:
    def __init__(self) -> None:
        self.notifications: list[tuple[str, str | None]] = []
        self.statuses: dict[str, str | None] = {}

    def notify(self, message: str, type: str | None = None) -> None:
        self.notifications.append((message, type))

    def setStatus(self, key: str, text: str | None) -> None:  # noqa: N802
        self.statuses[key] = text


class _FakeSessionManager:
    def __init__(self, branch: list[dict[str, object]] | None = None) -> None:
        self.branch = branch or []

    def get_branch(self) -> list[dict[str, object]]:
        return self.branch


class _FakeContext:
    def __init__(self, branch: list[dict[str, object]] | None = None) -> None:
        self.ui = _FakeUI()
        self.sessionManager = _FakeSessionManager(branch)


class _FakeAPI:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Callable[..., object]]] = {}
        self.commands: dict[str, dict] = {}
        self.entries: list[tuple[str, object]] = []
        self.user_messages: list[tuple[str, dict[str, object] | None]] = []

    def on(self, event: str, handler: Callable[..., object]) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def registerCommand(self, name: str, options: dict) -> None:  # noqa: N802
        self.commands[name] = options

    def registerTool(self, tool: dict) -> None:  # noqa: N802
        raise AssertionError("plan extension should not register tools")

    def appendEntry(self, custom_type: str, data: object = None) -> None:  # noqa: N802
        self.entries.append((custom_type, data))

    def sendUserMessage(self, content: str, options: dict | None = None) -> None:  # noqa: N802
        self.user_messages.append((content, options))


def _load_extension(module_name: str) -> tuple[ModuleType, _FakeAPI]:
    spec = importlib.util.spec_from_file_location(module_name, PLAN_EXTENSION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)

    api = _FakeAPI()
    module.extension(api)
    return module, api


def _faux_model() -> tuple[FauxProviderHandle, AuthStorage, ModelRegistry, Model]:
    handle = faux_provider()
    auth = AuthStorage.in_memory()
    registry = ModelRegistry.in_memory(auth)
    definition = handle.models[0]
    registry.register_provider(
        "faux",
        {
            "name": "Faux",
            "api": handle.api,
            "baseUrl": "http://faux.local",
            "apiKey": "test",
            "streamSimple": handle.provider.stream_simple,
            "models": [
                {
                    "id": definition["id"],
                    "name": definition["name"],
                    "api": handle.api,
                    "baseUrl": "http://faux.local",
                    "contextWindow": definition["contextWindow"],
                    "maxTokens": definition["maxTokens"],
                }
            ],
        },
    )
    model = registry.find("faux", definition["id"])
    assert model is not None
    return handle, auth, registry, model


async def _create_session(
    tmp_path: Path,
) -> tuple[AgentSession, FauxProviderHandle]:
    settings = SettingsManager.in_memory()
    loader = DefaultResourceLoader(
        {
            "cwd": str(tmp_path),
            "agentDir": str(tmp_path / "agent"),
            "settingsManager": settings,
            "noExtensions": True,
            "additionalExtensionPaths": [str(PLAN_EXTENSION)],
            "noSkills": True,
            "noPromptTemplates": True,
            "noThemes": True,
            "noContextFiles": True,
        }
    )
    await loader.reload()
    assert loader.get_extensions()["errors"] == []

    handle, auth, registry, model = _faux_model()
    result = await create_agent_session(
        {
            "cwd": str(tmp_path),
            "model": model,
            "modelRegistry": registry,
            "authStorage": auth,
            "settingsManager": settings,
            "resourceLoader": loader,
            "sessionManager": SessionManager.in_memory(),
            "tools": ["read", "write"],
        }
    )
    return result["session"], handle


async def _assert_tool_blocking() -> None:
    _, api = _load_extension("plan_extension_unit")
    ctx = _FakeContext()
    handler = api.commands["plan"]["handler"]
    tool_call = api.handlers["tool_call"][0]

    await handler("on", ctx)
    assert ctx.ui.statuses["plan"] == "Plan mode"

    assert tool_call({"toolName": "write", "input": {}}, ctx)["block"] is True
    assert tool_call({"toolName": "edit", "input": {}}, ctx)["block"] is True
    assert tool_call({"toolName": "goal_update", "input": {}}, ctx)["block"] is True
    assert tool_call({"toolName": "goal_plan", "input": {}}, ctx)["block"] is True
    assert tool_call({"toolName": "goal_task", "input": {}}, ctx)["block"] is True
    assert tool_call({"toolName": "read", "input": {}}, ctx) is None
    assert tool_call({"toolName": "grep", "input": {}}, ctx) is None

    for command in (
        "git status",
        "git diff --stat",
        "git log -n 5",
        "git branch -a",
        "git branch --contains HEAD",
        "git tag -l",
        "git remote -v",
        "git stash list",
        "git config --get user.name",
        "rg --files",
        "find . -name '*.py'",
        "ls -la",
        "cat README.md",
    ):
        assert (
            tool_call({"toolName": "bash", "input": {"command": command}}, ctx) is None
        ), command

    for command in (
        "rm -rf build",
        "touch new.txt",
        "cat a > b",
        "echo hi >> log",
        "git add .",
        "git commit -m x",
        "git checkout main",
        "git log --output=log.txt",
        "git grep --open-files-in-pager=less foo",
        "git branch -D main",
        "git tag v1",
        "git remote add origin x",
        "git stash",
        "git config user.name x",
        "find . -delete",
        "find . -exec rm {} ;",
        "rg --pre 'cat' foo",
        "rg --pre-glob='*.py' --pre='cat' foo",
        "date -s 2020-01-01",
        "git status 2>/dev/null",
        "FOO=bar git status",
        "python -c 'print(1)'",
        "ls | tee out",
        "echo $(whoami)",
    ):
        result = tool_call({"toolName": "bash", "input": {"command": command}}, ctx)
        assert result is not None and result["block"] is True, command

    system_prompt = api.handlers["before_agent_start"][0]({"systemPrompt": "BASE"}, ctx)
    assert "<plan_mode>" in system_prompt["systemPrompt"]

    await handler("off", ctx)
    assert ctx.ui.statuses["plan"] is None
    assert tool_call({"toolName": "write", "input": {}}, ctx) is None
    assert api.handlers["before_agent_start"][0]({"systemPrompt": "BASE"}, ctx) is None

    await handler("refactor the module", ctx)
    assert ctx.ui.statuses["plan"] == "Plan mode"
    assert api.user_messages[-1][1] == {"deliverAs": "followUp"}
    assert "refactor the module" in api.user_messages[-1][0]

    restore_ctx = _FakeContext(
        [
            {
                "type": "custom",
                "customType": "plan_mode",
                "data": {"enabled": True},
            }
        ]
    )
    api.handlers["session_start"][0]({"type": "session_start"}, restore_ctx)
    assert restore_ctx.ui.statuses["plan"] == "Plan mode"
    assert tool_call({"toolName": "write", "input": {}}, restore_ctx)["block"] is True


async def _assert_plan_blocks_write(tmp_path: Path) -> None:
    session, handle = await _create_session(tmp_path)
    target = tmp_path / "output.txt"
    handle.set_responses(
        [
            faux_assistant_message(
                [
                    faux_tool_call(
                        "write",
                        {"path": str(target), "content": "first"},
                        {"id": "write-1"},
                    )
                ]
            ),
            faux_assistant_message("write blocked"),
            faux_assistant_message(
                [
                    faux_tool_call(
                        "write",
                        {"path": str(target), "content": "second"},
                        {"id": "write-2"},
                    )
                ]
            ),
            faux_assistant_message("write allowed"),
        ]
    )

    try:
        await session.prompt("/plan on")
        await session.prompt("write the output file")
        assert handle.state.call_count == 2
        assert not target.exists()

        await session.prompt("/plan off")
        await session.prompt("now write the output file")
        assert handle.state.call_count == 4
        assert target.read_text(encoding="utf-8") == "second"
    finally:
        session.dispose()


class TestPlanExtension:
    """验证工具拦截分类与状态切换。"""

    def test_tool_blocking(self) -> None:
        asyncio.run(_assert_tool_blocking())

    def test_extension_annotations_resolve(self) -> None:
        # 不写 future 版的 annotations 导入时，函数注解在运行时要能求值；
        # 事件类型必须从 ``coding_agent.core.extensions.types`` 运行时导入，不能藏在
        # ``TYPE_CHECKING`` 块里，否则 ``get_type_hints`` 抛 ``NameError``。
        module, _api = _load_extension("plan_annotations_probe")
        hints = get_type_hints(module.extension)
        assert hints["api"] is ExtensionAPI
        assert hints["return"] is type(None)


class TestPlanModeEnforcement:
    """验证真实 agent 循环中被拦截的写入不会落盘。"""

    def test_plan_blocks_write(self, tmp_path: Path) -> None:
        asyncio.run(_assert_plan_blocks_write(tmp_path))
