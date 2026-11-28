"""Terminal image capability detection."""

import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from .protocols import ImageProtocol


@dataclass(frozen=True, slots=True)
class TerminalCapabilities:
    """Terminal feature flags detected from the environment."""

    images: ImageProtocol
    true_color: bool
    hyperlinks: bool


_cached_capabilities: TerminalCapabilities | None = None


def probe_tmux_hyperlinks() -> bool:
    """Return whether the attached tmux client forwards OSC 8 hyperlinks.

    tmux only re-emits hyperlinks when its ``client_termfeatures`` lists
    ``hyperlinks``. Never raises; any failure means "not forwarded".

    ponytail: this spawns ``tmux`` as a subprocess (upstream's default), so it is
    opt-in via ``detect_capabilities(probe_tmux_hyperlinks)`` rather than the
    default; enable it once a real tmux integration needs the extra fidelity.
    """
    if shutil.which("tmux") is None:
        return False
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "#{client_termfeatures}"],
            capture_output=True,
            text=True,
            timeout=0.25,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError, subprocess.SubprocessError:
        return False
    if result.returncode != 0:
        return False
    return "hyperlinks" in (feature.strip() for feature in result.stdout.split(","))


def detect_capabilities(
    tmux_forwards_hyperlink: Callable[[], bool] | None = None,
) -> TerminalCapabilities:
    """Detect terminal capabilities from environment variables.

    ``tmux_forwards_hyperlink`` is consulted only under tmux. When omitted, tmux
    hyperlinks are reported as unavailable instead of spawning a probe; pass
    :func:`probe_tmux_hyperlinks` (or any callable) to opt in.
    """
    term_program = os.environ.get("TERM_PROGRAM", "").lower()
    terminal_emulator = os.environ.get("TERMINAL_EMULATOR", "").lower()
    term = os.environ.get("TERM", "").lower()
    color_term = os.environ.get("COLORTERM", "").lower()
    has_true_color_hint = color_term in ("truecolor", "24bit")

    def tmux_hyperlinks_forwarded() -> bool:
        if tmux_forwards_hyperlink is None:
            return False
        return tmux_forwards_hyperlink()

    # Emit OSC 8 hyperlinks only when tmux confirms it forwards.
    # Image protocols are unreliable under tmux, so leave `images` empty.
    if os.environ.get("TMUX") or term.startswith("tmux"):
        return TerminalCapabilities(
            images=None,
            true_color=has_true_color_hint,
            hyperlinks=tmux_hyperlinks_forwarded(),
        )

    # screen does not forward OSC 8 hyperlinks, so keep them off there.
    if term.startswith("screen"):
        return TerminalCapabilities(
            images=None, true_color=has_true_color_hint, hyperlinks=False
        )

    if os.environ.get("KITTY_WINDOW_ID") or term_program == "kitty":
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    if (
        term_program == "ghostty"
        or "ghostty" in term
        or os.environ.get("GHOSTTY_RESOURCES_DIR")
    ):
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    if os.environ.get("WEZTERM_PANE") or term_program == "wezterm":
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    # Warp supports the Kitty graphics protocol and OSC 8 hyperlinks.
    if (
        term_program == "warpterminal"
        or os.environ.get("WARP_SESSION_ID")
        or os.environ.get("WARP_TERMINAL_SESSION_UUID")
    ):
        return TerminalCapabilities(images="kitty", true_color=True, hyperlinks=True)

    if os.environ.get("ITERM_SESSION_ID") or term_program == "iterm.app":
        return TerminalCapabilities(images="iterm2", true_color=True, hyperlinks=True)

    if os.environ.get("WT_SESSION"):
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=True)

    if term_program == "vscode":
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=True)

    if term_program == "alacritty":
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=True)

    if terminal_emulator == "jetbrains-jediterm":
        return TerminalCapabilities(images=None, true_color=True, hyperlinks=False)

    # Unknown terminal: be conservative. OSC 8 is rendered invisibly as "just
    # text" on terminals that swallow it, which means the URL disappears from
    # the rendered output. Default to the legacy `text (url)` behavior unless we
    # have positively identified a hyperlink-capable terminal above.
    return TerminalCapabilities(
        images=None, true_color=has_true_color_hint, hyperlinks=False
    )


def get_capabilities() -> TerminalCapabilities:
    """Return the cached capabilities, detecting them on first use."""
    global _cached_capabilities
    if _cached_capabilities is None:
        _cached_capabilities = detect_capabilities()
    return _cached_capabilities


def reset_capabilities_cache() -> None:
    """Drop the cached capabilities so the next read detects them again."""
    global _cached_capabilities
    _cached_capabilities = None


def set_capabilities(caps: TerminalCapabilities) -> None:
    """Override the cached capabilities (used by tests and by the terminal)."""
    global _cached_capabilities
    _cached_capabilities = caps
