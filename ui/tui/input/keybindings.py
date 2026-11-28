"""Keybinding definitions and resolution."""

from dataclasses import dataclass

from .keys import KeyId, matches_key

#: Identifier of a keybinding action, e.g. ``"tui.input.submit"``.
Keybinding = str


@dataclass(frozen=True, slots=True)
class KeybindingDefinition:
    """Default keys and description for one keybinding."""

    default_keys: KeyId | list[KeyId]
    description: str | None = None


@dataclass(frozen=True, slots=True)
class KeybindingConflict:
    """A key claimed by more than one user binding."""

    key: KeyId
    keybindings: list[str]


#: Registry of keybinding ids to their definitions.
KeybindingDefinitions = dict[str, KeybindingDefinition]
#: User overrides keyed by keybinding id; ``None`` means "unset".
KeybindingsConfig = dict[str, KeyId | list[KeyId] | None]


TUI_KEYBINDINGS: dict[str, KeybindingDefinition] = {
    # Editor navigation and editing
    "tui.editor.cursorUp": KeybindingDefinition("up", "Move cursor up"),
    "tui.editor.cursorDown": KeybindingDefinition("down", "Move cursor down"),
    "tui.editor.cursorLeft": KeybindingDefinition(
        ["left", "ctrl+b"], "Move cursor left"
    ),
    "tui.editor.cursorRight": KeybindingDefinition(
        ["right", "ctrl+f"], "Move cursor right"
    ),
    "tui.editor.cursorWordLeft": KeybindingDefinition(
        ["alt+left", "ctrl+left", "alt+b"], "Move cursor word left"
    ),
    "tui.editor.cursorWordRight": KeybindingDefinition(
        ["alt+right", "ctrl+right", "alt+f"], "Move cursor word right"
    ),
    "tui.editor.cursorLineStart": KeybindingDefinition(
        ["home", "ctrl+a"], "Move to line start"
    ),
    "tui.editor.cursorLineEnd": KeybindingDefinition(
        ["end", "ctrl+e"], "Move to line end"
    ),
    "tui.editor.jumpForward": KeybindingDefinition(
        "ctrl+]", "Jump forward to character"
    ),
    "tui.editor.jumpBackward": KeybindingDefinition(
        "ctrl+alt+]", "Jump backward to character"
    ),
    "tui.editor.pageUp": KeybindingDefinition("pageUp", "Page up"),
    "tui.editor.pageDown": KeybindingDefinition("pageDown", "Page down"),
    "tui.editor.deleteCharBackward": KeybindingDefinition(
        "backspace", "Delete character backward"
    ),
    "tui.editor.deleteCharForward": KeybindingDefinition(
        ["delete", "ctrl+d"], "Delete character forward"
    ),
    "tui.editor.deleteWordBackward": KeybindingDefinition(
        ["ctrl+w", "alt+backspace"], "Delete word backward"
    ),
    "tui.editor.deleteWordForward": KeybindingDefinition(
        ["alt+d", "alt+delete"], "Delete word forward"
    ),
    "tui.editor.deleteToLineStart": KeybindingDefinition(
        "ctrl+u", "Delete to line start"
    ),
    "tui.editor.deleteToLineEnd": KeybindingDefinition("ctrl+k", "Delete to line end"),
    "tui.editor.yank": KeybindingDefinition("ctrl+y", "Yank"),
    "tui.editor.yankPop": KeybindingDefinition("alt+y", "Yank pop"),
    "tui.editor.undo": KeybindingDefinition("ctrl+-", "Undo"),
    # Generic input actions
    "tui.input.newLine": KeybindingDefinition(
        ["shift+enter", "ctrl+j"], "Insert newline"
    ),
    "tui.input.submit": KeybindingDefinition("enter", "Submit input"),
    "tui.input.tab": KeybindingDefinition("tab", "Tab / autocomplete"),
    "tui.input.copy": KeybindingDefinition("ctrl+c", "Copy selection"),
    # Generic selection actions
    "tui.select.up": KeybindingDefinition("up", "Move selection up"),
    "tui.select.down": KeybindingDefinition("down", "Move selection down"),
    "tui.select.pageUp": KeybindingDefinition("pageUp", "Selection page up"),
    "tui.select.pageDown": KeybindingDefinition("pageDown", "Selection page down"),
    "tui.select.confirm": KeybindingDefinition("enter", "Confirm selection"),
    "tui.select.cancel": KeybindingDefinition(["escape", "ctrl+c"], "Cancel selection"),
}


def _normalize_keys(keys: KeyId | list[KeyId] | None) -> list[KeyId]:
    if keys is None:
        return []
    key_list = keys if isinstance(keys, list) else [keys]
    seen: set[KeyId] = set()
    result: list[KeyId] = []
    for key in key_list:
        if key not in seen:
            seen.add(key)
            result.append(key)
    return result


class KeybindingsManager:
    """Resolves user keybinding overrides against a set of definitions."""

    def __init__(
        self,
        definitions: KeybindingDefinitions,
        user_bindings: KeybindingsConfig | None = None,
    ) -> None:
        """Create a manager and resolve the initial user bindings."""
        self._definitions = definitions
        self._user_bindings: KeybindingsConfig = dict(user_bindings or {})
        self._keys_by_id: dict[str, list[KeyId]] = {}
        self._conflicts: list[KeybindingConflict] = []
        self._rebuild()

    def _rebuild(self) -> None:
        self._keys_by_id.clear()
        self._conflicts = []

        # User claims in insertion order, mirroring the upstream Set ordering so
        # conflict reports stay deterministic.
        user_claims: dict[KeyId, list[str]] = {}
        for keybinding, keys in self._user_bindings.items():
            if keybinding not in self._definitions:
                continue
            for key in _normalize_keys(keys):
                claimants = user_claims.setdefault(key, [])
                if keybinding not in claimants:
                    claimants.append(keybinding)

        for key, keybindings in user_claims.items():
            if len(keybindings) > 1:
                self._conflicts.append(
                    KeybindingConflict(key=key, keybindings=list(keybindings))
                )

        for keybinding, definition in self._definitions.items():
            user_keys = self._user_bindings.get(keybinding)
            keys = (
                _normalize_keys(definition.default_keys)
                if keybinding not in self._user_bindings or user_keys is None
                else _normalize_keys(user_keys)
            )
            self._keys_by_id[keybinding] = keys

    def matches(self, data: str, keybinding: str) -> bool:
        """Return whether raw input triggers ``keybinding``."""
        for key in self._keys_by_id.get(keybinding, ()):
            if matches_key(data, key):
                return True
        return False

    def get_keys(self, keybinding: str) -> list[KeyId]:
        """Return the keys currently bound to ``keybinding``."""
        return list(self._keys_by_id.get(keybinding, ()))

    def get_definition(self, keybinding: str) -> KeybindingDefinition | None:
        """Return the definition for ``keybinding``, if any."""
        return self._definitions.get(keybinding)

    def get_conflicts(self) -> list[KeybindingConflict]:
        """Return conflicts among user bindings (defaults never conflict)."""
        return [
            KeybindingConflict(key=conflict.key, keybindings=list(conflict.keybindings))
            for conflict in self._conflicts
        ]

    def set_user_bindings(self, user_bindings: KeybindingsConfig) -> None:
        """Replace the user bindings and rebuild the resolved keys."""
        self._user_bindings = dict(user_bindings)
        self._rebuild()

    def get_user_bindings(self) -> KeybindingsConfig:
        """Return a copy of the user bindings."""
        return dict(self._user_bindings)

    def get_resolved_bindings(self) -> KeybindingsConfig:
        """Return the effective binding for every defined keybinding."""
        resolved: KeybindingsConfig = {}
        for keybinding in self._definitions:
            keys = self._keys_by_id.get(keybinding, [])
            resolved[keybinding] = keys[0] if len(keys) == 1 else list(keys)
        return resolved


_global_keybindings: KeybindingsManager | None = None


def set_keybindings(keybindings: KeybindingsManager) -> None:
    """Set the global keybindings manager."""
    global _global_keybindings
    _global_keybindings = keybindings


def get_keybindings() -> KeybindingsManager:
    """Return the global keybindings manager, creating the default one lazily."""
    global _global_keybindings
    if _global_keybindings is None:
        _global_keybindings = KeybindingsManager(TUI_KEYBINDINGS)
    return _global_keybindings
