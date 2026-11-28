"""App keybindings on top of the TUI ones."""

import json
import os
import sys
from typing import Any, TypedDict

from ui.tui import (
    TUI_KEYBINDINGS,
    Keybinding,  # noqa: F401 - 为兼容保留的重新导出
    KeybindingDefinition,
    KeybindingsConfig,
)
from ui.tui import (
    KeybindingsManager as TuiKeybindingsManager,
)

from ..config import get_agent_dir


class AppKeybindings(TypedDict):
    """The app-specific keybinding ids added on top of ``TUI_KEYBINDINGS``."""

    app_interrupt: bool
    app_clear: bool
    app_exit: bool
    app_suspend: bool
    app_thinking_cycle: bool
    app_model_cycleForward: bool
    app_model_cycleBackward: bool
    app_model_select: bool
    app_tools_expand: bool
    app_thinking_toggle: bool
    app_session_toggleNamedFilter: bool
    app_editor_external: bool
    app_message_followUp: bool
    app_message_dequeue: bool
    app_clipboard_pasteImage: bool
    app_session_new: bool
    app_session_tree: bool
    app_session_fork: bool
    app_session_resume: bool
    app_tree_foldOrUp: bool
    app_tree_unfoldOrDown: bool
    app_tree_editLabel: bool
    app_tree_toggleLabelTimestamp: bool
    app_session_togglePath: bool
    app_session_toggleSort: bool
    app_session_rename: bool
    app_session_delete: bool
    app_session_deleteNoninvasive: bool
    app_models_save: bool
    app_models_enableAll: bool
    app_models_clearAll: bool
    app_models_toggleProvider: bool
    app_models_reorderUp: bool
    app_models_reorderDown: bool
    app_tree_filter_default: bool
    app_tree_filter_noTools: bool
    app_tree_filter_userOnly: bool
    app_tree_filter_labeledOnly: bool
    app_tree_filter_all: bool
    app_tree_filter_cycleForward: bool
    app_tree_filter_cycleBackward: bool


AppKeybinding = str  # ``keyof AppKeybindings``

KEYBINDINGS: dict[str, KeybindingDefinition] = {
    **TUI_KEYBINDINGS,
    "app.interrupt": KeybindingDefinition("escape", "Cancel or abort"),
    "app.clear": KeybindingDefinition("ctrl+c", "Clear editor"),
    "app.exit": KeybindingDefinition("ctrl+d", "Exit when editor is empty"),
    "app.suspend": KeybindingDefinition(
        [] if sys.platform == "win32" else "ctrl+z",
        "Suspend to background",
    ),
    "app.thinking.cycle": KeybindingDefinition("shift+tab", "Cycle thinking level"),
    "app.model.cycleForward": KeybindingDefinition("ctrl+p", "Cycle to next model"),
    "app.model.cycleBackward": KeybindingDefinition(
        "shift+ctrl+p", "Cycle to previous model"
    ),
    "app.model.select": KeybindingDefinition("ctrl+l", "Open model selector"),
    "app.tools.expand": KeybindingDefinition("ctrl+o", "Toggle tool output"),
    "app.thinking.toggle": KeybindingDefinition("ctrl+t", "Toggle thinking blocks"),
    "app.session.toggleNamedFilter": KeybindingDefinition(
        "ctrl+n", "Toggle named session filter"
    ),
    "app.editor.external": KeybindingDefinition("ctrl+g", "Open external editor"),
    "app.message.followUp": KeybindingDefinition(
        "alt+enter", "Queue follow-up message"
    ),
    "app.message.dequeue": KeybindingDefinition("alt+up", "Restore queued messages"),
    "app.clipboard.pasteImage": KeybindingDefinition(
        "alt+v" if sys.platform == "win32" else "ctrl+v",
        "Paste image from clipboard",
    ),
    "app.session.new": KeybindingDefinition([], "Start a new session"),
    "app.session.tree": KeybindingDefinition([], "Open session tree"),
    "app.session.fork": KeybindingDefinition([], "Fork current session"),
    "app.session.resume": KeybindingDefinition([], "Resume a session"),
    "app.tree.foldOrUp": KeybindingDefinition(
        ["ctrl+left", "alt+left"], "Fold tree branch or move up"
    ),
    "app.tree.unfoldOrDown": KeybindingDefinition(
        ["ctrl+right", "alt+right"], "Unfold tree branch or move down"
    ),
    "app.tree.editLabel": KeybindingDefinition("shift+l", "Edit tree label"),
    "app.tree.toggleLabelTimestamp": KeybindingDefinition(
        "shift+t", "Toggle tree label timestamps"
    ),
    "app.session.togglePath": KeybindingDefinition(
        "ctrl+p", "Toggle session path display"
    ),
    "app.session.toggleSort": KeybindingDefinition(
        "ctrl+s", "Toggle session sort mode"
    ),
    "app.session.rename": KeybindingDefinition("ctrl+r", "Rename session"),
    "app.session.delete": KeybindingDefinition("ctrl+d", "Delete session"),
    "app.session.deleteNoninvasive": KeybindingDefinition(
        "ctrl+backspace", "Delete session when query is empty"
    ),
    "app.models.save": KeybindingDefinition("ctrl+s", "Save model selection"),
    "app.models.enableAll": KeybindingDefinition("ctrl+a", "Enable all models"),
    "app.models.clearAll": KeybindingDefinition("ctrl+x", "Clear all models"),
    "app.models.toggleProvider": KeybindingDefinition(
        "ctrl+p", "Toggle all models for provider"
    ),
    "app.models.reorderUp": KeybindingDefinition("alt+up", "Move model up in order"),
    "app.models.reorderDown": KeybindingDefinition(
        "alt+down", "Move model down in order"
    ),
    "app.tree.filter.default": KeybindingDefinition(
        "ctrl+d", "Tree filter: default view"
    ),
    "app.tree.filter.noTools": KeybindingDefinition(
        "ctrl+t", "Tree filter: hide tool results"
    ),
    "app.tree.filter.userOnly": KeybindingDefinition(
        "ctrl+u", "Tree filter: user messages only"
    ),
    "app.tree.filter.labeledOnly": KeybindingDefinition(
        "ctrl+l", "Tree filter: labeled entries only"
    ),
    "app.tree.filter.all": KeybindingDefinition(
        "ctrl+a", "Tree filter: show all entries"
    ),
    "app.tree.filter.cycleForward": KeybindingDefinition(
        "ctrl+o", "Tree filter: cycle forward"
    ),
    "app.tree.filter.cycleBackward": KeybindingDefinition(
        "shift+ctrl+o", "Tree filter: cycle backward"
    ),
}

KEYBINDING_NAME_MIGRATIONS: dict[str, str] = {
    "cursorUp": "tui.editor.cursorUp",
    "cursorDown": "tui.editor.cursorDown",
    "cursorLeft": "tui.editor.cursorLeft",
    "cursorRight": "tui.editor.cursorRight",
    "cursorWordLeft": "tui.editor.cursorWordLeft",
    "cursorWordRight": "tui.editor.cursorWordRight",
    "cursorLineStart": "tui.editor.cursorLineStart",
    "cursorLineEnd": "tui.editor.cursorLineEnd",
    "jumpForward": "tui.editor.jumpForward",
    "jumpBackward": "tui.editor.jumpBackward",
    "pageUp": "tui.editor.pageUp",
    "pageDown": "tui.editor.pageDown",
    "deleteCharBackward": "tui.editor.deleteCharBackward",
    "deleteCharForward": "tui.editor.deleteCharForward",
    "deleteWordBackward": "tui.editor.deleteWordBackward",
    "deleteWordForward": "tui.editor.deleteWordForward",
    "deleteToLineStart": "tui.editor.deleteToLineStart",
    "deleteToLineEnd": "tui.editor.deleteToLineEnd",
    "yank": "tui.editor.yank",
    "yankPop": "tui.editor.yankPop",
    "undo": "tui.editor.undo",
    "newLine": "tui.input.newLine",
    "submit": "tui.input.submit",
    "tab": "tui.input.tab",
    "copy": "tui.input.copy",
    "selectUp": "tui.select.up",
    "selectDown": "tui.select.down",
    "selectPageUp": "tui.select.pageUp",
    "selectPageDown": "tui.select.pageDown",
    "selectConfirm": "tui.select.confirm",
    "selectCancel": "tui.select.cancel",
    "interrupt": "app.interrupt",
    "clear": "app.clear",
    "exit": "app.exit",
    "suspend": "app.suspend",
    "cycleThinkingLevel": "app.thinking.cycle",
    "cycleModelForward": "app.model.cycleForward",
    "cycleModelBackward": "app.model.cycleBackward",
    "selectModel": "app.model.select",
    "expandTools": "app.tools.expand",
    "toggleThinking": "app.thinking.toggle",
    "toggleSessionNamedFilter": "app.session.toggleNamedFilter",
    "externalEditor": "app.editor.external",
    "followUp": "app.message.followUp",
    "dequeue": "app.message.dequeue",
    "pasteImage": "app.clipboard.pasteImage",
    "newSession": "app.session.new",
    "tree": "app.session.tree",
    "fork": "app.session.fork",
    "resume": "app.session.resume",
    "treeFoldOrUp": "app.tree.foldOrUp",
    "treeUnfoldOrDown": "app.tree.unfoldOrDown",
    "treeEditLabel": "app.tree.editLabel",
    "treeToggleLabelTimestamp": "app.tree.toggleLabelTimestamp",
    "toggleSessionPath": "app.session.togglePath",
    "toggleSessionSort": "app.session.toggleSort",
    "renameSession": "app.session.rename",
    "deleteSession": "app.session.delete",
    "deleteSessionNoninvasive": "app.session.deleteNoninvasive",
}


def is_record(value: object) -> bool:
    return isinstance(value, dict)


def is_legacy_keybinding_name(key: str) -> bool:
    return key in KEYBINDING_NAME_MIGRATIONS


def to_keybindings_config(value: object) -> KeybindingsConfig:
    if not is_record(value):
        return {}

    config: KeybindingsConfig = {}
    for key, binding in value.items():  # type: ignore[union-attr]
        if isinstance(binding, str):
            config[key] = binding
            continue
        if isinstance(binding, list) and all(
            isinstance(entry, str) for entry in binding
        ):
            config[key] = list(binding)
    return config


def migrate_keybindings_config(raw_config: dict[str, Any]) -> dict[str, Any]:
    config: dict[str, Any] = {}
    migrated = False

    for key, value in raw_config.items():
        next_key = (
            KEYBINDING_NAME_MIGRATIONS[key] if is_legacy_keybinding_name(key) else key
        )
        if next_key != key:
            migrated = True
        if key != next_key and next_key in raw_config:
            migrated = True
            continue
        config[next_key] = value

    return {"config": order_keybindings_config(config), "migrated": migrated}


def order_keybindings_config(config: dict[str, Any]) -> dict[str, Any]:
    ordered: dict[str, Any] = {}
    for keybinding in KEYBINDINGS:
        if keybinding in config:
            ordered[keybinding] = config[keybinding]

    extras = sorted(key for key in config if key not in ordered)
    for key in extras:
        ordered[key] = config[key]

    return ordered


def load_raw_config(path: str) -> dict[str, Any] | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as file:
            parsed = json.load(file)
        return parsed if is_record(parsed) else None
    except OSError, ValueError:
        return None


class KeybindingsManager(TuiKeybindingsManager):
    """App keybindings manager with file-backed user bindings."""

    def __init__(
        self,
        user_bindings: KeybindingsConfig | None = None,
        config_path: str | None = None,
    ) -> None:
        super().__init__(KEYBINDINGS, user_bindings or {})
        self._configPath = config_path

    @staticmethod
    def create(agent_dir: str | None = None) -> KeybindingsManager:
        agent_dir = agent_dir if agent_dir is not None else get_agent_dir()
        config_path = os.path.join(agent_dir, "keybindings.json")
        user_bindings = KeybindingsManager._load_from_file(config_path)
        return KeybindingsManager(user_bindings, config_path)

    def reload(self) -> None:
        if not self._configPath:
            return
        self.set_user_bindings(KeybindingsManager._load_from_file(self._configPath))

    def get_effective_config(self) -> KeybindingsConfig:
        return self.get_resolved_bindings()

    @staticmethod
    def _load_from_file(path: str) -> KeybindingsConfig:
        raw_config = load_raw_config(path)
        if not raw_config:
            return {}
        return to_keybindings_config(migrate_keybindings_config(raw_config)["config"])
