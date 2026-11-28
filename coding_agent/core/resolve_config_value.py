"""Resolve API keys/headers.

Values may be shell commands (``!cmd``), environment-variable templates
(``$VAR``/``${VAR}``) or literals. Command results are cached for the process
lifetime; ``$$`` and ``$!`` escape a literal ``$``/``!``.
"""

import os
import re
import subprocess
import sys
from typing import Literal, TypedDict

from ..utils.shell import get_shell_config

# Cache for shell command results (persists for process lifetime)
_command_result_cache: dict[str, str | None] = {}
ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENV_VAR_NAME_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*")


class TemplatePartLiteral(TypedDict):
    type: Literal["literal"]
    value: str


class TemplatePartEnv(TypedDict):
    type: Literal["env"]
    name: str


TemplatePart = TemplatePartLiteral | TemplatePartEnv


class ConfigValueCommand(TypedDict):
    type: Literal["command"]
    config: str


class ConfigValueTemplate(TypedDict):
    type: Literal["template"]
    parts: list[TemplatePart]


ConfigValueReference = ConfigValueCommand | ConfigValueTemplate


def append_literal(parts: list[TemplatePart], value: str) -> None:
    if not value:
        return
    previous_part = parts[-1] if parts else None
    if previous_part is not None and previous_part["type"] == "literal":
        previous_part["value"] += value  # type: ignore[index]
        return
    parts.append(TemplatePartLiteral(type="literal", value=value))


def parse_config_value_template(config: str) -> list[TemplatePart]:
    parts: list[TemplatePart] = []
    index = 0

    while index < len(config):
        dollar_index = config.find("$", index)
        if dollar_index < 0:
            append_literal(parts, config[index:])
            break

        append_literal(parts, config[index:dollar_index])
        next_char = config[dollar_index + 1] if dollar_index + 1 < len(config) else None

        if next_char == "$" or next_char == "!":
            append_literal(parts, next_char)
            index = dollar_index + 2
            continue

        if next_char == "{":
            end_index = config.find("}", dollar_index + 2)
            if end_index < 0:
                append_literal(parts, "$")
                index = dollar_index + 1
                continue

            name = config[dollar_index + 2 : end_index]
            if ENV_VAR_NAME_RE.match(name):
                parts.append(TemplatePartEnv(type="env", name=name))
            else:
                append_literal(parts, config[dollar_index : end_index + 1])
            index = end_index + 1
            continue

        match = ENV_VAR_NAME_PREFIX_RE.match(config[dollar_index + 1 :])
        if match:
            parts.append(TemplatePartEnv(type="env", name=match.group(0)))
            index = dollar_index + 1 + len(match.group(0))
            continue

        append_literal(parts, "$")
        index = dollar_index + 1

    return parts


def parse_config_value_reference(config: str) -> ConfigValueReference:
    if config.startswith("!"):
        return ConfigValueCommand(type="command", config=config)

    return ConfigValueTemplate(
        type="template", parts=parse_config_value_template(config)
    )


def resolve_env_config_value(
    name: str, env: dict[str, str] | None = None
) -> str | None:
    return (env.get(name) if env else None) or os.environ.get(name) or None


def get_template_env_var_names(parts: list[TemplatePart]) -> list[str]:
    names: list[str] = []
    for part in parts:
        if part["type"] != "env" or part["name"] in names:
            continue
        names.append(part["name"])
    return names


def resolve_template(
    parts: list[TemplatePart], env: dict[str, str] | None = None
) -> str | None:
    resolved = ""
    for part in parts:
        if part["type"] == "literal":
            resolved += part["value"]
            continue
        env_value = resolve_env_config_value(part["name"], env)
        if env_value is None:
            return None
        resolved += env_value
    return resolved


def get_config_value_env_var_names(config: str) -> list[str]:
    reference = parse_config_value_reference(config)
    return (
        get_template_env_var_names(reference["parts"])
        if reference["type"] == "template"
        else []
    )


def get_missing_config_value_env_var_names(
    config: str, env: dict[str, str] | None = None
) -> list[str]:
    return [
        name
        for name in get_config_value_env_var_names(config)
        if resolve_env_config_value(name, env) is None
    ]


def is_command_config_value(config: str) -> bool:
    return parse_config_value_reference(config)["type"] == "command"


def is_config_value_configured(config: str, env: dict[str, str] | None = None) -> bool:
    return len(get_missing_config_value_env_var_names(config, env)) == 0


def resolve_config_value(config: str, env: dict[str, str] | None = None) -> str | None:
    """Resolve a config value (API key, header value, etc.) to an actual value."""
    reference = parse_config_value_reference(config)
    if reference["type"] == "command":
        return execute_command(reference["config"])
    return resolve_template(reference["parts"], env)


def _execute_with_configured_shell(command: str) -> dict[str, object]:
    try:
        shell_config = get_shell_config()
        shell = shell_config["shell"]
        args = list(shell_config.get("args", []))
        command_transport = shell_config.get("commandTransport")
        command_from_stdin = command_transport == "stdin"
        argv = list(args) if command_from_stdin else [*args, command]
        try:
            result = subprocess.run(
                [shell, *argv],
                input=command if command_from_stdin else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.PIPE if command_from_stdin else subprocess.DEVNULL,
                timeout=10,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            return {"executed": False, "value": None}
        except subprocess.SubprocessError, OSError:
            return {"executed": True, "value": None}

        if result.returncode != 0:
            return {"executed": True, "value": None}

        value = (result.stdout or "").strip()
        return {"executed": True, "value": value or None}
    except Exception:  # noqa: BLE001 - mirrors the source's catch-all
        return {"executed": False, "value": None}


def _execute_with_default_shell(command: str) -> str | None:
    try:
        result = subprocess.run(
            command,
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            text=True,
            check=False,
        )
        output = (result.stdout or "").strip()
        return output or None
    except Exception:  # noqa: BLE001 - mirrors the source's catch-all
        return None


def execute_command_uncached(command_config: str) -> str | None:
    command = command_config[1:]
    if sys.platform == "win32":
        configured_result = _execute_with_configured_shell(command)
        if configured_result["executed"]:
            return configured_result["value"]  # type: ignore[return-value]
        return _execute_with_default_shell(command)
    return _execute_with_default_shell(command)


def execute_command(command_config: str) -> str | None:
    if command_config in _command_result_cache:
        return _command_result_cache[command_config]

    result = execute_command_uncached(command_config)
    _command_result_cache[command_config] = result
    return result


def resolve_config_value_uncached(
    config: str, env: dict[str, str] | None = None
) -> str | None:
    """Resolve all header values using the same resolution logic as API keys."""
    reference = parse_config_value_reference(config)
    if reference["type"] == "command":
        return execute_command_uncached(reference["config"])
    return resolve_template(reference["parts"], env)


def resolve_config_value_or_throw(
    config: str, description: str, env: dict[str, str] | None = None
) -> str:
    resolved_value = resolve_config_value_uncached(config, env)
    if resolved_value is not None:
        return resolved_value

    reference = parse_config_value_reference(config)
    if reference["type"] == "command":
        raise RuntimeError(
            f"Failed to resolve {description} from shell command: {reference['config'][1:]}"
        )

    if reference["type"] == "template":
        missing_env_vars = get_missing_config_value_env_var_names(config, env)
        if len(missing_env_vars) == 1:
            raise RuntimeError(
                f"Failed to resolve {description} from environment variable: {missing_env_vars[0]}"
            )
        if len(missing_env_vars) > 1:
            raise RuntimeError(
                f"Failed to resolve {description} from environment variables: {', '.join(missing_env_vars)}"
            )

    raise RuntimeError(f"Failed to resolve {description}")


def resolve_headers_or_throw(
    headers: dict[str, str] | None,
    description: str,
    env: dict[str, str] | None = None,
) -> dict[str, str] | None:
    if not headers:
        return None
    resolved: dict[str, str] = {}
    for key, value in headers.items():
        resolved[key] = resolve_config_value_or_throw(
            value, f'{description} header "{key}"', env
        )
    return resolved if resolved else None


def clear_config_value_cache() -> None:
    """Clear the config value command cache. Exported for testing."""
    _command_result_cache.clear()
