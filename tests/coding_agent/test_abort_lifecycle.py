"""abort 必须覆盖 prompt preflight 与自动压缩，而不只是正在流式输出的回合。"""

import asyncio
import textwrap
from pathlib import Path

from agent.harness.session import SessionManager
from ai.providers.faux import (
    FauxProviderHandle,
    faux_assistant_message,
    faux_provider,
)
from ai.types import Model
from coding_agent.core.agent_session import AgentSession
from coding_agent.core.model_access import ModelRegistry
from coding_agent.core.resources import DefaultResourceLoader
from coding_agent.core.session import AuthStorage, create_agent_session
from coding_agent.core.settings import SettingsManager

PREFLIGHT_EXTENSION = """
import asyncio
from pathlib import Path

BASE = Path(__file__).parent


def extension(api):
    async def on_input(event, ctx):
        (BASE / "preflight.entered").write_text("1")
        while not (BASE / "preflight.release").exists():
            await asyncio.sleep(0.01)
        return None

    api.on("input", on_input)
"""

COMPACTION_EXTENSION = """
import asyncio
from pathlib import Path

BASE = Path(__file__).parent


def extension(api):
    async def on_before_compact(event, ctx):
        (BASE / "compact.entered").write_text("1")
        while not (BASE / "compact.release").exists():
            await asyncio.sleep(0.01)
        preparation = event["preparation"]
        return {
            "compaction": {
                "summary": "extension summary",
                "firstKeptEntryId": preparation["firstKeptEntryId"],
                "tokensBefore": preparation["tokensBefore"],
            }
        }

    api.on("session_before_compact", on_before_compact)
"""


def _faux_model() -> tuple[FauxProviderHandle, ModelRegistry, Model]:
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
    return handle, registry, model


async def _create_session(
    tmp_path: Path,
    extension_source: str | None = None,
    settings: SettingsManager | None = None,
) -> tuple[AgentSession, FauxProviderHandle]:
    settings = settings or SettingsManager.in_memory()
    extension_paths: list[str] = []
    if extension_source is not None:
        extension_path = tmp_path / "blocking_extension.py"
        extension_path.write_text(textwrap.dedent(extension_source))
        extension_paths.append(str(extension_path))

    loader = DefaultResourceLoader(
        {
            "cwd": str(tmp_path),
            "agentDir": str(tmp_path / "agent"),
            "settingsManager": settings,
            "noExtensions": True,
            "additionalExtensionPaths": extension_paths,
            "noSkills": True,
            "noPromptTemplates": True,
            "noThemes": True,
            "noContextFiles": True,
        }
    )
    await loader.reload()
    assert loader.get_extensions()["errors"] == []

    handle, registry, model = _faux_model()
    auth = AuthStorage.in_memory()
    result = await create_agent_session(
        {
            "cwd": str(tmp_path),
            "model": model,
            "modelRegistry": registry,
            "authStorage": auth,
            "settingsManager": settings,
            "resourceLoader": loader,
            "sessionManager": SessionManager.in_memory(),
            "tools": [],
        }
    )
    return result["session"], handle


async def _wait_for_file(path: Path, timeout: float = 2.0) -> None:
    for _ in range(int(timeout / 0.01)):
        if path.exists():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"等待文件超时：{path}")


def test_abort_during_prompt_preflight_does_not_start_a_run(tmp_path) -> None:
    """preflight 中的 await 之后收到 abort，不得再启动模型回合。"""

    async def run() -> None:
        session, handle = await _create_session(tmp_path, PREFLIGHT_EXTENSION)
        events: list[dict] = []
        session.subscribe(events.append)
        entered = tmp_path / "preflight.entered"
        release = tmp_path / "preflight.release"
        try:
            task = asyncio.create_task(session.prompt("hello"))
            await _wait_for_file(entered)
            await session.abort()
            release.write_text("1", encoding="utf-8")
            await asyncio.wait_for(task, timeout=2)

            assert handle.state.call_count == 0
            assert not any(event.get("type") == "agent_start" for event in events)
            assert {"type": "agent_settled", "aborted": True} in events
        finally:
            session.dispose()

    asyncio.run(run())


def test_abort_cancels_auto_compaction_before_it_retries(tmp_path) -> None:
    """overflow 压缩期间 abort，不得写入压缩结果或进入重试回合。"""

    settings = SettingsManager.in_memory(
        {
            "compaction": {
                "enabled": True,
                "reserveTokens": 10,
                "keepRecentTokens": 0,
            }
        }
    )

    async def run() -> None:
        session, handle = await _create_session(
            tmp_path, COMPACTION_EXTENSION, settings
        )
        for index, (role, text) in enumerate(
            [
                ("user", "one"),
                ("assistant", "two"),
                ("user", "three"),
                ("assistant", "four"),
            ]
        ):
            session.sessionManager.append_message(
                {"role": role, "content": text, "timestamp": index + 1}
            )
        session.agent.set_messages(
            list(session.sessionManager.build_session_context()["messages"])
        )

        events: list[dict] = []
        session.subscribe(events.append)
        entered = tmp_path / "compact.entered"
        release = tmp_path / "compact.release"
        try:
            task = asyncio.create_task(session._run_auto_compaction("overflow", True))
            await _wait_for_file(entered)
            await session.abort()
            release.write_text("1", encoding="utf-8")
            should_retry = await asyncio.wait_for(task, timeout=2)

            assert should_retry is False
            assert handle.state.call_count == 0
            entries = session.sessionManager.get_entries()
            assert not any(entry.get("type") == "compaction" for entry in entries)
            assert any(
                event.get("type") == "compaction_end" and event.get("aborted") is True
                for event in events
            )
        finally:
            session.dispose()

    asyncio.run(run())


def test_prompt_after_abort_still_starts_a_run(tmp_path) -> None:
    """abort 代数只拦截 preflight 期间的那次 abort，不影响之后的正常 prompt。"""

    async def run() -> None:
        session, handle = await _create_session(tmp_path)
        try:
            await session.abort()
            handle.set_responses([faux_assistant_message("after abort")])
            await asyncio.wait_for(session.prompt("hello again"), timeout=2)
            assert handle.state.call_count == 1
        finally:
            session.dispose()

    asyncio.run(run())
