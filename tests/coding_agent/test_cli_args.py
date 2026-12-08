"""``--agent-dir`` 的解析与进程级覆盖。"""

from pathlib import Path

from coding_agent.app_config import (
    ENV_AGENT_DIR,
    get_agent_dir,
    set_agent_dir_override,
)
from coding_agent.cli.args import extract_agent_dir, parse_args


class TestAgentDirArgument:
    def test_extract_consumes_flag_before_subcommand(self) -> None:
        rest, value = extract_agent_dir(["--agent-dir", "/tmp/agent", "install", "pkg"])

        assert rest == ["install", "pkg"]
        assert value == "/tmp/agent"

    def test_extract_accepts_equals_form(self) -> None:
        rest, value = extract_agent_dir(["--agent-dir=/tmp/agent", "--version"])

        assert rest == ["--version"]
        assert value == "/tmp/agent"

    def test_extract_keeps_missing_value_for_diagnostics(self) -> None:
        rest, value = extract_agent_dir(["--agent-dir"])

        assert rest == ["--agent-dir"]
        assert value is None
        assert any(
            diagnostic["type"] == "error"
            for diagnostic in parse_args(["--agent-dir"])["diagnostics"]
        )

    def test_parse_args_records_agent_dir(self) -> None:
        parsed = parse_args(["--agent-dir", "/tmp/agent", "hello"])

        assert parsed["agentDir"] == "/tmp/agent"
        assert parsed["messages"] == ["hello"]

    def test_override_beats_environment(self, monkeypatch) -> None:
        monkeypatch.setenv(ENV_AGENT_DIR, "/tmp/from-env")
        set_agent_dir_override("/tmp/from-flag")
        try:
            assert get_agent_dir() == "/tmp/from-flag"
        finally:
            set_agent_dir_override(None)

        assert get_agent_dir() == "/tmp/from-env"

    def test_clearing_override_restores_default_location(self) -> None:
        set_agent_dir_override(None)

        assert Path(get_agent_dir()).name == "agent"
