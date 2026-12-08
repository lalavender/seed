"""``core.session_manager`` 的会话列举：时间戳单位、脏数据容错与失败上报。

回归对象：
- ``message.timestamp`` 由 ``now_ms()`` 写成毫秒，而会话信息需要 UTC 秒。
  单位不一致时 ``build_session_info`` 抛 ``ValueError``，被列表逻辑吞成空列表，
  表现为 ``seed -r`` 完全列不出会话。
- 单个文件损坏应跳过；**全部**文件都读不出来时必须报错，不能假装「没有会话」。
"""

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from agent.harness.session import (
    SessionManager,
    list_sessions_for_cwd,
)
from agent.harness.session.manager import (
    SessionListError,
    build_session_info,
    get_message_activity_time,
    parse_session_entry_line,
)
from coding_agent.modes.interactive.components.selectors.session_selector import (
    format_session_date,
)

# 与真实会话文件一致：message.timestamp 是毫秒，entry.timestamp 是 ISO 字符串。
MESSAGE_TIMESTAMP_MS = 1794912422021
EXPECTED_MODIFIED = datetime(2026, 11, 17, 10, 47, 2, 21000, tzinfo=UTC)


def session_header(cwd: str, session_id: str = "sess-1") -> str:
    return json.dumps(
        {
            "type": "session",
            "version": 3,
            "id": session_id,
            "timestamp": "2026-11-17T10:47:01.358Z",
            "cwd": cwd,
        }
    )


def user_message_entry(message: dict) -> str:
    return json.dumps(
        {
            "type": "message",
            "id": "m1",
            "timestamp": "2026-11-17T10:47:02.022Z",
            "message": message,
        }
    )


def write_session_file(path: Path, cwd: str) -> None:
    entry = user_message_entry(
        {
            "role": "user",
            "content": [{"type": "text", "text": "hi"}],
            "timestamp": MESSAGE_TIMESTAMP_MS,
        }
    )
    path.write_text(f"{session_header(cwd)}\n{entry}\n", encoding="utf-8")


class TestMessageActivityTime(unittest.TestCase):
    """``get_message_activity_time`` 统一返回 UTC 秒。"""

    def test_converts_millisecond_message_timestamp_to_seconds(self) -> None:
        entry = {
            "message": {"role": "user", "content": [], "timestamp": 1794912422021},
            "timestamp": "2026-11-17T10:47:02.022Z",
        }
        self.assertAlmostEqual(
            get_message_activity_time(entry) or 0, 1794912422.021, places=3
        )

    def test_falls_back_to_entry_timestamp(self) -> None:
        entry = {
            "message": {"role": "user", "content": []},
            "timestamp": "2026-11-17T10:47:02.022Z",
        }
        self.assertEqual(get_message_activity_time(entry), 1794912422.022)

    def test_ignores_non_finite_timestamp(self) -> None:
        # JSON 允许 NaN/Infinity 字面量，但转 datetime 会抛错。
        for value in (float("inf"), float("nan")):
            entry = {
                "message": {"role": "user", "content": [], "timestamp": value},
                "timestamp": "2026-11-17T10:47:02.022Z",
            }
            self.assertEqual(get_message_activity_time(entry), 1794912422.022)


class TestCorruptEntries(unittest.TestCase):
    """脏行、脏字段被跳过，不抛异常。"""

    def test_non_object_json_lines_are_ignored(self) -> None:
        for line in ("null", "[1, 2]", '"x"', "3", "   ", "not json"):
            self.assertIsNone(parse_session_entry_line(line))
        self.assertEqual(
            parse_session_entry_line('{"type": "session"}'), {"type": "session"}
        )


class TestBuildSessionInfo(unittest.IsolatedAsyncioTestCase):
    """毫秒时间戳不再让会话信息构造失败，脏字段也不会。"""

    async def test_reads_millisecond_message_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            session_file = Path(root) / "s.jsonl"
            write_session_file(session_file, root)

            info = await build_session_info(str(session_file))

        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info["id"], "sess-1")
        self.assertEqual(info["modified"], EXPECTED_MODIFIED)

    async def test_treats_naive_header_timestamp_as_utc(self) -> None:
        header = json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": "sess-naive",
                "timestamp": "2026-11-17T10:47:01.358",
                "cwd": "/tmp",
            }
        )
        with tempfile.TemporaryDirectory() as root:
            session_file = Path(root) / "s.jsonl"
            session_file.write_text(
                f"{header}\n"
                + json.dumps(
                    {
                        "type": "message",
                        "id": "m1",
                        "message": {"role": "user", "content": "hi"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            info = await build_session_info(str(session_file))

        assert info is not None
        self.assertEqual(
            info["created"], datetime(2026, 11, 17, 10, 47, 1, 358000, tzinfo=UTC)
        )

    async def test_tolerates_non_string_entry_timestamp(self) -> None:
        entry = json.dumps(
            {
                "type": "message",
                "id": "m1",
                "timestamp": 123,
                "message": {"role": "user", "content": "hi"},
            }
        )
        with tempfile.TemporaryDirectory() as root:
            session_file = Path(root) / "s.jsonl"
            session_file.write_text(
                f"{session_header(root, 'sess-num-ts')}\n{entry}\n",
                encoding="utf-8",
            )

            info = await build_session_info(str(session_file))

        assert info is not None
        self.assertEqual(info["id"], "sess-num-ts")

    async def test_tolerates_bad_entries(self) -> None:
        bodies = [
            "null\n",
            user_message_entry({"role": "user", "content": 5}),
            user_message_entry({"role": "user", "content": [{"type": "text"}]}),
            '{"type": "message"}',
        ]
        with tempfile.TemporaryDirectory() as root:
            session_file = Path(root) / "s.jsonl"
            session_file.write_text(
                f"{session_header(root)}\n" + "\n".join(bodies) + "\n",
                encoding="utf-8",
            )

            info = await build_session_info(str(session_file))

        assert info is not None
        self.assertEqual(info["id"], "sess-1")
        self.assertEqual(info.get("firstMessage"), "(no messages)")

    async def test_rejects_file_without_session_header(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            session_file = Path(root) / "s.jsonl"
            session_file.write_text('{"type": "session", "version": 3}\n')

            self.assertIsNone(await build_session_info(str(session_file)))


class TestSessionList(unittest.IsolatedAsyncioTestCase):
    """会话列表：正常列出、跳过坏文件、全部失败时报错。"""

    async def test_lists_session_with_millisecond_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            write_session_file(Path(root) / "s.jsonl", root)

            sessions = await list_sessions_for_cwd(root, root)

        self.assertEqual([session["id"] for session in sessions], ["sess-1"])

    async def test_skips_single_corrupt_file(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            write_session_file(Path(root) / "good.jsonl", root)
            (Path(root) / "bad.jsonl").write_text("[1, 2]\n", encoding="utf-8")

            sessions = await list_sessions_for_cwd(root, root)

        self.assertEqual([session["id"] for session in sessions], ["sess-1"])

    async def test_reports_error_when_every_file_fails(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            for index in range(2):
                (Path(root) / f"bad{index}.jsonl").write_bytes(
                    b'{"type": "session", "id": "x", "cwd": "/tmp"}\n'
                    b'{"type": "message", "message": {"role": "user", "content": "\xff"}}\n'
                )

            with self.assertRaises(SessionListError):
                await list_sessions_for_cwd(root, root)

    async def test_empty_directory_returns_no_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(await list_sessions_for_cwd(root, root), [])

    async def test_list_all_progress_spans_project_directories(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            for name in ("project-a", "project-b"):
                project = Path(root) / name
                project.mkdir()
                write_session_file(project / f"{name}.jsonl", str(project))

            progress: list[tuple[int, int]] = []
            sessions = await SessionManager.list_all(
                root, lambda loaded, total: progress.append((loaded, total))
            )

        self.assertEqual(len(sessions), 2)
        self.assertEqual(progress[-1], (2, 2))


class TestFormatSessionDate(unittest.TestCase):
    """``format_session_date`` 必须接受 UTC aware 的 ``modified``。"""

    def test_formats_aware_datetime(self) -> None:
        now = datetime.now(UTC)
        self.assertEqual(format_session_date(now), "now")
        self.assertTrue(
            format_session_date(now.replace(year=now.year - 2)).endswith("y")
        )


class TestOpenSessionDefaultDir(unittest.TestCase):
    """打开别的项目的会话后，新会话不落回被打开文件的目录。"""

    def test_new_session_lands_in_default_dir(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            file_dir = Path(root, "opened-file-dir")
            file_dir.mkdir()
            default_dir = Path(root, "default-sessions")
            cwd = str(Path(root, "project"))
            session_file = file_dir / "2026-11-17T10-47-01.358Z_sess-1.jsonl"
            write_session_file(session_file, cwd)

            manager = SessionManager.open(
                str(session_file),
                None,
                None,
                default_session_dir=str(default_dir),
            )
            new_file = manager.new_session()

            self.assertEqual(
                os.path.realpath(manager.get_session_dir()),
                os.path.realpath(default_dir),
            )
            self.assertIsNotNone(new_file)
            self.assertEqual(
                os.path.realpath(Path(str(new_file)).parent),
                os.path.realpath(default_dir),
            )

    def test_explicit_session_dir_wins_over_default_dir(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            file_dir = Path(root, "opened-file-dir")
            file_dir.mkdir()
            custom_dir = Path(root, "custom")
            session_file = file_dir / "2026-11-17T10-47-01.358Z_sess-1.jsonl"
            write_session_file(session_file, str(Path(root, "project")))

            manager = SessionManager.open(
                str(session_file),
                str(custom_dir),
                None,
                default_session_dir=str(Path(root, "default")),
            )

            self.assertEqual(
                os.path.realpath(manager.get_session_dir()),
                os.path.realpath(custom_dir),
            )


class TestResolveDefaultSessionDir(unittest.TestCase):
    """默认目录由会话文件里的 cwd 决定，而不是文件所在目录。"""

    def test_uses_header_cwd(self) -> None:
        from coding_agent.core.workspace import resolve_default_session_dir

        with tempfile.TemporaryDirectory() as root:
            session_file = Path(root, "file-dir", "sess.jsonl")
            session_file.parent.mkdir()
            session_cwd = str(Path(root, "other-project"))
            write_session_file(session_file, session_cwd)

            resolved = resolve_default_session_dir(
                str(session_file), str(Path(root, "fallback")), agent_dir=root
            )

            from coding_agent.core.workspace import get_default_session_dir_path

            expected = get_default_session_dir_path(session_cwd, root)
            self.assertEqual(
                os.path.realpath(resolved), os.path.realpath(str(expected))
            )


class TestUsageEntries(unittest.TestCase):
    """用量条目不进入上下文，但保留完整字段供统计使用。"""

    def test_append_usage_writes_entry(self) -> None:
        manager = SessionManager.in_memory()
        payload = {
            "input": 10,
            "output": 5,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 15,
            "cost": {"total": 0.3},
        }

        entry_id = manager.append_usage("subagent", "faux", "faux-1", payload)

        entry = manager.get_entry(entry_id)
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry["type"], "usage")
        self.assertEqual(entry["kind"], "subagent")
        self.assertEqual(entry["provider"], "faux")
        self.assertEqual(entry["model"], "faux-1")
        self.assertEqual(entry["usage"], payload)

    def test_append_compaction_and_branch_summary_keep_usage(self) -> None:
        manager = SessionManager.in_memory()
        payload = {"input": 3, "output": 1, "totalTokens": 4}

        compaction_id = manager.append_compaction("summary", "leaf", 100, usage=payload)
        branch_id = manager.branch_with_summary(None, "branch", usage=payload)

        compaction = manager.get_entry(compaction_id)
        branch = manager.get_entry(branch_id)
        assert compaction is not None and branch is not None
        self.assertEqual(compaction["usage"], payload)
        self.assertEqual(branch["usage"], payload)


class TestToolsState(unittest.TestCase):
    def test_records_and_reads_last_tools_change(self) -> None:
        manager = SessionManager.in_memory()

        manager.append_tools_change(["read"])
        manager.append_tools_change(["read", "grep"])

        self.assertEqual(manager.get_active_tools_state(), ["read", "grep"])
