"""Kill ring for Emacs-style kill/yank operations."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PushOptions:
    """How a killed text fragment joins the previous ring entry."""

    prepend: bool
    accumulate: bool = False


class KillRing:
    """Ring buffer for Emacs-style kill/yank operations."""

    def __init__(self) -> None:
        """Create an empty kill ring."""
        self._ring: list[str] = []

    def push(self, text: str, opts: PushOptions) -> None:
        """Push ``text``, optionally accumulating it with the newest entry."""
        if not text:
            return
        if opts.accumulate and self._ring:
            last = self._ring.pop()
            self._ring.append(text + last if opts.prepend else last + text)
        else:
            self._ring.append(text)

    def peek(self) -> str | None:
        return self._ring[-1] if self._ring else None

    def rotate(self) -> None:
        if len(self._ring) > 1:
            self._ring.insert(0, self._ring.pop())

    def __len__(self) -> int:
        """Return the number of ring entries."""
        return len(self._ring)
