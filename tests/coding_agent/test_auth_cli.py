"""``auth`` 子命令的检查与凭据输出。"""

import asyncio

from coding_agent.cli.auth_cli import run_auth_command
from coding_agent.core.model_access import AuthStorage


def _storage() -> AuthStorage:
    return AuthStorage.in_memory({"faux": {"type": "api_key", "key": "secret-key"}})


def test_auth_check_reports_ready(capsys) -> None:
    code = asyncio.run(
        run_auth_command(["auth", "check", "--provider", "faux"], _storage())
    )

    assert code == 0
    assert capsys.readouterr().out.strip() == "ready"


def test_auth_check_reports_not_ready(capsys) -> None:
    code = asyncio.run(
        run_auth_command(["auth", "check", "--provider", "missing"], _storage())
    )

    assert code == 1
    assert capsys.readouterr().out.strip() == "not_ready"


def test_auth_print_api_key(capsys) -> None:
    code = asyncio.run(
        run_auth_command(["auth", "print-api-key", "--provider", "faux"], _storage())
    )

    assert code == 0
    assert capsys.readouterr().out.strip() == "secret-key"


def test_non_auth_command_is_ignored() -> None:
    assert asyncio.run(run_auth_command(["list"], _storage())) is None
