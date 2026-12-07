# ui.tui

Inline, differential terminal rendering with the public API of the upstream
TypeScript package. Public names follow Python conventions: classes use
PascalCase, functions and methods use `snake_case`, and modules use `snake_case`.

```python
import asyncio

from ui.tui import ProcessTerminal, Text, TUI


async def main() -> None:
    tui = TUI(ProcessTerminal())
    tui.add_child(Text("Hello from pi-tui (Python)"))
    tui.start()
    try:
        await asyncio.Event().wait()  # drive your app here
    finally:
        tui.stop()


asyncio.run(main())
```

## Layout

| Layer | Modules |
|---|---|
| Text | `text/graphemes.py`, `text/width.py`, `text/ansi.py`, `text/wrap.py`, `text/slice.py` |
| Input | `input/buffer.py` (`StdinBuffer`), `input/keys.py`, `input/keybindings.py`, `input/native_modifiers.py` |
| Terminal | `terminal.py`, `terminals/unix.py`, `terminals/windows.py`, `terminals/virtual.py` |
| Core | `tui.py` (`TUI`, overlays, focus, cursor), `component.py`, `container.py` |
| Components | `components/*.py` (`Text`, `Box`, `Input`, `Editor`, `Markdown`, `Loader`, `SelectList`, `SettingsList`, `Image`, …) |
| Markdown | `markdown/parser.py` (Mistune AST), `markdown/renderer.py`（高亮由主题注入） |
| Images | `images/dimensions.py` (Pillow), `images/protocols.py` (Kitty/iTerm2), `images/capabilities.py` |
| Autocomplete | `autocomplete/provider.py`, `autocomplete/paths.py`, `autocomplete/files.py`, `fuzzy.py` |

## Rendering model

`TUI` keeps the previous frame and rewrites only changed lines. Every rendered
line gets a trailing SGR reset and OSC 8 close, lines are wrapped in
`CSI 2026` synchronized updates, and Kitty image placements reserve their rows.
A focused component emits `CURSOR_MARKER`; `TUI` strips it and positions the
hardware cursor for IMEs. Overlays are composited by column, preserving ANSI
styles and wide-character boundaries.

Rendering is throttled to 16 ms. When `TUI.start()` runs inside an asyncio
event loop, renders are scheduled on that loop (`call_soon`/`call_later`);
without a loop they fall back to a daemon timer thread. Terminal input callbacks
are marshalled onto the loop when one is running.

## Platform notes

- **Unix**: raw mode via `termios`, `TIOCGWINSZ`, `SIGWINCH`, bracketed paste,
  Kitty keyboard protocol negotiation with `modifyOtherKeys` fallback, Apple
  Terminal Shift+Enter normalization.
- **Windows**: `ctypes` console modes (`ENABLE_VIRTUAL_TERMINAL_INPUT`), VT input,
  resize polling. Interactive Windows behavior requires a Windows console to
  verify; the module imports safely everywhere and raises on `start()` elsewhere.
- **Termux**: terminal-height changes do not force a full redraw (software
  keyboard toggles would replay history).
- **Mouse**: SGR mouse reporting is opt-in via `SEED_TUI_MOUSE=1`. It is
  disabled by default so terminal-native drag selection, copying, and wheel
  scrolling keep working. With mouse reporting on, most terminals require
  `Shift+drag` (or `Option+drag` on macOS) for selection and `Shift+wheel` for
  native scrolling.

## Known deviations

- `Key.return` is exposed as `Key.return_` (Python keyword); the key id remains
  `"return"`.
- Text editing uses Python code-point/grapheme indices, never UTF-16 offsets.
- `StdinBuffer` uses threading timers; events may arrive on the timer thread.
- `detect_capabilities()` does not spawn `tmux` for OSC 8 probing by default;
  pass `probe_tmux_hyperlinks` to opt in.
- Pygments colors differ from highlight.js; layout and SGR semantics match.

## Environment

- `SEED_TUI_MOUSE=1` — opt into SGR mouse reporting.
- `SEED_HARDWARE_CURSOR=1` — show the hardware cursor (IME positioning).
- `SEED_CLEAR_ON_SHRINK=1` — clear lines that fall outside the shrunken terminal.
- `SEED_TUI_WRITE_LOG=<file|dir>` — log every terminal write; a directory gets one file per run.
- `SEED_DEBUG_REDRAW=1` — include the redraw reason in the render log.

## Tests

```bash
./scripts/check.sh tests/tui
```

The suite (749 tests) covers text measurement/wrapping, ANSI parsing, stdin
buffering, key matching, terminal drivers (pty), differential rendering,
overlays and focus restoration, all components, the editor with autocomplete,
markdown, images, packaging imports, Hypothesis fuzzing and upstream API
parity.
