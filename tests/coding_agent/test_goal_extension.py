"""``/goal`` 扩展的端到端测试。"""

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
GOAL_EXTENSION = REPO_ROOT / "example" / "extensions" / "goal.py"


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
) -> tuple[AgentSession, tuple[FauxProviderHandle, SessionManager]]:
    settings = SettingsManager.in_memory()
    loader = DefaultResourceLoader(
        {
            "cwd": str(tmp_path),
            "agentDir": str(tmp_path / "agent"),
            "settingsManager": settings,
            "noExtensions": True,
            "additionalExtensionPaths": [str(GOAL_EXTENSION)],
            "noSkills": True,
            "noPromptTemplates": True,
            "noThemes": True,
            "noContextFiles": True,
        }
    )
    await loader.reload()
    assert loader.get_extensions()["errors"] == []

    handle, auth, registry, model = _faux_model()
    session_manager = SessionManager.in_memory()
    result = await create_agent_session(
        {
            "cwd": str(tmp_path),
            "model": model,
            "modelRegistry": registry,
            "authStorage": auth,
            "settingsManager": settings,
            "resourceLoader": loader,
            "sessionManager": session_manager,
            "tools": ["read", "goal_update", "goal_plan", "goal_task"],
        }
    )
    return result["session"], (handle, session_manager)


def _goal_entries(session_manager: SessionManager) -> list[dict]:
    return [
        entry
        for entry in session_manager.get_entries()
        if entry.get("type") == "custom" and entry.get("customType") == "goal"
    ]


class _FakeUI:
    def __init__(self) -> None:
        self.notifications: list[tuple[str, str | None]] = []
        self.statuses: dict[str, str | None] = {}

    def notify(self, message: str, type: str | None = None) -> None:
        self.notifications.append((message, type))

    def setStatus(self, key: str, text: str | None) -> None:  # noqa: N802
        self.statuses[key] = text


class _FakeSessionManager:
    def __init__(self) -> None:
        self.branch: list[dict[str, object]] = []

    def get_branch(self) -> list[dict[str, object]]:
        return self.branch


class _FakeContext:
    def __init__(
        self,
        model: Model | None = None,
        modelRegistry: ModelRegistry | None = None,  # noqa: N803
        cwd: str = "",
    ) -> None:
        self.ui = _FakeUI()
        self.sessionManager = _FakeSessionManager()
        self.model = model
        self.modelRegistry = modelRegistry
        self.cwd = cwd

    def hasPendingMessages(self) -> bool:  # noqa: N802
        return False


class _FakeAPI:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Callable[..., object]]] = {}
        self.commands: dict[str, dict] = {}
        self.tools: dict[str, dict] = {}
        self.entries: list[tuple[str, object]] = []
        self.user_messages: list[tuple[str, dict[str, object] | None]] = []
        self.exec_code = 0
        self.exec_calls: list[tuple[str, list[str], dict | None]] = []

    def on(self, event: str, handler: Callable[..., object]) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def registerCommand(self, name: str, options: dict) -> None:  # noqa: N802
        self.commands[name] = options

    def registerTool(self, tool: dict) -> None:  # noqa: N802
        self.tools[tool["name"]] = tool

    def appendEntry(self, custom_type: str, data: object = None) -> None:  # noqa: N802
        self.entries.append((custom_type, data))

    def sendUserMessage(self, content: str, options: dict | None = None) -> None:  # noqa: N802
        self.user_messages.append((content, options))

    async def exec(
        self, command: str, args: list[str], options: dict | None = None
    ) -> dict[str, object]:
        self.exec_calls.append((command, args, options))
        return {
            "stdout": "verification output" if self.exec_code == 0 else "",
            "stderr": "" if self.exec_code == 0 else "verification failed",
            "code": self.exec_code,
            "killed": False,
        }


def _load_goal_extension(module_name: str) -> tuple[ModuleType, _FakeAPI]:
    spec = importlib.util.spec_from_file_location(module_name, GOAL_EXTENSION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)

    api = _FakeAPI()
    module.extension(api)
    return module, api


def _read_note(tmp_path: Path) -> dict:
    note = tmp_path / "note.txt"
    note.write_text("hello\n", encoding="utf-8")
    return {
        "type": "toolCall",
        "id": "read-1",
        "name": "read",
        "arguments": {"path": str(note)},
    }


async def _set_goal(session: AgentSession) -> None:
    await session.prompt("/goal fix all failing tests")
    await asyncio.sleep(0.1)


async def _assert_commands_registered() -> None:
    _, api = _load_goal_extension("goal_extension_commands")
    names = set(api.commands)
    expected = {
        "goal",
        "goal-status",
        "goal-tasks",
        "goal-pause",
        "goal-resume",
        "goal-done",
        "goal-max",
        "goal-verify",
        "goal-audit",
        "goal-clear",
    }
    assert names == expected
    assert api.commands["goal-clear"]["description"]


async def _assert_tool_listed(tmp_path: Path) -> None:
    session, _ = await _create_session(tmp_path)
    try:
        names = {tool["name"] for tool in session.getAllTools()}
        assert {"goal_update", "goal_plan", "goal_task"} <= names
        assert "goal_update" in session.getActiveToolNames()
    finally:
        session.dispose()


async def _assert_goal_autocontinues(tmp_path: Path) -> None:
    session, (handle, session_manager) = await _create_session(tmp_path)
    read_call = _read_note(tmp_path)

    handle.set_responses(
        [
            faux_assistant_message([read_call]),
            faux_assistant_message("still working"),
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_update",
                        {"status": "complete", "summary": "all tests pass"},
                        {"id": "call-goal"},
                    )
                ]
            ),
        ]
    )

    try:
        await _set_goal(session)

        assert handle.state.call_count == 3
        last = _goal_entries(session_manager)[-1]["data"]
        assert last["status"] == "done"
        assert last["rounds"] == 1
        assert last["summary"] == "all tests pass"

        prompts = [
            block["text"]
            for message in session.state.messages
            if message.get("role") == "user"
            for block in message.get("content", [])
            if block.get("type") == "text"
        ]
        assert sum(text.startswith("Continue working") for text in prompts) == 1
    finally:
        session.dispose()


async def _assert_task_gate(tmp_path: Path) -> None:
    session, (handle, session_manager) = await _create_session(tmp_path)

    handle.set_responses(
        [
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_plan",
                        {
                            "tasks": [
                                {"id": "t1", "title": "inspect the code"},
                                {"id": "t2", "title": "fix the failure"},
                            ]
                        },
                        {"id": "plan-1"},
                    )
                ]
            ),
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_update",
                        {"status": "complete", "summary": "done too early"},
                        {"id": "complete-1"},
                    )
                ]
            ),
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_task",
                        {
                            "task_id": "t1",
                            "status": "done",
                            "evidence": "inspected",
                        },
                        {"id": "task-1"},
                    ),
                    faux_tool_call(
                        "goal_task",
                        {"task_id": "t2", "status": "done", "evidence": "fixed"},
                        {"id": "task-2"},
                    ),
                ]
            ),
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_update",
                        {"status": "complete", "summary": "all tasks done"},
                        {"id": "complete-2"},
                    )
                ]
            ),
        ]
    )

    try:
        await _set_goal(session)
        await asyncio.sleep(0.2)

        assert handle.state.call_count == 4
        last = _goal_entries(session_manager)[-1]["data"]
        assert last["status"] == "done"
        assert [task["status"] for task in last["tasks"]] == ["done", "done"]

        tool_text = "\n".join(
            block["text"]
            for message in session.state.messages
            if message.get("role") == "toolResult"
            for block in message.get("content", [])
            if block.get("type") == "text"
        )
        assert "不能标记目标完成" in tool_text
    finally:
        session.dispose()


async def _assert_blocked_stops_continuation(tmp_path: Path) -> None:
    session, (handle, session_manager) = await _create_session(tmp_path)

    handle.set_responses(
        [
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_update",
                        {
                            "status": "blocked",
                            "reason": "missing API key",
                            "attempted_actions": ["read config"],
                        },
                        {"id": "call-blocked"},
                    )
                ]
            ),
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_update",
                        {"status": "complete", "summary": "unblocked and done"},
                        {"id": "call-complete"},
                    )
                ]
            ),
        ]
    )

    try:
        await _set_goal(session)
        assert handle.state.call_count == 1
        blocked = _goal_entries(session_manager)[-1]["data"]
        assert blocked["status"] == "blocked"
        assert blocked["reason"] == "missing API key"
        assert blocked["attempted_actions"] == ["read config"]

        await session.prompt("/goal-resume")
        await asyncio.sleep(0.1)
        assert handle.state.call_count == 2
        assert _goal_entries(session_manager)[-1]["data"]["status"] == "done"
    finally:
        session.dispose()


async def _assert_no_tool_turn_pauses(tmp_path: Path) -> None:
    session, (handle, session_manager) = await _create_session(tmp_path)

    handle.set_responses(
        [
            faux_assistant_message("I cannot make progress."),
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_update",
                        {"status": "complete", "summary": "done after resume"},
                        {"id": "call-complete"},
                    )
                ]
            ),
        ]
    )

    try:
        await _set_goal(session)
        assert handle.state.call_count == 1
        paused = _goal_entries(session_manager)[-1]["data"]
        assert paused["status"] == "paused"
        assert "没有调用任何工具" in paused["reason"]

        await session.prompt("/goal-resume")
        await asyncio.sleep(0.1)
        assert handle.state.call_count == 2
        assert _goal_entries(session_manager)[-1]["data"]["status"] == "done"
    finally:
        session.dispose()


async def _assert_abort_pauses(tmp_path: Path) -> None:
    session, (handle, session_manager) = await _create_session(tmp_path)

    handle.set_responses([faux_assistant_message("stopped", {"stopReason": "aborted"})])

    try:
        await _set_goal(session)
        assert handle.state.call_count == 1
        paused = _goal_entries(session_manager)[-1]["data"]
        assert paused["status"] == "paused"
        assert "中止" in paused["reason"]
    finally:
        session.dispose()


async def _assert_verification_gate() -> None:
    _, api = _load_goal_extension("goal_extension_verify")
    ctx = _FakeContext()
    command = api.commands["goal"]["handler"]
    verify = api.commands["goal-verify"]["handler"]
    update = api.tools["goal_update"]["execute"]

    await command("fix the bug", ctx)
    await verify("test -f ready", ctx)

    api.exec_code = 1
    blocked = await update(
        "call-1",
        {"status": "complete", "summary": "looks done"},
        None,
        None,
        ctx,
    )
    assert blocked.get("terminate") is not True
    assert "验证命令失败" in blocked["content"][0]["text"]
    assert api.entries[-1][1]["status"] == "active"

    api.exec_code = 0
    completed = await update(
        "call-2",
        {"status": "complete", "summary": "verified done"},
        None,
        None,
        ctx,
    )
    assert completed.get("terminate") is True
    entry = api.entries[-1][1]
    assert entry["status"] == "done"
    assert "验证命令通过" in entry["summary"]
    assert api.exec_calls[0][0] == "bash"
    assert api.exec_calls[0][1][:2] == ["-lc", "test -f ready"]


async def _assert_verification_failure_limit() -> None:
    _, api = _load_goal_extension("goal_extension_verify_limit")
    ctx = _FakeContext()
    command = api.commands["goal"]["handler"]
    verify = api.commands["goal-verify"]["handler"]
    update = api.tools["goal_update"]["execute"]

    await command("fix the bug", ctx)
    await verify("false", ctx)
    api.exec_code = 1

    results = [
        await update(
            f"call-{index}",
            {"status": "complete", "summary": "looks done"},
            None,
            None,
            ctx,
        )
        for index in range(3)
    ]

    assert results[-1].get("terminate") is True
    paused = api.entries[-1][1]
    assert paused["status"] == "paused"
    assert "验证命令连续失败" in paused["reason"]


async def _assert_auditor_roundtrip(tmp_path: Path) -> None:
    module, _ = _load_goal_extension("goal_extension_auditor_roundtrip")
    handle, _auth, registry, model = _faux_model()
    ctx = _FakeContext(
        model=model,
        modelRegistry=registry,
        cwd=str(tmp_path),
    )
    handle.set_responses([faux_assistant_message("<approved/>")])

    approved, report = await module._run_auditor(
        ctx, module.GoalState(text="add documentation"), "documentation added"
    )

    assert approved is True
    assert "<approved/>" in report
    assert handle.state.call_count == 1
    assert module._parse_audit_verdict("missing docs\n<disapproved/>") is False
    assert module._parse_audit_verdict("no verdict") is None


async def _assert_audit_approved() -> None:
    module, api = _load_goal_extension("goal_extension_audit_approved")
    ctx = _FakeContext()
    command = api.commands["goal"]["handler"]
    audit = api.commands["goal-audit"]["handler"]
    update = api.tools["goal_update"]["execute"]

    async def approve(_ctx: object, _goal: object, _summary: str) -> tuple[bool, str]:
        return True, "approved"

    module._run_auditor = approve

    await command("fix the bug", ctx)
    await audit("on", ctx)
    result = await update(
        "call-audit",
        {"status": "complete", "summary": "fixed"},
        None,
        None,
        ctx,
    )

    assert result.get("terminate") is True
    entry = api.entries[-1][1]
    assert entry["status"] == "done"
    assert "独立审计通过" in entry["summary"]


async def _assert_audit_rejection_limit() -> None:
    module, api = _load_goal_extension("goal_extension_audit_reject")
    ctx = _FakeContext()
    command = api.commands["goal"]["handler"]
    audit = api.commands["goal-audit"]["handler"]
    update = api.tools["goal_update"]["execute"]

    async def reject(_ctx: object, _goal: object, _summary: str) -> tuple[bool, str]:
        return False, "missing documentation"

    module._run_auditor = reject

    await command("fix the bug", ctx)
    await audit("on", ctx)
    results = [
        await update(
            f"call-{index}",
            {"status": "complete", "summary": "fixed"},
            None,
            None,
            ctx,
        )
        for index in range(3)
    ]

    assert results[0].get("terminate") is not True
    assert results[1].get("terminate") is not True
    assert results[-1].get("terminate") is True
    paused = api.entries[-1][1]
    assert paused["status"] == "paused"
    assert "独立审计" in paused["reason"]


async def _assert_no_progress_circuit_breaker(tmp_path: Path) -> None:
    session, (handle, session_manager) = await _create_session(tmp_path)
    note = tmp_path / "note.txt"
    note.write_text("hello\n", encoding="utf-8")

    def read_call(index: int) -> dict:
        return faux_tool_call("read", {"path": str(note)}, {"id": f"read-{index}"})

    # 每个 agent run 以一次纯文本回复结束：规划轮算进度，随后三轮只读不算。
    handle.set_responses(
        [
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_plan",
                        {"tasks": [{"id": "t1", "title": "inspect the code"}]},
                        {"id": "plan-1"},
                    )
                ]
            ),
            faux_assistant_message("plan recorded"),
            faux_assistant_message([read_call(1)]),
            faux_assistant_message("reading files 1"),
            faux_assistant_message([read_call(2)]),
            faux_assistant_message("scanning call sites 2"),
            faux_assistant_message([read_call(3)]),
            faux_assistant_message("checking pointers 3"),
        ]
    )

    try:
        await _set_goal(session)
        await asyncio.sleep(0.2)

        assert handle.state.call_count == 8
        last = _goal_entries(session_manager)[-1]["data"]
        assert last["status"] == "blocked"
        assert "没有实质进度" in last["reason"]
        assert last["rounds"] == 3
    finally:
        session.dispose()


async def _assert_same_blocker_blocks(tmp_path: Path) -> None:
    session, (handle, session_manager) = await _create_session(tmp_path)
    note = tmp_path / "note.txt"
    note.write_text("hello\n", encoding="utf-8")
    blocker = "the Session root refactor is blocked by errors.g_root_ptr"

    def read_call(index: int) -> dict:
        return faux_tool_call("read", {"path": str(note)}, {"id": f"read-{index}"})

    handle.set_responses(
        [
            faux_assistant_message(
                [
                    faux_tool_call(
                        "goal_plan",
                        {"tasks": [{"id": "t1", "title": "inspect the code"}]},
                        {"id": "plan-1"},
                    )
                ]
            ),
            faux_assistant_message("plan recorded"),
            faux_assistant_message([read_call(1)]),
            faux_assistant_message(blocker),
            faux_assistant_message([read_call(2)]),
            faux_assistant_message(blocker),
            faux_assistant_message([read_call(3)]),
            faux_assistant_message(blocker),
        ]
    )

    try:
        await _set_goal(session)
        await asyncio.sleep(0.2)

        assert handle.state.call_count == 8
        last = _goal_entries(session_manager)[-1]["data"]
        assert last["status"] == "blocked"
        assert "同一个阻塞连续 3 轮未解决" in last["reason"]
        assert "errors.g_root_ptr" in last["reason"]
    finally:
        session.dispose()


async def _assert_invalid_status_pauses() -> None:
    _, api = _load_goal_extension("goal_extension_invalid_status")
    ctx = _FakeContext()
    command = api.commands["goal"]["handler"]
    update = api.tools["goal_update"]["execute"]

    await command("fix the bug", ctx)

    first = await update("call-1", {"reason": "blocked"}, None, None, ctx)
    assert first.get("terminate") is not True
    entry = api.entries[-1][1]
    assert entry["status"] == "active"

    second = await update("call-2", {"reason": "still blocked"}, None, None, ctx)
    assert second.get("terminate") is True
    paused = api.entries[-1][1]
    assert isinstance(paused, dict)
    assert paused["status"] == "paused"
    assert "缺少合法 status" in paused["reason"]


async def _assert_default_max_rounds() -> None:
    _, api = _load_goal_extension("goal_extension_max_default")
    ctx = _FakeContext()
    command = api.commands["goal"]["handler"]
    maximum = api.commands["goal-max"]["handler"]

    await command("fix the bug", ctx)
    entry = api.entries[-1][1]
    assert isinstance(entry, dict)
    assert entry["max_rounds"] == 30

    await maximum("5", ctx)
    entry = api.entries[-1][1]
    assert isinstance(entry, dict)
    assert entry["max_rounds"] == 5

    await maximum("0", ctx)
    entry = api.entries[-1][1]
    assert isinstance(entry, dict)
    assert entry["max_rounds"] == 0

    await maximum("", ctx)
    last = ctx.ui.notifications[-1][0]
    assert "不限制" in last


class TestGoalExtension:
    """验证扩展工具注册、终态和自动续跑。"""

    def test_commands_registered(self) -> None:
        asyncio.run(_assert_commands_registered())

    def test_extension_tool_is_listed(self, tmp_path: Path) -> None:
        asyncio.run(_assert_tool_listed(tmp_path))

    def test_goal_autocontinues_until_complete(self, tmp_path: Path) -> None:
        asyncio.run(_assert_goal_autocontinues(tmp_path))

    def test_task_gate_blocks_premature_completion(self, tmp_path: Path) -> None:
        asyncio.run(_assert_task_gate(tmp_path))

    def test_blocked_stops_continuation_and_resume(self, tmp_path: Path) -> None:
        asyncio.run(_assert_blocked_stops_continuation(tmp_path))

    def test_no_tool_turn_pauses_goal(self, tmp_path: Path) -> None:
        asyncio.run(_assert_no_tool_turn_pauses(tmp_path))

    def test_abort_pauses_goal(self, tmp_path: Path) -> None:
        asyncio.run(_assert_abort_pauses(tmp_path))

    def test_verification_gate(self) -> None:
        asyncio.run(_assert_verification_gate())

    def test_verification_failure_limit(self) -> None:
        asyncio.run(_assert_verification_failure_limit())

    def test_auditor_roundtrip(self, tmp_path: Path) -> None:
        asyncio.run(_assert_auditor_roundtrip(tmp_path))

    def test_audit_approved(self) -> None:
        asyncio.run(_assert_audit_approved())

    def test_audit_rejection_limit(self) -> None:
        asyncio.run(_assert_audit_rejection_limit())

    def test_no_progress_circuit_breaker(self, tmp_path: Path) -> None:
        asyncio.run(_assert_no_progress_circuit_breaker(tmp_path))

    def test_same_blocker_blocks(self, tmp_path: Path) -> None:
        asyncio.run(_assert_same_blocker_blocks(tmp_path))

    def test_invalid_goal_update_pauses(self) -> None:
        asyncio.run(_assert_invalid_status_pauses())

    def test_default_max_rounds(self) -> None:
        asyncio.run(_assert_default_max_rounds())

    def test_extension_annotations_resolve(self) -> None:
        # 与 plan.py 同理：事件类型必须运行时导入，否则 get_type_hints 抛 NameError。
        module, _api = _load_goal_extension("goal_annotations_probe")
        hints = get_type_hints(module.extension)
        assert hints["api"] is ExtensionAPI
        assert hints["return"] is type(None)
