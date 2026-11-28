"""Editor component protocol for custom editor implementations."""

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from .component import Component


@runtime_checkable
class EditorComponent(Component, Protocol):
    """Interface for custom editor implementations (vim mode, emacs mode, ...).

    Only the required members are declared here: the optional extensions
    (``add_to_history``, ``insert_text_at_cursor``, ``get_expanded_text``,
    ``set_autocomplete_provider``, ``border_color``, ``set_padding_x``,
    ``set_autocomplete_max_visible``) are duck-typed so an implementation that omits
    them stays a valid editor.
    """

    on_submit: Callable[[str], None] | None
    on_change: Callable[[str], None] | None

    def get_text(self) -> str:
        """Return the current text content."""
        ...

    def set_text(self, text: str) -> None:
        """Replace the text content."""
        ...

    def handle_input(self, data: str) -> None:
        """Handle raw terminal input (key presses, paste sequences, ...)."""
        ...
