"""命令行参数解析与帮助文本。"""

from typing import TYPE_CHECKING, Literal, Required, TypedDict

from ai.providers.schema.model import MODEL_THINKING_LEVELS
from coding_agent.utils.text import chalk

from ..app_config import (
    APP_NAME,
    CONFIG_DIR_NAME,
)
from ..core.model_resolution import is_valid_thinking_level

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import ExtensionFlag

Mode = Literal["text", "json", "rpc"]


class Diagnostic(TypedDict):
    type: str  # "warning" | "error"
    message: str


# ``continue`` 是 Python 关键字，因此 ``Args`` 使用函数式 TypedDict；
# 键名保持上游 CLI 契约不变。
Args = TypedDict(
    "Args",
    {
        "provider": str,
        "model": str,
        "apiKey": str,
        "systemPrompt": str,
        "appendSystemPrompt": list[str],
        "thinking": str,
        "continue": bool,
        "resume": bool,
        "help": bool,
        "version": bool,
        "mode": Mode,
        "name": str,
        "noSession": bool,
        "session": str,
        "sessionId": str,
        "fork": str,
        "agentDir": str,
        "sessionDir": str,
        "models": list[str],
        "tools": list[str],
        "excludeTools": list[str],
        "noTools": bool,
        "noBuiltinTools": bool,
        "extensions": list[str],
        "noExtensions": bool,
        "print": bool,
        "export": str,
        "noSkills": bool,
        "skills": list[str],
        "promptTemplates": list[str],
        "noPromptTemplates": bool,
        "themes": list[str],
        "noThemes": bool,
        "noContextFiles": bool,
        "list_models": str | bool,
        "offline": bool,
        "verbose": bool,
        "env": bool,
        "projectTrustOverride": bool,
        "messages": Required[list[str]],
        "fileArgs": Required[list[str]],
        # Unknown flags (potentially extension flags) - map of flag name to value
        "unknownFlags": Required[dict[str, bool | str]],
        "diagnostics": Required[list[Diagnostic]],
    },
    total=False,
)


def parse_args(args: list[str]) -> Args:
    """把命令行参数解析为 :class:`Args`，未知标志收集到 ``unknownFlags``。"""
    result: Args = {
        "messages": [],
        "fileArgs": [],
        "unknownFlags": {},
        "diagnostics": [],
    }

    i = 0
    while i < len(args):
        arg = args[i]
        has_next = i + 1 < len(args)

        if arg in ("--help", "-h"):
            result["help"] = True
        elif arg in ("--version", "-v"):
            result["version"] = True
        elif arg == "--mode" and has_next:
            i += 1
            mode = args[i]
            if mode in ("text", "json", "rpc"):
                result["mode"] = mode
        elif arg in ("--continue", "-c"):
            result["continue"] = True
        elif arg in ("--resume", "-r"):
            result["resume"] = True
        elif arg == "--provider" and has_next:
            i += 1
            result["provider"] = args[i]
        elif arg == "--model" and has_next:
            i += 1
            result["model"] = args[i]
        elif arg == "--api-key" and has_next:
            i += 1
            result["apiKey"] = args[i]
        elif arg == "--system-prompt" and has_next:
            i += 1
            result["systemPrompt"] = args[i]
        elif arg == "--append-system-prompt" and has_next:
            i += 1
            result.setdefault("appendSystemPrompt", []).append(args[i])
        elif arg in ("--name", "-n"):
            if has_next:
                i += 1
                result["name"] = args[i]
            else:
                result["diagnostics"].append(
                    {"type": "error", "message": "--name requires a value"}
                )
        elif arg == "--no-session":
            result["noSession"] = True
        elif arg == "--session" and has_next:
            i += 1
            result["session"] = args[i]
        elif arg == "--session-id" and has_next:
            i += 1
            result["sessionId"] = args[i]
        elif arg == "--fork" and has_next:
            i += 1
            result["fork"] = args[i]
        elif arg == "--agent-dir":
            if has_next:
                i += 1
                result["agentDir"] = args[i]
            else:
                result["diagnostics"].append(
                    {"type": "error", "message": "--agent-dir requires a value"}
                )
        elif arg.startswith("--agent-dir="):
            value = arg.split("=", 1)[1]
            if value:
                result["agentDir"] = value
            else:
                result["diagnostics"].append(
                    {"type": "error", "message": "--agent-dir requires a value"}
                )
        elif arg == "--session-dir" and has_next:
            i += 1
            result["sessionDir"] = args[i]
        elif arg == "--models" and has_next:
            i += 1
            result["models"] = [s.strip() for s in args[i].split(",")]
        elif arg in ("--no-tools", "-nt"):
            result["noTools"] = True
        elif arg in ("--no-builtin-tools", "-nbt"):
            result["noBuiltinTools"] = True
        elif arg in ("--tools", "-t") and has_next:
            i += 1
            result["tools"] = [
                name for name in (s.strip() for s in args[i].split(",")) if name
            ]
        elif arg in ("--exclude-tools", "-xt") and has_next:
            i += 1
            result["excludeTools"] = [
                name for name in (s.strip() for s in args[i].split(",")) if name
            ]
        elif arg == "--thinking" and has_next:
            i += 1
            level = args[i]
            if is_valid_thinking_level(level):
                result["thinking"] = level
            else:
                result["diagnostics"].append(
                    {
                        "type": "warning",
                        "message": (
                            f'Invalid thinking level "{level}". '
                            f"Valid values: {', '.join(MODEL_THINKING_LEVELS)}"
                        ),
                    }
                )
        elif arg in ("--print", "-p"):
            result["print"] = True
            next_arg = args[i + 1] if i + 1 < len(args) else None
            if (
                next_arg is not None
                and not next_arg.startswith("@")
                and (not next_arg.startswith("-") or next_arg.startswith("---"))
            ):
                result["messages"].append(next_arg)
                i += 1
        elif arg == "--export" and has_next:
            i += 1
            result["export"] = args[i]
        elif arg in ("--extension", "-e") and has_next:
            i += 1
            result.setdefault("extensions", []).append(args[i])
        elif arg in ("--no-extensions", "-ne"):
            result["noExtensions"] = True
        elif arg == "--skill" and has_next:
            i += 1
            result.setdefault("skills", []).append(args[i])
        elif arg == "--prompt-template" and has_next:
            i += 1
            result.setdefault("promptTemplates", []).append(args[i])
        elif arg == "--theme" and has_next:
            i += 1
            result.setdefault("themes", []).append(args[i])
        elif arg in ("--no-skills", "-ns"):
            result["noSkills"] = True
        elif arg in ("--no-prompt-templates", "-np"):
            result["noPromptTemplates"] = True
        elif arg == "--no-themes":
            result["noThemes"] = True
        elif arg in ("--no-context-files", "-nc"):
            result["noContextFiles"] = True
        elif arg == "--list-models":
            # Check if next arg is a search pattern (not a flag or file arg)
            if (
                has_next
                and not args[i + 1].startswith("-")
                and not args[i + 1].startswith("@")
            ):
                i += 1
                result["list_models"] = args[i]
            else:
                result["list_models"] = True
        elif arg == "--verbose":
            result["verbose"] = True
        elif arg == "--env":
            result["env"] = True
        elif arg in ("--approve", "-a"):
            result["projectTrustOverride"] = True
        elif arg in ("--no-approve", "-na"):
            result["projectTrustOverride"] = False
        elif arg == "--offline":
            result["offline"] = True
        elif arg.startswith("@"):
            result["fileArgs"].append(arg[1:])  # Remove @ prefix
        elif arg.startswith("--"):
            eq_index = arg.find("=")
            if eq_index != -1:
                result["unknownFlags"][arg[2:eq_index]] = arg[eq_index + 1 :]
            else:
                flag_name = arg[2:]
                next_arg = args[i + 1] if i + 1 < len(args) else None
                if (
                    next_arg is not None
                    and not next_arg.startswith("-")
                    and not next_arg.startswith("@")
                ):
                    result["unknownFlags"][flag_name] = next_arg
                    i += 1
                else:
                    result["unknownFlags"][flag_name] = True
        elif arg.startswith("-"):
            result["diagnostics"].append(
                {"type": "error", "message": f"Unknown option: {arg}"}
            )
        elif not arg.startswith("-"):
            result["messages"].append(arg)

        i += 1

    return result


def extract_agent_dir(args: list[str]) -> tuple[list[str], str | None]:
    """取出全局 ``--agent-dir``，返回剩余参数与目录值。

    子命令（install/config 等）要求命令名在首位，因此全局选项在分发前就被消费。
    缺少值时保留原参数，交给 :func:`parse_args` 报错。
    """
    remaining: list[str] = []
    value: str | None = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--agent-dir" and i + 1 < len(args):
            value = args[i + 1]
            i += 2
            continue
        if arg.startswith("--agent-dir=") and arg.split("=", 1)[1]:
            value = arg.split("=", 1)[1]
            i += 1
            continue
        remaining.append(arg)
        i += 1
    return remaining, value


def print_help(extension_flags: list[ExtensionFlag] | None = None) -> None:
    """打印 CLI 帮助文本，并附加扩展注册的标志。"""
    extension_flags_text = ""
    if extension_flags:
        lines: list[str] = []
        for flag in extension_flags:
            value = " <value>" if flag.get("type") == "string" else ""
            description = (
                flag.get("description") or f"Registered by {flag['extensionPath']}"
            )
            lines.append(f"  --{flag['name']}{value}".ljust(30) + description)
        extension_flags_text = (
            f"\n{chalk.bold('Extension CLI Flags:')}\n" + "\n".join(lines) + "\n"
        )

    print(
        f"""{chalk.bold(APP_NAME)} - AI coding assistant with read, bash, edit, write tools

{chalk.bold("Usage:")}
  {APP_NAME} [options] [@files...] [messages...]

{chalk.bold("Commands:")}
  {APP_NAME} install <source> [-l]     Install extension source and add to settings
  {APP_NAME} remove <source> [-l]      Remove extension source from settings
  {APP_NAME} uninstall <source> [-l]   Alias for remove
  {APP_NAME} update [source|self|seed]   Update seed (use --all for seed and extensions)
  {APP_NAME} list                      List installed extensions from settings
  {APP_NAME} config                    Open TUI to enable/disable package resources
  {APP_NAME} auth check|print-api-key --provider <p>   Inspect credentials without a session
  {APP_NAME} <command> --help          Show help for install/remove/uninstall/update/list

{chalk.bold("Options:")}
  --provider <name>              Provider name (default: google)
  --model <pattern>              Model pattern or ID (supports "provider/id" and optional ":<thinking>")
  --api-key <key>                API key (defaults to env vars)
  --system-prompt <text>         System prompt (default: coding assistant prompt)
  --append-system-prompt <text>  Append text or file contents to the system prompt (can be used multiple times)
  --mode <mode>                  Output mode: text (default), json, or rpc
  --print, -p                    Non-interactive mode: process prompt and exit
  --continue, -c                 Continue previous session
  --resume, -r                   Select a session to resume
  --session <path|id>            Use specific session file or partial UUID
  --session-id <id>              Use exact project session ID, creating it if missing
  --fork <path|id>               Fork specific session file or partial UUID into a new session
  --agent-dir <dir>              Config directory (default: ~/.seed/agent)
  --session-dir <dir>            Directory for session storage and lookup
  --no-session                   Don't save session (ephemeral)
  --name, -n <name>              Set session display name
  --models <patterns>            Comma-separated model patterns for Ctrl+P cycling
                                 Supports globs (anthropic/*, *sonnet*) and fuzzy matching
  --no-tools, -nt                Disable all tools by default (built-in and extension)
  --no-builtin-tools, -nbt       Disable built-in tools by default but keep extension/custom tools enabled
  --tools, -t <tools>            Comma-separated allowlist of tool names to enable
                                 Applies to built-in, extension, and custom tools
  --exclude-tools, -xt <tools>   Comma-separated denylist of tool names to disable
                                 Applies to built-in, extension, and custom tools
  --thinking <level>             Set thinking level: {", ".join(MODEL_THINKING_LEVELS)}
  --extension, -e <path>         Load an extension file (can be used multiple times)
  --no-extensions, -ne           Disable extension discovery (explicit -e paths still work)
  --skill <path>                 Load a skill file or directory (can be used multiple times)
  --no-skills, -ns               Disable skills discovery and loading
  --prompt-template <path>       Load a prompt template file or directory (can be used multiple times)
  --no-prompt-templates, -np     Disable prompt template discovery and loading
  --theme <path>                 Load a theme file or directory (can be used multiple times)
  --no-themes                    Disable theme discovery and loading
  --no-context-files, -nc        Disable AGENTS.md and CLAUDE.md discovery and loading
  --export <file>                Export session file to HTML and exit
  --list-models [search]         List available models (with optional fuzzy search)
  --verbose                      Force verbose startup (overrides quietStartup setting)
  --approve, -a                  Trust project-local files for this run
  --no-approve, -na              Ignore project-local files for this run
  --offline                      Disable startup network operations (same as SEED_OFFLINE=1)
  --help, -h                     Show this help
  --version, -v                  Show version number
  --env                          Show all environment variables

Extensions can register additional flags (e.g., --plan from plan-mode extension).{extension_flags_text}

{chalk.bold("Examples:")}
  # Interactive mode
  {APP_NAME}

  # Interactive mode with initial prompt
  {APP_NAME} "List all .ts files in src/"

  # Include files in initial message
  {APP_NAME} @prompt.md @image.png "What color is the sky?"

  # Non-interactive mode (process and exit)
  {APP_NAME} -p "List all .ts files in src/"

  # Multiple messages (interactive)
  {APP_NAME} "Read package.json" "What dependencies do we have?"

  # Continue previous session
  {APP_NAME} --continue "What did we discuss?"

  # Start a named session
  {APP_NAME} --name "Refactor auth module"

  # Use different model
  {APP_NAME} --provider openai --model gpt-4o-mini "Help me refactor this code"

  # Use model with provider prefix (no --provider needed)
  {APP_NAME} --model openai/gpt-4o "Help me refactor this code"

  # Use model with thinking level shorthand
  {APP_NAME} --model sonnet:high "Solve this complex problem"

  # Limit model cycling to specific models
  {APP_NAME} --models claude-sonnet,claude-haiku,gpt-4o

  # Limit to a specific provider with glob pattern
  {APP_NAME} --models "github-copilot/*"

  # Cycle models with fixed thinking levels
  {APP_NAME} --models sonnet:high,haiku:low

  # Start with a specific thinking level
  {APP_NAME} --thinking high "Solve this complex problem"

  # Read-only mode (no file modifications possible)
  {APP_NAME} --tools read,grep,find,ls -p "Review the code in src/"

  # Disable one tool while keeping the rest available
  {APP_NAME} --exclude-tools ask_question

  # Export a session file to HTML
  {APP_NAME} --export ~/{CONFIG_DIR_NAME}/agent/sessions/--path--/session.jsonl
  {APP_NAME} --export session.jsonl output.html

{chalk.bold("Built-in Tool Names:")}
  read   - Read file contents
  bash   - Execute bash commands
  edit   - Edit files with find/replace
  write  - Write files (creates/overwrites)
  grep   - Search file contents (read-only, off by default)
  find   - Find files by glob pattern (read-only, off by default)
  ls     - List directory contents (read-only, off by default)
"""
    )
