"""Terminal implementations."""

import os

if os.name == "nt":
    from .windows import WindowsTerminal as ProcessTerminal  # type: ignore[assignment]
else:
    from .unix import UnixTerminal as ProcessTerminal  # type: ignore[assignment]

__all__ = ["ProcessTerminal"]
