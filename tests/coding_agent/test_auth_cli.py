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


def test_auth_logout_removes_credential() -> None:
    storage = _storage()

    code = asyncio.run(
        run_auth_command(["auth", "logout", "--provider", "faux"], storage)
    )

    assert code == 0
    assert asyncio.run(storage.get_api_key("faux")) is None


def test_auth_login_api_key(monkeypatch) -> None:
    storage = AuthStorage.in_memory({})
    monkeypatch.setattr("coding_agent.cli.auth_cli.getpass.getpass", lambda _p: "k")

    code = asyncio.run(
        run_auth_command(["auth", "login", "--provider", "faux", "--api-key"], storage)
    )

    assert code == 0
    assert asyncio.run(storage.get_api_key("faux")) == "k"


def test_cli_oauth_callbacks_read_input(monkeypatch) -> None:
    from coding_agent.cli.auth_cli import _CliOAuthCallbacks

    callbacks = _CliOAuthCallbacks(no_browser=True)
    answers = iter(["value", "2"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    assert asyncio.run(callbacks.on_prompt({"message": "Value"})) == "value"
    selected = asyncio.run(
        callbacks.on_select(
            {"options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]}
        )
    )
    assert selected == "b"
