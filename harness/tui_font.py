"""Filled 3D block banners for the Traveller TUI."""

from __future__ import annotations

# ANSI-shadow style: bulky, filled, slight 3D. Light-grey in the TUI.
_GLYPHS: dict[str, list[str]] = {
    "L": [
        "██╗     ",
        "██║     ",
        "██║     ",
        "██║     ",
        "███████╗",
        "╚══════╝",
    ],
    "I": [
        "██╗",
        "██║",
        "██║",
        "██║",
        "██║",
        "╚═╝",
    ],
    "N": [
        "███╗   ██╗",
        "████╗  ██║",
        "██╔██╗ ██║",
        "██║╚██╗██║",
        "██║ ╚████║",
        "╚═╝  ╚═══╝",
    ],
    "U": [
        "██╗   ██╗",
        "██║   ██║",
        "██║   ██║",
        "██║   ██║",
        "╚██████╔╝",
        " ╚═════╝ ",
    ],
    "X": [
        "██╗  ██╗",
        "╚██╗██╔╝",
        " ╚███╔╝ ",
        " ██╔██╗ ",
        "██╔╝ ██╗",
        "╚═╝  ╚═╝",
    ],
    "T": [
        "████████╗",
        "╚══██╔══╝",
        "   ██║   ",
        "   ██║   ",
        "   ██║   ",
        "   ╚═╝   ",
    ],
    "R": [
        "██████╗ ",
        "██╔══██╗",
        "██████╔╝",
        "██╔══██╗",
        "██║  ██║",
        "╚═╝  ╚═╝",
    ],
    "A": [
        " █████╗ ",
        "██╔══██╗",
        "███████║",
        "██╔══██║",
        "██║  ██║",
        "╚═╝  ╚═╝",
    ],
    "V": [
        "██╗   ██╗",
        "██║   ██║",
        "██║   ██║",
        "╚██╗ ██╔╝",
        " ╚████╔╝ ",
        "  ╚═══╝  ",
    ],
    "E": [
        "███████╗",
        "██╔════╝",
        "█████╗  ",
        "██╔══╝  ",
        "███████╗",
        "╚══════╝",
    ],
    " ": [
        "  ",
        "  ",
        "  ",
        "  ",
        "  ",
        "  ",
    ],
}

BANNER_NARROW = ["LINUX TRAVELLER"]


def _compose(text: str) -> list[str]:
    rows = [""] * 6
    for ch in text.upper():
        glyph = _GLYPHS.get(ch) or _GLYPHS[" "]
        for i, line in enumerate(glyph):
            rows[i] += line
    return [line.rstrip() for line in rows]


BANNER_WIDE = _compose("LINUX TRAVELLER")
BANNER_MID = _compose("TRAVELLER")


def banner(cols: int) -> list[str]:
    """Pick the bulkiest filled title that fits."""
    room = max(20, int(cols) - 2)
    for art in (BANNER_WIDE, BANNER_MID):
        width = max(len(line) for line in art)
        if width <= room:
            return list(art)
    return list(BANNER_NARROW)
