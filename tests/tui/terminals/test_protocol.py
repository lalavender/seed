from ui.tui.terminal import Terminal


class FakeTerminal:
    def __init__(self) -> None:
        self.started = False

    def start(self, on_input, on_resize) -> None:
        self.started = True

    def stop(self) -> None:
        pass

    async def drain_input(self, max_ms: int = 1000, idle_ms: int = 50) -> None:
        pass

    def write(self, data: str) -> None:
        pass

    @property
    def columns(self) -> int:
        return 80

    @property
    def rows(self) -> int:
        return 24

    @property
    def kitty_protocol_active(self) -> bool:
        return False

    def move_by(self, lines: int) -> None:
        pass

    def hide_cursor(self) -> None:
        pass

    def show_cursor(self) -> None:
        pass

    def clear_line(self) -> None:
        pass

    def clear_from_cursor(self) -> None:
        pass

    def clear_screen(self) -> None:
        pass

    def set_title(self, title: str) -> None:
        pass

    def set_progress(self, active: bool) -> None:
        pass


def test_terminal_protocol_is_runtime_checkable():
    assert isinstance(FakeTerminal(), Terminal)
