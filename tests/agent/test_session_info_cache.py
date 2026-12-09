import asyncio
import json
import tempfile
from pathlib import Path

from agent.harness.session.manager import (
    SESSION_INFO_CACHE_NAME,
    list_sessions_from_dir,
)


def _write_session(path: Path, *, assistant: bool = False) -> None:
    header = {
        "type": "session",
        "version": 3,
        "id": "cache-test",
        "timestamp": "2026-01-01T00:00:00.000Z",
        "cwd": str(path.parent),
    }
    user = {
        "type": "message",
        "id": "u1",
        "parentId": None,
        "timestamp": "2026-01-01T00:00:01.000Z",
        "message": {"role": "user", "content": "hello", "timestamp": 1767225601000},
    }
    lines = [json.dumps(header), json.dumps(user)]
    if assistant:
        lines.append(
            json.dumps(
                {
                    "type": "message",
                    "id": "a1",
                    "parentId": "u1",
                    "timestamp": "2026-01-01T00:00:02.000Z",
                    "message": {
                        "role": "assistant",
                        "content": "world",
                        "provider": "p",
                        "model": "m",
                        "stopReason": "stop",
                        "timestamp": 1767225602000,
                    },
                }
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_cache_warms_and_invalidates_on_append() -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        session_file = directory / "s.jsonl"
        _write_session(session_file)

        first = asyncio.run(list_sessions_from_dir(root))
        cache_file = directory / SESSION_INFO_CACHE_NAME
        assert cache_file.is_file()
        assert [item["messageCount"] for item in first] == [1]

        second = asyncio.run(list_sessions_from_dir(root))
        assert [item["messageCount"] for item in second] == [1]
        assert [item["path"] for item in second] == [str(session_file)]

        _write_session(session_file, assistant=True)
        third = asyncio.run(list_sessions_from_dir(root))
        assert [item["messageCount"] for item in third] == [2]
        assert third[0]["status"] == "completed"
        assert third[0]["model"] == {"provider": "p", "id": "m"}


def test_corrupt_cache_is_ignored_and_repaired() -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        _write_session(directory / "s.jsonl")
        (directory / SESSION_INFO_CACHE_NAME).write_text("{bad", encoding="utf-8")

        sessions = asyncio.run(list_sessions_from_dir(root))

        assert [item["id"] for item in sessions] == ["cache-test"]
        repaired = json.loads((directory / SESSION_INFO_CACHE_NAME).read_text())
        assert repaired["version"] == 1
        assert "s.jsonl" in repaired["files"]


def test_cache_file_is_not_listed_as_session() -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        _write_session(directory / "s.jsonl")
        asyncio.run(list_sessions_from_dir(root))
        sessions = asyncio.run(list_sessions_from_dir(root))
        assert all(
            not item["path"].endswith(SESSION_INFO_CACHE_NAME) for item in sessions
        )
