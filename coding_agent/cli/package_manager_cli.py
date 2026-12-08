"""扩展与自更新命令的 CLI 处理。"""

import os
import shutil
import sys
import traceback
from typing import Literal, Required, TypedDict, cast

from ui.tui import Markdown, MarkdownTheme

from ..app_config import APP_NAME, CONFIG_DIR_NAME, VERSION, get_agent_dir
from ..core.extensions.types import ExtensionFactory
from ..core.package_changelog import (
    package_version,
    read_package_changelog,
)
from ..core.package_manager import (
    ConfiguredPackage,
    DefaultPackageManager,
    ProgressEvent,
)
from ..core.resources import DefaultResourceLoader
from ..core.settings import (
    AppMode,
    ProjectTrustStore,
    SettingsManager,
    has_trust_requiring_project_resources,
    resolve_project_trusted,
)
from ..self_update import (
    SelfUpdateCommand,
    SelfUpdatePlan,
    detect_install_method,
    get_self_update_command,
    get_self_update_plan,
    get_self_update_unavailable_instruction,
    run_self_update,
)
from ..utils.text import chalk
from .config_selector import select_config
from .project_trust import create_project_trust_context

PackageCommand = Literal["install", "remove", "update", "list"]

#: Mirrors ``process.exitCode``: set to 1 when a handled command failed.
exit_code = 0


class UpdateTarget(TypedDict, total=False):
    """``{type: "all"} | {type: "self"} | {type: "extensions"; source?}``."""

    type: str  # "all" | "self" | "extensions"
    source: str


SELF_UPDATE_NOTE_MARKDOWN_THEME = MarkdownTheme(
    heading=lambda text: chalk.bold(chalk.yellow(text)),
    link=lambda text: chalk.cyan(text),
    link_url=lambda text: chalk.dim(text),
    code=lambda text: chalk.yellow(text),
    code_block=lambda text: chalk.dim(text),
    code_block_border=lambda text: chalk.dim(text),
    quote=lambda text: chalk.dim(text),
    quote_border=lambda text: chalk.dim(text),
    hr=lambda text: chalk.dim(text),
    list_bullet=lambda text: chalk.yellow(text),
    bold=lambda text: chalk.bold(text),
    italic=lambda text: chalk.italic(text),
    strikethrough=lambda text: chalk.strikethrough(text),
    underline=lambda text: chalk.underline(text),
)


class PackageCommandOptions(TypedDict, total=False):
    command: PackageCommand
    source: str
    updateTarget: UpdateTarget
    showExtensionsSkippedNote: bool
    local: bool
    force: bool
    projectTrustOverride: bool
    help: bool
    invalidOption: str
    invalidArgument: str
    missingOptionValue: str
    conflictingOptions: str


def _format_stack(error: BaseException) -> str | None:
    """``error.stack`` for a caught exception."""
    if error.__traceback__ is None:
        return None
    text = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    ).rstrip("\n")
    return text or None


def _mark_failure() -> None:
    global exit_code
    exit_code = 1


def report_settings_errors(settings_manager: SettingsManager, context: str) -> None:
    errors = settings_manager.drain_errors()
    for entry in errors:
        scope = entry["scope"]
        error = entry["error"]
        print(
            chalk.yellow(f"Warning ({context}, {scope} settings): {error}"),
            file=sys.stderr,
        )
        stack = _format_stack(error)
        if stack:
            print(chalk.dim(stack), file=sys.stderr)


def get_package_command_usage(command: PackageCommand) -> str:
    if command == "install":
        return f"{APP_NAME} install <source> [-l] [--approve|--no-approve]"
    if command == "remove":
        return f"{APP_NAME} remove <source> [-l] [--approve|--no-approve]"
    if command == "update":
        return (
            f"{APP_NAME} update [source|self|seed] [--self|--extensions|--all] "
            f"[--extension <source>] [--approve|--no-approve] [--force]"
        )
    if command == "list":
        return f"{APP_NAME} list [--approve|--no-approve]"
    return ""


def print_package_command_help(command: PackageCommand) -> None:
    if command == "install":
        print(
            f"""{chalk.bold("Usage:")}
  {get_package_command_usage("install")}

Install a package and add it to settings.

Options:
  -l, --local       Install project-locally ({CONFIG_DIR_NAME}/settings.json)
  -a, --approve     Trust project-local files for this command
  -na, --no-approve Ignore project-local files for this command

Examples:
  {APP_NAME} install npm:@foo/bar
  {APP_NAME} install git:github.com/user/repo
  {APP_NAME} install git:git@github.com:user/repo
  {APP_NAME} install https://github.com/user/repo
  {APP_NAME} install ssh://git@github.com/user/repo
  {APP_NAME} install ./local/path
"""
        )
        return

    if command == "remove":
        print(
            f"""{chalk.bold("Usage:")}
  {get_package_command_usage("remove")}

Remove a package and its source from settings.
Alias: {APP_NAME} uninstall <source> [-l]

Options:
  -l, --local       Remove from project settings ({CONFIG_DIR_NAME}/settings.json)
  -a, --approve     Trust project-local files for this command
  -na, --no-approve Ignore project-local files for this command

Examples:
  {APP_NAME} remove npm:@foo/bar
  {APP_NAME} uninstall npm:@foo/bar
"""
        )
        return

    if command == "update":
        print(
            f"""{chalk.bold("Usage:")}
  {get_package_command_usage("update")}

Update seed and installed packages.

Options:
  --self                  Update seed only (default when no target is given)
  --extensions            Update installed packages only
  --all                   Update seed and installed packages
  --extension <source>    Update one package only
  -a, --approve           Trust project-local files for this command
  -na, --no-approve       Ignore project-local files for this command
  --force                 Reinstall seed even if the current version is latest

Short forms:
  {APP_NAME} update                Update seed only
  {APP_NAME} update --all          Update seed and all extensions
  {APP_NAME} update <source>       Update one package
  {APP_NAME} update seed             Update seed only (self works as alias to seed)
"""
        )
        return

    if command == "list":
        print(
            f"""{chalk.bold("Usage:")}
  {get_package_command_usage("list")}

List installed packages from user and project settings.

Options:
  -a, --approve      Trust project-local files for this command
  -na, --no-approve  Ignore project-local files for this command
"""
        )
        return


def parse_package_command(args: list[str]) -> PackageCommandOptions | None:
    raw_command = args[0] if len(args) > 0 else None
    rest = args[1:]
    command: PackageCommand | None = None
    if raw_command == "uninstall":
        command = "remove"
    elif raw_command in ("install", "remove", "update", "list"):
        command = raw_command
    if not command:
        return None

    local = False
    force = False
    project_trust_override: bool | None = None
    help = False
    invalid_option: str | None = None
    invalid_argument: str | None = None
    missing_option_value: str | None = None
    conflicting_options: str | None = None
    source: str | None = None
    self_flag = False
    extensions_flag = False
    all_flag = False
    extension_flag_source: str | None = None

    index = 0
    while index < len(rest):
        arg = rest[index]
        if arg == "-h" or arg == "--help":
            help = True
            index += 1
            continue

        if arg == "-l" or arg == "--local":
            if command == "install" or command == "remove":
                local = True
            else:
                invalid_option = invalid_option if invalid_option is not None else arg
            index += 1
            continue

        if arg == "--self":
            if command == "update":
                self_flag = True
            else:
                invalid_option = invalid_option if invalid_option is not None else arg
            index += 1
            continue

        if arg == "--extensions":
            if command == "update":
                extensions_flag = True
            else:
                invalid_option = invalid_option if invalid_option is not None else arg
            index += 1
            continue

        if arg == "--all":
            if command == "update":
                all_flag = True
            else:
                invalid_option = invalid_option if invalid_option is not None else arg
            index += 1
            continue

        if arg == "--approve" or arg == "-a":
            project_trust_override = True
            index += 1
            continue

        if arg == "--no-approve" or arg == "-na":
            project_trust_override = False
            index += 1
            continue

        if arg == "--force":
            if command == "update":
                force = True
            else:
                invalid_option = invalid_option if invalid_option is not None else arg
            index += 1
            continue

        if arg == "--extension":
            if command != "update":
                invalid_option = invalid_option if invalid_option is not None else arg
                index += 1
                continue

            value = rest[index + 1] if index + 1 < len(rest) else None
            if not value or value.startswith("-"):
                missing_option_value = (
                    missing_option_value if missing_option_value is not None else arg
                )
                index += 1
                continue
            if extension_flag_source:
                conflicting_options = (
                    conflicting_options
                    if conflicting_options is not None
                    else "--extension can only be provided once"
                )
            else:
                extension_flag_source = value
            index += 2
            continue

        if arg.startswith("-"):
            invalid_option = invalid_option if invalid_option is not None else arg
            index += 1
            continue

        if not source:
            source = arg
        else:
            invalid_argument = invalid_argument if invalid_argument is not None else arg
        index += 1

    update_target: UpdateTarget | None = None
    show_extensions_skipped_note = False
    if command == "update":
        if all_flag and (self_flag or extensions_flag or extension_flag_source):
            conflicting_options = (
                conflicting_options
                if conflicting_options is not None
                else "--all cannot be combined with --self, --extensions, or --extension"
            )
        if all_flag and source:
            conflicting_options = (
                conflicting_options
                if conflicting_options is not None
                else "--all cannot be combined with a positional source"
            )

        if extension_flag_source:
            if self_flag or extensions_flag or all_flag:
                conflicting_options = (
                    conflicting_options
                    if conflicting_options is not None
                    else "--extension cannot be combined with --self, --extensions, or --all"
                )
            if source:
                conflicting_options = (
                    conflicting_options
                    if conflicting_options is not None
                    else "--extension cannot be combined with a positional source"
                )
            update_target = {"type": "extensions", "source": extension_flag_source}
        elif source:
            source_is_self = source == "self" or source == "seed"
            if source_is_self:
                update_target = {"type": "all"} if extensions_flag else {"type": "self"}
            else:
                if extensions_flag or self_flag or all_flag:
                    conflicting_options = (
                        conflicting_options
                        if conflicting_options is not None
                        else "positional update targets cannot be combined with --self, --extensions, or --all"
                    )
                update_target = {"type": "extensions", "source": source}
        elif all_flag or self_flag and extensions_flag:
            update_target = {"type": "all"}
        elif self_flag:
            update_target = {"type": "self"}
        elif extensions_flag:
            update_target = {"type": "extensions"}
        else:
            update_target = {"type": "self"}
            show_extensions_skipped_note = True

    result: PackageCommandOptions = {
        "command": command,
        "showExtensionsSkippedNote": show_extensions_skipped_note,
        "local": local,
        "force": force,
        "help": help,
    }
    if source is not None:
        result["source"] = source
    if update_target is not None:
        result["updateTarget"] = update_target
    if project_trust_override is not None:
        result["projectTrustOverride"] = project_trust_override
    if invalid_option is not None:
        result["invalidOption"] = invalid_option
    if invalid_argument is not None:
        result["invalidArgument"] = invalid_argument
    if missing_option_value is not None:
        result["missingOptionValue"] = missing_option_value
    if conflicting_options is not None:
        result["conflictingOptions"] = conflicting_options
    return result


def update_target_includes_self(target: UpdateTarget) -> bool:
    return target["type"] == "all" or target["type"] == "self"


def update_target_includes_extensions(target: UpdateTarget) -> bool:
    return target["type"] == "all" or target["type"] == "extensions"


def print_self_update_unavailable(install_method: str, plan: SelfUpdatePlan) -> None:
    print(f"error: {APP_NAME} cannot self-update this installation.", file=sys.stderr)
    print(
        get_self_update_unavailable_instruction(install_method, plan),
        file=sys.stderr,
    )

    entrypoint = sys.argv[0] if sys.argv else None
    if entrypoint:
        print(file=sys.stderr)
        print(f"Location of seed executable: {entrypoint}", file=sys.stderr)


def print_self_update_fallback(command: SelfUpdateCommand) -> None:
    print(
        chalk.dim(
            f"If this keeps failing, run this command yourself: {command['display']}"
        ),
        file=sys.stderr,
    )


def print_self_update_note(note: str) -> None:
    trimmed_note = note.strip()
    if not trimmed_note:
        return

    print()
    print(chalk.bold(chalk.yellow("Update note")))
    try:
        width = max(20, shutil.get_terminal_size((80, 24)).columns)
        rendered_lines = [
            line.rstrip()
            for line in Markdown(
                trimmed_note, 0, 0, SELF_UPDATE_NOTE_MARKDOWN_THEME
            ).render(width)
        ]
        print("\n".join(rendered_lines))
    except Exception:  # noqa: BLE001 - mirrors the source's catch
        print(trimmed_note)
    print()


def parse_project_trust_override(args: list[str]) -> bool | None:
    trust_override: bool | None = None
    for arg in args:
        if arg == "--approve" or arg == "-a":
            trust_override = True
        elif arg == "--no-approve" or arg == "-na":
            trust_override = False
    return trust_override


class PackageCommandRuntimeOptions(TypedDict, total=False):
    extensionFactories: list[ExtensionFactory] | None


class CommandSettingsResult(TypedDict):
    settingsManager: SettingsManager
    projectTrustWarnings: list[str]


def get_command_app_mode() -> AppMode:
    return "interactive" if sys.stdin.isatty() and sys.stdout.isatty() else "print"


def report_project_trust_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        print(chalk.yellow(f"Warning: {warning}"), file=sys.stderr)


class CreateCommandSettingsManagerOptions(TypedDict, total=False):
    cwd: Required[str]
    agentDir: Required[str]
    projectTrustOverride: bool | None
    useSavedProjectTrustOnly: bool
    extensionFactories: list[ExtensionFactory] | None


async def create_command_settings_manager(
    options: CreateCommandSettingsManagerOptions,
) -> CommandSettingsResult:
    settings_manager = SettingsManager.create(
        options["cwd"], options["agentDir"], {"projectTrusted": False}
    )
    project_trust_warnings: list[str] = []
    trust_store = ProjectTrustStore(options["agentDir"])
    if options.get("useSavedProjectTrustOnly"):
        saved_project_trusted = trust_store.get(options["cwd"]) is True
        override = options.get("projectTrustOverride")
        settings_manager.set_project_trusted(
            saved_project_trusted if override is None else override
        )
        return {
            "settingsManager": settings_manager,
            "projectTrustWarnings": project_trust_warnings,
        }

    app_mode = get_command_app_mode()
    extensions_result = None
    if options.get(
        "projectTrustOverride"
    ) is None and has_trust_requiring_project_resources(options["cwd"]):
        extensions_result = await DefaultResourceLoader(
            {
                "cwd": options["cwd"],
                "agentDir": options["agentDir"],
                "settingsManager": settings_manager,
                "extensionFactories": options.get("extensionFactories"),
            }
        ).load_project_trust_extensions()
    for error in (
        (extensions_result.get("errors") or []) if extensions_result is not None else []
    ):
        project_trust_warnings.append(
            f'Failed to load extension "{error["path"]}": {error["error"]}'
        )

    project_trusted = await resolve_project_trusted(
        {
            "cwd": options["cwd"],
            "trustStore": trust_store,
            "trustOverride": options.get("projectTrustOverride"),
            "defaultProjectTrust": settings_manager.get_default_project_trust(),
            "extensionsResult": extensions_result,
            "projectTrustContext": create_project_trust_context(
                {
                    "cwd": options["cwd"],
                    "mode": app_mode,
                    "settingsManager": settings_manager,
                    "hasUI": app_mode == "interactive",
                }
            ),
            "onExtensionError": project_trust_warnings.append,
        }
    )
    settings_manager.set_project_trusted(project_trusted)
    return {
        "settingsManager": settings_manager,
        "projectTrustWarnings": project_trust_warnings,
    }


async def handle_config_command(
    args: list[str],
    runtime_options: PackageCommandRuntimeOptions | None = None,
) -> bool:
    if len(args) == 0 or args[0] != "config":
        return False

    runtime_options = runtime_options or {}
    cwd = os.getcwd()
    agent_dir = get_agent_dir()
    command_settings = await create_command_settings_manager(
        {
            "cwd": cwd,
            "agentDir": agent_dir,
            "projectTrustOverride": parse_project_trust_override(args),
            "extensionFactories": runtime_options.get("extensionFactories"),
        }
    )
    settings_manager = command_settings["settingsManager"]
    report_project_trust_warnings(command_settings["projectTrustWarnings"])
    report_settings_errors(settings_manager, "config command")
    package_manager = DefaultPackageManager(
        {"cwd": cwd, "agentDir": agent_dir, "settingsManager": settings_manager}
    )
    resolved_paths = await package_manager.resolve()

    await select_config(
        {
            "resolvedPaths": resolved_paths,
            "settingsManager": settings_manager,
            "cwd": cwd,
            "agentDir": agent_dir,
        }
    )

    sys.exit(0)


async def handle_package_command(
    args: list[str],
    runtime_options: PackageCommandRuntimeOptions | None = None,
) -> bool:
    runtime_options = runtime_options or {}
    options = parse_package_command(args)
    if options is None:
        return False

    command = options["command"]

    if options.get("help"):
        print_package_command_help(command)
        return True

    if options.get("invalidOption"):
        print(
            chalk.red(f'Unknown option {options["invalidOption"]} for "{command}".'),
            file=sys.stderr,
        )
        print(
            chalk.dim(
                f'Use "{APP_NAME} --help" or "{get_package_command_usage(command)}".'
            ),
            file=sys.stderr,
        )
        _mark_failure()
        return True

    if options.get("missingOptionValue"):
        print(
            chalk.red(f"Missing value for {options['missingOptionValue']}."),
            file=sys.stderr,
        )
        print(
            chalk.dim(f"Usage: {get_package_command_usage(command)}"), file=sys.stderr
        )
        _mark_failure()
        return True

    if options.get("invalidArgument"):
        print(
            chalk.red(f"Unexpected argument {options['invalidArgument']}."),
            file=sys.stderr,
        )
        print(
            chalk.dim(f"Usage: {get_package_command_usage(command)}"), file=sys.stderr
        )
        _mark_failure()
        return True

    if options.get("conflictingOptions"):
        print(chalk.red(options["conflictingOptions"]), file=sys.stderr)
        print(
            chalk.dim(f"Usage: {get_package_command_usage(command)}"), file=sys.stderr
        )
        _mark_failure()
        return True

    source = options.get("source")
    if (command == "install" or command == "remove") and not source:
        print(chalk.red(f"Missing {command} source."), file=sys.stderr)
        print(
            chalk.dim(f"Usage: {get_package_command_usage(command)}"), file=sys.stderr
        )
        _mark_failure()
        return True

    cwd = os.getcwd()
    agent_dir = get_agent_dir()
    writes_project_package_config = (
        command == "install" or command == "remove"
    ) and bool(options.get("local"))
    command_settings = await create_command_settings_manager(
        {
            "cwd": cwd,
            "agentDir": agent_dir,
            "projectTrustOverride": options.get("projectTrustOverride"),
            "useSavedProjectTrustOnly": command == "update",
            "extensionFactories": runtime_options.get("extensionFactories"),
        }
    )
    settings_manager = command_settings["settingsManager"]
    report_project_trust_warnings(command_settings["projectTrustWarnings"])
    if not settings_manager.is_project_trusted() and writes_project_package_config:
        print(
            chalk.red(
                "Project is not trusted. Use --approve to modify local package config."
            ),
            file=sys.stderr,
        )
        _mark_failure()
        return True
    report_settings_errors(settings_manager, "package command")

    package_manager = DefaultPackageManager(
        {"cwd": cwd, "agentDir": agent_dir, "settingsManager": settings_manager}
    )

    def on_progress(event: ProgressEvent) -> None:
        if event.get("type") == "start":
            sys.stdout.write(chalk.dim(f"{event.get('message')}\n"))

    package_manager.set_progress_callback(on_progress)

    try:
        if command == "install":
            await package_manager.install_and_persist(
                cast("str", source), {"local": options.get("local")}
            )
            print(chalk.green(f"Installed {source}"))
            return True

        if command == "remove":
            removed = await package_manager.remove_and_persist(
                cast("str", source), {"local": options.get("local")}
            )
            if not removed:
                print(
                    chalk.red(f"No matching package found for {source}"),
                    file=sys.stderr,
                )
                _mark_failure()
                return True
            print(chalk.green(f"Removed {source}"))
            return True

        if command == "list":
            configured_packages = package_manager.list_configured_packages()
            user_packages = [
                pkg for pkg in configured_packages if pkg.get("scope") == "user"
            ]
            project_packages = [
                pkg for pkg in configured_packages if pkg.get("scope") == "project"
            ]

            if len(configured_packages) == 0:
                print(chalk.dim("No packages installed."))
                return True

            def format_package(pkg: ConfiguredPackage) -> None:
                source = pkg.get("source") or ""
                display = f"{source} (filtered)" if pkg.get("filtered") else source
                print(f"  {display}")
                installed_path = pkg.get("installedPath")
                if installed_path:
                    print(chalk.dim(f"    {installed_path}"))

            if len(user_packages) > 0:
                print(chalk.bold("User packages:"))
                for pkg in user_packages:
                    format_package(pkg)

            if len(project_packages) > 0:
                if len(user_packages) > 0:
                    print()
                print(chalk.bold("Project packages:"))
                for pkg in project_packages:
                    format_package(pkg)

            return True

        if command == "update":
            target = options.get("updateTarget") or {"type": "self"}
            if options.get("showExtensionsSkippedNote"):
                print(
                    chalk.dim(
                        f"Extensions are skipped. Run {APP_NAME} update --extensions to update extensions."
                    )
                )
            if update_target_includes_extensions(target):
                update_source = (
                    target.get("source") if target["type"] == "extensions" else None
                )
                versions_before = {
                    pkg["source"]: package_version(pkg["installedPath"] or "")
                    for pkg in package_manager.list_configured_packages()
                }
                await package_manager.update(update_source)
                for pkg in package_manager.list_configured_packages():
                    installed_path = pkg.get("installedPath")
                    if not installed_path:
                        continue
                    before = versions_before.get(pkg["source"])
                    after = package_version(installed_path)
                    if not before or not after or before == after:
                        continue
                    for entry in read_package_changelog(installed_path, before):
                        print(chalk.bold(f"{pkg['source']} {entry['version']}"))
                        if entry["content"]:
                            print(entry["content"])
                if update_source:
                    print(chalk.green(f"Updated {update_source}"))
                else:
                    print(chalk.green("Updated packages"))
            if update_target_includes_self(target):
                install_method = detect_install_method()
                if install_method == "desktop":
                    print_self_update_unavailable(
                        install_method,
                        {"version": VERSION, "tag": f"v{VERSION}", "shouldRun": True},
                    )
                    _mark_failure()
                    return True
                self_update_plan = await get_self_update_plan(
                    options.get("force", False)
                )
                if not self_update_plan["shouldRun"]:
                    print(chalk.green(f"{APP_NAME} is already up to date (v{VERSION})"))
                    return True
                self_update_command = get_self_update_command(
                    install_method, self_update_plan
                )
                if self_update_command is None:
                    print_self_update_unavailable(install_method, self_update_plan)
                    _mark_failure()
                    return True
                note = self_update_plan.get("note")
                if note:
                    print_self_update_note(note)
                try:
                    print(
                        chalk.dim(
                            f"Updating {APP_NAME} with {self_update_command.get('display') or ''}..."
                        )
                    )
                    await run_self_update(self_update_command)
                except Exception as error:  # noqa: BLE001 - mirrors the source's catch
                    message = str(error) or "Unknown package command error"
                    print(chalk.red(f"Error: {message}"), file=sys.stderr)
                    print_self_update_fallback(self_update_command)
                    _mark_failure()
                    return True
                print(
                    chalk.green(
                        f"Updated {APP_NAME} from {VERSION} to {self_update_plan['version']}"
                    )
                )
                print(
                    chalk.dim("Restart seed to use the new version."),
                    file=sys.stderr,
                )
            return True
    except Exception as error:  # noqa: BLE001 - mirrors the source's catch
        message = str(error) or "Unknown package command error"
        print(chalk.red(f"Error: {message}"), file=sys.stderr)
        _mark_failure()
        return True

    return True
