"""Undo stack."""

import copy


class UndoStack[S]:
    """Stack of detached state snapshots."""

    def __init__(self) -> None:
        """Create an empty undo stack."""
        self._stack: list[S] = []

    def push(self, state: S) -> None:
        """Push a deep copy of ``state`` onto the stack."""
        self._stack.append(copy.deepcopy(state))

    def pop(self) -> S | None:
        return self._stack.pop() if self._stack else None

    def clear(self) -> None:
        self._stack.clear()

    def __len__(self) -> int:
        """Return the number of stored snapshots."""
        return len(self._stack)
