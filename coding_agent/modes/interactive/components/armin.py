"""Animated XBM easter egg."""

import math
import random
import threading
from typing import TYPE_CHECKING, Any, Literal

from coding_agent.modes.interactive.theme.theme import theme
from ui.tui import Component

if TYPE_CHECKING:
    from ui.tui import TUI

# XBM image: 31x36 pixels, LSB first, 1=background, 0=foreground
WIDTH = 31
HEIGHT = 36
BITS = [
    0xFF,
    0xFF,
    0xFF,
    0x7F,
    0xFF,
    0xF0,
    0xFF,
    0x7F,
    0xFF,
    0xED,
    0xFF,
    0x7F,
    0xFF,
    0xDB,
    0xFF,
    0x7F,
    0xFF,
    0xB7,
    0xFF,
    0x7F,
    0xFF,
    0x77,
    0xFE,
    0x7F,
    0x3F,
    0xF8,
    0xFE,
    0x7F,
    0xDF,
    0xFF,
    0xFE,
    0x7F,
    0xDF,
    0x3F,
    0xFC,
    0x7F,
    0x9F,
    0xC3,
    0xFB,
    0x7F,
    0x6F,
    0xFC,
    0xF4,
    0x7F,
    0xF7,
    0x0F,
    0xF7,
    0x7F,
    0xF7,
    0xFF,
    0xF7,
    0x7F,
    0xF7,
    0xFF,
    0xE3,
    0x7F,
    0xF7,
    0x07,
    0xE8,
    0x7F,
    0xEF,
    0xF8,
    0x67,
    0x70,
    0x0F,
    0xFF,
    0xBB,
    0x6F,
    0xF1,
    0x00,
    0xD0,
    0x5B,
    0xFD,
    0x3F,
    0xEC,
    0x53,
    0xC1,
    0xFF,
    0xEF,
    0x57,
    0x9F,
    0xFD,
    0xEE,
    0x5F,
    0x9F,
    0xFC,
    0xAE,
    0x5F,
    0x1F,
    0x78,
    0xAC,
    0x5F,
    0x3F,
    0x00,
    0x50,
    0x6C,
    0x7F,
    0x00,
    0xDC,
    0x77,
    0xFF,
    0xC0,
    0x3F,
    0x78,
    0xFF,
    0x01,
    0xF8,
    0x7F,
    0xFF,
    0x03,
    0x9C,
    0x78,
    0xFF,
    0x07,
    0x8C,
    0x7C,
    0xFF,
    0x0F,
    0xCE,
    0x78,
    0xFF,
    0xFF,
    0xCF,
    0x7F,
    0xFF,
    0xFF,
    0xCF,
    0x78,
    0xFF,
    0xFF,
    0xDF,
    0x78,
    0xFF,
    0xFF,
    0xDF,
    0x7D,
    0xFF,
    0xFF,
    0x3F,
    0x7E,
    0xFF,
    0xFF,
    0xFF,
    0x7F,
]
BYTES_PER_ROW = math.ceil(WIDTH / 8)
DISPLAY_HEIGHT = math.ceil(HEIGHT / 2)  # Half-block rendering

Effect = Literal["typewriter", "scanline", "rain", "fade", "crt", "glitch", "dissolve"]

EFFECTS: list[Effect] = [
    "typewriter",
    "scanline",
    "rain",
    "fade",
    "crt",
    "glitch",
    "dissolve",
]


def get_pixel(x: int, y: int) -> bool:
    """Get pixel at ``(x, y)``: True = foreground, False = background."""
    if y >= HEIGHT:
        return False
    byte_index = y * BYTES_PER_ROW + x // 8
    bit_index = x % 8
    return ((BITS[byte_index] >> bit_index) & 1) == 0


def get_char(x: int, row: int) -> str:
    """Get the character for a cell (2 vertical pixels packed)."""
    upper = get_pixel(x, row * 2)
    lower = get_pixel(x, row * 2 + 1)
    if upper and lower:
        return "█"
    if upper:
        return "▀"
    if lower:
        return "▄"
    return " "


def build_final_grid() -> list[list[str]]:
    """Build the final image grid."""
    grid: list[list[str]] = []
    for row in range(DISPLAY_HEIGHT):
        line: list[str] = []
        for x in range(WIDTH):
            line.append(get_char(x, row))
        grid.append(line)
    return grid


def _shuffle(positions: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Fisher-Yates shuffle, matching the source's in-place swap."""
    for i in range(len(positions) - 1, 0, -1):
        j = random.randrange(i + 1)
        positions[i], positions[j] = positions[j], positions[i]
    return positions


class ArminComponent(Component):
    """Armin says hi! A fun easter egg with animated XBM art."""

    def __init__(self, ui: TUI) -> None:
        self.ui = ui
        self.interval: threading.Timer | None = None
        self.effect: Effect = EFFECTS[random.randrange(len(EFFECTS))]
        self.finalGrid = build_final_grid()
        self.currentGrid = self.create_empty_grid()
        self.effectState: dict[str, Any] = {}
        self.cachedLines: list[str] = []
        self.cachedWidth = 0
        self.gridVersion = 0
        self.cachedVersion = -1
        self._intervalSeconds = 1.0 / 30

        self.init_effect()
        self.start_animation()

    def invalidate(self) -> None:
        self.cachedWidth = 0

    def render(self, width: int) -> list[str]:
        if width == self.cachedWidth and self.cachedVersion == self.gridVersion:
            return self.cachedLines

        padding = 1
        available_width = width - padding

        self.cachedLines = []
        for row in self.currentGrid:
            # Clip row to available width before applying color
            clipped = "".join(row[:available_width])
            pad_right = max(0, width - padding - len(clipped))
            self.cachedLines.append(f" {theme.fg('accent', clipped)}{' ' * pad_right}")

        # Add "ARMIN SAYS HI" at the end
        message = "ARMIN SAYS HI"
        msg_pad_right = max(0, width - padding - len(message))
        self.cachedLines.append(f" {theme.fg('accent', message)}{' ' * msg_pad_right}")

        self.cachedWidth = width
        self.cachedVersion = self.gridVersion

        return self.cachedLines

    def create_empty_grid(self) -> list[list[str]]:
        return [[" " for _ in range(WIDTH)] for _ in range(DISPLAY_HEIGHT)]

    def init_effect(self) -> None:
        if self.effect == "typewriter":
            self.effectState = {"pos": 0}
        elif self.effect == "scanline":
            self.effectState = {"row": 0}
        elif self.effect == "rain":
            # Track falling position for each column
            self.effectState = {
                "drops": [
                    {
                        "y": -math.floor(random.random() * DISPLAY_HEIGHT * 2),
                        "settled": 0,
                    }
                    for _ in range(WIDTH)
                ],
            }
        elif self.effect == "fade":
            # Shuffle all pixel positions
            positions: list[tuple[int, int]] = []
            for row in range(DISPLAY_HEIGHT):
                for x in range(WIDTH):
                    positions.append((row, x))
            _shuffle(positions)
            self.effectState = {"positions": positions, "idx": 0}
        elif self.effect == "crt":
            self.effectState = {"expansion": 0}
        elif self.effect == "glitch":
            self.effectState = {"phase": 0, "glitchFrames": 8}
        elif self.effect == "dissolve":
            # Start with random noise
            chars = [" ", "░", "▒", "▓", "█", "▀", "▄"]
            self.currentGrid = [
                [chars[random.randrange(len(chars))] for _ in range(WIDTH)]
                for _ in range(DISPLAY_HEIGHT)
            ]
            # Shuffle positions for gradual resolve
            dissolve_positions: list[tuple[int, int]] = []
            for row in range(DISPLAY_HEIGHT):
                for x in range(WIDTH):
                    dissolve_positions.append((row, x))
            _shuffle(dissolve_positions)
            self.effectState = {"positions": dissolve_positions, "idx": 0}

    def start_animation(self) -> None:
        fps = 60 if self.effect == "glitch" else 30
        self._intervalSeconds = 1.0 / fps
        self._schedule_tick()

    def _schedule_tick(self) -> None:
        timer = threading.Timer(self._intervalSeconds, self._on_tick)
        timer.daemon = True
        self.interval = timer
        timer.start()

    def _on_tick(self) -> None:
        done = self.tick_effect()
        self.update_display()
        self.ui.request_render()
        if done:
            self.stop_animation()
            return
        self._schedule_tick()

    def stop_animation(self) -> None:
        if self.interval is not None:
            self.interval.cancel()
            self.interval = None

    def tick_effect(self) -> bool:
        if self.effect == "typewriter":
            return self.tick_typewriter()
        if self.effect == "scanline":
            return self.tick_scanline()
        if self.effect == "rain":
            return self.tick_rain()
        if self.effect == "fade":
            return self.tick_fade()
        if self.effect == "crt":
            return self.tick_crt()
        if self.effect == "glitch":
            return self.tick_glitch()
        if self.effect == "dissolve":
            return self.tick_dissolve()
        return True

    def tick_typewriter(self) -> bool:
        state = self.effectState
        pixels_per_frame = 3

        for _ in range(pixels_per_frame):
            row = state["pos"] // WIDTH
            x = state["pos"] % WIDTH
            if row >= DISPLAY_HEIGHT:
                return True
            self.currentGrid[row][x] = self.finalGrid[row][x]
            state["pos"] += 1
        return False

    def tick_scanline(self) -> bool:
        state = self.effectState
        if state["row"] >= DISPLAY_HEIGHT:
            return True

        # Copy row
        for x in range(WIDTH):
            self.currentGrid[state["row"]][x] = self.finalGrid[state["row"]][x]
        state["row"] += 1
        return False

    def tick_rain(self) -> bool:
        state = self.effectState

        all_settled = True
        self.currentGrid = self.create_empty_grid()

        for x in range(WIDTH):
            drop = state["drops"][x]

            # Draw settled pixels
            for row in range(
                DISPLAY_HEIGHT - 1, DISPLAY_HEIGHT - drop["settled"] - 1, -1
            ):
                if row >= 0:
                    self.currentGrid[row][x] = self.finalGrid[row][x]

            # Check if this column is done
            if drop["settled"] >= DISPLAY_HEIGHT:
                continue

            all_settled = False

            # Find the target row for this column (lowest non-space pixel)
            target_row = -1
            for row in range(DISPLAY_HEIGHT - 1 - drop["settled"], -1, -1):
                if self.finalGrid[row][x] != " ":
                    target_row = row
                    break

            # Move drop down
            drop["y"] += 1

            # Draw falling drop
            if 0 <= drop["y"] < DISPLAY_HEIGHT:
                if target_row >= 0 and drop["y"] >= target_row:
                    # Settle
                    drop["settled"] = DISPLAY_HEIGHT - target_row
                    drop["y"] = -math.floor(random.random() * 5) - 1
                else:
                    # Still falling
                    self.currentGrid[drop["y"]][x] = "▓"

        return all_settled

    def tick_fade(self) -> bool:
        state = self.effectState
        pixels_per_frame = 15

        for _ in range(pixels_per_frame):
            if state["idx"] >= len(state["positions"]):
                return True
            row, x = state["positions"][state["idx"]]
            self.currentGrid[row][x] = self.finalGrid[row][x]
            state["idx"] += 1
        return False

    def tick_crt(self) -> bool:
        state = self.effectState
        mid_row = DISPLAY_HEIGHT // 2

        self.currentGrid = self.create_empty_grid()

        # Draw from middle expanding outward
        top = mid_row - state["expansion"]
        bottom = mid_row + state["expansion"]

        for row in range(max(0, top), min(DISPLAY_HEIGHT - 1, bottom) + 1):
            for x in range(WIDTH):
                self.currentGrid[row][x] = self.finalGrid[row][x]

        state["expansion"] += 1
        return state["expansion"] > DISPLAY_HEIGHT

    def tick_glitch(self) -> bool:
        state = self.effectState

        if state["phase"] < state["glitchFrames"]:
            # Glitch phase: show corrupted version
            glitched: list[list[str]] = []
            for row in self.finalGrid:
                offset = math.floor(random.random() * 7) - 3
                glitch_row = list(row)

                # Random horizontal offset
                if random.random() < 0.3:
                    # ``slice(offset)`` semantics: a negative offset counts from the end
                    shifted = glitch_row[offset:] + glitch_row[:offset]
                    glitched.append(shifted[:WIDTH])
                    continue

                # Random vertical swap
                if random.random() < 0.2:
                    swap_row = math.floor(random.random() * DISPLAY_HEIGHT)
                    glitched.append(list(self.finalGrid[swap_row]))
                    continue

                glitched.append(glitch_row)
            self.currentGrid = glitched
            state["phase"] += 1
            return False

        # Final frame: show clean image
        self.currentGrid = [list(row) for row in self.finalGrid]
        return True

    def tick_dissolve(self) -> bool:
        state = self.effectState
        pixels_per_frame = 20

        for _ in range(pixels_per_frame):
            if state["idx"] >= len(state["positions"]):
                return True
            row, x = state["positions"][state["idx"]]
            self.currentGrid[row][x] = self.finalGrid[row][x]
            state["idx"] += 1
        return False

    def update_display(self) -> None:
        self.gridVersion += 1

    def dispose(self) -> None:
        self.stop_animation()
