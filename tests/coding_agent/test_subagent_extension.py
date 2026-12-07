"""``subagent`` 扩展的注册、端到端委派、参数边界、abort 转发与 v2 live 事件测试。"""

import asyncio
import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from unittest import mock

from agent.harness.session import SessionManager, list_sessions_from_dir
from ai.providers.faux import (
    FauxProviderHandle,
    FauxProviderState,
    faux_assistant_message,
    faux_provider,
    faux_tool_call,
)
from ai.types import (
    AssistantMessage,
    Message,
    Model,
    SimpleStreamOptions,
    TranscriptContext,
)
from coding_agent.core.agent_session import AgentSession
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.resources import DefaultResourceLoader
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager

REPO_ROOT = Path(__file__).resolve().parents[2]
SUBAGENT_EXTENSION = REPO_ROOT / "example" / "extensions" / "subagent.py"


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
                },
                # 第二个模型用来证明子agent继承的是父会话 ctx.model，而不是注册表默认项。
                {
                    "id": "faux-2",
                    "name": "Faux Model 2",
                    "api": handle.api,
                    "baseUrl": "http://faux.local",
                    "contextWindow": definition["contextWindow"],
                    "maxTokens": definition["maxTokens"],
                },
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
            "additionalExtensionPaths": [str(SUBAGENT_EXTENSION)],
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
            "tools": ["read", "subagent"],
        }
    )
    return result["session"], handle


class _FakeAPI:
    """记录扩展注册结果的 fake API。"""

    def __init__(self) -> None:
        self.tools: dict[str, dict] = {}

    def registerTool(self, tool: dict) -> None:  # noqa: N802 - 扩展 API 名
        self.tools[tool["name"]] = tool


class _FakeUI:
    """记录 ``emitCustomEvent`` 调用的 fake UI 上下文。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def emitCustomEvent(self, custom_type: str, payload: dict) -> None:  # noqa: N802 - 扩展 API 名
        self.events.append((custom_type, payload))


class _FakeContext:
    """只提供子 agent 委派读取的上下文属性。"""

    def __init__(
        self,
        model: Model | None = None,
        modelRegistry: ModelRegistry | None = None,  # noqa: N803 - 扩展 API 名
        cwd: str = "",
        ui: _FakeUI | None = None,
        sessionManager: SessionManager | None = None,  # noqa: N803 - 扩展 API 名
    ) -> None:
        self.model = model
        self.modelRegistry = modelRegistry
        self.cwd = cwd
        self.ui = ui if ui is not None else _FakeUI()
        self.sessionManager = (
            sessionManager if sessionManager is not None else SessionManager.in_memory()
        )


class _RecordingSignal:
    """记录 abort 监听器注册与移除的 fake signal。"""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.removed: list[object] = []

    def add_event_listener(self, event: str, listener: object) -> None:
        assert event == "abort"
        self.added.append(listener)

    def remove_event_listener(self, event: str, listener: object) -> None:
        assert event == "abort"
        self.removed.append(listener)


def _load_subagent_extension(module_name: str) -> tuple[ModuleType, _FakeAPI]:
    spec = importlib.util.spec_from_file_location(module_name, SUBAGENT_EXTENSION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)

    api = _FakeAPI()
    module.extension(api)
    return module, api


def _texts(messages: list[Message], role: str | None = None) -> list[str]:
    """拼出消息里的文本块；``role`` 为 None 时包含所有角色。"""
    texts: list[str] = []
    for message in messages:
        if role is not None and message["role"] != role:
            continue
        content = message["content"]
        if isinstance(content, str):
            texts.append(content)
            continue
        texts.extend(block["text"] for block in content if block.get("type") == "text")
    return texts


def _payloads(ui: _FakeUI) -> list[dict]:
    return [payload for _custom_type, payload in ui.events]


def _payloads_for(ui: _FakeUI, subagent_id: str) -> list[dict]:
    return [payload for payload in _payloads(ui) if payload["id"] == subagent_id]


def _event_text(event: dict) -> str:
    """把转发事件里的消息或工具结果压成文本，便于断言事件归属。"""
    parts: list[str] = []
    message = event.get("message")
    if isinstance(message, dict):
        parts.extend(_texts([message]))
    result = event.get("result")
    if isinstance(result, dict):
        parts.extend(_texts([result]))
    return "\n".join(parts)


async def _assert_registered() -> None:
    _module, api = _load_subagent_extension("subagent_extension_registration")

    assert "subagent" in api.tools
    tool = api.tools["subagent"]
    assert tool["label"] == "Subagent"
    assert tool["parameters"]["required"] == ["prompt"]
    assert set(tool["parameters"]["properties"]) == {"prompt", "description"}
    # v2 允许同一批工具调用并行，不再声明串行执行。
    assert "executionMode" not in tool


async def _assert_delegation(tmp_path: Path) -> None:
    module, _api = _load_subagent_extension("subagent_extension_delegation")
    session, handle = await _create_session(tmp_path)
    task = "List every Python file in the working directory and report the names."
    child_messages: list[list[Message]] = []

    def child_response(
        context: TranscriptContext,
        _options: SimpleStreamOptions | None,
        _state: FauxProviderState,
        _model: Model[str],
    ) -> AssistantMessage:
        child_messages.append(context["messages"])
        return faux_assistant_message("child report")

    handle.set_responses(
        [
            faux_assistant_message(
                [
                    faux_tool_call(
                        "subagent",
                        {"description": "inspect the tree", "prompt": task},
                        {"id": "call-1"},
                    )
                ]
            ),
            child_response,
            faux_assistant_message("parent done"),
        ]
    )

    try:
        await session.prompt("delegate the task")

        # 父会话按 父 -> 子 -> 父 的顺序共调用三次模型。
        assert handle.state.call_count == 3
        assert "child report" in _texts(session.state.messages, "toolResult")
        assert _texts(session.state.messages, "assistant")[-1] == "parent done"

        # 子会话有独立上下文：自己的 system prompt、带有任务与 cwd 的 user 消息，
        # 且完全看不到父会话的对话。
        assert len(child_messages) == 1
        child = child_messages[0]
        assert module.SUBAGENT_SYSTEM_PROMPT in "\n".join(_texts(child, "system"))
        child_user = "\n".join(_texts(child, "user"))
        assert task in child_user
        assert str(tmp_path) in child_user
        assert all("delegate the task" not in text for text in _texts(child))
    finally:
        session.dispose()


async def _assert_parameter_errors(tmp_path: Path) -> None:
    _module, api = _load_subagent_extension("subagent_extension_parameters")
    handle, _auth, registry, model = _faux_model()
    ctx = _FakeContext(
        model=model,
        modelRegistry=registry,
        cwd=str(tmp_path),
    )
    execute = api.tools["subagent"]["execute"]

    empty_prompt = await execute("call-empty", {"prompt": ""}, None, None, ctx)
    bad_description = await execute(
        "call-description",
        {"prompt": "inspect the repository", "description": 42},
        None,
        None,
        ctx,
    )

    assert empty_prompt["isError"] is True
    assert "prompt" in empty_prompt["content"][0]["text"]
    assert bad_description["isError"] is True
    assert "description" in bad_description["content"][0]["text"]
    assert handle.state.call_count == 0


async def _assert_abort_listener(tmp_path: Path) -> None:
    _module, api = _load_subagent_extension("subagent_extension_abort")
    handle, _auth, registry, model = _faux_model()
    ctx = _FakeContext(
        model=model,
        modelRegistry=registry,
        cwd=str(tmp_path),
    )
    signal = _RecordingSignal()
    execute = api.tools["subagent"]["execute"]
    handle.set_responses([faux_assistant_message("child report")])

    result = await execute(
        "call-abort", {"prompt": "inspect the repository"}, signal, None, ctx
    )

    assert result["content"][0]["text"] == "child report"
    # abort 监听器必须在结束时按同一个对象移除，否则父会话的中止信号会泄漏。
    assert len(signal.added) == 1
    assert len(signal.removed) == 1
    assert signal.removed[0] is signal.added[0]


async def _assert_live_events(tmp_path: Path) -> None:
    module, api = _load_subagent_extension("subagent_extension_events")
    handle, _auth, registry, _default_model = _faux_model()
    # 父会话用第二个模型：若子会话退回注册表默认项，断言会失败。
    model = registry.find("faux", "faux-2")
    assert model is not None
    # read 必须真的读到文件，转发事件里的工具结果才有内容可断言。
    target = tmp_path / "notes.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    ui = _FakeUI()
    ctx = _FakeContext(
        model=model,
        modelRegistry=registry,
        cwd=str(tmp_path),
        ui=ui,
    )
    execute = api.tools["subagent"]["execute"]
    handle.set_responses(
        [
            faux_assistant_message(
                [faux_tool_call("read", {"path": str(target)}, {"id": "call-read"})]
            ),
            faux_assistant_message("child report"),
        ]
    )

    result = await execute(
        "call-events",
        {"description": "inspect the notes", "prompt": "Read notes.txt and report."},
        None,
        None,
        ctx,
    )

    assert result["isError"] is False
    assert result["content"][0]["text"] == "child report"
    assert {custom_type for custom_type, _payload in ui.events} == {"subagent"}

    start = ui.events[0][1]
    assert set(start) == {"id", "description", "status", "sessionPath", "model"}
    assert start["description"] == "inspect the notes"
    assert start["status"] == "running"
    # 父会话纯内存，子会话也不落盘。
    assert start["sessionPath"] is None
    # 修订 5：子agent默认继承父会话模型，开始事件带模型供客户端显示。
    assert start["model"] == {
        "provider": model["provider"],
        "id": model["id"],
        "name": model["name"],
    }
    subagent_id = start["id"]
    assert subagent_id

    payloads = _payloads_for(ui, subagent_id)
    assert len(payloads) == len(ui.events)
    for payload in payloads[1:-1]:
        assert set(payload) == {"id", "status", "event"}
        assert payload["status"] == "running"
    assert payloads[-1] == {
        "id": subagent_id,
        "status": "completed",
        "sessionPath": None,
    }

    forwarded = [payload["event"] for payload in payloads[1:-1]]
    event_types = {event["type"] for event in forwarded}
    # 修订 2：只转发转录与工具事件，agent/turn/queue 事件由信封 status 表达。
    assert event_types <= module.SUBAGENT_FORWARDED_EVENTS
    assert not event_types & {
        "agent_start",
        "agent_end",
        "turn_start",
        "turn_end",
        "queue_update",
    }
    assert {"message_start", "message_end", "tool_execution_start"} <= event_types
    tool_start = next(e for e in forwarded if e["type"] == "tool_execution_start")
    assert tool_start["toolName"] == "read"
    tool_end = next(e for e in forwarded if e["type"] == "tool_execution_end")
    assert tool_end["isError"] is False
    assert "alpha" in _event_text(tool_end)
    assistant_messages = [
        e["message"]
        for e in forwarded
        if e["type"] == "message_end" and e["message"]["role"] == "assistant"
    ]
    assert assistant_messages
    # 运行时继承证据：子会话产出的 assistant 消息带父会话的 provider/model。
    for message in assistant_messages:
        assert message["provider"] == model["provider"]
        assert message["model"] == model["id"]
    assert "\n".join(_texts([assistant_messages[-1]])) == "child report"


async def _assert_parallel_subagents(tmp_path: Path) -> None:
    _module, api = _load_subagent_extension("subagent_extension_parallel")
    handle, _auth, registry, model = _faux_model()
    alpha_file = tmp_path / "alpha.txt"
    beta_file = tmp_path / "beta.txt"
    alpha_file.write_text("alpha-content\n", encoding="utf-8")
    beta_file.write_text("beta-content\n", encoding="utf-8")
    sessions_dir = tmp_path / "sessions"
    parent = SessionManager.create(str(tmp_path), str(sessions_dir))
    parent_file = parent.get_session_file()
    assert parent_file is not None
    ui = _FakeUI()
    ctx = _FakeContext(
        model=model,
        modelRegistry=registry,
        cwd=str(tmp_path),
        ui=ui,
        sessionManager=parent,
    )
    execute = api.tools["subagent"]["execute"]

    def respond(
        context: TranscriptContext,
        _options: SimpleStreamOptions | None,
        _state: FauxProviderState,
        _model: Model[str],
    ) -> AssistantMessage:
        """两路子会话共享它；只依据各自上下文里的文件内容作答。"""
        texts = "\n".join(_texts(context["messages"]))
        if "alpha-content" in texts:
            return faux_assistant_message("report alpha")
        if "beta-content" in texts:
            return faux_assistant_message("report beta")
        if alpha_file.name in texts:
            return faux_assistant_message(
                [
                    faux_tool_call(
                        "read", {"path": str(alpha_file)}, {"id": "call-alpha"}
                    )
                ]
            )
        return faux_assistant_message(
            [faux_tool_call("read", {"path": str(beta_file)}, {"id": "call-beta"})]
        )

    handle.set_responses([respond, respond, respond, respond])

    alpha_result, beta_result = await asyncio.gather(
        execute(
            "call-alpha",
            {"description": "alpha task", "prompt": f"Read {alpha_file.name}."},
            None,
            None,
            ctx,
        ),
        execute(
            "call-beta",
            {"description": "beta task", "prompt": f"Read {beta_file.name}."},
            None,
            None,
            ctx,
        ),
    )

    assert alpha_result["content"][0]["text"] == "report alpha"
    assert beta_result["content"][0]["text"] == "report beta"

    starts = [payload for payload in _payloads(ui) if "description" in payload]
    assert len(starts) == 2
    by_description = {payload["description"]: payload for payload in starts}
    alpha_id = by_description["alpha task"]["id"]
    beta_id = by_description["beta task"]["id"]
    # 两路子会话各有独立 id 与独立会话文件。
    assert alpha_id != beta_id
    assert (
        by_description["alpha task"]["sessionPath"]
        != by_description["beta task"]["sessionPath"]
    )

    # 子会话文件落在父会话的 session 目录，头部 parentSession 指向父文件，名字是描述。
    infos = await list_sessions_from_dir(str(sessions_dir))
    children = [info for info in infos if info.get("parentSessionPath") == parent_file]
    assert {info.get("name") for info in children} == {"alpha task", "beta task"}
    # 修订 1：子会话头部带 parentSessionKind=subagent，与 fork 区分。
    assert {info.get("parentSessionKind") for info in children} == {"subagent"}
    files = {info["path"] for info in children}
    # 通用会话元数据：内部子会话带自己的状态与模型（客户端按 parentSession 过滤）。
    assert len(children) == 2
    expected_model = {"provider": model["provider"], "id": model["id"]}
    assert [info.get("model") for info in children] == [expected_model, expected_model]
    assert [info.get("status") for info in children] == ["completed", "completed"]
    assert by_description["alpha task"]["sessionPath"] in files
    assert by_description["beta task"]["sessionPath"] in files

    # 每路子会话的事件与转录只含自己的内容。
    for description, own_report, own_output, foreign_report in (
        ("alpha task", "report alpha", "alpha-content", "report beta"),
        ("beta task", "report beta", "beta-content", "report alpha"),
    ):
        subagent_id = by_description[description]["id"]
        payloads = _payloads_for(ui, subagent_id)
        assert payloads[0] == {
            "id": subagent_id,
            "description": description,
            "status": "running",
            "sessionPath": by_description[description]["sessionPath"],
            "model": {
                "provider": model["provider"],
                "id": model["id"],
                "name": model["name"],
            },
        }
        assert payloads[-1]["status"] == "completed"
        forwarded_text = "\n".join(
            _event_text(payload["event"]) for payload in payloads[1:-1]
        )
        assert own_report in forwarded_text
        assert own_output in forwarded_text
        assert foreign_report not in forwarded_text

        child = SessionManager.open(by_description[description]["sessionPath"])
        child_text = "\n".join(_texts(child.build_session_context()["messages"]))
        assert own_report in child_text
        assert foreign_report not in child_text


async def _assert_failure_event(tmp_path: Path) -> None:
    _module, api = _load_subagent_extension("subagent_extension_failure")
    _handle, _auth, registry, _model = _faux_model()
    ui = _FakeUI()
    ctx = _FakeContext(
        model=None,
        modelRegistry=registry,
        cwd=str(tmp_path),
        ui=ui,
    )
    execute = api.tools["subagent"]["execute"]

    result = await execute(
        "call-failure", {"prompt": "inspect the repository"}, None, None, ctx
    )

    assert result["isError"] is True
    assert "没有可用模型" in result["content"][0]["text"]
    running, failed = _payloads(ui)
    assert running["status"] == "running"
    assert running["id"] == failed["id"]
    # 没有模型时不带 model 字段。
    assert "model" not in running
    assert failed["status"] == "failed"
    # 失败只通过 error 字段上报，不伪造 message 事件。
    assert set(failed) == {"id", "status", "error"}
    assert "没有可用模型" in failed["error"]


async def _assert_manager_failure_event(tmp_path: Path) -> None:
    module, api = _load_subagent_extension("subagent_extension_manager_failure")
    _handle, _auth, registry, model = _faux_model()
    parent = SessionManager.create(str(tmp_path), str(tmp_path / "sessions"))
    ui = _FakeUI()
    ctx = _FakeContext(
        model=model,
        modelRegistry=registry,
        cwd=str(tmp_path),
        ui=ui,
        sessionManager=parent,
    )
    execute = api.tools["subagent"]["execute"]

    with mock.patch.object(
        module.SessionManager, "create", side_effect=OSError("磁盘不可写")
    ):
        result = await execute(
            "call-manager-failure",
            {"prompt": "inspect the repository"},
            None,
            None,
            ctx,
        )

    assert result["isError"] is True
    assert "磁盘不可写" in result["content"][0]["text"]
    payloads = _payloads(ui)
    # 创建失败发生在 start 事件之前，只发一个失败事件。
    assert len(payloads) == 1
    failed = payloads[0]
    assert failed["status"] == "failed"
    assert "磁盘不可写" in failed["error"]
    # 修订 3：没有真实会话 id 时必须生成 sub-<uuid>，不能为空。
    assert re.fullmatch(
        r"sub-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        failed["id"],
    )


class TestSubagentExtension:
    """验证 subagent 工具的注册、端到端委派、参数边界、abort、并行与 live 事件。"""

    def test_tool_registered(self) -> None:
        asyncio.run(_assert_registered())

    def test_delegation_end_to_end(self, tmp_path: Path) -> None:
        asyncio.run(_assert_delegation(tmp_path))

    def test_parameter_boundaries(self, tmp_path: Path) -> None:
        asyncio.run(_assert_parameter_errors(tmp_path))

    def test_abort_listener_lifecycle(self, tmp_path: Path) -> None:
        asyncio.run(_assert_abort_listener(tmp_path))

    def test_live_events(self, tmp_path: Path) -> None:
        asyncio.run(_assert_live_events(tmp_path))

    def test_parallel_subagents_stay_independent(self, tmp_path: Path) -> None:
        asyncio.run(_assert_parallel_subagents(tmp_path))

    def test_failure_event_carries_error(self, tmp_path: Path) -> None:
        asyncio.run(_assert_failure_event(tmp_path))

    def test_manager_failure_event_generates_id(self, tmp_path: Path) -> None:
        asyncio.run(_assert_manager_failure_event(tmp_path))
