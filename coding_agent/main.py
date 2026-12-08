"""CLI 主流程：解析参数并启动对应运行模式。"""

import asyncio
import os
import sys
from typing import Any, Literal, TypedDict, cast

from agent.harness.session import (
    NewSessionOptions,
    SessionManager,
    assert_valid_session_id,
    list_sessions_for_cwd,
    list_sessions_from_dir,
)
from ai import models_are_equal
from ai.types import Model
from coding_agent.theme import init_theme, stop_theme_watcher

from .app_config import (
    ENV_SESSION_DIR,
    VERSION,
    expand_tilde_path,
    get_agent_dir,
    set_agent_dir_override,
)
from .cli import package_manager_cli
from .cli.args import Args, extract_agent_dir, parse_args, print_help
from .cli.auth_cli import run_auth_command
from .cli.file_processor import process_file_arguments
from .cli.initial_message import InitialMessageResult, build_initial_message
from .cli.list_models import list_models
from .cli.package_manager_cli import handle_config_command, handle_package_command
from .cli.project_trust import create_project_trust_context
from .cli.session_picker import select_session
from .cli.startup_ui import (
    should_run_first_time_setup,
    show_first_time_setup,
    show_startup_selector,
)
from .core.export_html import export_from_file
from .core.extensions.types import ExtensionFactory
from .core.model_access import ModelRegistry, format_no_models_available_message
from .core.model_resolution import (
    ScopedModel,
    resolve_cli_model,
    resolve_model_scope,
)
from .core.resources import ResourceLoaderReloadOptions
from .core.runtime import restore_stdout, take_over_stdout
from .core.session import (
    AgentSessionRuntimeDiagnostic,
    AuthStorage,
    CreateAgentSessionOptions,
    CreateAgentSessionRuntimeOptions,
    CreateAgentSessionRuntimeResult,
    create_agent_session_from_services,
    create_agent_session_runtime,
    create_agent_session_services,
)
from .core.settings import (
    AppMode,
    ProjectTrustStore,
    SettingsManager,
    apply_http_proxy_settings,
    has_trust_requiring_project_resources,
    resolve_project_trusted,
)
from .core.tool_selection import resolve_tool_selection
from .core.workspace import (
    MissingSessionCwdError,
    SessionCwdIssue,
    format_missing_session_cwd_prompt,
    get_default_session_dir,
    get_missing_session_cwd_issue,
    get_sessions_dir,
    resolve_default_session_dir,
)
from .env import (
    SEED_OFFLINE,
    SEED_SKIP_VERSION_CHECK,
    offline_mode_enabled,
)
from .modes.interactive.interactive_mode import InteractiveMode
from .modes.print_mode import run_print_mode
from .modes.rpc.rpc_mode import run_rpc_mode
from .utils.paths import is_local_path, normalize_path, resolve_path
from .utils.text import chalk


async def read_piped_stdin() -> str | None:
    if sys.stdin.isatty():
        return None

    data = await asyncio.to_thread(sys.stdin.read)
    return (data or "").strip() or None


def collect_settings_diagnostics(
    settings_manager: SettingsManager,
    context: str,
) -> list[AgentSessionRuntimeDiagnostic]:
    diagnostics: list[AgentSessionRuntimeDiagnostic] = [
        {
            "type": "warning",
            "message": f"({context}, {entry['scope']} settings) {entry['error']}",
        }
        for entry in settings_manager.drain_errors()
    ]
    for message in settings_manager.get_schema_errors():
        diagnostics.append(
            {"type": "warning", "message": f"({context}) settings schema: {message}"}
        )
    return diagnostics


def report_diagnostics(diagnostics: list[AgentSessionRuntimeDiagnostic]) -> None:
    for diagnostic in diagnostics:
        if diagnostic["type"] == "error":
            color = chalk.red
        elif diagnostic["type"] == "warning":
            color = chalk.yellow
        else:
            color = chalk.dim
        prefix = (
            "Error: "
            if diagnostic["type"] == "error"
            else "Warning: "
            if diagnostic["type"] == "warning"
            else ""
        )
        print(color(f"{prefix}{diagnostic['message']}"), file=sys.stderr)


def resolve_app_mode(parsed: Args, stdin_is_tty: bool, stdout_is_tty: bool) -> AppMode:
    if parsed.get("mode") == "rpc":
        return "rpc"
    if parsed.get("mode") == "json":
        return "json"
    if parsed.get("print") or not stdin_is_tty or not stdout_is_tty:
        return "print"
    return "interactive"


def to_print_output_mode(app_mode: AppMode) -> Literal["text", "json"]:
    return "json" if app_mode == "json" else "text"


def is_plain_runtime_metadata_command(parsed: Args) -> bool:
    return (
        not parsed.get("print")
        and parsed.get("mode") is None
        and (
            parsed.get("help") is True
            or parsed.get("list_models") is not None
            or parsed.get("env") is True
        )
    )


async def prepare_initial_message(
    parsed: Args,
    auto_resize_images: bool,
    stdin_content: str | None = None,
) -> InitialMessageResult:
    if len(parsed["fileArgs"]) == 0:
        return build_initial_message({"parsed": parsed, "stdinContent": stdin_content})

    processed = await process_file_arguments(
        parsed["fileArgs"], {"autoResizeImages": auto_resize_images}
    )
    return build_initial_message(
        {
            "parsed": parsed,
            "fileText": processed["text"],
            "fileImages": processed["images"],
            "stdinContent": stdin_content,
        }
    )


class ResolvedSession(TypedDict, total=False):
    """Result from resolving a session argument."""

    type: str  # "path" | "local" | "global" | "not_found"
    path: str
    cwd: str
    arg: str


async def find_local_session_by_exact_id(
    session_id: str,
    cwd: str,
    session_dir: str | None = None,
) -> ResolvedSession | None:
    local_sessions = await list_sessions_for_cwd(
        cwd, session_dir or get_default_session_dir(cwd)
    )
    local_match = next((s for s in local_sessions if s["id"] == session_id), None)
    return {"type": "local", "path": local_match["path"]} if local_match else None


async def resolve_session_path(
    session_arg: str,
    cwd: str,
    session_dir: str | None = None,
) -> ResolvedSession:
    # If it looks like a file path, resolve it before handing it to the session manager.
    if "/" in session_arg or "\\" in session_arg or session_arg.endswith(".jsonl"):
        return {"type": "path", "path": resolve_path(session_arg, cwd)}

    # Try to match as session ID in current project first
    local_sessions = await list_sessions_for_cwd(
        cwd, session_dir or get_default_session_dir(cwd)
    )
    local_match = next(
        (s for s in local_sessions if s["id"] == session_arg), None
    ) or next((s for s in local_sessions if s["id"].startswith(session_arg)), None)

    if local_match:
        return {"type": "local", "path": local_match["path"]}

    # Try global search across all projects
    all_sessions = (
        await SessionManager.list_all(get_sessions_dir())
        if session_dir is None
        else await list_sessions_from_dir(session_dir)
    )
    global_match = next(
        (s for s in all_sessions if s["id"] == session_arg), None
    ) or next((s for s in all_sessions if s["id"].startswith(session_arg)), None)

    if global_match:
        return {
            "type": "global",
            "path": global_match["path"],
            "cwd": global_match["cwd"],
        }

    # Not found anywhere
    return {"type": "not_found", "arg": session_arg}


async def prompt_confirm(message: str) -> bool:
    """Prompt user for yes/no confirmation."""
    prompt = f"{message} [y/N] "
    try:
        answer = await asyncio.to_thread(input, prompt)
    except EOFError:
        return False
    return answer.lower() == "y" or answer.lower() == "yes"


def validate_fork_flags(parsed: Args) -> None:
    if not parsed.get("fork"):
        return

    conflicting_flags = [
        flag
        for flag in [
            "--session" if parsed.get("session") else None,
            "--continue" if parsed.get("continue") else None,
            "--resume" if parsed.get("resume") else None,
            "--no-session" if parsed.get("noSession") else None,
        ]
        if flag is not None
    ]

    if len(conflicting_flags) > 0:
        print(
            chalk.red(
                f"Error: --fork cannot be combined with {', '.join(conflicting_flags)}"
            ),
            file=sys.stderr,
        )
        sys.exit(1)


def validate_session_id_flags(parsed: Args) -> None:
    if parsed.get("sessionId") is None:
        return

    conflicting_flags = [
        flag
        for flag in [
            "--session" if parsed.get("session") else None,
            "--continue" if parsed.get("continue") else None,
            "--resume" if parsed.get("resume") else None,
            "--no-session" if parsed.get("noSession") else None,
        ]
        if flag is not None
    ]

    if len(conflicting_flags) > 0:
        print(
            chalk.red(
                f"Error: --session-id cannot be combined with {', '.join(conflicting_flags)}"
            ),
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        session_id = parsed.get("sessionId")
        if session_id is not None:
            assert_valid_session_id(session_id)
    except Exception as error:  # noqa: BLE001 - mirrors the source's catch
        print(chalk.red(f"Error: {error}"), file=sys.stderr)
        sys.exit(1)


def fork_session_or_exit(
    source_path: str,
    cwd: str,
    session_dir: str | None = None,
    session_id: str | None = None,
) -> SessionManager:
    try:
        options = {"id": session_id} if session_id is not None else None
        return SessionManager.fork_from(
            source_path,
            cwd,
            session_dir or get_default_session_dir(cwd),
            cast("NewSessionOptions | None", options),
        )
    except Exception as error:  # noqa: BLE001 - mirrors the source's catch
        print(chalk.red(f"Error: {error}"), file=sys.stderr)
        sys.exit(1)


def open_session_with_default_dir(
    path: str, cwd: str, session_dir: str | None
) -> SessionManager:
    """打开会话；没有自定义目录时，新会话写到该会话 cwd 的默认目录。"""
    if session_dir is not None:
        return SessionManager.open(path, session_dir)
    return SessionManager.open(
        path,
        None,
        None,
        default_session_dir=resolve_default_session_dir(path, cwd),
    )


async def create_session_manager(
    parsed: Args,
    cwd: str,
    session_dir: str | None,
    settings_manager: SettingsManager,
) -> SessionManager:
    if (
        parsed.get("noSession")
        or parsed.get("help")
        or parsed.get("list_models") is not None
    ):
        return SessionManager.in_memory(cwd)

    if parsed.get("fork"):
        if parsed.get("sessionId"):
            existing_target = await find_local_session_by_exact_id(
                parsed["sessionId"], cwd, session_dir
            )
            if existing_target:
                print(
                    chalk.red(
                        f"Session already exists with id '{parsed['sessionId']}'"
                    ),
                    file=sys.stderr,
                )
                sys.exit(1)

        resolved = await resolve_session_path(parsed["fork"], cwd, session_dir)

        if resolved["type"] in ("path", "local", "global"):
            return fork_session_or_exit(
                resolved["path"], cwd, session_dir, parsed.get("sessionId")
            )

        print(
            chalk.red(f"No session found matching '{resolved['arg']}'"), file=sys.stderr
        )
        sys.exit(1)

    if parsed.get("session"):
        resolved = await resolve_session_path(parsed["session"], cwd, session_dir)

        if resolved["type"] == "path" or resolved["type"] == "local":
            return open_session_with_default_dir(resolved["path"], cwd, session_dir)

        if resolved["type"] == "global":
            print(
                chalk.yellow(f"Session found in different project: {resolved['cwd']}")
            )
            should_fork = await prompt_confirm(
                "Fork this session into current directory?"
            )
            if not should_fork:
                print(chalk.dim("Aborted."))
                sys.exit(0)
            return fork_session_or_exit(resolved["path"], cwd, session_dir)

        print(
            chalk.red(f"No session found matching '{resolved['arg']}'"), file=sys.stderr
        )
        sys.exit(1)

    if parsed.get("resume"):

        def load_current(on_progress=None):
            return list_sessions_for_cwd(
                cwd, session_dir or get_default_session_dir(cwd), on_progress
            )

        def load_all(on_progress=None):
            if session_dir is None:
                return SessionManager.list_all(get_sessions_dir(), on_progress)
            return list_sessions_from_dir(session_dir, on_progress)

        try:
            selected_path = await select_session(
                load_current, load_all, settings_manager
            )
            if not selected_path:
                print(chalk.dim("No session selected"))
                sys.exit(0)
            return open_session_with_default_dir(selected_path, cwd, session_dir)
        finally:
            stop_theme_watcher()

    if parsed.get("continue"):
        return SessionManager.continue_recent(
            cwd, session_dir or get_default_session_dir(cwd)
        )

    if parsed.get("sessionId"):
        existing_session = await find_local_session_by_exact_id(
            parsed["sessionId"], cwd, session_dir
        )
        if existing_session:
            return open_session_with_default_dir(
                cast(str, existing_session.get("path")), cwd, session_dir
            )

    session_id = parsed.get("sessionId")
    return SessionManager.create(
        cwd,
        session_dir or get_default_session_dir(cwd),
        {"id": session_id} if session_id is not None else None,
    )


def build_session_options(
    parsed: Args,
    scoped_models: list[ScopedModel],
    has_existing_session: bool,
    model_registry: ModelRegistry,
    settings_manager: SettingsManager,
) -> dict[str, Any]:
    options: CreateAgentSessionOptions = {}
    diagnostics: list[AgentSessionRuntimeDiagnostic] = []
    cli_thinking_from_model = False

    # Model from CLI
    # - supports --provider <name> --model <pattern>
    # - supports --model <provider>/<pattern>
    if parsed.get("model"):
        resolved = resolve_cli_model(
            {
                "cliProvider": parsed.get("provider"),
                "cliModel": parsed.get("model"),
                "cliThinking": parsed.get("thinking"),
                "modelRegistry": model_registry,
            }
        )
        warning = resolved.get("warning")
        if warning:
            diagnostics.append({"type": "warning", "message": warning})
        error = resolved.get("error")
        if error:
            diagnostics.append({"type": "error", "message": error})
        resolved_model = resolved.get("model")
        if resolved_model:
            options["model"] = cast("Model", resolved_model)
            # Allow "--model <pattern>:<thinking>" as a shorthand.
            # Explicit --thinking still takes precedence (applied later).
            resolved_thinking = resolved.get("thinkingLevel")
            if not parsed.get("thinking") and resolved_thinking:
                options["thinkingLevel"] = resolved_thinking
                cli_thinking_from_model = True

    if not options.get("model") and len(scoped_models) > 0 and not has_existing_session:
        # Check if saved default is in scoped models - use it if so, otherwise first scoped model
        saved_provider = settings_manager.get_default_provider()
        saved_model_id = settings_manager.get_default_model()
        saved_model = (
            model_registry.find(saved_provider, saved_model_id)
            if saved_provider and saved_model_id
            else None
        )
        saved_in_scope = (
            next(
                (
                    sm
                    for sm in scoped_models
                    if saved_model is not None
                    and models_are_equal(cast(Any, sm["model"]), cast(Any, saved_model))
                ),
                None,
            )
            if saved_model
            else None
        )

        if saved_in_scope:
            options["model"] = cast("Model", saved_in_scope["model"])
            # Use thinking level from scoped model config if explicitly set
            saved_thinking = saved_in_scope.get("thinkingLevel")
            if not parsed.get("thinking") and saved_thinking:
                options["thinkingLevel"] = cast("Any", saved_thinking)
        else:
            options["model"] = cast("Model", scoped_models[0]["model"])
            # Use thinking level from first scoped model if explicitly set
            first_scoped_thinking = scoped_models[0].get("thinkingLevel")
            if not parsed.get("thinking") and first_scoped_thinking:
                options["thinkingLevel"] = cast("Any", first_scoped_thinking)

    # Thinking level from CLI (takes precedence over scoped model thinking levels set above)
    if parsed.get("thinking"):
        options["thinkingLevel"] = cast("Any", parsed["thinking"])

    # Scoped models for Ctrl+P cycling
    # Keep thinking level undefined when not explicitly set in the model pattern.
    # Undefined means "inherit current session thinking level" during cycling.
    if len(scoped_models) > 0:
        options["scopedModels"] = [
            {"model": sm["model"], "thinkingLevel": sm.get("thinkingLevel")}
            for sm in scoped_models
        ]

    # API key from CLI - set in authStorage
    # (handled by caller before create_agent_session)

    # Tools
    if parsed.get("noTools"):
        options["noTools"] = "all"
    elif parsed.get("noBuiltinTools"):
        options["noTools"] = "builtin"
    cli_tools = parsed.get("tools")
    settings_tools = settings_manager.get_default_tools()
    if cli_tools:
        try:
            if all(entry.startswith(("+", "-")) for entry in cli_tools):
                options["tools"] = resolve_tool_selection(cli_tools, settings_tools)
            else:
                options["tools"] = list(cli_tools)
        except ValueError as error:
            diagnostics.append({"type": "error", "message": str(error)})
    elif settings_tools is not None:
        try:
            options["tools"] = resolve_tool_selection(settings_tools)
        except ValueError as error:
            diagnostics.append({"type": "error", "message": str(error)})
    if parsed.get("excludeTools"):
        options["excludeTools"] = list(parsed["excludeTools"])

    return {
        "options": options,
        "cliThinkingFromModel": cli_thinking_from_model,
        "diagnostics": diagnostics,
    }


def resolve_cli_paths(cwd: str, paths: list[str] | None) -> list[str] | None:
    if paths is None:
        return None
    return [
        resolve_path(value, cwd) if is_local_path(value) else value for value in paths
    ]


async def prompt_for_missing_session_cwd(
    issue: SessionCwdIssue,
    settings_manager: SettingsManager,
) -> Literal["continue", "fork"] | None:
    result = await show_startup_selector(
        settings_manager,
        format_missing_session_cwd_prompt(issue),
        [
            {"label": "Continue", "value": "continue"},
            {"label": "Fork into this directory", "value": "fork"},
            {"label": "Cancel", "value": None},
        ],
    )
    return result if result in ("continue", "fork") else None


class MainOptions(TypedDict, total=False):
    extensionFactories: list[ExtensionFactory]


# ── 主流程：解析参数 → 解析会话 → 组装 runtime → 进入运行模式 ──
# 详见 docs/（若无）或本文件注释。整体顺序：
#   1. 离线/代理设置
#   2. 一次性命令（package/config）短路退出
#   3. 解析参数、决定 app_mode
#   4. 解析 session_manager（可能指向其他项目）
#   5. 用最终 cwd 创建 SettingsManager / AuthStorage / ResourceLoader
#   6. create_agent_session_runtime 组装 Agent + AgentSession
#   7. 按 app_mode 分发到 interactive / print / rpc
def _print_seed_env_vars() -> None:
    """打印 seed 支持的环境变量及其说明。"""
    env_vars = [
        ("ANTHROPIC_API_KEY", "Anthropic Claude API key"),
        ("ANTHROPIC_OAUTH_TOKEN", "Anthropic OAuth token (alternative to API key)"),
        ("ANT_LING_API_KEY", "Ant Ling API key"),
        ("OPENAI_API_KEY", "OpenAI GPT API key"),
        ("AZURE_OPENAI_API_KEY", "Azure OpenAI API key"),
        (
            "AZURE_OPENAI_BASE_URL",
            "Azure OpenAI/Cognitive Services base URL (e.g. https://{{resource}}.openai.azure.com)",
        ),
        (
            "AZURE_OPENAI_RESOURCE_NAME",
            "Azure OpenAI resource name (alternative to base URL)",
        ),
        ("AZURE_OPENAI_API_VERSION", "Azure OpenAI API version (default: v1)"),
        (
            "AZURE_OPENAI_DEPLOYMENT_NAME_MAP",
            "Azure OpenAI model=deployment map (comma-separated)",
        ),
        ("DEEPSEEK_API_KEY", "DeepSeek API key"),
        ("NVIDIA_API_KEY", "NVIDIA NIM API key"),
        ("GEMINI_API_KEY", "Google Gemini API key"),
        ("GROQ_API_KEY", "Groq API key"),
        ("CEREBRAS_API_KEY", "Cerebras API key"),
        ("XAI_API_KEY", "xAI Grok API key"),
        ("FIREWORKS_API_KEY", "Fireworks API key"),
        ("TOGETHER_API_KEY", "Together AI API key"),
        ("OPENROUTER_API_KEY", "OpenRouter API key"),
        ("AI_GATEWAY_API_KEY", "Vercel AI Gateway API key"),
        ("ZAI_API_KEY", "ZAI Coding Plan API key (Global)"),
        ("ZAI_CODING_CN_API_KEY", "ZAI Coding Plan API key (China)"),
        ("MISTRAL_API_KEY", "Mistral API key"),
        ("MINIMAX_API_KEY", "MiniMax API key"),
        ("MOONSHOT_API_KEY", "Moonshot AI API key"),
        ("OPENCODE_API_KEY", "OpenCode Zen/OpenCode Go API key"),
        ("KIMI_API_KEY", "Kimi For Coding API key"),
        ("CLOUDFLARE_API_KEY", "Cloudflare API token (Workers AI and AI Gateway)"),
        ("CLOUDFLARE_ACCOUNT_ID", "Cloudflare account id (required for both)"),
        (
            "CLOUDFLARE_GATEWAY_ID",
            "Cloudflare AI Gateway slug (required for AI Gateway)",
        ),
        ("XIAOMI_API_KEY", "Xiaomi MiMo API key (api.xiaomimimo.com billing)"),
        (
            "XIAOMI_TOKEN_PLAN_CN_API_KEY",
            "Xiaomi MiMo Token Plan API key (China region)",
        ),
        (
            "XIAOMI_TOKEN_PLAN_AMS_API_KEY",
            "Xiaomi MiMo Token Plan API key (Amsterdam region)",
        ),
        (
            "XIAOMI_TOKEN_PLAN_SGP_API_KEY",
            "Xiaomi MiMo Token Plan API key (Singapore region)",
        ),
        ("AWS_PROFILE", "AWS profile for Amazon Bedrock"),
        ("AWS_ACCESS_KEY_ID", "AWS access key for Amazon Bedrock"),
        ("AWS_SECRET_ACCESS_KEY", "AWS secret key for Amazon Bedrock"),
        ("AWS_BEARER_TOKEN_BEDROCK", "Bedrock API key (bearer token)"),
        ("AWS_REGION", "AWS region for Amazon Bedrock (e.g., us-east-1)"),
        ("SEED_CODING_AGENT_DIR", "Config directory (default: ~/.seed/agent)"),
        (
            "SEED_CODING_AGENT_SESSION_DIR",
            "Session storage directory (overridden by --session-dir)",
        ),
        ("SEED_PACKAGE_DIR", "Override package directory (for Nix/Guix store paths)"),
        ("SEED_OFFLINE", "Disable startup network operations when set to 1/true/yes"),
        (
            "SEED_TELEMETRY",
            "Override install telemetry when set to 1/true/yes or 0/false/no",
        ),
        (
            "SEED_SHARE_VIEWER_URL",
            "Base URL for /share command (default: https://github.com/lalavender/seed/)",
        ),
    ]

    for name, desc in env_vars:
        value = os.environ.get(name)
        suffix = f" = {value}" if value else ""
        print(f"{name.ljust(32)} - {desc}{suffix}")


async def main(args: list[str], options: MainOptions | None = None) -> None:
    options = options or {}
    args, agent_dir_override = extract_agent_dir(args)
    if agent_dir_override:
        set_agent_dir_override(agent_dir_override)
    auth_exit = await run_auth_command(args)
    if auth_exit is not None:
        sys.exit(auth_exit)
    offline_mode = "--offline" in args or offline_mode_enabled()
    if offline_mode:
        os.environ[SEED_OFFLINE] = "1"
        os.environ[SEED_SKIP_VERSION_CHECK] = "1"

    cwd = os.getcwd()
    agent_dir = get_agent_dir()
    bootstrap_settings_manager = SettingsManager.create(
        cwd, agent_dir, {"projectTrusted": False}
    )
    apply_http_proxy_settings(
        bootstrap_settings_manager.get_global_settings().get("httpProxy")
    )

    if await handle_package_command(
        args, {"extensionFactories": options.get("extensionFactories")}
    ):
        exit_code = package_manager_cli.exit_code
        if (
            sys.platform == "win32"
            and exit_code == 0
            and len(args) > 0
            and args[0] == "update"
        ):
            # We normally prefer exit for package commands so bad extensions cannot keep
            # one-shot commands alive. On Windows, Node can assert after fetch() if the
            # process exits during teardown; let successful ``seed update`` drain naturally.
            return
        sys.exit(exit_code)

    if await handle_config_command(
        args, {"extensionFactories": options.get("extensionFactories")}
    ):
        return

    parsed = parse_args(args)
    if len(parsed["diagnostics"]) > 0:
        for diagnostic in parsed["diagnostics"]:
            color = chalk.red if diagnostic["type"] == "error" else chalk.yellow
            prefix = "Error" if diagnostic["type"] == "error" else "Warning"
            print(color(f"{prefix}: {diagnostic['message']}"), file=sys.stderr)
        if any(diagnostic["type"] == "error" for diagnostic in parsed["diagnostics"]):
            sys.exit(1)

    if parsed.get("version"):
        print(VERSION)
        sys.exit(0)

    if parsed.get("env"):
        _print_seed_env_vars()
        sys.exit(0)

    export_path = parsed.get("export")
    if export_path:
        try:
            output_path = parsed["messages"][0] if len(parsed["messages"]) > 0 else None
            result = await export_from_file(export_path, output_path)
        except Exception as error:  # noqa: BLE001 - mirrors the source's catch
            message = str(error) or "Failed to export session"
            print(chalk.red(f"Error: {message}"), file=sys.stderr)
            sys.exit(1)
        print(f"Exported to: {result}")
        sys.exit(0)

    # ── 阶段 3：决定运行模式（interactive / print / rpc） ──
    app_mode = resolve_app_mode(parsed, sys.stdin.isatty(), sys.stdout.isatty())
    should_take_over_stdout = (
        app_mode != "interactive" and not is_plain_runtime_metadata_command(parsed)
    )
    if should_take_over_stdout:
        take_over_stdout()

    if parsed.get("mode") == "rpc" and len(parsed["fileArgs"]) > 0:
        print(
            chalk.red("Error: @file arguments are not supported in RPC mode"),
            file=sys.stderr,
        )
        sys.exit(1)

    validate_fork_flags(parsed)
    validate_session_id_flags(parsed)

    startup_settings_manager = SettingsManager.create(cwd, agent_dir)
    report_diagnostics(
        collect_settings_diagnostics(startup_settings_manager, "startup session lookup")
    )

    # Experimental first-time setup: theme choice and analytics opt-in.
    # Runs before any runtime services are created so the chosen settings apply everywhere.
    if (
        app_mode == "interactive"
        and not parsed.get("help")
        and parsed.get("list_models") is None
        and should_run_first_time_setup()
    ):
        await show_first_time_setup(startup_settings_manager)

    # Decide the final runtime cwd before creating cwd-bound runtime services.
    # --session and --resume may select a session from another project, so project-local
    # settings, resources, provider registrations, and models must be resolved only after
    # the target session cwd is known. The startup-cwd settings manager is used only for
    # sessionDir lookup during session selection.
    env_session_dir = os.environ.get(ENV_SESSION_DIR)
    session_dir_option = parsed.get("sessionDir")
    session_dir = normalize_path(session_dir_option) if session_dir_option else None
    if session_dir is None:
        session_dir = expand_tilde_path(env_session_dir) if env_session_dir else None
    if session_dir is None:
        session_dir = startup_settings_manager.get_session_dir()
    # ── 阶段 4：解析 session_manager（--session/--resume/--fork 等） ──
    # 注意：session 可能指向另一个项目，cwd 之后才最终确定
    session_manager = await create_session_manager(
        parsed, cwd, session_dir, startup_settings_manager
    )
    missing_session_cwd_issue = get_missing_session_cwd_issue(session_manager, cwd)
    if missing_session_cwd_issue:
        if app_mode == "interactive":
            missing_cwd_action = await prompt_for_missing_session_cwd(
                missing_session_cwd_issue, startup_settings_manager
            )
            if missing_cwd_action is None:
                sys.exit(0)
            missing_session_file = cast(
                str, missing_session_cwd_issue.get("sessionFile")
            )
            if missing_cwd_action == "fork":
                session_manager = fork_session_or_exit(
                    missing_session_file, cwd, session_dir
                )
            else:
                session_manager = SessionManager.open(
                    missing_session_file,
                    session_dir,
                    cwd,
                    default_session_dir=(
                        None
                        if session_dir is not None
                        else get_default_session_dir(cwd)
                    ),
                )
        else:
            print(
                chalk.red(str(MissingSessionCwdError(missing_session_cwd_issue))),
                file=sys.stderr,
            )
            sys.exit(1)
    if parsed.get("name") is not None:
        name = parsed["name"].strip()
        if not name:
            print(
                chalk.red("Error: --name requires a non-empty value"), file=sys.stderr
            )
            sys.exit(1)
        session_manager.append_session_info(name)

    trust_store = ProjectTrustStore(agent_dir)
    session_cwd = session_manager.get_cwd()
    auto_trust_on_reload_cwd = (
        session_cwd
        if parsed.get("projectTrustOverride") is None
        and not has_trust_requiring_project_resources(session_cwd)
        else None
    )
    trust_prompt_mode: AppMode = (
        "print"
        if (parsed.get("help") or parsed.get("list_models") is not None)
        else app_mode
    )
    project_trust_by_cwd: dict[str, bool] = {}

    resolved_extension_paths = resolve_cli_paths(cwd, parsed.get("extensions"))
    resolved_skill_paths = resolve_cli_paths(cwd, parsed.get("skills"))
    resolved_prompt_template_paths = resolve_cli_paths(
        cwd, parsed.get("promptTemplates")
    )
    resolved_theme_paths = resolve_cli_paths(cwd, parsed.get("themes"))
    auth_storage = AuthStorage.create()

    # ── 阶段 5：runtime 工厂（每次 cwd 切换或 /new /resume /fork 都复用） ──
    # 先造 cwd 相关服务（SettingsManager/ModelRegistry/AuthStorage/ResourceLoader），
    # 再造 Agent + AgentSession，并装工具钩子与工具注册表。
    async def create_runtime(
        runtime_options: CreateAgentSessionRuntimeOptions,
    ) -> CreateAgentSessionRuntimeResult:
        runtime_cwd = runtime_options["cwd"]
        runtime_agent_dir = runtime_options["agentDir"]
        runtime_session_manager = runtime_options["sessionManager"]
        session_start_event = runtime_options.get("sessionStartEvent")
        project_trust_context = runtime_options.get("projectTrustContext")
        is_initial_runtime = session_start_event is None
        project_trust_diagnostics: list[AgentSessionRuntimeDiagnostic] = []
        cached_project_trust = project_trust_by_cwd.get(runtime_cwd)
        has_trust_requiring_resources = has_trust_requiring_project_resources(
            runtime_cwd
        )
        should_resolve_project_trust = (
            parsed.get("projectTrustOverride") is None
            and cached_project_trust is None
            and has_trust_requiring_resources
        )
        if should_resolve_project_trust:
            project_trusted = False
        elif cached_project_trust is not None:
            project_trusted = cached_project_trust
        elif parsed.get("projectTrustOverride") is not None:
            project_trusted = bool(parsed.get("projectTrustOverride"))
        else:
            project_trusted = (
                not has_trust_requiring_resources
                or trust_store.get(runtime_cwd) is True
            )

        runtime_settings_manager = SettingsManager.create(
            runtime_cwd, runtime_agent_dir, {"projectTrusted": project_trusted}
        )

        resource_loader_reload_options: ResourceLoaderReloadOptions | None = None
        if should_resolve_project_trust:

            async def resolve_project_trust_for_reload(
                reload_options: dict[str, Any],
            ) -> bool:
                trusted = await resolve_project_trusted(
                    {
                        "cwd": runtime_cwd,
                        "trustStore": trust_store,
                        "trustOverride": parsed.get("projectTrustOverride"),
                        "defaultProjectTrust": startup_settings_manager.get_default_project_trust(),
                        "extensionsResult": reload_options.get("extensionsResult"),
                        "projectTrustContext": project_trust_context
                        or create_project_trust_context(
                            {
                                "cwd": runtime_cwd,
                                "mode": trust_prompt_mode
                                if is_initial_runtime
                                else app_mode,
                                "settingsManager": startup_settings_manager,
                                "hasUI": is_initial_runtime
                                and trust_prompt_mode == "interactive",
                            }
                        ),
                        "onExtensionError": lambda message: (
                            project_trust_diagnostics.append(
                                {"type": "warning", "message": message}
                            )
                        ),
                    }
                )
                project_trust_by_cwd[runtime_cwd] = trusted
                return trusted

            resource_loader_reload_options = {
                "resolveProjectTrust": resolve_project_trust_for_reload
            }

        services = await create_agent_session_services(
            {
                "cwd": runtime_cwd,
                "agentDir": runtime_agent_dir,
                "authStorage": auth_storage,
                "settingsManager": runtime_settings_manager,
                "extensionFlagValues": parsed["unknownFlags"],
                "resourceLoaderReloadOptions": resource_loader_reload_options,
                "resourceLoaderOptions": {
                    "additionalExtensionPaths": resolved_extension_paths,
                    "additionalSkillPaths": resolved_skill_paths,
                    "additionalPromptTemplatePaths": resolved_prompt_template_paths,
                    "additionalThemePaths": resolved_theme_paths,
                    "noExtensions": parsed.get("noExtensions"),
                    "noSkills": parsed.get("noSkills"),
                    "noPromptTemplates": parsed.get("noPromptTemplates"),
                    "noThemes": parsed.get("noThemes"),
                    "noContextFiles": parsed.get("noContextFiles"),
                    "systemPrompt": parsed.get("systemPrompt"),
                    "appendSystemPrompt": parsed.get("appendSystemPrompt"),
                    "extensionFactories": options.get("extensionFactories"),
                },
            }
        )
        settings_manager = services["settingsManager"]
        model_registry = services["modelRegistry"]
        resource_loader = services["resourceLoader"]
        extension_diagnostics: list[AgentSessionRuntimeDiagnostic] = [
            {
                # 坏扩展只跳过自身，不阻断会话启动；桌面端依赖这一行为才能在
                # 扩展与宿主版本不匹配时继续列出和附着会话。
                "type": "warning",
                "message": f'Failed to load extension "{error["path"]}": {error["error"]}',
            }
            for error in (resource_loader.get_extensions().get("errors") or [])
        ]
        diagnostics: list[AgentSessionRuntimeDiagnostic] = [
            *project_trust_diagnostics,
            *services.get("diagnostics", []),
            *collect_settings_diagnostics(settings_manager, "runtime creation"),
            *extension_diagnostics,
        ]

        model_patterns = (
            parsed["models"]
            if parsed.get("models") is not None
            else settings_manager.get_enabled_models()
        )
        scoped_models = (
            await resolve_model_scope(model_patterns, model_registry)
            if model_patterns and len(model_patterns) > 0
            else []
        )
        session_options_result = build_session_options(
            parsed,
            scoped_models,
            len(runtime_session_manager.build_session_context()["messages"]) > 0,
            model_registry,
            settings_manager,
        )
        session_options = session_options_result["options"]
        cli_thinking_from_model = session_options_result["cliThinkingFromModel"]
        diagnostics.extend(session_options_result["diagnostics"])

        if parsed.get("apiKey"):
            if not session_options.get("model"):
                diagnostics.append(
                    {
                        "type": "error",
                        "message": "--api-key requires a model to be specified via --model, --provider/--model, or --models",
                    }
                )
            else:
                selected_model = session_options.get("model")
                if selected_model:
                    auth_storage.set_runtime_api_key(
                        cast(Any, selected_model).get("provider") or "",
                        parsed.get("apiKey") or "",
                    )

        created = await create_agent_session_from_services(
            {  # type: ignore[reportArgumentType] - sessionStartEvent 允许省略
                "services": services,
                "sessionManager": runtime_session_manager,
                "sessionStartEvent": session_start_event,  # type: ignore[reportArgumentType]
                "model": session_options.get("model"),
                "thinkingLevel": session_options.get("thinkingLevel"),
                "scopedModels": session_options.get("scopedModels"),
                "tools": session_options.get("tools"),
                "excludeTools": session_options.get("excludeTools"),
                "noTools": session_options.get("noTools"),
                "customTools": session_options.get("customTools"),
            }
        )
        cli_thinking_override = (
            parsed.get("thinking") is not None or cli_thinking_from_model
        )
        if created["session"].model and cli_thinking_override:
            created["session"].setThinkingLevel(created["session"].thinking_level)

        return {**created, "services": services, "diagnostics": diagnostics}

    runtime = await create_agent_session_runtime(
        create_runtime,
        {
            "cwd": session_manager.get_cwd(),
            "agentDir": agent_dir,
            "sessionManager": session_manager,
        },
    )
    services = runtime.services
    session = runtime.session
    model_fallback_message = runtime.model_fallback_message
    settings_manager = services["settingsManager"]
    model_registry = services["modelRegistry"]
    resource_loader = services["resourceLoader"]
    apply_http_proxy_settings(settings_manager.get_global_settings().get("httpProxy"))

    if parsed.get("help"):
        extension_flags = [
            flag
            for extension in (resource_loader.get_extensions().get("extensions") or [])
            for flag in extension["flags"].values()
        ]
        print_help(extension_flags)
        sys.exit(0)

    list_models_option = parsed.get("list_models")
    if list_models_option is not None:
        search_pattern = (
            list_models_option if isinstance(list_models_option, str) else None
        )
        await list_models(model_registry, search_pattern)
        sys.exit(0)

    # Read piped stdin content (if any) - skip for RPC mode which uses stdin for JSON-RPC
    stdin_content: str | None = None
    if app_mode != "rpc":
        stdin_content = await read_piped_stdin()
        if stdin_content is not None and app_mode == "interactive":
            app_mode = "print"

    initial = await prepare_initial_message(
        parsed, settings_manager.get_image_auto_resize(), stdin_content
    )
    initial_message = initial.get("initialMessage")
    initial_images = initial.get("initialImages")
    init_theme(settings_manager.get_theme(), app_mode == "interactive")

    report_diagnostics(runtime.diagnostics)
    if any(diagnostic["type"] == "error" for diagnostic in runtime.diagnostics):
        sys.exit(1)

    if app_mode != "interactive" and session.model is None:
        print(chalk.red(format_no_models_available_message()), file=sys.stderr)
        sys.exit(1)

    # ── 阶段 7：按 app_mode 分发 ──
    if app_mode == "rpc":
        await run_rpc_mode(runtime)
    elif app_mode == "interactive":
        interactive_mode = InteractiveMode(
            runtime,
            {
                "modelFallbackMessage": model_fallback_message,
                "autoTrustOnReloadCwd": auto_trust_on_reload_cwd,
                "initialMessage": initial_message,
                "initialImages": initial_images,
                "initialMessages": parsed["messages"],
                "verbose": parsed.get("verbose"),
            },
        )
        await interactive_mode.run()
    else:
        print_exit_code = await run_print_mode(
            runtime,
            {
                "mode": to_print_output_mode(app_mode),
                "messages": parsed["messages"],
                "initialMessage": initial_message,
                "initialImages": initial_images,
            },
        )
        stop_theme_watcher()
        restore_stdout()
        if print_exit_code != 0:
            sys.exit(print_exit_code)
        return
