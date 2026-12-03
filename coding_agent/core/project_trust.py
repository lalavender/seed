"""Project trust resolution for startup.

``emit_project_trust_event`` is imported lazily from ``core.extensions.runner`` so a
mode that never wires extensions does not pay for the runner import.
"""

from collections.abc import Callable, Mapping
from typing import Any, TypedDict

from ..config import CONFIG_DIR_NAME
from .settings_manager import DefaultProjectTrust
from .trust_manager import (
    ProjectTrustOption,
    ProjectTrustStore,
    get_project_trust_options,
    has_trust_requiring_project_resources,
)

AppMode = str  # "interactive" | "print" | "json" | "rpc"


class ResolveProjectTrustedOptions(TypedDict, total=False):
    cwd: str
    trustStore: ProjectTrustStore
    trustOverride: bool | None
    defaultProjectTrust: DefaultProjectTrust
    extensionsResult: Any  # LoadExtensionsResult
    projectTrustContext: Any  # ProjectTrustContext
    onExtensionError: Callable[[str], None]


def format_project_trust_prompt(cwd: str) -> str:
    return (
        "Trust project folder?\n"
        f"{cwd}\n\n"
        f"This allows seed to load {CONFIG_DIR_NAME} settings and resources, install missing "
        "project packages, and execute project extensions."
    )


def _field(target: Any, name: str, default: Any = None) -> Any:
    """Read a property from an object or a mapping (the port mixes both shapes)."""
    if isinstance(target, Mapping):
        return target.get(name, default)
    return getattr(target, name, default)


async def select_project_trust_option(
    cwd: str,
    ctx: Any,
) -> ProjectTrustOption | None:
    options = get_project_trust_options(cwd, {"includeSessionOnly": True})
    ui = _field(ctx, "ui")
    select = _field(ui, "select")
    selected = await select(
        format_project_trust_prompt(cwd),
        [option.get("label") or "" for option in options],
    )
    return next((option for option in options if option.get("label") == selected), None)


def save_project_trust_prompt_result(
    trust_store: ProjectTrustStore, result: ProjectTrustOption
) -> None:
    updates = result.get("updates")
    if updates:
        trust_store.set_many(updates)


async def resolve_project_trusted(options: ResolveProjectTrustedOptions) -> bool:
    trust_override = options.get("trustOverride")
    if trust_override is not None:
        return trust_override
    if not has_trust_requiring_project_resources(options.get("cwd") or ""):
        return True

    extensions_result = options.get("extensionsResult")
    if extensions_result is not None:
        from .extensions.runner import emit_project_trust_event

        emitted = await emit_project_trust_event(
            extensions_result,
            {"type": "project_trust", "cwd": options["cwd"]},
            options["projectTrustContext"],
        )
        on_extension_error = options.get("onExtensionError")
        for error in emitted["errors"]:
            if on_extension_error is not None:
                on_extension_error(
                    f'Extension "{error["extensionPath"]}" project_trust error: {error["error"]}'
                )
        result = emitted.get("result")
        if result is not None:
            trusted = result["trusted"] == "yes"
            if result.get("remember") is True:
                options["trustStore"].set(options["cwd"], trusted)
            return trusted

    decision = options["trustStore"].get(options["cwd"])
    if decision is not None:
        return decision

    default_project_trust = options.get("defaultProjectTrust") or "ask"
    if default_project_trust == "always":
        return True
    if default_project_trust == "never":
        return False

    if not _field(options["projectTrustContext"], "hasUI"):
        return False

    selected = await select_project_trust_option(
        options["cwd"], options["projectTrustContext"]
    )
    trust_store = options.get("trustStore")
    if selected is not None and trust_store is not None:
        save_project_trust_prompt_result(trust_store, selected)
        return bool(selected.get("trusted"))
    return False
