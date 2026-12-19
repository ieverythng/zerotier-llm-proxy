"""Terminal-only host chart rasterizer: 2 time pixels × 4 levels per cell."""

from collections.abc import Iterator, Sequence
from itertools import groupby
from math import isfinite

from rich.style import Style
from rich.text import Text

# Braille bit positions, indexed by horizontal half and then vertical pixel.
_DOTS = ((1, 2, 4, 64), (8, 16, 32, 128))
_BELOW = tuple(tuple(sum(half[y:]) for y in range(5)) for half in _DOTS)
_GRID = Style(color="grey42")
_AREA = {
    "bright_cyan": "#347585",
    "bright_magenta": "#70466f",
    "bright_green": "#407352",
    "bright_yellow": "#79662f",
}
_AREA_BG = {
    "bright_cyan": "#163139",
    "bright_magenta": "#361f37",
    "bright_green": "#213426",
    "bright_yellow": "#39301a",
}


def _rasterize(values: Sequence[float | None], height: int) -> tuple[list[list[int]], list[list[int]]]:
    """Return independent line and downward-fill Braille masks for each cell."""
    if type(height) is not int or height < 1:
        raise ValueError("A chart needs at least one row.")
    width = (len(values) + 1) // 2
    trace = [[0] * width for _ in range(height)]
    area = [[0] * width for _ in range(height)]
    baseline = height * 4 - 1

    def ink(x: int, start: int, end: int) -> None:
        column, half = divmod(x, 2)
        for y in range(start, end + 1):
            trace[y // 4][column] |= _DOTS[half][y % 4]

    previous_y = None
    for x, value in enumerate(values):
        if value is None or not isfinite(value):
            previous_y = None
            continue
        y = round((100 - max(0, min(100, value))) * baseline / 100)
        if previous_y is None or previous_y == y:
            ink(x, y, y)
        else:
            # Split the riser across both neighboring pixels rather than drawing
            # a vertical wall at the newer sample. A gap resets previous_y.
            middle = (previous_y + y) // 2
            if previous_y < y:
                ink(x - 1, previous_y, middle)
                ink(x, middle + 1, y)
            else:
                ink(x - 1, middle + 1, previous_y)
                ink(x, y, middle)
        previous_y = y

        column, half = divmod(x, 2)
        row, offset = divmod(y, 4)
        area[row][column] |= _BELOW[half][offset + 1]
        for lower in range(row + 1, height):
            area[lower][column] |= _BELOW[half][0]
    return trace, area


def ruled_trace(values: Sequence[float | None], height: int, color: str) -> Iterator[Text]:
    """Render chart pixels as Rich rows, with neutral divisions behind the signal.

    Line pixels win over area pixels in mixed cells: terminal cells permit only
    one foreground style, and painting their entire background would spill over
    a steep contour or erase a half-cell gap. The shade is therefore exact in
    fill-only cells, while the contour remains bright and one pixel thick.
    """
    trace, area = _rasterize(values, height)
    width = len(trace[0])
    vertical = {round(i * (width - 1) / 4) for i in range(5)}
    horizontal = {min(height - 1, i * height // 4) for i in range(5)} if height > 1 else set()
    contour = Style(color=color, bold=True)
    fill = Style(color=_AREA.get(color, color), dim=color not in _AREA)
    solid_fill = Style(color=_AREA_BG[color], bgcolor=_AREA_BG[color]) if color in _AREA_BG else fill

    for y, (trace_row, area_row) in enumerate(zip(trace, area)):
        def cells():
            for x, (line, shade) in enumerate(zip(trace_row, area_row)):
                if line:
                    yield chr(0x2800 + line), contour
                elif shade:
                    yield chr(0x2800 + shade), solid_fill if shade == 255 else fill
                elif x in vertical:
                    yield "┊", _GRID
                elif y in horizontal and x % 2 == 0:
                    yield "·", _GRID
                else:
                    yield " ", None

        row = Text(no_wrap=True)
        for style, run in groupby(cells(), key=lambda cell: cell[1]):
            row.append("".join(glyph for glyph, _ in run), style=style)
        yield row


def main() -> None:
    """Deterministic, synthetic preview; no sensors, stack, or network needed."""
    from argparse import ArgumentParser
    from datetime import datetime, timedelta, timezone

    from rich.console import Console
    from rich.panel import Panel

    from .civilian_graph_signal import project_series
    from .resource_history import COLORS, ResourceHistory

    parser = ArgumentParser(description=main.__doc__)
    parser.add_argument("--width", type=int, default=98)
    parser.add_argument("--height", type=int, default=12, help="plot rows, before axes/title")
    parser.add_argument("--mode", choices=("raw", "smooth"), default="raw")
    args = parser.parse_args()
    if not 30 <= args.width <= 240 or not 1 <= args.height <= 80:
        parser.error("width must be 30–240 and height must be 1–80")

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    history = ResourceHistory(window_seconds=60, fresh_seconds=2.5)
    for t in range(61):
        stamp = start + timedelta(seconds=t)
        if 28 <= t <= 34:
            history.observe({}, connected=False, now=stamp)
            continue
        value = (14 + (t * 7) % 8 + max(0, 76 - 10 * abs(t - 15))
                 + max(0, 51 - 10 * abs(t - 41)) + max(0, 35 - 9 * abs(t - 56)))
        sample = {"gpu_utilization_percent": None if 49 <= t <= 50 else value}
        history.observe({}, connected=False, now=stamp, system_sample=(stamp, sample))

    width = args.width - 8
    values = project_series(history, "gpu", width * 2, start + timedelta(seconds=60), mode=args.mode, connect=True)
    body = Text(no_wrap=True)
    for index, row in enumerate(ruled_trace(values, args.height, COLORS["gpu"])):
        tick = "100" if index == 0 else "  0" if index == args.height - 1 else "   "
        body.append(tick + "│", style=_GRID)
        body.append_text(row)
        body.append("\n")
    body.append("    −60s" + "─" * (width - 7) + "now", style=_GRID)
    Console(width=args.width).print(Panel(body, padding=(0, 1), title=f"GPU · SYNTHETIC · {args.mode.upper()}"))


if __name__ == "__main__":
    main()
