"""Tests for terminal capability detection."""

import pytest

from ui.tui.images import (
    TerminalCapabilities,
    detect_capabilities,
    get_capabilities,
    probe_tmux_hyperlinks,
    reset_capabilities_cache,
    set_capabilities,
)
from ui.tui.images import capabilities as capabilities_module

_ENV_KEYS = (
    "TERM",
    "TERM_PROGRAM",
    "TERMINAL_EMULATOR",
    "COLORTERM",
    "TMUX",
    "KITTY_WINDOW_ID",
    "GHOSTTY_RESOURCES_DIR",
    "WEZTERM_PANE",
    "ITERM_SESSION_ID",
    "WT_SESSION",
    "CMUX_WORKSPACE_ID",
    "WARP_SESSION_ID",
    "WARP_TERMINAL_SESSION_UUID",
)


@pytest.fixture(autouse=True)
def _clean_env_and_cache(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    reset_capabilities_cache()
    yield
    reset_capabilities_cache()


def test_unknown_terminal_is_conservative(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    caps = detect_capabilities()
    assert caps == TerminalCapabilities(images=None, true_color=False, hyperlinks=False)
    assert caps.hyperlinks is False
    assert caps.images is None


def test_colortruecolor_hint_sets_truecolor_for_unknown_terminal(monkeypatch):
    monkeypatch.setenv("COLORTERM", "truecolor")
    assert detect_capabilities().true_color is True

    monkeypatch.setenv("COLORTERM", "24bit")
    assert detect_capabilities().true_color is True


def test_tmux_hyperlinks_follow_the_probe(monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    monkeypatch.setenv("TERM_PROGRAM", "ghostty")

    forwarded = detect_capabilities(lambda: True)
    assert forwarded.hyperlinks is True
    assert forwarded.images is None

    not_forwarded = detect_capabilities(lambda: False)
    assert not_forwarded.hyperlinks is False
    assert not_forwarded.images is None


def test_tmux_is_detected_from_term_prefix(monkeypatch):
    monkeypatch.setenv("TERM", "tmux-256color")
    monkeypatch.setenv("TERM_PROGRAM", "iterm.app")

    assert detect_capabilities(lambda: True).hyperlinks is True
    assert detect_capabilities(lambda: False).hyperlinks is False


def test_tmux_without_probe_does_not_spawn_tmux(monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    monkeypatch.setenv("TERM", "tmux-256color")

    def _fail(*args, **kwargs):
        raise AssertionError("detectCapabilities must not probe tmux by default")

    monkeypatch.setattr(capabilities_module.subprocess, "run", _fail)

    caps = detect_capabilities()
    assert caps == TerminalCapabilities(images=None, true_color=False, hyperlinks=False)


def test_tmux_keeps_explicit_truecolor_hint(monkeypatch):
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    monkeypatch.setenv("TERM", "tmux-256color")

    caps = detect_capabilities(lambda: False)
    assert caps.true_color is True
    assert caps.images is None


def test_screen_never_forwards_hyperlinks(monkeypatch):
    monkeypatch.setenv("TERM", "screen-256color")
    caps = detect_capabilities()
    assert caps.hyperlinks is False
    assert caps.images is None


def test_kitty(monkeypatch):
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    caps = detect_capabilities()
    assert caps == TerminalCapabilities(
        images="kitty", true_color=True, hyperlinks=True
    )


def test_kitty_detected_from_term_program(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "kitty")
    assert detect_capabilities().images == "kitty"


def test_ghostty(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "ghostty")
    assert detect_capabilities() == TerminalCapabilities(
        images="kitty", true_color=True, hyperlinks=True
    )


def test_ghostty_detected_from_term_and_resources_dir(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-ghostty")
    assert detect_capabilities().images == "kitty"

    monkeypatch.delenv("TERM")
    monkeypatch.setenv("GHOSTTY_RESOURCES_DIR", "/usr/share/ghostty")
    assert detect_capabilities().images == "kitty"


def test_ghostty_images_survive_cmux(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "ghostty")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace")
    caps = detect_capabilities()
    assert caps.images == "kitty"
    assert caps.hyperlinks is True


def test_wezterm(monkeypatch):
    monkeypatch.setenv("WEZTERM_PANE", "0")
    assert detect_capabilities() == TerminalCapabilities(
        images="kitty", true_color=True, hyperlinks=True
    )

    monkeypatch.delenv("WEZTERM_PANE")
    monkeypatch.setenv("TERM_PROGRAM", "wezterm")
    assert detect_capabilities().images == "kitty"


@pytest.mark.parametrize(
    "key", ["TERM_PROGRAM", "WARP_SESSION_ID", "WARP_TERMINAL_SESSION_UUID"]
)
def test_warp(monkeypatch, key):
    monkeypatch.setenv(
        key, "WarpTerminal" if key == "TERM_PROGRAM" else "some-session-id"
    )
    caps = detect_capabilities()
    assert caps == TerminalCapabilities(
        images="kitty", true_color=True, hyperlinks=True
    )


def test_warp_images_disabled_under_tmux(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "WarpTerminal")
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    monkeypatch.setenv("TERM", "tmux-256color")

    caps = detect_capabilities(lambda: True)
    assert caps.images is None
    assert caps.hyperlinks is True


def test_iterm2(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "iterm.app")
    assert detect_capabilities() == TerminalCapabilities(
        images="iterm2", true_color=True, hyperlinks=True
    )

    monkeypatch.delenv("TERM_PROGRAM")
    monkeypatch.setenv("ITERM_SESSION_ID", "session")
    assert detect_capabilities().images == "iterm2"


def test_windows_terminal(monkeypatch):
    monkeypatch.setenv("WT_SESSION", "session")
    monkeypatch.setenv("TERM", "xterm-256color")
    caps = detect_capabilities()
    assert caps.true_color is True
    assert caps.hyperlinks is True
    assert caps.images is None


def test_windows_terminal_truecolor_does_not_leak_through_tmux(monkeypatch):
    monkeypatch.setenv("WT_SESSION", "session")
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    monkeypatch.setenv("TERM", "tmux-256color")

    caps = detect_capabilities(lambda: False)
    assert caps == TerminalCapabilities(images=None, true_color=False, hyperlinks=False)


def test_vscode(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    assert detect_capabilities() == TerminalCapabilities(
        images=None, true_color=True, hyperlinks=True
    )


def test_alacritty(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "alacritty")
    assert detect_capabilities() == TerminalCapabilities(
        images=None, true_color=True, hyperlinks=True
    )


def test_jetbrains_terminal_has_no_hyperlinks(monkeypatch):
    monkeypatch.setenv("TERMINAL_EMULATOR", "JetBrains-JediTerm")
    monkeypatch.setenv("TERM", "xterm-256color")

    caps = detect_capabilities()
    assert caps == TerminalCapabilities(images=None, true_color=True, hyperlinks=False)


def test_apple_terminal_falls_back_to_conservative_default(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    monkeypatch.setenv("TERM", "xterm-256color")

    caps = detect_capabilities()
    assert caps == TerminalCapabilities(images=None, true_color=False, hyperlinks=False)


def test_get_capabilities_caches_detection(monkeypatch):
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    assert get_capabilities().images == "kitty"

    monkeypatch.delenv("KITTY_WINDOW_ID")
    assert get_capabilities().images == "kitty"

    reset_capabilities_cache()
    assert get_capabilities().images is None


def test_set_capabilities_overrides_cache():
    override = TerminalCapabilities(images="iterm2", true_color=False, hyperlinks=False)
    set_capabilities(override)
    assert get_capabilities() is override


def test_probe_tmux_hyperlinks_returns_false_without_tmux(monkeypatch):
    monkeypatch.setattr(capabilities_module.shutil, "which", lambda name: None)
    assert probe_tmux_hyperlinks() is False


class _Completed:
    def __init__(self, returncode: int, stdout: str) -> None:
        self.returncode = returncode
        self.stdout = stdout


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ("title,hyperlinks\n", True),
        (" clipboard , hyperlinks \n", True),
        ("clipboard\n", False),
        ("", False),
    ],
)
def test_probe_tmux_hyperlinks_parses_client_termfeatures(
    monkeypatch, stdout, expected
):
    monkeypatch.setattr(
        capabilities_module.shutil, "which", lambda name: "/usr/bin/tmux"
    )
    monkeypatch.setattr(
        capabilities_module.subprocess,
        "run",
        lambda *args, **kwargs: _Completed(0, stdout),
    )
    assert probe_tmux_hyperlinks() is expected


def test_probe_tmux_hyperlinks_falls_back_on_error(monkeypatch):
    monkeypatch.setattr(
        capabilities_module.shutil, "which", lambda name: "/usr/bin/tmux"
    )

    def _raise(*args, **kwargs):
        raise OSError("tmux failed")

    monkeypatch.setattr(capabilities_module.subprocess, "run", _raise)
    assert probe_tmux_hyperlinks() is False


def test_probe_tmux_hyperlinks_falls_back_on_nonzero_exit(monkeypatch):
    monkeypatch.setattr(
        capabilities_module.shutil, "which", lambda name: "/usr/bin/tmux"
    )
    monkeypatch.setattr(
        capabilities_module.subprocess,
        "run",
        lambda *args, **kwargs: _Completed(1, "hyperlinks\n"),
    )
    assert probe_tmux_hyperlinks() is False
