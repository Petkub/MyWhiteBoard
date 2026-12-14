#!/usr/bin/env python3
"""MyWhiteBoard (native): a GTK3/Cairo handwriting notebook built on QuickInk's pen.

Why native: the Electron app only ever received pen positions rounded to whole screen
pixels (Chromium on X11), so its ink could never feel like QuickInk. GTK reads the
tablet's sub-pixel position + pressure directly, exactly like QuickInk does.

Notebooks are the same .whiteboard files in ~/Documents/MyWhiteBoard.
`mywhiteboard --help` prints the shortcuts; ? shows them in the app.
"""

import json
import math
import os
import random
import sys
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mwb_model as model  # noqa: E402
import mwb_render as R  # noqa: E402

APP_ID = "dev.petkub.MyWhiteBoard"
STATE_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                         "mywhiteboard")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
THUMB_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
                         "mywhiteboard", "thumbs")

COLORS = [
    ("Black", "#111111"), ("Red", "#d62828"), ("Blue", "#1d3fb6"), ("Green", "#2f9e44"),
    ("Purple", "#7048e8"), ("Pink", "#e64980"), ("Orange", "#f08c00"), ("Yellow", "#fde047"),
]
# (name, tooltip, key). "shape" draws whichever SHAPES entry is picked.
TOOLS = [
    ("pen", "Pen", "p"), ("highlighter", "Highlighter", "m"), ("eraser", "Eraser", "e"),
    ("shape", "Shapes", ""), ("lock", "Lock / unlock ink", "u"), ("laser", "Laser pointer", "x"),
    ("pan", "Move the page", "n"),
]
SHAPES = [("line", "Line", "l"), ("arrow", "Arrow", "a"), ("rect", "Rectangle", "r"),
          ("ellipse", "Ellipse", "o"), ("table", "Table / grid", "t")]
SHAPE_KIND = {"line": "line", "arrow": "arrow", "rect": "rect", "ellipse": "circle", "table": "grid"}
MAX_TABLE = 30   # most rows / columns a table can have
# Widths are SCREEN px at the zoom you draw at (like QuickInk), stored in page units.
DEFAULT_WIDTH = {"pen": 2, "highlighter": 16, "eraser": 20}
DEFAULT_COLOR = {"pen": 0, "highlighter": 7}
# Thin / medium / thick quick picks per tool (shapes use the pen's).
SIZE_PRESETS = {"pen": (1, 2, 4), "highlighter": (10, 16, 28), "eraser": (12, 24, 48)}
TOOL_LABEL = {"pen": "Pen", "highlighter": "Highlighter", "eraser": "Eraser", "laser": "Laser pointer",
              "lock": "Lock — drag a box over ink (click: one stroke). Again to unlock",
              "pan": "Move the page", "line": "Line", "arrow": "Arrow", "rect": "Rectangle",
              "ellipse": "Ellipse", "table": "Table"}

# Retro JRPG look (2026-12-13): blue menu windows over a night pixel scene, gold for
# whatever is picked. One look only (the light / dark glass switch is gone). Windows
# are opaque, so nothing under them is blurred: a pen redraw is one blit + the ink.
PALETTE = {"icon": (0.89, 0.91, 0.98), "shadow": 0.9, "well": (0.04, 0.06, 0.21, 1),
           "ring": (0.93, 0.95, 1, 0.85)}


def pal():
    return PALETTE
MIN_WIDTH, MAX_WIDTH = 1, 60
WIDTH_STEPS = [1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 18, 22, 26, 30, 36, 42, 50, 60]
MIN_ZOOM, MAX_ZOOM = 0.2, 8.0
SCROLL_STEP = 60
LASER_LIFE = 0.7
LASER_WIDTH = 7
UNDO_LIMIT = 200
SAVE_DELAY_MS = 800
EDGE = 24
GAP_EDGE = 12     # floating panels sit this far from the window edges

HELP = [
    ("Tools", [(key.upper(), tip) for _n, tip, key in TOOLS if key]
     + [(key.upper(), tip) for _n, tip, key in SHAPES] + [
        ("Shift + pen", "Straight line (pen & highlighter)"),
        ("U then drag", "Lock what the box touches (click: one stroke). Again to unlock"),
        ("Shift + drag", "Snap shapes: 45° lines, squares, circles"),
        ("Pen eraser end", "Erases, whatever tool is picked"),
    ]),
    ("Table (T)", [
        ("↑  ↓", "More / fewer rows (also while dragging)"),
        ("←  →", "Fewer / more columns"),
        ("Shift + drag", "Square cells"),
    ]),
    ("Colour & size", [
        ("1 – 8", ", ".join(name for name, _ in COLORS)),
        ("[  ]", "Thinner / thicker"),
        ("S", f"Type a size ({MIN_WIDTH}–{MAX_WIDTH} px), Enter to set"),
    ]),
    ("Edit", [
        ("Ctrl+Z", "Undo"),
        ("Ctrl+Shift+Z  Ctrl+Y", "Redo"),
    ]),
    ("Pictures", [
        ("Ctrl+V", "Paste a picture or screenshot (or drop image files on the page)"),
        ("Right-click", "Select a picture: drag it to move, a corner to resize"),
        ("Delete", "Remove the selected picture · Esc deselects"),
    ]),
    ("Pages", [
        ("PgDn  →", "Next page"),
        ("PgUp  ←", "Previous page"),
        ("G", "Show / hide the page strip"),
        ("Ctrl+Enter", "New page after this one"),
        ("Ctrl+I", "Add pages from a PDF"),
        ("Ctrl+E", "Export the notebook as PDF"),
    ]),
    ("View", [
        ("Space  Middle-drag", "Hold / drag to pan with any tool"),
        ("Scroll  Shift+scroll", "Pan up-down / left-right"),
        ("Ctrl+scroll", "Zoom around the pointer"),
        ("Ctrl+=  Ctrl+-", "Zoom in / out"),
        ("Ctrl+0", "Fit the page"),
        ("F11", "Full screen"),
        ("H", "Hide / show the toolbar"),
    ]),
    ("App", [
        ("Ctrl+W", "Back to the library"),
        ("?", "Show / hide this help"),
    ]),
]
LIBRARY_KEYS = "Library: Ctrl+N new notebook · Ctrl+F or just type to search · Enter opens the first match"
HELP_NOTES = [
    "Locked ink can't be erased or cleared: lock a table or a slide's notes, then write around it.",
    "Pen ink is QuickInk's: exactly under the tip, width from pressure only.",
    "Sizes are screen px at the zoom you write at, like QuickInk.",
    "Everything saves by itself to ~/Documents/MyWhiteBoard.",
]

CSS = b"""
/* ===== Retro JRPG: blue menu windows (".glass" is the window class) over the night
   pixel scene that cairo paints (paint_night). Gold = picked / primary / progress. ===== */
* { font-family: "Chakra Petch", "Noto Sans Thai", "Noto Sans", sans-serif; }
.mwb-root, .mwb-lib { color: #ffffff; }

.glass, .mwb-dialog-box {
  background-color: #1d3086;
  background-image: linear-gradient(to bottom, #3d5fc9 0%, #2643a6 9%, #1d3086 55%, #16225f 100%);
  border: 2px solid rgba(236, 241, 255, 0.92); border-radius: 10px; padding: 6px;
  box-shadow: inset 0 1px rgba(255, 255, 255, 0.35), inset 0 0 0 1px rgba(117, 132, 189, 0.55),
              0 12px 28px rgba(5, 8, 30, 0.45);
  color: #ffffff; text-shadow: 1px 1px #0a0f2e;
}
.glass.toast { padding: 10px 16px; }
.glass.dock { padding: 10px 12px; }
.glass.help { padding: 24px 28px 20px 28px; }

/* buttons inside windows: flat until hovered, glossy gold when picked */
.glass button {
  background-color: transparent; background-image: none; border: 2px solid transparent;
  box-shadow: none; text-shadow: 1px 1px #0a0f2e; -gtk-icon-shadow: none; outline: none;
  border-radius: 8px; padding: 0 1px; min-width: 34px; min-height: 36px; color: #e2e7fb;
}
.glass button:hover { background-color: rgba(255, 255, 255, 0.10); }
.glass button:checked {
  background-image: linear-gradient(to bottom, #fff3b0, #ffe27a 50%, #e8b72c);
  border-color: #fff6c9; color: #231a08; text-shadow: none;
  box-shadow: inset 0 1px rgba(255, 255, 255, 0.8), 0 2px #8a6410;
}
.glass button.swatch { min-width: 24px; }
.glass button.swatch:checked {
  background-image: none; background-color: transparent; border-color: #ffe27a; box-shadow: none;
}
.glass button:disabled { opacity: 0.4; }
.glass button.title { font-weight: bold; font-size: 16px; padding: 0 12px; color: #ffffff; }
.glass-sep {
  min-width: 2px; margin: 6px 4px;
  background-image: linear-gradient(to bottom, rgba(236, 241, 255, 0), rgba(236, 241, 255, 0.45),
                                    rgba(236, 241, 255, 0));
}
.glass-hint { font-size: 12px; margin: 0 6px; color: #b0b9e8; }
.lbl { font-size: 12px; font-weight: bold; letter-spacing: 2px; color: #ffe27a; margin: 0 8px 0 6px; }
.glass .unit { font-size: 13px; margin: 0 4px 0 4px; color: #c3cbef; }

/* plain (secondary) / gold (primary) / red-outline (destructive) buttons */
button.btn, .glass button.btn, .glass button.mwb-card-menu {
  background-color: #1e2f80; background-image: linear-gradient(to bottom, #2c48ae, #1e2f80);
  border: 2px solid rgba(236, 241, 255, 0.92); border-radius: 8px; color: #ffffff;
  box-shadow: inset 0 1px rgba(255, 255, 255, 0.3); text-shadow: 1px 1px #0a0f2e;
  min-height: 34px; padding: 0 14px; font-weight: 500;
}
button.btn:hover, .glass button.btn:hover, .glass button.mwb-card-menu:hover {
  background-image: linear-gradient(to bottom, #3a5ac8, #27399a);
}
.glass button.btn:checked { color: #ffe27a; border-color: #ffe27a; }
button.btn-p {
  background-color: #ffe27a; background-image: linear-gradient(to bottom, #fff3b0, #ffe27a 50%, #e8b72c);
  border: 2px solid #fff6c9; border-radius: 8px; color: #231a08; font-weight: bold; text-shadow: none;
  box-shadow: inset 0 1px rgba(255, 255, 255, 0.8), 0 2px #8a6410; min-height: 36px; padding: 0 18px;
}
button.btn-p:hover { background-image: linear-gradient(to bottom, #fff8cc, #ffe98f 50%, #f0c440); }
button.btn-p label { color: #231a08; text-shadow: none; }
button.btn-del, .glass button.btn-del {
  background-color: rgba(251, 113, 133, 0.08); background-image: none; border: 2px solid #fb7185;
  border-radius: 8px; color: #ffd1d9; min-height: 34px; padding: 0 14px; font-weight: 600;
  box-shadow: none; text-shadow: 1px 1px #0a0f2e;
}
button.btn-del:hover, .glass button.btn-del:hover { background-color: rgba(251, 113, 133, 0.22); }

/* segmented toggle: one dark bar, only the picked option is gold */
.seg { background-color: #0d1440; border: 1px solid #7584bd; border-radius: 9px; padding: 2px; }
.seg button, .glass .seg button {
  min-width: 54px; min-height: 30px; border-radius: 6px; border: none; color: #c3cbef; font-size: 13px;
  background-image: none; background-color: transparent; box-shadow: none; padding: 0 6px;
}
.seg button:hover, .glass .seg button:hover { background-color: rgba(255, 255, 255, 0.08); }
.seg button:checked, .seg button.on, .glass .seg button:checked {
  background-image: linear-gradient(to bottom, #fff3b0, #ffe27a 50%, #e8b72c);
  color: #231a08; font-weight: bold; text-shadow: none; box-shadow: inset 0 1px rgba(255, 255, 255, 0.8);
}
.seg button.on label { color: #231a08; text-shadow: none; }

/* dark inset fields */
entry.num, entry.field, entry.mwb-search {
  background-color: #0e1648; background-image: linear-gradient(to bottom, #0a1036, #121b55);
  border: 2px solid rgba(236, 241, 255, 0.92); border-radius: 8px; color: #ffffff;
  box-shadow: inset 0 2px 5px rgba(0, 0, 0, 0.55); caret-color: #ffe27a; text-shadow: none;
}
entry.num { padding: 0 4px; min-height: 30px; font-weight: 600; }
entry.field, entry.mwb-search { min-height: 38px; padding: 0 10px; font-size: 15px; }
entry.num.editing, entry.field:focus, entry.mwb-search:focus {
  border-color: #ffe27a; box-shadow: inset 0 2px 5px rgba(0, 0, 0, 0.55), 0 0 0 3px rgba(255, 226, 122, 0.25);
}
entry.mwb-search image { color: #8f99c9; }
entry selection { background-color: #ffe27a; color: #231a08; }

/* page dock tiles */
.tile { border-radius: 8px; padding: 4px; border: 2px solid transparent; }
.tile:hover { background-color: rgba(255, 255, 255, 0.08); }
.tile.current { border-color: #ffe27a; background-color: rgba(255, 226, 122, 0.14); }
.tile-num { font-size: 12px; color: #b0b9e8; }
.tile.current .tile-num { color: #ffe27a; font-weight: bold; }

/* name tab on a window (toasts, dialogs) */
.tab { font-size: 12px; font-weight: bold; letter-spacing: 2px; color: #ffe27a; }
.tab.bad { color: #fb7185; }

/* help card */
.help-title { font-size: 24px; font-weight: bold; }
.help-head { font-size: 12px; font-weight: bold; letter-spacing: 2px; color: #ffe27a; margin-bottom: 2px; }
.dim { color: #b0b9e8; }
.key {
  font-family: "JetBrains Mono", "JetBrainsMono Nerd Font Mono", monospace; font-size: 12px; font-weight: bold;
  border-radius: 4px; padding: 1px 6px; background-color: #0d1440; border: 1px solid #7584bd;
  color: #ffe27a; text-shadow: none;
}
.inset {
  background-color: #0e1648; background-image: linear-gradient(to bottom, #05082a, #121b55);
  border: 1px solid rgba(117, 132, 189, 0.7); border-radius: 8px; padding: 10px 14px; text-shadow: none;
  color: #e2e7fb;
}

/* menus (popovers + right-click menus) are windows too */
popover.background {
  background-color: #1d3086;
  background-image: linear-gradient(to bottom, #3d5fc9 0%, #2643a6 9%, #1d3086 55%, #16225f 100%);
  border: 2px solid rgba(236, 241, 255, 0.92); border-radius: 10px; color: #e2e7fb;
  box-shadow: 0 12px 28px rgba(5, 8, 30, 0.45); text-shadow: 1px 1px #0a0f2e;
}
popover.background { padding: 0; }
popover label { color: #e2e7fb; }
/* the menu box paints the window itself, so menus look right even where GTK skips
   the popover's own background (seen on Broadway) */
.menu {
  padding: 6px; border-radius: 8px; background-color: #1d3086;
  background-image: linear-gradient(to bottom, #3d5fc9 0%, #2643a6 9%, #1d3086 55%, #16225f 100%);
}
popover button.menuitem, popover modelbutton {
  background-image: none; background-color: transparent; border: none; box-shadow: none;
  border-radius: 6px; min-height: 36px; padding: 0 12px; color: #e2e7fb; text-shadow: 1px 1px #0a0f2e;
}
popover button.menuitem:hover, popover modelbutton:hover {
  background-image: linear-gradient(to right, rgba(255, 226, 122, 0.24), rgba(255, 226, 122, 0.02));
}
popover button.menuitem:hover label.item, popover modelbutton:hover label { color: #ffffff; }
popover button.menuitem.danger label.item { color: #fb7185; }
popover separator { background-color: rgba(236, 241, 255, 0.25); min-height: 1px; margin: 4px 6px; }
menu, .context-menu {
  background-color: #1d3086;
  background-image: linear-gradient(to bottom, #3d5fc9 0%, #2643a6 9%, #1d3086 55%, #16225f 100%);
  border: 2px solid rgba(236, 241, 255, 0.92); padding: 6px; color: #e2e7fb;
}
menu menuitem { padding: 8px 14px; border-radius: 6px; color: #e2e7fb; text-shadow: 1px 1px #0a0f2e; }
menu menuitem:hover {
  background-image: linear-gradient(to right, rgba(255, 226, 122, 0.24), rgba(255, 226, 122, 0.02));
  color: #ffffff;
}
tooltip {
  background-color: #16225f; border: 1px solid rgba(236, 241, 255, 0.92); border-radius: 6px;
  color: #ffffff; text-shadow: none;
}
tooltip label { font-size: 13px; }

/* dialogs: an undecorated window holding one blue window */
window.mwb-dialog, dialog.mwb-dialog { background-color: transparent; background-image: none; }
window.mwb-dialog.solid, dialog.mwb-dialog.solid { background-color: #16225f; }
.mwb-dialog-box { padding: 18px 22px 18px 22px; margin: 18px; }
.dialog-title { font-size: 20px; font-weight: bold; color: #ffffff; }
.dialog-text { font-size: 14px; color: #e2e7fb; }
progressbar trough {
  min-height: 14px; border-radius: 99px; border: 2px solid #cfd4e6;
  background-color: #0b1140; background-image: linear-gradient(to bottom, #05082a, #121b55);
  box-shadow: inset 0 2px 4px rgba(0, 0, 0, 0.6);
}
progressbar progress {
  min-height: 14px; border-radius: 99px; border: none;
  background-image: linear-gradient(to bottom, #fffbe0 0%, #ffe27a 30%, #e8b72c 65%, #b88310 100%);
}

/* themed scrollbars: dark capsule track, gold thumb */
scrollbar { background-color: transparent; background-image: none; border: none; }
scrollbar trough {
  background-image: linear-gradient(to right, #05082a, #121b55); border: 1px solid rgba(207, 212, 230, 0.55);
  border-radius: 99px; min-width: 12px; min-height: 12px;
}
scrollbar.horizontal trough { background-image: linear-gradient(to bottom, #05082a, #121b55); }
scrollbar slider {
  background-image: linear-gradient(to right, #fffbe0 0%, #ffe27a 30%, #e8b72c 65%, #b88310 100%);
  background-color: transparent; border: 2px solid transparent; background-clip: padding-box;
  border-radius: 99px; min-width: 8px; min-height: 40px;
}
scrollbar.horizontal slider {
  background-image: linear-gradient(to bottom, #fffbe0 0%, #ffe27a 30%, #e8b72c 65%, #b88310 100%);
  min-width: 40px; min-height: 8px;
}

/* library */
.lib-head { padding: 8px 12px 8px 16px; }
.logo { font-size: 20px; font-weight: bold; }
.logo-chip {
  font-size: 20px; font-weight: bold; background-color: #ffe27a; color: #231a08; text-shadow: none;
  border-radius: 3px; padding: 0 6px; margin-left: 3px;
}
.lib-title-box { padding: 16px 22px; }
.mwb-lib-title { font-size: 30px; font-weight: bold; }
.mwb-lib-sub { font-size: 14px; color: #c3cbef; }
.mwb-lib-keys { font-size: 13px; color: #c3cbef; }
.mwb-card { padding: 10px 10px 14px 10px; }
.mwb-card:hover { border-color: #ffe27a; }
.mwb-card-title { font-weight: 600; font-size: 16px; }
.mwb-card-date { font-size: 12px; color: #b0b9e8; }
.tag {
  font-size: 12px; font-weight: bold; background-color: #2a3f9a; color: #e2e7fb; border-radius: 4px;
  padding: 1px 8px; box-shadow: inset 0 1px rgba(255, 255, 255, 0.22), 0 1px rgba(0, 0, 0, 0.45);
}
.glass button.mwb-card-menu { min-width: 34px; min-height: 34px; padding: 0; }
.mwb-empty { font-size: 15px; margin: 40px; padding: 18px 24px; }
flowbox, flowboxchild { background: none; }
flowboxchild { padding: 6px; }
scrolledwindow, viewport { background: none; border: none; }
"""


def help_text():
    lines = ["MyWhiteBoard — handwriting notebook on QuickInk's pen", ""]
    for title, rows in HELP:
        lines.append(title)
        lines += [f"  {keys:<22}{desc}" for keys, desc in rows]
        lines.append("")
    return "\n".join(lines + HELP_NOTES)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(state, f)
    except OSError:
        pass


def latin_keyval(widget, event):
    """Shortcuts follow the physical key, so they work on the Thai layout too."""
    if Gdk.keyval_to_unicode(event.keyval) < 0x80:
        return event.keyval
    keymap = Gdk.Keymap.get_for_display(widget.get_display())
    for group in range(4):
        ok, keyval, *_ = keymap.translate_keyboard_state(event.hardware_keycode, event.state, group)
        if ok and 0 < Gdk.keyval_to_unicode(keyval) < 0x80:
            return keyval
    return event.keyval


def add_class(widget, *names):
    ctx = widget.get_style_context()
    for name in names:
        ctx.add_class(name)
    return widget


# --------------------------------------------------------------------------
# Toolbar icons (cairo, crisp + theme-independent; QuickInk's set)
# --------------------------------------------------------------------------

# 12 x 12 pixel icons (same maps as the approved design canvas)
PIXEL_ICONS = {
    "pen": [
        "..........#.", ".........###", "........###.", ".......###..",
        "......###...", ".....###....", "....###.....", "...###......",
        "..###.......", "..##........", ".#..........", "............",
    ],
    "highlighter": [
        ".......##...", "......####..", ".....#####..", "....#####...",
        "...#####....", "..#####.....", "..####......", ".#.##.......",
        "##..........", "............", "############", "############",
    ],
    "eraser": [
        "......###...", ".....#####..", "....#######.", "...#######..",
        "..#.#####...", ".#...###....", "#...###.....", ".#.###......",
        "..###.......", "............", "############", "............",
    ],
    "shape": [
        "####........", "#..#........", "#..#........", "####........",
        "......#.....", ".....###....", "....#...#...", "...#.....#..",
        "..#.......#.", ".#####...###", "............", "............",
    ],
    "lock": [
        "...######...", "..##....##..", "..#......#..", "..#......#..",
        ".##########.", ".##########.", ".####..####.", ".####..####.",
        ".#####.####.", ".##########.", ".##########.", "............",
    ],
    "laser": [
        ".....##.....", ".....##.....", "..#..##..#..", "...#....#...",
        "............", "###..##..###", "###..##..###", "............",
        "...#....#...", "..#..##..#..", ".....##.....", ".....##.....",
    ],
    "pan": [
        ".....##.....", "....####....", ".....##.....", ".....##.....",
        "..#..##..#..", "############", "############", "..#..##..#..",
        ".....##.....", ".....##.....", "....####....", ".....##.....",
    ],
    "undo": [
        "....#.......", "...##.......", "..#######...", "...##....#..",
        "....#.....#.", "..........#.", "..........#.", ".........#..",
        "...######...", "............", "............", "............",
    ],
    "redo": [
        ".......#....", ".......##...", "...#######..", "..#....##...",
        ".#.....#....", ".#..........", ".#..........", "..#.........",
        "...######...", "............", "............", "............",
    ],
    "pages": [
        "#####.#####.", "#...#.#...#.", "#...#.#...#.", "#####.#####.",
        "............", "#####.#####.", "#...#.#...#.", "#...#.#...#.",
        "#####.#####.", "............", "............", "............",
    ],
    "menu": [
        "............", "############", "############", "............",
        "............", "############", "############", "............",
        "............", "############", "############", "............",
    ],
    "help": [
        "...######...", "..##....##..", "..##....##..", "........##..",
        ".......##...", ".....##.....", ".....##.....", "............",
        ".....##.....", ".....##.....", "............", "............",
    ],
    "book": [
        "##########..", "#........##.", "#.######.#.#", "#........#.#",
        "#.#####..#.#", "#........#.#", "#.######.#.#", "#........#.#",
        "##########.#", ".#........##", "..##########", "............",
    ],
    "back": [
        ".....#......", "....##......", "...###......", "..#########.",
        ".##########.", "..#########.", "...###......", "....##......",
        ".....#......", "............", "............", "............",
    ],
    "search": [
        "..#####.....", ".#.....#....", "#.......#...", "#.......#...",
        "#.......#...", ".#.....#....", "..######....", ".......###..",
        "........###.", ".........##.", "............", "............",
    ],
    "dots": [
        "............", "............", "............", "............",
        "............", ".##..##..##.", ".##..##..##.", "............",
        "............", "............", "............", "............",
    ],
    "line": [
        "............", "..........##", ".........##.", "........##..",
        ".......##...", "......##....", ".....##.....", "....##......",
        "...##.......", "..##........", ".##.........", "............",
    ],
    "arrow": [
        ".......#####", "........####", ".........###", "........####",
        ".......##.##", "......##...#", ".....##.....", "....##......",
        "...##.......", "..##........", ".##.........", "............",
    ],
    "rect": [
        "............", "############", "#..........#", "#..........#",
        "#..........#", "#..........#", "#..........#", "#..........#",
        "#..........#", "############", "............", "............",
    ],
    "ellipse": [
        "............", "....####....", "..##....##..", ".#........#.",
        "#..........#", "#..........#", "#..........#", ".#........#.",
        "..##....##..", "....####....", "............", "............",
    ],
    "table": [
        "############", "#...#...#..#", "#...#...#..#", "############",
        "#...#...#..#", "#...#...#..#", "############", "#...#...#..#",
        "#...#...#..#", "############", "............", "............",
    ],
    "close": [
        "............", ".##......##.", "..##....##..", "...##..##...",
        "....####....", ".....##.....", "....####....", "...##..##...",
        "..##....##..", ".##......##.", "............", "............",
    ],
}

def draw_tool_icon(cr, name):
    """Pixel icon on a 12 x 12 grid at 2 px per cell, in the colour already set on cr
    (icon_widget sets the button's CSS colour, so a picked tool goes dark on gold)."""
    rows = PIXEL_ICONS.get(name)
    if not rows:
        return
    cr.set_antialias(cairo.ANTIALIAS_NONE)
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            if row[x] == "#":
                start = x
                while x < len(row) and row[x] == "#":
                    x += 1
                cr.rectangle(start * 2, y * 2, (x - start) * 2, 2)
            else:
                x += 1
    cr.fill()


def icon_widget(draw_fn, size=24):
    area = Gtk.DrawingArea()
    area.set_size_request(size, size)
    area.set_halign(Gtk.Align.CENTER)
    area.set_valign(Gtk.Align.CENTER)

    def draw(widget, cr):
        ctx = widget.get_style_context()
        c = ctx.get_color(ctx.get_state())
        cr.set_source_rgba(c.red, c.green, c.blue, c.alpha)
        draw_fn(cr)
        return False
    area.connect("draw", draw)
    return area


def pixel_icon(name, size=24):
    return icon_widget(lambda cr: draw_tool_icon(cr, name), size)


def icon_button(icon, tip, handler):
    btn = Gtk.Button(can_focus=False)
    btn.add(pixel_icon(icon))
    btn.set_tooltip_text(tip)
    btn.connect("clicked", lambda _b: handler())
    return btn


def menu_item(pop, label, handler, key=None, note=None, danger=False):
    """A row in a popover menu: label on the left, its shortcut as a key cap on the
    right; hover is the gold row. Closes the menu, then runs handler."""
    btn = add_class(Gtk.Button(can_focus=False), "menuitem")
    if danger:
        add_class(btn, "danger")
    row = Gtk.Box(spacing=16)
    row.pack_start(add_class(Gtk.Label(label=label, xalign=0), "item"), True, True, 0)
    if key:
        row.pack_end(add_class(Gtk.Label(label=key), "key"), False, False, 0)
    if note:
        row.pack_end(add_class(Gtk.Label(label=note), "dim"), False, False, 0)
    btn.add(row)

    def clicked(_b):
        pop.popdown()
        GLib.idle_add(lambda: handler() and False)
    btn.connect("clicked", clicked)
    return btn


# --------------------------------------------------------------------------
# Night pixel scene (the desk behind the page and the library's background)
# --------------------------------------------------------------------------

def _scene_rects():
    """Stars, moon, three stepped ridges, a castle with lit windows and pines on a
    160 x 90 grid; returned as [(rgb, [(x, y, w, h), ...]), ...] (bottom layer first)."""
    rnd = random.Random(7)
    W, H = 160, 90
    stars, twinkle = [], []        # twinkle = one rect list per star (painted live, see paint_twinkle)
    for i in range(46):
        x, y = rnd.randrange(W), rnd.randrange(44)
        if i % 5 == 0:
            twinkle.append([(x, y, 1, 1)])
        else:
            stars.append((x, y, 1, 1))
    for x, y in ((29, 10), (117, 22), (73, 8)):
        twinkle.append([(x - 1, y, 3, 1), (x, y - 1, 1, 3)])
    moon, cx, cy, r = [], 132, 16, 6.5
    for y in range(int(cy - r), int(cy + r) + 1):
        xs = [x for x in range(int(cx - r), int(cx + r) + 1) if (x + .5 - cx) ** 2 + (y + .5 - cy) ** 2 <= r * r]
        if xs:
            moon.append((xs[0], y, len(xs), 1))
    craters = [(128, 13, 2, 1), (129, 14, 2, 1), (133, 18, 3, 1), (134, 19, 2, 1), (130, 17, 1, 1)]

    def ridge(base, amp, freq, phase):
        out = []
        for x in range(0, W, 2):
            h = round(base + amp * math.sin(x * freq + phase) + amp * 0.45 * math.sin(x * freq * 2.7 + phase * 1.9))
            out.append((x, h, 2, H - h))
        return out
    castle = [(96, 49, 14, 10), (94, 45, 4, 14), (108, 43, 4, 16), (101, 41, 4, 8)] + \
        [(x, 48, 1, 1) for x in range(96, 110, 2)]
    lit = [(102, 44, 2, 2), (109, 47, 1, 2), (95, 49, 1, 2)]
    pines = []
    for px, py in ((6, 66), (18, 67), (40, 65), (58, 68), (84, 70), (122, 73), (140, 67), (152, 68)):
        pines += [(px, py - 10, 1, 2), (px - 1, py - 8, 3, 4), (px - 2, py - 4, 5, 4), (px - 3, py, 7, 2),
                  (px, py + 2, 1, 2)]
    hexrgb = lambda h: tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))  # noqa: E731
    _SCENE["twinkle"] = twinkle
    return [(hexrgb("#ffffff"), stars), (hexrgb("#f3e9c6"), moon),
            (hexrgb("#e2d6ab"), craters), (hexrgb("#2a3466"), ridge(57, 4, 0.045, 0.3)),
            (hexrgb("#1d2550"), ridge(64, 4, 0.06, 2.1) + castle), (hexrgb("#ffe27a"), lit),
            (hexrgb("#141a3a"), ridge(73, 4, 0.05, 4.0)), (hexrgb("#0d1230"), pines)]


_SCENE = {"rects": None, "surf": None, "key": None, "twinkle": [], "boxes": None, "boxes_key": None}


def paint_night(cr, W, H, scale_factor=1):
    """Blit the night scene (rendered once per window size, then cached)."""
    key = (W, H, scale_factor)
    if _SCENE["key"] != key:
        if _SCENE["rects"] is None:
            _SCENE["rects"] = _scene_rects()
        surf = cairo.ImageSurface(cairo.FORMAT_RGB24, max(1, W * scale_factor), max(1, H * scale_factor))
        surf.set_device_scale(scale_factor, scale_factor)
        c = cairo.Context(surf)
        sky = cairo.LinearGradient(0, 0, 0, H)
        for stop, hexcode in ((0, "#0f1636"), (0.4, "#1c2758"), (0.7, "#2e3470"), (1, "#3a3a72")):
            sky.add_color_stop_rgb(stop, *R.hex_rgb(hexcode))
        c.set_source(sky)
        c.paint()
        k, dx, dy = _scene_map(W, H)
        c.translate(dx, dy)
        c.set_antialias(cairo.ANTIALIAS_NONE)
        for rgb, rects in _SCENE["rects"]:
            c.set_source_rgb(*rgb)
            for x, y, w, h in rects:
                x0, y0 = round(x * k), round(y * k)
                c.rectangle(x0, y0, round((x + w) * k) - x0, round((y + h) * k) - y0)
            c.fill()
        _SCENE["surf"], _SCENE["key"] = surf, key
    cr.set_source_surface(_SCENE["surf"], 0, 0)
    cr.paint()


def _scene_map(W, H):
    """preserveAspectRatio="xMidYMax slice": cover the window, anchored to the bottom."""
    k = max(W / 160, H / 90)
    return k, round((W - 160 * k) / 2), round(H - 90 * k)


def _star_boxes(W, H):
    """Each twinkling star in window pixels: [(bbox, [rects])], cached per window size."""
    if _SCENE["rects"] is None:
        _SCENE["rects"] = _scene_rects()
    if _SCENE["boxes_key"] != (W, H):
        k, dx, dy = _scene_map(W, H)
        boxes = []
        for star in _SCENE["twinkle"]:
            rects = []
            for x, y, w, h in star:
                x0, y0 = round(x * k), round(y * k)
                rects.append((dx + x0, dy + y0, round((x + w) * k) - x0, round((y + h) * k) - y0))
            bx0, by0 = min(r[0] for r in rects), min(r[1] for r in rects)
            bx1, by1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
            boxes.append(((bx0, by0, bx1 - bx0, by1 - by0), rects))
        _SCENE["boxes"], _SCENE["boxes_key"] = boxes, (W, H)
    return _SCENE["boxes"]


TWINKLE_PERIOD = 2.4                          # s, same as the design canvas' CSS twinkle
TWINKLE_LEVELS = (1.0, 0.78, 0.55, 0.35, 0.2)  # stepped like pixel art, so few repaints


def paint_twinkle(cr, W, H, levels):
    """Draw the twinkling stars over the (star-less) cached scene at their current levels."""
    boxes = _star_boxes(W, H)
    cr.save()
    cr.set_antialias(cairo.ANTIALIAS_NONE)
    for i, (_bbox, rects) in enumerate(boxes):
        cr.set_source_rgba(1, 0.953, 0.769, levels[i] if i < len(levels) else 1)
        for r in rects:
            cr.rectangle(*r)
        cr.fill()
    cr.restore()


def _rect_inside(a, b):
    return b[0] <= a[0] and b[1] <= a[1] and a[0] + a[2] <= b[0] + b[2] and a[1] + a[3] <= b[1] + b[3]


class Twinkle:
    """Fades a few stars of the night scene (1 → 0.2 → 1 every 2.4 s, each star with its own
    phase). A 10 Hz tick repaints only the small boxes of stars whose level changed and that
    no window (or the page) hides. Paused while `paused()` is true (pen down) and when GTK
    animations are off (reduced motion: stars stay lit)."""

    def __init__(self, widget, root, paused=lambda: False, covers=lambda: ()):
        self.widget, self.root, self.paused, self.covers = widget, root, paused, covers
        self.levels = [1.0] * 64
        self.glass, self.glass_t = [], 0.0
        self.timer = GLib.timeout_add(100, self._tick)
        widget.connect("destroy", lambda *_: self.timer and GLib.source_remove(self.timer))

    @staticmethod
    def enabled():
        st = Gtk.Settings.get_default()
        return st is None or st.props.gtk_enable_animations

    def _glass_rects(self):
        """Window rects (widget coords) of mapped .glass widgets, clipped by their parents
        (so scrolled-away cards don't count). Refreshed at most once a second."""
        now = time.monotonic()
        if now - self.glass_t < 1.0:
            return self.glass
        out = []

        def walk(w, clip):
            if not w.get_mapped():
                return
            a = w.get_allocation()
            pt = w.translate_coordinates(self.widget, 0, 0)
            if pt is None:
                return
            x0, y0 = max(pt[0], clip[0]), max(pt[1], clip[1])
            x1, y1 = min(pt[0] + a.width, clip[2]), min(pt[1] + a.height, clip[3])
            if x0 >= x1 or y0 >= y1:
                return
            if w.get_style_context().has_class("glass"):
                out.append((x0, y0, x1 - x0, y1 - y0))
                return
            if isinstance(w, Gtk.Container):
                for ch in w.get_children():
                    walk(ch, (x0, y0, x1, y1))
        walk(self.root, (-10 ** 6, -10 ** 6, 10 ** 6, 10 ** 6))
        self.glass, self.glass_t = out, now
        return out

    def _tick(self):
        w = self.widget
        if not (self.enabled() and w.get_mapped()) or self.paused():
            return True
        gw = w.get_window()
        if gw is not None and gw.get_toplevel().get_state() & Gdk.WindowState.ICONIFIED:
            return True
        boxes = _star_boxes(w.get_allocated_width(), w.get_allocated_height())
        t = time.monotonic() / TWINKLE_PERIOD
        hidden = None
        for i, (bbox, _rects) in enumerate(boxes):
            a = 0.6 + 0.4 * math.cos(2 * math.pi * (t + i * 0.381966))   # 1 … 0.2, own phase
            lv = min(TWINKLE_LEVELS, key=lambda v: abs(v - a))
            if lv == self.levels[i]:
                continue
            self.levels[i] = lv
            if hidden is None:
                hidden = list(self._glass_rects()) + list(self.covers())
            if not any(_rect_inside(bbox, c) for c in hidden):
                w.queue_draw_area(*bbox)
        return True


class NumberBox:
    """QuickInk's typed-number box: click (or S), type, Enter; Esc cancels; scroll steps.
    Keys are handled by hand so digits work on the Thai layout too."""

    def __init__(self, editor, name, unit, get, set_, step, tip):
        self.editor, self.name, self.unit = editor, name, unit
        self.get, self.set, self.step = get, set_, step
        entry = self.entry = Gtk.Entry(width_chars=2, max_width_chars=2, max_length=2,
                                       xalign=0.5, valign=Gtk.Align.CENTER)
        add_class(entry, "num")
        entry.set_tooltip_text(tip)
        entry.add_events(Gdk.EventMask.SCROLL_MASK)
        entry.connect("focus-in-event", self._focus_in)
        entry.connect("focus-out-event", lambda *_: self.commit() or False)
        entry.connect("activate", lambda *_: self.end_edit(commit=True))
        entry.connect("scroll-event", self._scroll)
        self.refresh()

    def refresh(self):
        if not self.entry.has_focus():
            self.entry.set_text(str(self.get()))

    def _editing(self, on):
        ctx = self.entry.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("editing")

    def _focus_in(self, entry, _event):
        self._editing(True)
        GLib.idle_add(lambda: entry.has_focus() and entry.select_region(0, -1) and False)
        return False

    def start_edit(self):
        self.entry.grab_focus()
        self.entry.select_region(0, -1)

    def commit(self):
        text = self.entry.get_text().strip()
        if text.isdigit():
            self.set(int(text))
        self.entry.set_text(str(self.get()))
        self._editing(False)

    def end_edit(self, commit):
        if commit:
            self.commit()
        else:
            self.entry.set_text(str(self.get()))
        self.entry.select_region(0, 0)
        top = self.entry.get_toplevel()
        if isinstance(top, Gtk.Window):
            top.set_focus(None)
        self._editing(False)

    def _scroll(self, _w, event):
        ok, _dx, dy = event.get_scroll_deltas()
        if event.direction == Gdk.ScrollDirection.UP or (ok and dy < 0):
            self.step(+1)
        elif event.direction == Gdk.ScrollDirection.DOWN or (ok and dy > 0):
            self.step(-1)
        return True

    def key(self, key):
        entry = self.entry
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_Tab):
            self.end_edit(commit=True)
        elif key == Gdk.KEY_Escape:
            self.end_edit(commit=False)
        elif key in (Gdk.KEY_Up, Gdk.KEY_Down):
            self.step(+1 if key == Gdk.KEY_Up else -1)
            entry.set_text(str(self.get()))
            entry.select_region(0, -1)
        elif key == Gdk.KEY_BackSpace:
            bounds = entry.get_selection_bounds()
            entry.set_text("" if bounds else entry.get_text()[:-1])
            entry.set_position(-1)
        elif Gdk.KEY_0 <= key <= Gdk.KEY_9 or Gdk.KEY_KP_0 <= key <= Gdk.KEY_KP_9:
            digit = str(key - (Gdk.KEY_0 if key <= Gdk.KEY_9 else Gdk.KEY_KP_0))
            text = "" if entry.get_selection_bounds() else entry.get_text()
            entry.set_text((text + digit)[-2:])
            entry.set_position(-1)
        return True


# --------------------------------------------------------------------------
# Saving (background thread, newest snapshot always wins)
# --------------------------------------------------------------------------

class Saver:
    def __init__(self):
        self.lock = threading.Lock()
        self.written = 0
        self.gen = 0
        self.error = None

    def snapshot(self, doc):
        nb = doc["notebook"]
        pages = [dict(p, strokes=list(p.get("strokes") or [])) for p in nb["pages"]]
        return {"format": doc["format"], "exported": doc.get("exported"),
                "notebook": dict(nb, pages=pages)}

    def save_async(self, doc, path):
        self.gen += 1
        gen, snap = self.gen, self.snapshot(doc)
        threading.Thread(target=self._write, args=(gen, snap, path), daemon=True).start()

    def save_now(self, doc, path):
        self.gen += 1
        self._write(self.gen, self.snapshot(doc), path)

    def _write(self, gen, snap, path):
        with self.lock:
            if gen < self.written:
                return
            try:
                model.save(snap, path)
                self.written = gen
                self.error = None
            except OSError as e:
                self.error = str(e)


# --------------------------------------------------------------------------
# Editor: one notebook, one page at a time
# --------------------------------------------------------------------------

class Editor(Gtk.Box):
    """Top bar / page area (canvas + shape bar + toast + help overlays) / page strip."""

    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.doc = None
        self.path = None
        self.cur = 0
        self.cache = R.Cache()
        self.saver = Saver()
        self.save_timer = 0
        self.history = {}           # id(page) -> (page, undo, redo)

        state = load_state()
        tool = state.get("tool", "pen")
        self.shape = state.get("shape", "line")
        if tool in SHAPE_KIND:          # older state stored the shape as the tool
            tool, self.shape = "shape", tool
        if self.shape not in SHAPE_KIND:
            self.shape = "line"
        self.tool = tool if tool in {n for n, _t, _k in TOOLS} else "pen"
        self.widths = dict(DEFAULT_WIDTH, **{k: v for k, v in (state.get("widths") or {}).items()
                                             if isinstance(v, (int, float))})
        self.colors = dict(DEFAULT_COLOR, **{k: v for k, v in (state.get("colors") or {}).items()
                                             if isinstance(v, int) and 0 <= v < len(COLORS)})
        self.strip_open = bool(state.get("strip_open", True))
        self.table_rows = max(1, min(MAX_TABLE, int(state.get("table_rows", 3) or 3)))
        self.table_cols = max(1, min(MAX_TABLE, int(state.get("table_cols", 3) or 3)))
        self.toolbar_hidden = False

        # view: screen = page * scale + (ox, oy)
        self.ox, self.oy, self.scale = 0.0, 0.0, 1.0
        self.layer = None
        self.layer_dirty = True
        self.zoom_timer = 0

        self.current = None
        self.current_snap = False
        self.straight_anchor = None   # index where Shift started a straight pen line
        self.straight_pmax = 0.0      # firmest pressure seen along that line
        self.lock_box = None          # Lock tool drag, screen coords [x0, y0, x1, y1]
        self.erasing = False
        self.erase_last = None
        self.pic = None               # selected picture stroke (move / resize / delete)
        self.pic_drag = None          # {"mode": "move" | corner 0-3, "start": (x, y), "orig": (x, y, w, h)}
        self.erase_checkpointed = False
        self.pan_drag = None
        self.space_down = False
        self.lasering = False
        self.laser_trails = []
        self.laser_timer = 0
        self.toast_timer = 0
        self.thumbs = {}            # id(page) -> (page, version, surface)
        self.thumb_job = 0
        self.thumb_stale_timer = 0

        self.overlay = Gtk.Overlay()
        self.canvas = Gtk.DrawingArea()
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                               | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.SCROLL_MASK
                               | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.canvas.connect("draw", self.on_draw)
        self.canvas.connect("button-press-event", self.on_press)
        self.canvas.connect("motion-notify-event", self.on_motion)
        self.canvas.connect("button-release-event", self.on_release)
        self.canvas.connect("scroll-event", self.on_scroll)
        self.canvas.connect("realize", self.on_canvas_realize)
        self.canvas.connect("size-allocate", self.on_canvas_allocate)
        self.canvas.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.canvas.drag_dest_add_uri_targets()
        self.canvas.drag_dest_add_image_targets()
        self.canvas.connect("drag-data-received", self.on_drop)
        self.overlay.add(self.canvas)
        # stars twinkle; paused while the pen/mouse is down (writing, erasing, panning, dragging)
        self.twinkle = Twinkle(self.canvas, self.overlay,
                               paused=lambda: any(getattr(self, a, None) for a in (
                                   "current", "erasing", "lasering", "lock_box", "pan_drag", "pic_drag")),
                               covers=lambda: [r for r in (self._page_screen_rect(),) if r])

        # Floating blue windows (retro JRPG). Opaque, so nothing under them is blurred.
        # One row: the centre window stays centred while it fits and slides aside instead
        # of overlapping its neighbours in a narrow window. The row lets clicks through to
        # the page; each window catches its own (input-only EventBox).
        self.pill_left, self.pill_center, self.pill_right = self._build_toolbar()
        self.topbar = Gtk.Box(spacing=GAP_EDGE, valign=Gtk.Align.START, margin_top=GAP_EDGE,
                              margin_start=GAP_EDGE, margin_end=GAP_EDGE)

        def catcher(pill):
            box = Gtk.EventBox(visible_window=False, valign=Gtk.Align.START)
            box.add(pill)
            return box
        self.topbar.pack_start(catcher(self.pill_left), False, False, 0)
        self.topbar.pack_end(catcher(self.pill_right), False, False, 0)
        self.topbar.set_center_widget(catcher(self.pill_center))
        self.overlay.add_overlay(self.topbar)
        self.overlay.set_overlay_pass_through(self.topbar, True)
        self.top_pills = (self.pill_left, self.pill_center, self.pill_right)

        self.shapebar = self._build_shapebar()
        self.overlay.add_overlay(self.shapebar)

        self.dock = self._build_strip()
        self.strip = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                  transition_duration=160, reveal_child=self.strip_open,
                                  halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
                                  margin_bottom=GAP_EDGE, margin_start=GAP_EDGE, margin_end=GAP_EDGE)
        self.strip.add(self.dock)
        self.strip.connect("notify::child-revealed", lambda *_: GLib.idle_add(self._after_strip))
        self.overlay.add_overlay(self.strip)

        # toast: a small window; errors get a red "ERROR" name tab
        self.toast = add_class(Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
                                       margin_bottom=GAP_EDGE), "glass", "toast")
        self.toast_tab = add_class(Gtk.Label(label="ERROR"), "tab", "bad")
        self.toast_label = Gtk.Label(wrap=True, max_width_chars=70, xalign=0)
        self.toast.pack_start(self.toast_tab, False, False, 0)
        self.toast.pack_start(self.toast_label, False, False, 0)
        self.toast.show_all()
        self.toast.set_no_show_all(True)
        self.toast.hide()
        self.overlay.add_overlay(self.toast)
        self.overlay.set_overlay_pass_through(self.toast, True)

        self.help = self._build_help()
        self.overlay.add_overlay(self.help)
        self.pack_start(self.overlay, True, True, 0)
        self.static = None          # night scene + shadow + page layer, see _paint_scene
        self.static_key = None
        self.layer_gen = 0          # bumped when ink is drawn straight onto the layer

        self.show_all()
        self._sync_toolbar()

    # ------------------------------------------------------------ notebook

    @property
    def nb(self):
        return self.doc["notebook"]

    @property
    def pages(self):
        return self.nb["pages"]

    @property
    def page(self):
        return self.pages[self.cur]

    def open(self, path):
        self.close()
        self.doc = model.load(path)
        self.path = path
        self.cache.clear()
        self.history = {}
        self.cur = max(0, min(len(self.pages) - 1, int(self.nb.get("current") or 0)))
        self.thumbs = {}
        self._show_title()
        self._rebuild_strip()
        self._page_changed(fit=True)

    def close(self):
        if self.doc is not None:
            self.flush()
        self.doc = None
        self.path = None
        self.current = None
        self.layer = None
        self.cache.clear()
        self.thumbs = {}
        self._rebuild_strip()

    def mark_dirty(self):
        self._touch_thumbs()
        if self.save_timer:
            GLib.source_remove(self.save_timer)
        self.save_timer = GLib.timeout_add(SAVE_DELAY_MS, self._save_tick)

    def _save_tick(self):
        self.save_timer = 0
        if self.doc is not None:
            self.saver.save_async(self.doc, self.path)
            GLib.timeout_add(1500, self._check_save_error)
        return False

    def _check_save_error(self):
        if self.saver.error:
            self.show_toast(f"Could not save: {self.saver.error}", 4000)
        return False

    def flush(self):
        if self.save_timer:
            GLib.source_remove(self.save_timer)
            self.save_timer = 0
            if self.doc is not None:
                self.saver.save_now(self.doc, self.path)

    def _hist(self):
        page = self.page
        hit = self.history.get(id(page))
        if not hit or hit[0] is not page:
            hit = self.history[id(page)] = (page, [], [])
        return hit

    def checkpoint(self):
        _p, undo, redo = self._hist()
        undo.append(list(self.page["strokes"]))
        del undo[:-UNDO_LIMIT]
        redo.clear()

    def undo(self):
        _p, undo, redo = self._hist()
        if undo:
            redo.append(self.page["strokes"])
            self.page["strokes"] = undo.pop()
            self._rerender()
            self.mark_dirty()

    def redo(self):
        _p, undo, redo = self._hist()
        if redo:
            undo.append(self.page["strokes"])
            self.page["strokes"] = redo.pop()
            self._rerender()
            self.mark_dirty()

    # ------------------------------------------------------------ pages

    def go_page(self, index):
        if self.doc is None:
            return
        index = max(0, min(len(self.pages) - 1, index))
        if index == self.cur:
            return
        self.cur = index
        self.nb["current"] = index
        self.mark_dirty()
        self._page_changed(fit=True)

    def _page_changed(self, fit=False):
        self.current = None
        self.pic = self.pic_drag = None
        self.layer = None
        self.layer_dirty = True
        self.pages_label.set_text(f"{self.cur + 1} / {len(self.pages)}")
        locked = bool(self.page.get("bgImage"))
        for btn in self.paper_buttons.values():
            btn.set_sensitive(not locked)
        self._sync_paper()
        self._sync_strip_current()
        if fit:
            self.fit()
        self.canvas.queue_draw()

    def _pages_changed(self, go=None):
        """The page LIST changed (add / move / delete / import)."""
        if go is not None:
            self.cur = max(0, min(len(self.pages) - 1, go))
        self.nb["current"] = self.cur
        self.mark_dirty()
        self._rebuild_strip()
        self._page_changed(fit=True)

    def add_page(self):
        page = self.page
        new = {"bg": "grid" if page.get("bgImage") else page.get("bg", "grid"),
               "ph": page.get("ph"), "strokes": []}
        if page.get("paperColor"):
            new["paperColor"] = page["paperColor"]
        self.pages.insert(self.cur + 1, new)
        self._pages_changed(go=self.cur + 1)
        self.show_toast(f"New page {self.cur + 1}")

    def duplicate_page(self):
        copy = json.loads(json.dumps(model._clean(self.page)))
        self.pages.insert(self.cur + 1, copy)
        self._pages_changed(go=self.cur + 1)
        self.show_toast(f"Copied to page {self.cur + 1}")

    def move_page(self, step):
        to = self.cur + step
        if not 0 <= to < len(self.pages):
            return
        self.pages[self.cur], self.pages[to] = self.pages[to], self.pages[self.cur]
        self._pages_changed(go=to)

    def delete_page(self):
        if not self.confirm(f"Delete page {self.cur + 1}?", "Its ink goes too. This can't be undone."):
            return
        if len(self.pages) == 1:
            self.pages[0] = model.blank_page(self.page.get("bg", "grid"), self.page.get("ph"))
        else:
            del self.pages[self.cur]
        self._pages_changed(go=min(self.cur, len(self.pages) - 1))

    def clear_page(self):
        if not self.page["strokes"]:
            return
        self.checkpoint()
        self.page["strokes"] = [s for s in self.page["strokes"] if s.get("locked")]
        self._rerender()
        self.mark_dirty()
        self.show_toast("Page cleared · Ctrl+Z brings it back")

    def lock_strokes(self, rect=None, point=None):
        """Lock tool: toggle the lock on every stroke the box touches (or, for a click,
        the top stroke under it). If they're all locked already, unlock them. Undoable:
        changed strokes are swapped for copies, so undo snapshots keep the old ones."""
        strokes = self.page["strokes"]
        if rect:
            picked = [s for s in strokes if R.stroke_in_rect(s, rect)]
        else:
            radius = 6 / self.scale
            picked = [s for s in reversed(strokes) if R.stroke_at(s, *point, radius)][:1]
        if not picked:
            self.show_toast("Nothing to lock here · drag a box over some ink")
            return
        lock = not all(s.get("locked") for s in picked)
        self.checkpoint()
        chosen = {id(s) for s in picked}
        new = []
        for s in strokes:
            if id(s) in chosen:
                s = dict(s)
                if lock:
                    s["locked"] = True
                else:
                    s.pop("locked", None)
            new.append(s)
        self.page["strokes"] = new
        self._rerender()
        self.mark_dirty()
        n = len(picked)
        self.show_toast(f"{'Locked' if lock else 'Unlocked'} {n} stroke{'s' * (n > 1)}"
                        + (" · eraser and Clear page skip it" if lock else ""))

    def _draw_lock_marks(self, cr):
        """While Lock is picked: a dashed orange outline round each locked stroke, plus
        the box being dragged."""
        cr.save()
        cr.set_line_width(1.5)
        cr.set_dash([5, 4])
        cr.set_source_rgba(1, 0.62, 0.04, 0.9)
        for st in self.page["strokes"]:
            if st.get("locked"):
                x0, y0, x1, y1 = R.stroke_bounds(st)
                if x1 > 1e8:
                    continue
                ax, ay = x0 * self.scale + self.ox, y0 * self.scale + self.oy
                bx, by = x1 * self.scale + self.ox, y1 * self.scale + self.oy
                cr.rectangle(round(ax) + 0.5, round(ay) + 0.5, round(bx - ax), round(by - ay))
        cr.stroke()
        if self.lock_box:
            x0, y0, x1, y1 = self.lock_box
            cr.set_dash([])
            cr.rectangle(min(x0, x1) + 0.5, min(y0, y1) + 0.5, abs(x1 - x0), abs(y1 - y0))
            cr.set_source_rgba(1, 0.62, 0.04, 0.12)
            cr.fill_preserve()
            cr.set_source_rgba(1, 0.62, 0.04, 0.9)
            cr.stroke()
        cr.restore()

    # ------------------------------------------------------------ pictures

    def paste(self):
        """Ctrl+V: an image on the clipboard (screenshot, copied picture) or copied image files."""
        clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        if clip.wait_is_image_available():
            pixbuf = clip.wait_for_image()
            if pixbuf is not None:
                self._insert_encoded(lambda: R.encode_picture(pixbuf=pixbuf))
                return
        if clip.wait_is_uris_available():
            self.insert_picture_files(clip.wait_for_uris() or [])
            return
        text = (clip.wait_for_text() or "").strip()
        if text and "\n" not in text and os.path.isfile(os.path.expanduser(text)):
            self.insert_picture_files([os.path.expanduser(text)])
            return
        self.show_toast("Nothing to paste: copy a picture or take a screenshot first", 2500)

    def choose_pictures(self):
        dialog = Gtk.FileChooserNative.new("Insert picture", self.win, Gtk.FileChooserAction.OPEN,
                                           "Insert", "Cancel")
        dialog.set_select_multiple(True)
        filt = Gtk.FileFilter()
        filt.set_name("Pictures")
        filt.add_pixbuf_formats()
        dialog.add_filter(filt)
        if dialog.run() == Gtk.ResponseType.ACCEPT:
            self.insert_picture_files(dialog.get_filenames())

    def on_drop(self, _w, _ctx, x, y, data, _info, _time):
        if self.doc is None:
            return
        at = self.to_page(x, y)
        uris = data.get_uris()
        if uris:
            self.insert_picture_files(uris, at)
            return
        pixbuf = data.get_pixbuf()
        if pixbuf is not None:
            self._insert_encoded(lambda: R.encode_picture(pixbuf=pixbuf), at)

    def insert_picture_files(self, names, at=None):
        """Paths or URIs. Several pictures are fanned out a little so none hides another."""
        added, skipped = 0, []
        for name in names:
            if name.startswith("file://"):
                name = Gio.File.new_for_uri(name).get_path()
            elif "://" in name:
                skipped.append(name.rsplit("/", 1)[-1] or name)  # web links: save the file first
                continue
            try:
                with open(name, "rb") as f:
                    raw = f.read()
                enc = R.encode_picture(raw=raw)
            except (OSError, ValueError):
                skipped.append(os.path.basename(name))
                continue
            off = 24 * added
            spot = (at[0] + off, at[1] + off) if at else None
            self._add_picture(*enc, spot, nudge=off)
            added += 1
        if skipped:
            self.show_toast(f"Not a picture this app can read: {', '.join(skipped[:3])}"
                            + (" (save web images to a file first)" if any("://" in n for n in names) else ""),
                            3000)

    def _insert_encoded(self, encode, at=None):
        try:
            enc = encode()
        except ValueError as e:
            self.show_toast(str(e), 2500)
            return
        self._add_picture(*enc, at)

    def _add_picture(self, src, iw, ih, at=None, nudge=0):
        """Place a picture: 1 image px = 1 page unit, shrunk to fit 80% of the page width
        and of the visible height; centred on `at` (page units) or the middle of the view."""
        W, H = self.canvas.get_allocated_width(), self.canvas.get_allocated_height()
        view_h = H / self.scale
        k = min(1.0, R.PAGE_W * 0.8 / iw, view_h * 0.8 / ih)
        w, h = round(iw * k, 2), round(ih * k, 2)
        cx, cy = at or self.to_page(W / 2, H / 2)
        if not at:
            cx, cy = cx + nudge, cy + nudge
        x = min(max(4, cx - w / 2), max(4, R.PAGE_W - w - 4))
        y = cy - h / 2
        ph = R.page_height(self.page)
        if ph:
            y = min(max(4, y), max(4, ph - h - 4))
        pic = {"tool": "image", "src": src, "x": round(x, 2), "y": round(y, 2), "w": w, "h": h}
        self.checkpoint()
        self.page["strokes"].append(pic)
        self._layer_add(pic)
        self.mark_dirty()
        self.select_picture(pic)
        self.show_toast("Picture added · drag to move, a corner to resize, Delete removes", 2500)

    def select_picture(self, pic):
        if pic is self.pic:
            return
        self.pic = pic
        self.pic_drag = None
        if pic is None:
            self._update_cursor()
        self.canvas.queue_draw()

    def select_picture_at(self, x, y):
        for s in reversed(self.page["strokes"]):
            if s.get("tool") == "image" and s["x"] <= x <= s["x"] + s["w"] and s["y"] <= y <= s["y"] + s["h"]:
                if s.get("locked"):
                    self.show_toast("That picture is locked · unlock it with the Lock tool (U)", 2200)
                    self.select_picture(None)
                else:
                    self.select_picture(s)
                return
        self.select_picture(None)

    def delete_picture(self):
        pic, self.pic = self.pic, None
        self.checkpoint()
        self.page["strokes"] = [s for s in self.page["strokes"] if s is not pic]
        self._layer_repaint((pic["x"], pic["y"], pic["x"] + pic["w"], pic["y"] + pic["h"]))
        self.mark_dirty()
        self._update_cursor()
        self.show_toast("Picture removed · Ctrl+Z brings it back", 1800)

    def _picture_box(self):
        p, s = self.pic, self.scale
        return p["x"] * s + self.ox, p["y"] * s + self.oy, p["w"] * s, p["h"] * s

    def _picture_part(self, ex, ey):
        """'move', a corner index (0 tl, 1 tr, 2 br, 3 bl) or None, for a screen point."""
        x, y, w, h = self._picture_box()
        grab = 14
        for i, (cx, cy) in enumerate(((x, y), (x + w, y), (x + w, y + h), (x, y + h))):
            if abs(ex - cx) <= grab and abs(ey - cy) <= grab:
                return i
        if x <= ex <= x + w and y <= ey <= y + h:
            return "move"
        return None

    def _picture_hover(self, event):
        part = self._picture_part(event.x, event.y)
        window = self.canvas.get_window()
        if part is None:
            if getattr(self, "_pic_cursor", None):
                self._pic_cursor = None
                self._update_cursor()
            return
        name = "move" if part == "move" else ("nwse-resize" if part in (0, 2) else "nesw-resize")
        if window and getattr(self, "_pic_cursor", None) != name:
            self._pic_cursor = name
            window.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), name))

    def _start_picture_drag(self, event):
        if not any(s is self.pic for s in self.page["strokes"]):
            self.pic = None  # undone / gone
            return False
        part = self._picture_part(event.x, event.y)
        if part is None:
            return False
        self.checkpoint()
        moved = dict(self.pic)  # the undo history keeps the old dict untouched
        self.page["strokes"] = [moved if s is self.pic else s for s in self.page["strokes"]]
        self.pic = moved
        self.pic_drag = {"mode": part, "start": self.to_page(event.x, event.y),
                         "orig": (moved["x"], moved["y"], moved["w"], moved["h"])}
        self._rerender()  # re-render the layer without it; it's drawn live while dragging
        return True

    def _drag_picture(self, event):
        d, p = self.pic_drag, self.pic
        x, y = self.to_page(event.x, event.y)
        dx, dy = x - d["start"][0], y - d["start"][1]
        ox, oy, ow, oh = d["orig"]
        if d["mode"] == "move":
            p["x"], p["y"] = round(ox + dx, 2), round(oy + dy, 2)
        else:
            # keep the aspect ratio; the opposite corner stays put
            corner = d["mode"]
            ax = ox + ow if corner in (0, 3) else ox
            ay = oy + oh if corner in (0, 1) else oy
            sx = -1 if corner in (0, 3) else 1
            sy = -1 if corner in (0, 1) else 1
            k = max((ow + sx * dx) / ow, (oh + sy * dy) / oh, 16 / ow)
            w, h = ow * k, oh * k
            p["w"], p["h"] = round(w, 2), round(h, 2)
            p["x"] = round(ax - w if sx < 0 else ax, 2)
            p["y"] = round(ay - h if sy < 0 else ay, 2)
        self.canvas.queue_draw()

    def _draw_picture_selection(self, cr):
        if not any(s is self.pic for s in self.page["strokes"]):
            self.pic = self.pic_drag = None  # undone, or the page changed under it
            return
        if self.pic_drag:
            # the dragged picture, live (bilinear: a full-size photo with the GOOD filter
            # costs too much per frame)
            hit = self.cache.image(None, self.pic.get("src") or "")
            if hit:
                surf, iw, ih = hit
                x, y, w, h = self._picture_box()
                cr.save()
                cr.translate(x, y)
                cr.scale(w / iw, h / ih)
                cr.set_source_surface(surf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_BILINEAR)
                cr.paint()
                cr.restore()
        x, y, w, h = self._picture_box()
        cr.save()
        cr.set_line_width(1.5)
        cr.set_source_rgba(0.04, 0.52, 1, 0.95)
        cr.rectangle(round(x) + 0.5, round(y) + 0.5, round(w), round(h))
        cr.stroke()
        for cx, cy in ((x, y), (x + w, y), (x + w, y + h), (x, y + h)):
            cr.rectangle(round(cx) - 5, round(cy) - 5, 10, 10)
            cr.set_source_rgb(1, 1, 1)
            cr.fill_preserve()
            cr.set_source_rgba(0.04, 0.52, 1, 0.95)
            cr.stroke()
        cr.restore()

    def set_paper(self, bg):
        if self.page.get("bgImage"):
            return
        self.page["bg"] = bg
        self._sync_paper()
        self._rerender()
        self.mark_dirty()

    def _sync_paper(self):
        """The ☰ menu's paper toggle shows the current page's paper in gold."""
        bg = (self.page.get("bg") or "plain") if self.doc else None
        for name, btn in self.paper_buttons.items():
            ctx = btn.get_style_context()
            (ctx.add_class if name == bg else ctx.remove_class)("on")

    def import_pdf(self):
        path = self.win.choose_pdf()
        if not path:
            return

        def done(pages):
            at = self.cur + 1
            self.pages[at:at] = pages
            self._pages_changed(go=at)
            self.show_toast(f"Added {len(pages)} page{'s' * (len(pages) != 1)}")
        self.win.run_pdf_import(path, done)

    def export_pdf(self):
        dialog = Gtk.FileChooserNative.new("Export PDF", self.win, Gtk.FileChooserAction.SAVE,
                                           "Export", "Cancel")
        dialog.set_do_overwrite_confirmation(True)
        dialog.set_current_name((self.nb.get("title") or "notebook") + ".pdf")
        if dialog.run() != Gtk.ResponseType.ACCEPT:
            return
        out = dialog.get_filename()
        if not out.lower().endswith(".pdf"):
            out += ".pdf"
        try:
            R.export_pdf(out, self.pages, self.cache)
            self.show_toast(f"Saved {os.path.basename(out)}", 2500)
        except (OSError, cairo.Error) as e:
            self.show_toast(f"Export failed: {e}", 4000)

    def rename(self, title):
        title = model._safe_title(title)
        if self.doc is None or title == self.nb.get("title"):
            return
        self.nb["title"] = title
        new_path = model.unique_path(title, exclude=self.path)
        if self.save_timer:
            GLib.source_remove(self.save_timer)
            self.save_timer = 0
        self.saver.save_now(self.doc, new_path)
        if self.saver.error:
            self.show_toast(f"Could not rename: {self.saver.error}", 4000)
            return
        if new_path != self.path:
            try:
                os.unlink(self.path)
            except OSError:
                pass
            self.path = new_path
        self._show_title()
        self.show_toast(f"Renamed to “{title}”")

    def _show_title(self):
        title = self.nb.get("title") or "Untitled" if self.doc else ""
        self.title_label.set_text(title)
        self.title_button.set_tooltip_text(f"{title}\nClick to rename")
        self.win.set_title(f"{title} — MyWhiteBoard")

    def confirm(self, title, detail, ok="Delete page"):
        return self.win.dialog("Delete", title, detail, ok=ok, danger=True)

    # ------------------------------------------------------------ glass panels

    @staticmethod
    def _sep(box):
        box.pack_start(add_class(Gtk.Box(), "glass-sep"), False, False, 0)

    def _build_toolbar(self):
        # left pill: back to the library + the notebook's name (click to rename)
        left = add_class(Gtk.Box(spacing=2), "glass")
        lib = add_class(Gtk.Button(can_focus=False), "btn")
        inner = Gtk.Box(spacing=6)
        inner.pack_start(pixel_icon("back", 22), False, False, 0)
        inner.pack_start(Gtk.Label(label="Library"), False, False, 0)
        lib.add(inner)
        lib.set_tooltip_text("Back to all notebooks (Ctrl+W)")
        lib.connect("clicked", lambda _b: self.win.show_library())
        left.pack_start(lib, False, False, 0)
        self.title_button = add_class(Gtk.MenuButton(can_focus=False), "title")
        self.title_button.set_tooltip_text("Click to rename this notebook")
        tbox = Gtk.Box(spacing=6)
        self.title_label = Gtk.Label(label="Untitled", max_width_chars=18)
        self.title_label.set_ellipsize(3)  # Pango.EllipsizeMode.END — long names never push into the tools
        tbox.pack_start(self.title_label, False, False, 0)
        tbox.pack_start(add_class(Gtk.Label(label="✎"), "dim"), False, False, 0)
        self.title_button.add(tbox)
        self.title_button.set_popover(self._build_rename())
        left.pack_start(self.title_button, False, False, 0)

        # centre pill: tools · colours · size
        center = add_class(Gtk.Box(spacing=1), "glass")

        def tool_icon(name):
            return lambda cr: draw_tool_icon(cr, self.shape if name == "shape" else name)
        self.tool_buttons = self._radio_group(
            center, [(name, f"{tip} ({key.upper()})" if key else
                      "Shapes: line L · arrow A · rectangle R · ellipse O · table T", tool_icon(name))
                     for name, tip, key in TOOLS], self.on_tool_toggled)
        self._sep(center)

        def swatch(rgb):
            def draw(cr):
                cr.arc(12, 12, 9, 0, math.tau)
                cr.set_source_rgb(*rgb)
                cr.fill_preserve()
                cr.set_source_rgba(*pal()["ring"])
                cr.set_line_width(2)
                cr.stroke()
            return draw
        self.color_group = Gtk.Box(spacing=1)
        self.color_buttons = self._radio_group(
            self.color_group, [(i, f"{name} ({i + 1})", swatch(R.hex_rgb(hexcode)))
                               for i, (name, hexcode) in enumerate(COLORS)], self.on_color_toggled)
        for btn in self.color_buttons.values():
            add_class(btn, "swatch")
        center.pack_start(self.color_group, False, False, 0)
        self._sep(center)

        # Thin / Medium / Thick: a gold-on-dark segmented toggle, equal widths
        self.size_group = Gtk.Box(spacing=4)
        seg = add_class(Gtk.Box(spacing=2, valign=Gtk.Align.CENTER), "seg")
        self.size_buttons = self._radio_group(
            seg, [(i, label, label) for i, label in enumerate(("Thin", "Medium", "Thick"))], self.on_size_toggled)
        self.size_group.pack_start(seg, False, False, 0)
        self.size_custom = Gtk.RadioButton.new_from_widget(self.size_buttons[0])
        self.size_box = NumberBox(
            self, "Size", " px", lambda: self.width, self.set_width, self.step_width,
            f"Exact size in screen px ({MIN_WIDTH}–{MAX_WIDTH}). Click or press S, type, Enter")
        self.size_box.entry.set_margin_start(4)
        self.size_group.pack_start(self.size_box.entry, False, False, 0)
        self.size_group.pack_start(add_class(Gtk.Label(label="px"), "unit"), False, False, 0)
        center.pack_start(self.size_group, False, False, 0)

        # right pill: undo / redo · pages · more · help
        right = add_class(Gtk.Box(spacing=1), "glass")
        right.pack_start(icon_button("undo", "Undo (Ctrl+Z)", self.undo), False, False, 0)
        right.pack_start(icon_button("redo", "Redo (Ctrl+Shift+Z)", self.redo), False, False, 0)
        self._sep(right)
        self.pages_toggle = add_class(Gtk.ToggleButton(can_focus=False, active=self.strip_open), "btn")
        pbox = Gtk.Box(spacing=8)
        pbox.pack_start(pixel_icon("pages", 22), False, False, 0)
        # fixed width so "9 / 9" → "10 / 12" never moves the buttons beside it
        self.pages_label = Gtk.Label(label="1 / 1", width_chars=7)
        pbox.pack_start(self.pages_label, False, False, 0)
        self.pages_toggle.add(pbox)
        self.pages_toggle.set_tooltip_text("Show / hide the pages (G)")
        self.pages_toggle.connect("toggled", lambda b: self.set_strip(b.get_active()))
        right.pack_start(self.pages_toggle, False, False, 4)
        menu = Gtk.MenuButton(can_focus=False)
        menu.add(pixel_icon("menu"))
        menu.set_tooltip_text("More: picture, PDF, paper, full screen")
        menu.set_popover(self._build_menu(menu))
        right.pack_start(menu, False, False, 0)
        right.pack_start(icon_button("help", "Shortcuts & help (?)", self.toggle_help), False, False, 0)
        return left, center, right

    def _build_rename(self):
        pop = Gtk.Popover()
        box = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=6), "menu")
        box.pack_start(add_class(Gtk.Label(label="NOTEBOOK NAME", xalign=0), "lbl"), False, False, 0)
        row = Gtk.Box(spacing=8)
        entry = add_class(Gtk.Entry(width_chars=28), "field")
        ok = add_class(Gtk.Button(label="Rename"), "btn-p")
        row.pack_start(entry, True, True, 0)
        row.pack_start(ok, False, False, 0)
        box.pack_start(row, False, False, 0)

        def apply(*_):
            pop.popdown()
            self.rename(entry.get_text())
        entry.connect("activate", apply)
        ok.connect("clicked", apply)

        def shown(*_):
            entry.set_text(self.nb.get("title") or "" if self.doc else "")
            entry.grab_focus()
            entry.select_region(0, -1)
        pop.connect("show", shown)
        pop.connect("closed", lambda *_: self.win.set_focus(None))
        box.show_all()
        pop.add(box)
        return pop

    def _build_shapebar(self):
        bar = add_class(Gtk.Box(spacing=1, halign=Gtk.Align.CENTER, valign=Gtk.Align.START), "glass")
        bar.set_margin_top(GAP_EDGE + 58)
        bar.pack_start(add_class(Gtk.Label(label="SHAPE"), "lbl"), False, False, 0)
        self.shape_buttons = self._radio_group(
            bar, [(name, f"{tip} ({key.upper()}) · hold Shift to snap", lambda cr, n=name: draw_tool_icon(cr, n))
                  for name, tip, key in SHAPES], self.on_shape_toggled)
        # rows × columns: always there (so nothing shifts), dimmed unless Table is picked
        self.table_group = Gtk.Box(spacing=2)
        self._sep(self.table_group)
        self.rows_box = NumberBox(self, "Rows", "", lambda: self.table_rows,
                                  lambda n: self.set_table(rows=n),
                                  lambda d: self.set_table(rows=self.table_rows + d),
                                  f"Rows (1–{MAX_TABLE}). Click, type, Enter · scroll or ↑ ↓")
        self.cols_box = NumberBox(self, "Columns", "", lambda: self.table_cols,
                                  lambda n: self.set_table(cols=n),
                                  lambda d: self.set_table(cols=self.table_cols + d),
                                  f"Columns (1–{MAX_TABLE}). Click, type, Enter · scroll or ← →")
        self.table_group.pack_start(add_class(Gtk.Label(label="Rows"), "glass-hint"), False, False, 0)
        self.table_group.pack_start(self.rows_box.entry, False, False, 0)
        self.table_group.pack_start(add_class(Gtk.Label(label="×"), "unit"), False, False, 0)
        self.table_group.pack_start(self.cols_box.entry, False, False, 0)
        self.table_group.pack_start(add_class(Gtk.Label(label="Columns"), "glass-hint"), False, False, 0)
        self.table_group.pack_start(add_class(Gtk.Label(label="↑↓ ←→ · Shift = square"), "glass-hint"),
                                    False, False, 0)
        bar.pack_start(self.table_group, False, False, 0)
        bar.show_all()
        bar.set_no_show_all(True)
        return bar

    def _build_menu(self, relative):
        pop = Gtk.Popover(relative_to=relative)
        box = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), "menu")
        box.set_size_request(320, -1)
        item = lambda label, handler, key=None, **kw: box.pack_start(  # noqa: E731
            menu_item(pop, label, handler, key, **kw), False, False, 0)

        item("Insert picture…", self.choose_pictures, "Ctrl+V")
        item("Add pages from PDF…", self.import_pdf, "Ctrl+I")
        item("Export notebook as PDF…", self.export_pdf, "Ctrl+E")
        box.pack_start(Gtk.Separator(), False, False, 0)
        paper = Gtk.Box(spacing=10, margin_start=10, margin_end=6, margin_top=4, margin_bottom=4)
        paper.pack_start(add_class(Gtk.Label(label="PAPER"), "lbl"), False, False, 0)
        seg = add_class(Gtk.Box(spacing=2, homogeneous=True), "seg")
        self.paper_buttons = {}
        for bg in ("plain", "grid", "dotted", "lined"):
            btn = Gtk.Button(label=bg.capitalize(), can_focus=False)
            btn.connect("clicked", lambda _b, bg=bg: self.set_paper(bg))
            seg.pack_start(btn, True, True, 0)
            self.paper_buttons[bg] = btn
        paper.pack_start(seg, True, True, 0)
        box.pack_start(paper, False, False, 0)
        box.pack_start(Gtk.Separator(), False, False, 0)
        item("Full screen", self.win.toggle_fullscreen, "F11")
        item("Clear this page", self.clear_page, note="Ctrl+Z undoes", danger=True)
        box.show_all()
        pop.add(box)
        return pop

    # ------------------------------------------------------------ page dock

    TILE_W, TILE_H = 120, 78

    def _build_strip(self):
        box = add_class(Gtk.Box(spacing=10), "glass", "dock")
        actions = Gtk.Grid(row_spacing=6, column_spacing=6, valign=Gtk.Align.CENTER, column_homogeneous=True)
        for i, (label, tip, handler) in enumerate((
                ("◀ Move", "Move this page earlier", lambda: self.move_page(-1)),
                ("Move ▶", "Move this page later", lambda: self.move_page(+1)),
                ("Duplicate", "Copy this page (with its ink) right after it", self.duplicate_page),
                ("Delete…", "Delete this page", self.delete_page))):
            btn = add_class(Gtk.Button(label=label, can_focus=False), "btn-del" if i == 3 else "btn")
            btn.set_tooltip_text(tip)
            btn.connect("clicked", lambda _b, h=handler: h())
            actions.attach(btn, i % 2, i // 2, 1, 1)
        box.pack_start(actions, False, False, 0)
        self._sep(box)

        self.strip_scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER,
                                               hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self.strip_scroll.set_propagate_natural_width(True)
        self.strip_scroll.set_min_content_height(self.TILE_H + 30)
        self.tiles_box = Gtk.Box(spacing=6)
        self.strip_scroll.add(self.tiles_box)
        box.pack_start(self.strip_scroll, True, True, 0)
        self._sep(box)

        adds = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, homogeneous=True)
        for label, tip, handler in (("+ Page", "New page after this one (Ctrl+Enter)", self.add_page),
                                    ("+ PDF…", "Add pages from a PDF (Ctrl+I)", self.import_pdf)):
            btn = add_class(Gtk.Button(label=label, can_focus=False), "btn")
            btn.set_tooltip_text(tip)
            btn.connect("clicked", lambda _b, h=handler: h())
            adds.pack_start(btn, False, False, 0)
        box.pack_start(adds, False, False, 0)
        self.tiles = []
        return box

    def set_strip(self, show):
        self.strip_open = bool(show)
        if self.pages_toggle.get_active() != self.strip_open:
            self.pages_toggle.set_active(self.strip_open)
        self.strip.set_reveal_child(self.strip_open)
        self._remember()
        if self.strip_open:
            self._sync_strip_current()

    def _after_strip(self):
        """The dock finished showing/hiding: keep the toast above it and refit the page."""
        dock_h = self.dock.get_allocated_height() if self.strip.get_child_revealed() else 0
        self.toast.set_margin_bottom(GAP_EDGE + (dock_h + GAP_EDGE if dock_h else 0))
        self.fit()
        return False

    def _rebuild_strip(self):
        for child in self.tiles_box.get_children():
            self.tiles_box.remove(child)
        self.tiles = []
        if self.doc is None:
            return
        for i, page in enumerate(self.pages):
            ph = R.page_height(page)
            h = self.TILE_H if not ph else max(40, min(self.TILE_H, round(self.TILE_W * ph / R.PAGE_W)))
            events = Gtk.EventBox(visible_window=False)
            tile = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3), "tile")
            area = Gtk.DrawingArea(valign=Gtk.Align.CENTER)
            area.set_size_request(self.TILE_W, h)
            area.connect("draw", self._draw_tile, page)
            holder = Gtk.Box(valign=Gtk.Align.CENTER)
            holder.set_size_request(self.TILE_W, self.TILE_H)
            holder.set_center_widget(area)
            tile.pack_start(holder, False, False, 0)
            tile.pack_start(add_class(Gtk.Label(label=str(i + 1)), "tile-num"), False, False, 0)
            events.add(tile)
            events.set_tooltip_text(f"Page {i + 1}")
            events.connect("button-press-event", lambda _w, e, i=i: e.button == 1 and self.go_page(i) or True)
            self.tiles_box.pack_start(events, False, False, 0)
            self.tiles.append((events, tile, area))
        self.tiles_box.show_all()
        self._sync_strip_current()

    def _sync_strip_current(self):
        for i, (events, tile, _area) in enumerate(self.tiles):
            ctx = tile.get_style_context()
            (ctx.add_class if i == self.cur else ctx.remove_class)("current")
        if self.tiles and self.strip_open:
            GLib.idle_add(self._scroll_strip_to_current)

    def _scroll_strip_to_current(self):
        if not self.tiles or self.cur >= len(self.tiles):
            return False
        alloc = self.tiles[self.cur][0].get_allocation()
        adj = self.strip_scroll.get_hadjustment()
        if alloc.x < adj.get_value():
            adj.set_value(max(0, alloc.x - 20))
        elif alloc.x + alloc.width > adj.get_value() + adj.get_page_size():
            adj.set_value(alloc.x + alloc.width - adj.get_page_size() + 20)
        return False

    @staticmethod
    def _thumb_version(page):
        return (id(page["strokes"]), len(page["strokes"]), page.get("bg"), page.get("paperColor"))

    def _draw_tile(self, area, cr, page):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        hit = self.thumbs.get(id(page))
        if not hit or hit[0] is not page:
            cr.set_source_rgb(0.95, 0.95, 0.96)
            cr.rectangle(0, 0, w, h)
            cr.fill()
            self._queue_thumbs()
            return
        if hit[1] != self._thumb_version(page):
            self._queue_thumbs()  # keep showing the old one until the new one is ready
        surf = hit[2]
        k = w / surf.get_width()
        cr.rectangle(0, 0, w, h)
        cr.clip()
        cr.scale(k, k)
        cr.set_source_surface(surf, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.paint()

    def _queue_thumbs(self):
        if not self.thumb_job:
            self.thumb_job = GLib.idle_add(self._thumb_step)

    def _thumb_step(self):
        """Render one missing/stale page thumbnail per idle tick (current page first)."""
        if self.doc is None or not self.strip_open:
            self.thumb_job = 0
            return False
        order = [self.cur] + [i for i in range(len(self.pages)) if i != self.cur]
        for i in order:
            page = self.pages[i]
            hit = self.thumbs.get(id(page))
            version = self._thumb_version(page)
            if hit and hit[0] is page and hit[1] == version:
                continue
            try:
                surf = R.render_thumbnail(page, self.TILE_W * 2, self.cache)
            except Exception:  # noqa: BLE001 — a bad page keeps its placeholder
                surf = cairo.ImageSurface(cairo.FORMAT_RGB24, 2, 2)
            self.thumbs[id(page)] = (page, version, surf)
            if i < len(self.tiles):
                self.tiles[i][2].queue_draw()
            return True
        self.thumb_job = 0
        return False

    def _touch_thumbs(self):
        """Ink changed: refresh the current page's tile a moment after drawing stops."""
        if self.thumb_stale_timer:
            GLib.source_remove(self.thumb_stale_timer)

        def fire():
            self.thumb_stale_timer = 0
            if self.doc is not None and self.cur < len(self.tiles):
                self.tiles[self.cur][2].queue_draw()
            return False
        self.thumb_stale_timer = GLib.timeout_add(700, fire)

    def _build_help(self):
        box = Gtk.EventBox(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, visible_window=False)
        box.connect("button-press-event", lambda *_: self.toggle_help(False) or True)
        card = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14), "glass", "help")
        box.add(card)
        self.help_card = card

        def label(text, css, **kw):
            return add_class(Gtk.Label(label=text, xalign=0, **kw), css)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        header.pack_start(label("Shortcuts", "help-title"), False, False, 0)
        header.pack_start(label("Press ? or Esc, or click anywhere, to close · mywhiteboard --help prints this list",
                                "dim"), False, False, 0)
        card.pack_start(header, False, False, 0)
        columns = Gtk.Box(spacing=32)
        card.pack_start(columns, False, False, 0)
        sections = dict(HELP)
        for chunk in (("Tools",), ("Table (T)", "Colour & size", "Edit", "Pictures"), ("Pages", "View", "App")):
            grid = Gtk.Grid(column_spacing=12, row_spacing=5, valign=Gtk.Align.START)
            columns.pack_start(grid, False, False, 0)
            row = 0
            for title in chunk:
                grid.attach(label(title.upper(), "help-head", margin_top=14 if row else 0), 0, row, 2, 1)
                row += 1
                for keys, desc in sections[title]:
                    caps = Gtk.Box(spacing=4, valign=Gtk.Align.START)
                    for cap in keys.split("  "):
                        caps.pack_start(label(cap, "key"), False, False, 0)
                    grid.attach(caps, 0, row, 1, 1)
                    grid.attach(Gtk.Label(label=desc, xalign=0, valign=Gtk.Align.START, wrap=True,
                                          width_chars=26, max_width_chars=26), 1, row, 1, 1)
                    row += 1
        notes = add_class(Gtk.Grid(column_spacing=28, row_spacing=4, column_homogeneous=True), "inset")
        for i, note in enumerate(HELP_NOTES):
            notes.attach(Gtk.Label(label="• " + note, xalign=0, wrap=True), i % 2, i // 2, 1, 1)
        card.pack_start(notes, False, False, 0)
        box.show_all()
        box.set_no_show_all(True)
        box.hide()
        return box

    def toggle_help(self, show=None):
        show = not self.help.get_visible() if show is None else show
        self.help.set_visible(show)

    def _radio_group(self, bar, items, handler):
        buttons, group = {}, None
        for key, tip, draw in items:
            btn = Gtk.RadioButton.new_from_widget(group)
            btn.set_mode(False)
            btn.set_can_focus(False)
            btn.set_tooltip_text(tip)
            btn.add(Gtk.Label(label=draw) if isinstance(draw, str) else icon_widget(draw))
            btn.connect("toggled", handler, key)
            bar.pack_start(btn, False, False, 0)
            buttons[key] = btn
            group = group or btn
        return buttons

    def _sync_toolbar(self):
        self.tool_buttons[self.tool].set_active(True)
        self.shape_buttons[self.shape].set_active(True)
        self.color_buttons[self.color_index].set_active(True)
        self.shapebar.set_visible(self.tool == "shape")
        self.table_group.set_sensitive(self.shape == "table")
        self.rows_box.refresh()
        self.cols_box.refresh()
        # colours mean nothing for the eraser / laser / move; size nothing for laser / move
        self.color_group.set_sensitive(self.tool not in ("eraser", "laser", "pan", "lock"))
        self.size_group.set_sensitive(self.tool not in ("laser", "pan", "lock"))
        self.canvas.queue_draw()  # lock outlines show only while Lock is picked
        self._sync_size()
        self._update_cursor()

    def _sync_size(self):
        self._syncing = True
        presets = SIZE_PRESETS[self.width_key]
        if self.width in presets:
            self.size_buttons[presets.index(self.width)].set_active(True)
        else:
            self.size_custom.set_active(True)
        for i, px in enumerate(presets):
            label = ("Thin", "Medium", "Thick")[i]
            self.size_buttons[i].set_tooltip_text(f"{label}: {px} px  ([ / ] steps)")
        self._syncing = False
        self.size_box.refresh()

    def _remember(self):
        save_state({"tool": self.tool, "shape": self.shape, "widths": self.widths,
                    "colors": self.colors, "strip_open": self.strip_open,
                    "table_rows": self.table_rows, "table_cols": self.table_cols})

    @property
    def width_key(self):
        return self.tool if self.tool in DEFAULT_WIDTH else "pen"

    @property
    def color_key(self):
        return "highlighter" if self.tool == "highlighter" else "pen"

    @property
    def width(self):
        return self.widths[self.width_key]

    @property
    def color_index(self):
        return self.colors[self.color_key]

    def on_tool_toggled(self, btn, name):
        if not btn.get_active():
            return
        changed = name != self.tool
        self.tool = name
        if changed:
            self.select_picture(None)
        self._sync_toolbar()
        self._remember()
        if changed:
            label = TOOL_LABEL.get(self.shape if name == "shape" else name, name)
            self.show_toast(label, 900)

    def on_shape_toggled(self, btn, name):
        if not btn.get_active():
            return
        self.shape = name
        self.table_group.set_sensitive(name == "table")
        self.tool_buttons["shape"].queue_draw()
        for child in self.tool_buttons["shape"].get_children():
            child.queue_draw()
        self._remember()

    def select_shape(self, name):
        self.shape_buttons[name].set_active(True)
        if self.tool != "shape":
            self.tool_buttons["shape"].set_active(True)
        else:
            self.show_toast(TOOL_LABEL[name], 900)

    def on_color_toggled(self, btn, index):
        if not btn.get_active():
            return
        self.colors[self.color_key] = index
        self._remember()
        self._update_cursor()

    def on_size_toggled(self, btn, index):
        if btn.get_active() and not getattr(self, "_syncing", False):
            self.set_width(SIZE_PRESETS[self.width_key][index])

    def set_width(self, width):
        self.widths[self.width_key] = max(MIN_WIDTH, min(MAX_WIDTH, int(round(width))))
        self._sync_size()
        self._remember()
        self._update_cursor()

    def step_width(self, direction):
        w = self.width
        steps = [s for s in WIDTH_STEPS if (s > w if direction > 0 else s < w)]
        if steps:
            self.set_width(steps[0] if direction > 0 else steps[-1])
        self.show_toast(f"Size {self.width} px", 900)

    def _focused_box(self):
        return next((b for b in (self.size_box, self.rows_box, self.cols_box) if b.entry.has_focus()), None)

    def set_table(self, rows=None, cols=None):
        if rows is not None:
            self.table_rows = max(1, min(MAX_TABLE, int(rows)))
        if cols is not None:
            self.table_cols = max(1, min(MAX_TABLE, int(cols)))
        self.rows_box.refresh()
        self.cols_box.refresh()
        cur = self.current
        if cur and cur.get("kind") == "grid":  # change it mid-drag too
            cur["rows"], cur["cols"] = self.table_rows, self.table_cols
            self.canvas.queue_draw()
        self._remember()

    def toggle_toolbar(self):
        self.toolbar_hidden = not self.toolbar_hidden
        for pill in self.top_pills:
            pill.set_visible(not self.toolbar_hidden)
        self.shapebar.set_visible(not self.toolbar_hidden and self.tool == "shape")
        GLib.idle_add(lambda: self.fit() and False)

    # ------------------------------------------------------------ toast

    def show_toast(self, text, duration=1800):
        # always just above the page dock when it's showing
        dock_h = self.dock.get_allocated_height() if self.strip.get_reveal_child() else 0
        self.toast.set_margin_bottom(GAP_EDGE + (dock_h + GAP_EDGE if dock_h > 1 else 0))
        low = text.lower()
        self.toast_tab.set_visible(any(w in low for w in ("could not", "failed", "not a picture")))
        self.toast_label.set_text(text)
        self.toast.show()
        if self.toast_timer:
            GLib.source_remove(self.toast_timer)

        def hide():
            self.toast.hide()
            self.toast_timer = 0
            return False
        self.toast_timer = GLib.timeout_add(duration, hide)

    # ------------------------------------------------------------ cursor

    def _brush_px(self):
        return LASER_WIDTH if self.tool == "laser" else self.width

    def _update_cursor(self):
        window = self.canvas.get_window()
        if not window:
            return
        named = None
        if self.pan_drag:
            named = "grabbing"
        elif self.tool == "pan" or self.space_down:
            named = "grab"
        elif self.tool in ("shape", "lock"):
            named = "crosshair"
        if named:
            window.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), named))
            return
        rgb = R.hex_rgb(COLORS[self.color_index][1])
        if self.tool == "laser":
            size = 22
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
            cr = cairo.Context(surface)
            cr.set_source_rgba(1, 0.23, 0.19, 0.3)
            cr.arc(size / 2, size / 2, 9, 0, math.tau)
            cr.fill()
            cr.set_source_rgb(1, 0.23, 0.19)
            cr.arc(size / 2, size / 2, 4.5, 0, math.tau)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 0.9)
            cr.arc(size / 2, size / 2, 1.8, 0, math.tau)
            cr.fill()
            window.set_cursor(Gdk.Cursor.new_from_surface(self.get_display(), surface, size / 2, size / 2))
            return
        diameter = max(6, int(self._brush_px()) + 2)
        size = diameter + 4
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        cr = cairo.Context(surface)
        c = size / 2
        cr.arc(c, c, diameter / 2, 0, math.tau)
        if self.tool == "eraser":
            cr.set_source_rgba(1, 1, 1, 0.15)
        else:
            cr.set_source_rgba(*rgb, 0.4 if self.tool == "highlighter" else 0.9)
        cr.fill_preserve()
        cr.set_line_width(1)
        cr.set_source_rgba(0, 0, 0, 0.8)
        cr.stroke_preserve()
        cr.set_source_rgba(1, 1, 1, 0.8)
        cr.set_dash([2, 2])
        cr.stroke()
        window.set_cursor(Gdk.Cursor.new_from_surface(self.get_display(), surface, c, c))

    # ------------------------------------------------------------ view

    def on_canvas_realize(self, canvas):
        # Keep every pen motion event: compression makes fast strokes jagged.
        canvas.get_window().set_event_compression(False)
        self._update_cursor()

    def on_canvas_allocate(self, _w, alloc):
        size = (alloc.width, alloc.height)
        if getattr(self, "_last_size", None) != size:
            first = getattr(self, "_last_size", None) is None
            self._last_size = size
            if self.doc is not None and first:
                self.fit()
            self._rerender()

    def to_page(self, x, y):
        return (x - self.ox) / self.scale, (y - self.oy) / self.scale

    def fit(self):
        if self.doc is None:
            return
        W, H = self.canvas.get_allocated_width(), self.canvas.get_allocated_height()
        if W < 50 or H < 50:
            return
        # leave room for the floating glass panels (they can still float over ink later)
        pill_h = max(p.get_allocated_height() for p in self.top_pills)
        top = EDGE if self.toolbar_hidden else GAP_EDGE + max(pill_h, 44) + GAP_EDGE
        bottom = EDGE
        if self.strip_open and self.strip.get_child_revealed():
            bottom = GAP_EDGE + self.dock.get_allocated_height() + GAP_EDGE
        ph = R.page_height(self.page)
        if ph:
            s = min((W - 2 * EDGE) / R.PAGE_W, (H - top - bottom) / ph)
            self.scale = max(MIN_ZOOM, min(MAX_ZOOM, s))
            self.ox = (W - R.PAGE_W * self.scale) / 2
            self.oy = top + (H - top - bottom - ph * self.scale) / 2
        else:
            self.scale = max(MIN_ZOOM, min(MAX_ZOOM, (W - 2 * EDGE) / R.PAGE_W))
            self.ox = EDGE
            self.oy = top
        self.ox, self.oy = round(self.ox), round(self.oy)
        self._rerender()

    def _clamp_view(self):
        W, H = self.canvas.get_allocated_width(), self.canvas.get_allocated_height()
        pw = R.PAGE_W * self.scale
        self.ox = max(80 - pw, min(W - 80, self.ox))
        ph = R.page_height(self.page)
        if ph:
            self.oy = max(80 - ph * self.scale, min(H - 80, self.oy))
        else:
            self.oy = min(H / 2, self.oy)
        self.ox, self.oy = round(self.ox), round(self.oy)

    def zoom_at(self, x, y, factor):
        scale = max(MIN_ZOOM, min(MAX_ZOOM, self.scale * factor))
        f = scale / self.scale
        self.ox = x - (x - self.ox) * f
        self.oy = y - (y - self.oy) * f
        self.scale = scale
        self._clamp_view()
        # Show the old ink layer stretched while zooming; re-render once it settles.
        if self.zoom_timer:
            GLib.source_remove(self.zoom_timer)
        self.zoom_timer = GLib.timeout_add(140, self._zoom_settled)
        self.canvas.queue_draw()
        self.show_toast(f"Zoom {round(scale * 100)}%", 900)

    def _zoom_settled(self):
        self.zoom_timer = 0
        self.canvas.queue_draw()
        return False

    def zoom_keys(self, factor):
        if factor is None:
            self.fit()
            self.show_toast("Fit page", 900)
        else:
            self.zoom_at(self.canvas.get_allocated_width() / 2, self.canvas.get_allocated_height() / 2, factor)

    def pan_by(self, dx, dy):
        self.ox += dx
        self.oy += dy
        self._clamp_view()
        self.canvas.queue_draw()

    def on_scroll(self, _w, event):
        if self.doc is None:
            return False
        if event.direction == Gdk.ScrollDirection.SMOOTH:
            _ok, dx, dy = event.get_scroll_deltas()
        else:
            dx, dy = {Gdk.ScrollDirection.UP: (0, -1), Gdk.ScrollDirection.DOWN: (0, 1),
                      Gdk.ScrollDirection.LEFT: (-1, 0),
                      Gdk.ScrollDirection.RIGHT: (1, 0)}.get(event.direction, (0, 0))
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            if dy:
                self.zoom_at(event.x, event.y, 1.12 ** -dy)
            return True
        if event.state & Gdk.ModifierType.SHIFT_MASK and not dx:
            dx, dy = dy, 0
        self.pan_by(-dx * SCROLL_STEP, -dy * SCROLL_STEP)
        return True

    # ------------------------------------------------------------ rendering

    def _rerender(self):
        self.layer_dirty = True
        self.canvas.queue_draw()

    def _page_screen_rect(self):
        """The page in canvas pixels (x, y, w, h), or None with no notebook open."""
        if self.doc is None:
            return None
        s = self.scale
        px0, py0, px1, py1 = self._page_rect()
        H = self.canvas.get_allocated_height()
        bottom = self.oy + py1 * s if py1 != math.inf else H + 1
        return (self.ox + px0 * s, self.oy + py0 * s, (px1 - px0) * s, max(0, bottom - self.oy - py0 * s))

    def _page_rect(self):
        ph = R.page_height(self.page)
        return (0.0, 0.0, float(R.PAGE_W), float(ph) if ph else math.inf)

    def _ensure_layer(self, W, H):
        """The page (paper + background + committed ink) rendered at the current zoom for
        the visible part of the page plus a margin, so panning is just a blit."""
        s = self.scale
        px0, py0, px1, py1 = self._page_rect()
        vx0, vy0 = self.to_page(0, 0)
        vx1, vy1 = self.to_page(W, H)
        need = (max(vx0, px0), max(vy0, py0), min(vx1, px1), min(vy1, py1))
        if need[0] >= need[2] or need[1] >= need[3]:
            return self.layer if self.layer and self.layer["page"] is self.page else None
        L = self.layer
        same_page = L is not None and L["page"] is self.page and not self.layer_dirty
        if same_page and self.zoom_timer:
            return L  # mid-zoom: stretch the old layer, re-render when the zoom settles
        if (same_page and L["ls"] == s and L["r"][0] <= need[0] + 1e-6 and L["r"][1] <= need[1] + 1e-6
                and L["r"][2] >= need[2] - 1e-6 and L["r"][3] >= need[3] - 1e-6):
            return L
        mx, my = (vx1 - vx0) * 0.5, (vy1 - vy0) * 0.5
        if (vx1 - vx0) * (vy1 - vy0) * s * s * 4 > 40e6:
            mx = my = 0  # very large view: skip the pan margin to bound memory
        rx0 = math.floor(max(px0, vx0 - mx) * s) / s
        ry0 = math.floor(max(py0, vy0 - my) * s) / s
        rx1 = min(px1, vx1 + mx)
        ry1 = min(py1, vy1 + my)
        w, h = max(1, math.ceil((rx1 - rx0) * s)), max(1, math.ceil((ry1 - ry0) * s))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(surf)
        cr.scale(s, s)
        cr.translate(-rx0, -ry0)
        R.paint_page(cr, self.page, (rx0, ry0, rx1, ry1), self.cache, s,
                     skip=self.pic if self.pic_drag else None)
        self.layer = {"surf": surf, "ls": s, "r": (rx0, ry0, rx1, ry1), "page": self.page}
        self.layer_dirty = False
        return self.layer

    def _layer_add(self, stroke):
        """Draw one new stroke straight onto the layer (no full re-render)."""
        L = self.layer
        if not L or self.layer_dirty or L["page"] is not self.page:
            self._rerender()
            return
        self.layer_gen += 1
        cr = cairo.Context(L["surf"])
        cr.scale(L["ls"], L["ls"])
        cr.translate(-L["r"][0], -L["r"][1])
        R.draw_stroke(cr, stroke, self.cache, R.node_map_of(self.page["strokes"]))

    def _layer_repaint(self, rect):
        """Re-render just one patch of the layer (page units), e.g. where ink was erased —
        a full re-render of a busy or PDF page takes tens of ms per erased stroke."""
        L = self.layer
        if not L or self.layer_dirty or L["page"] is not self.page:
            self._rerender()
            return
        ls, (rx0, ry0, rx1, ry1) = L["ls"], L["r"]
        surf = L["surf"]
        # whole layer pixels, so the patch's edges can't leave antialiasing seams
        x0 = max(0, math.floor((rect[0] - rx0) * ls) - 1)
        y0 = max(0, math.floor((rect[1] - ry0) * ls) - 1)
        x1 = min(surf.get_width(), math.ceil((rect[2] - rx0) * ls) + 1)
        y1 = min(surf.get_height(), math.ceil((rect[3] - ry0) * ls) + 1)
        if x0 < x1 and y0 < y1:
            cr = cairo.Context(surf)
            cr.rectangle(x0, y0, x1 - x0, y1 - y0)
            cr.clip()
            cr.scale(ls, ls)
            cr.translate(-rx0, -ry0)
            pad = 2 / ls
            region = (max(rx0, rx0 + x0 / ls - pad), max(ry0, ry0 + y0 / ls - pad),
                      min(rx1, rx0 + x1 / ls + pad), min(ry1, ry0 + y1 / ls + pad))
            R.paint_page(cr, self.page, region, self.cache, ls)
            self.layer_gen += 1
        self.canvas.queue_draw()

    def on_draw(self, _w, cr):
        """Night scene + page layer (cached, one blit) + the live stroke. The windows on
        top are opaque, so nothing is blurred — a pen redraw stays as cheap as QuickInk's."""
        self._paint_scene(cr, self.canvas.get_allocated_width(), self.canvas.get_allocated_height())
        return True

    def _paint_static(self, cr, W, H):
        """Night scene + soft page shadow + the page layer (everything but live ink)."""
        paint_night(cr, W, H, self.canvas.get_scale_factor())
        if self.doc is None:
            return
        s = self.scale
        py1 = self._page_rect()[3]
        # soft page shadow (stacked translucent rects ≈ a blurred drop shadow)
        bottom = min(H + 40, self.oy + py1 * s) if py1 != math.inf else H + 40
        strength = pal()["shadow"]
        for i, a in enumerate((0.16, 0.12, 0.09, 0.06, 0.04, 0.025, 0.015)):
            g = 1 + i * 2.2
            cr.set_source_rgba(0, 0, 0, a * strength)
            cr.rectangle(self.ox - g, self.oy - g + 5, R.PAGE_W * s + 2 * g, bottom - self.oy + 2 * g)
            cr.fill()
        L = self._ensure_layer(W, H)
        if L:
            cr.save()
            if L["ls"] == s:
                cr.set_source_surface(L["surf"], round(self.ox + L["r"][0] * s), round(self.oy + L["r"][1] * s))
            else:
                cr.translate(self.ox, self.oy)
                cr.scale(s / L["ls"], s / L["ls"])
                cr.set_source_surface(L["surf"], L["r"][0] * L["ls"], L["r"][1] * L["ls"])
            cr.paint()
            cr.restore()

    def _paint_scene(self, cr, W, H):
        # The static part is cached until the view, page, ink layer or look changes,
        # so a pen stroke only costs one blit + the live stroke.
        f = self.canvas.get_scale_factor()
        L = self.layer
        key = (W, H, f, self.ox, self.oy, self.scale, id(self.page) if self.doc else None,
               id(L["surf"]) if L else None, self.layer_gen, bool(self.zoom_timer), self.layer_dirty)
        if self.static_key != key or not self.static:
            if not self.static or (self.static.get_width(), self.static.get_height()) != (W * f, H * f):
                self.static = cairo.ImageSurface(cairo.FORMAT_RGB24, W * f, H * f)
                self.static.set_device_scale(f, f)
            self._paint_static(cairo.Context(self.static), W, H)
            L = self.layer
            self.static_key = (W, H, f, self.ox, self.oy, self.scale,
                               id(self.page) if self.doc else None, id(L["surf"]) if L else None,
                               self.layer_gen, bool(self.zoom_timer), self.layer_dirty)
        cr.set_source_surface(self.static, 0, 0)
        cr.paint()
        page = self._page_screen_rect()
        cr.save()
        if page:
            cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            cr.rectangle(0, 0, W, H)
            cr.rectangle(*page)
            cr.clip()
        paint_twinkle(cr, W, H, self.twinkle.levels if Twinkle.enabled() else ())
        cr.restore()
        if self.doc is None:
            return
        s = self.scale
        px0, py0, px1, py1 = self._page_rect()
        if self.current:
            cr.save()
            cr.translate(self.ox, self.oy)
            cr.scale(s, s)
            if py1 != math.inf:
                cr.rectangle(px0, py0, px1 - px0, py1 - py0)
                cr.clip()
            R.draw_stroke(cr, self.current, self.cache)
            cr.restore()
        if self.pic is not None:
            self._draw_picture_selection(cr)
        if self.tool == "lock" or self.lock_box:
            self._draw_lock_marks(cr)
        if self.laser_trails:
            self._draw_laser(cr)

    # ------------------------------------------------------------ laser (screen coords)

    def _laser_point(self, x, y, new_trail=False):
        if new_trail or not self.laser_trails:
            self.laser_trails.append([])
        self.laser_trails[-1].append((x, y, time.monotonic()))
        if not self.laser_timer:
            self.laser_timer = GLib.timeout_add(16, self._laser_tick)
        self.canvas.queue_draw()

    def _laser_tick(self):
        cutoff = time.monotonic() - LASER_LIFE
        for trail in self.laser_trails:
            while trail and trail[0][2] < cutoff:
                trail.pop(0)
        active = self.laser_trails[-1] if self.lasering and self.laser_trails else None
        self.laser_trails = [t for t in self.laser_trails if t or t is active]
        self.canvas.queue_draw()
        if any(self.laser_trails) or self.lasering:
            return True
        self.laser_trails = []
        self.laser_timer = 0
        return False

    def _draw_laser(self, cr):
        now = time.monotonic()
        r, g, b = 1, 0.23, 0.19
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        for trail in self.laser_trails:
            if not trail:
                continue
            if len(trail) == 1:
                x, y, t = trail[0]
                fade = max(0.0, 1 - (now - t) / LASER_LIFE)
                cr.set_source_rgba(r, g, b, fade)
                cr.arc(x, y, LASER_WIDTH / 2, 0, math.tau)
                cr.fill()
                continue
            for (x0, y0, _t0), (x1, y1, t1) in zip(trail, trail[1:]):
                fade = max(0.0, 1 - (now - t1) / LASER_LIFE)
                width = LASER_WIDTH * (0.3 + 0.7 * fade)
                for w, alpha, rgb in ((width * 2.6, 0.22, (r, g, b)), (width, 1.0, (r, g, b)),
                                      (width * 0.35, 0.85, (1, 1, 1))):
                    cr.set_source_rgba(*rgb, alpha * fade)
                    cr.set_line_width(w)
                    cr.move_to(x0, y0)
                    cr.line_to(x1, y1)
                    cr.stroke()

    # ------------------------------------------------------------ input (QuickInk's)

    @staticmethod
    def _source(event):
        device = event.get_source_device()
        return device.get_source() if device else Gdk.InputSource.MOUSE

    def _pressure(self, event):
        if self._source(event) in (Gdk.InputSource.PEN, Gdk.InputSource.ERASER):
            # PyGObject returns (ok, value) for a generic Gdk.Event but a bare float
            # for the typed EventButton/EventMotion that signal handlers receive.
            result = event.get_axis(Gdk.AxisUse.PRESSURE)
            ok, value = result if isinstance(result, tuple) else (True, result)
            if ok and value is not None:
                return max(0.05, min(1.0, value))
        return 0.5  # mouse / touchpad: the base width

    @staticmethod
    def _is_eraser_end(event):
        device = event.get_source_device()
        return bool(device) and (device.get_source() == Gdk.InputSource.ERASER
                                 or "eraser" in (device.get_name() or "").lower())

    def _start_pan(self, event):
        self.pan_drag = (event.x, event.y, self.ox, self.oy, event.button)
        self._update_cursor()

    def on_press(self, _w, event):
        if self.doc is None or event.button not in (1, 2, 3):
            return False
        if event.type != Gdk.EventType.BUTTON_PRESS:
            return True  # ignore synthesized double/triple clicks
        if self.help.get_visible():
            self.toggle_help(False)
            return True
        box = self._focused_box()
        if box:
            box.end_edit(commit=True)
        if self.pan_drag or self.current or self.erasing or self.lasering or self.lock_box:
            return True
        if event.button == 2 or self.tool == "pan" or self.space_down:
            self._start_pan(event)
            return True
        if event.button == 3:
            self.select_picture_at(*self.to_page(event.x, event.y))
            return True
        if self.pic is not None:
            if self._start_picture_drag(event):
                return True
            self.select_picture(None)  # pressed elsewhere: deselect and carry on writing
        tool = "eraser" if self._is_eraser_end(event) else self.tool
        if tool == "laser":
            self.lasering = True
            self._laser_point(event.x, event.y, new_trail=True)
            return True
        if tool == "lock":
            self.lock_box = [event.x, event.y, event.x, event.y]
            self.canvas.queue_draw()
            return True
        x, y = self.to_page(event.x, event.y)
        if tool == "eraser":
            self.erasing = True
            self.erase_checkpointed = False
            self.erase_last = None
            self._erase_at(x, y)
            return True
        color = COLORS[self.colors["highlighter" if tool == "highlighter" else "pen"]][1]
        size = round(self._width_for(tool) / self.scale, 4)
        if tool == "shape":
            self.current = {"tool": "shape", "kind": SHAPE_KIND[self.shape], "color": color, "size": size,
                            "filled": False, "seed": random.randrange(1, 2 ** 31),
                            "a": {"x": x, "y": y}, "b": {"x": x, "y": y}}
            if self.shape == "table":
                self.current.update(rows=self.table_rows, cols=self.table_cols)
            if self.shape == "arrow":
                self.current.update(arrowStart=False, arrowEnd=True, arrowSize=14)
        elif tool == "highlighter":
            self.current = {"tool": "highlighter", "color": color, "size": size, "sharpness": 0.3,
                            "points": [self._point(event, x, y)]}
        else:
            self.current = {"tool": "pen", "color": color, "size": size, "style": "ink",
                            "taper": 0.7, "sharpness": 0.28, "points": [self._point(event, x, y)]}
        self.current_snap = False
        self.straight_anchor = None
        self.canvas.queue_draw()
        return True

    def _width_for(self, tool):
        return self.widths.get(tool if tool in DEFAULT_WIDTH else "pen", 2)

    def _point(self, event, x, y):
        return {"x": round(x, 3), "y": round(y, 3), "t": int(event.time), "p": round(self._pressure(event), 3)}

    def on_motion(self, _w, event):
        if self.pan_drag:
            x0, y0, ox, oy, _button = self.pan_drag
            self.ox = ox + event.x - x0
            self.oy = oy + event.y - y0
            self._clamp_view()
            self.canvas.queue_draw()
            return True
        if self.lasering:
            self._laser_point(event.x, event.y)
            return True
        if self.erasing:
            self._erase_at(*self.to_page(event.x, event.y))
            return True
        if self.lock_box:
            self.lock_box[2:] = [event.x, event.y]
            self.canvas.queue_draw()
            return True
        if self.pic_drag:
            self._drag_picture(event)
            return True
        stroke = self.current
        if not stroke:
            if self.pic is not None:
                self._picture_hover(event)
            return False
        x, y = self.to_page(event.x, event.y)
        if stroke["tool"] == "shape":
            a = stroke["a"]
            if event.state & Gdk.ModifierType.SHIFT_MASK:
                x, y = self._snap(a["x"], a["y"], x, y, stroke["kind"], stroke.get("rows", 1), stroke.get("cols", 1))
            stroke["b"] = {"x": x, "y": y}
        elif event.state & Gdk.ModifierType.SHIFT_MASK:
            # Shift: straight line from where Shift came in (the pen-down point if it was
            # held from the start) to the tip. Freehand ink before it stays.
            pts = stroke["points"]
            if self.straight_anchor is None:
                self.straight_anchor = len(pts) - 1
                self.straight_pmax = 0.0
            tip = self._point(event, x, y)
            # Width = the firmest pressure used along the line, not the latest sample:
            # pressure falls toward 0 as the pen lifts, which made the whole line hairline.
            self.straight_pmax = max(self.straight_pmax, tip["p"])
            tip["p"] = self.straight_pmax
            anchor = self.straight_anchor
            if anchor == 0:
                pts[0]["p"] = self.straight_pmax  # whole stroke is the line: keep its width even
                stroke["straight"] = True
            stroke["points"] = pts[:anchor + 1] + [tip]
        else:
            if self.straight_anchor is not None:  # Shift let go: back to freehand from the line's end
                self.straight_anchor = None
                stroke.pop("straight", None)
            last = stroke["points"][-1]
            if abs(x - last["x"]) + abs(y - last["y"]) < 0.75 / self.scale:
                return True
            stroke["points"].append(self._point(event, x, y))
        self.cache.forget(stroke)
        self.canvas.queue_draw()
        return True

    @staticmethod
    def _snap(x0, y0, x1, y1, kind, rows=1, cols=1):
        """Shift: 45° lines, squares / circles, square table cells."""
        dx, dy = x1 - x0, y1 - y0
        if kind in ("line", "arrow"):
            angle = round(math.atan2(dy, dx) / (math.pi / 4)) * (math.pi / 4)
            length = math.hypot(dx, dy)
            return x0 + length * math.cos(angle), y0 + length * math.sin(angle)
        if kind != "grid":
            rows = cols = 1
        cell = max(abs(dx) / cols, abs(dy) / rows)
        return x0 + math.copysign(cell * cols, dx or 1), y0 + math.copysign(cell * rows, dy or 1)

    def on_release(self, _w, event):
        if self.pan_drag:
            if event.button == self.pan_drag[4]:
                self.pan_drag = None
                self._update_cursor()
            return True
        if self.pic_drag:
            self.pic_drag = None
            self._rerender()
            self.mark_dirty()
            return True
        if event.button != 1:
            return False
        if self.lasering:
            self.lasering = False
            return True
        if self.erasing:
            self.erasing = False
            self.canvas.queue_draw()  # refresh the glass blur, reused while erasing
            return True
        if self.lock_box:
            sx0, sy0, sx1, sy1 = self.lock_box
            self.lock_box = None
            if abs(sx1 - sx0) < 4 and abs(sy1 - sy0) < 4:  # a click: the stroke under it
                self.lock_strokes(point=self.to_page(sx1, sy1))
            else:
                (x0, y0), (x1, y1) = self.to_page(sx0, sy0), self.to_page(sx1, sy1)
                self.lock_strokes(rect=(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
            self.canvas.queue_draw()
            return True
        stroke, self.current = self.current, None
        if not stroke:
            return True
        if stroke["tool"] == "shape":
            a, b = stroke["a"], stroke["b"]
            if math.hypot(b["x"] - a["x"], b["y"] - a["y"]) < 4 / self.scale:
                self.canvas.queue_draw()
                return True
        self.cache.forget(stroke)
        self.checkpoint()
        self.page["strokes"].append(stroke)
        self._layer_add(stroke)
        self.mark_dirty()
        self.canvas.queue_draw()
        return True

    def _erase_at(self, x, y):
        radius = self.widths["eraser"] / 2 / self.scale
        lx, ly = self.erase_last or (x, y)
        self.erase_last = (x, y)
        strokes = self.page["strokes"]
        hits = R.erase_hits(strokes, (lx, ly), (x, y), radius)
        if hits:
            if not self.erase_checkpointed:
                self.checkpoint()
                self.erase_checkpointed = True
            gone = set(map(id, hits))
            self.page["strokes"] = [s for s in strokes if id(s) not in gone]
            bounds = [R.stroke_bounds(s) for s in hits]
            self._layer_repaint((min(b[0] for b in bounds), min(b[1] for b in bounds),
                                 max(b[2] for b in bounds), max(b[3] for b in bounds)))
            self.mark_dirty()

    # ------------------------------------------------------------ keys

    def on_key(self, event):
        if self.doc is None:
            return False
        ctrl = event.state & Gdk.ModifierType.CONTROL_MASK
        shift = event.state & Gdk.ModifierType.SHIFT_MASK
        key = Gdk.keyval_to_lower(latin_keyval(self, event))
        box = self._focused_box()
        if box:
            return box.key(key)
        if isinstance(self.win.get_focus(), Gtk.Editable):
            return False  # typing a name (rename box): let the entry have the keys
        if self.pic is not None and not ctrl and key in (Gdk.KEY_Delete, Gdk.KEY_BackSpace, Gdk.KEY_Escape):
            if key == Gdk.KEY_Escape:
                self.select_picture(None)
            else:
                self.delete_picture()
            return True
        if key == Gdk.KEY_Escape:
            if self.help.get_visible():
                self.toggle_help(False)
            elif self.win.is_fullscreen:
                self.win.toggle_fullscreen()
            return True
        if key in (Gdk.KEY_question, Gdk.KEY_F1) or (shift and key == Gdk.KEY_slash):
            self.toggle_help()
            return True
        if key == Gdk.KEY_F11:
            self.win.toggle_fullscreen()
            return True
        if ctrl:
            action = {Gdk.KEY_z: self.redo if shift else self.undo, Gdk.KEY_y: self.redo,
                      Gdk.KEY_v: self.paste,
                      Gdk.KEY_w: self.win.show_library, Gdk.KEY_e: self.export_pdf,
                      Gdk.KEY_i: self.import_pdf, Gdk.KEY_Return: self.add_page,
                      Gdk.KEY_KP_Enter: self.add_page,
                      Gdk.KEY_0: lambda: self.zoom_keys(None), Gdk.KEY_KP_0: lambda: self.zoom_keys(None),
                      Gdk.KEY_equal: lambda: self.zoom_keys(1.25), Gdk.KEY_plus: lambda: self.zoom_keys(1.25),
                      Gdk.KEY_KP_Add: lambda: self.zoom_keys(1.25),
                      Gdk.KEY_minus: lambda: self.zoom_keys(0.8),
                      Gdk.KEY_KP_Subtract: lambda: self.zoom_keys(0.8)}.get(key)
            if action:
                action()
                return True
            return False
        if key == Gdk.KEY_space:
            if not self.space_down:
                self.space_down = True
                self._update_cursor()
            return True
        if (self.tool == "shape" and self.shape == "table"
                and key in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Left, Gdk.KEY_Right)):
            if key in (Gdk.KEY_Up, Gdk.KEY_Down):
                self.set_table(rows=self.table_rows + (1 if key == Gdk.KEY_Up else -1))
            else:
                self.set_table(cols=self.table_cols + (1 if key == Gdk.KEY_Right else -1))
            self.show_toast(f"Table: {self.table_rows} rows × {self.table_cols} columns", 1200)
            return True
        if key in (Gdk.KEY_Page_Down, Gdk.KEY_Right, Gdk.KEY_Down):
            self.go_page(self.cur + 1)
        elif key in (Gdk.KEY_Page_Up, Gdk.KEY_Left, Gdk.KEY_Up):
            self.go_page(self.cur - 1)
        elif key == Gdk.KEY_Home:
            self.go_page(0)
        elif key == Gdk.KEY_End:
            self.go_page(len(self.pages) - 1)
        elif Gdk.KEY_1 <= key <= Gdk.KEY_8:
            self.color_buttons[key - Gdk.KEY_1].set_active(True)
        elif key == Gdk.KEY_bracketleft:
            self.step_width(-1)
        elif key == Gdk.KEY_bracketright:
            self.step_width(+1)
        elif key == Gdk.KEY_s:
            self.size_box.start_edit()
        elif key == Gdk.KEY_h:
            self.toggle_toolbar()
        elif key == Gdk.KEY_g:
            self.set_strip(not self.strip_open)
        else:
            char = chr(Gdk.keyval_to_unicode(key) or 0)
            shape = next((name for name, _tip, k in SHAPES if k == char), None)
            if shape:
                self.select_shape(shape)
                return True
            tool = next((name for name, _tip, k in TOOLS if k and k == char), None)
            if not tool:
                return False
            self.tool_buttons[tool].set_active(True)
        return True

    def on_key_release(self, event):
        if Gdk.keyval_to_lower(latin_keyval(self, event)) == Gdk.KEY_space and self.space_down:
            self.space_down = False
            self._update_cursor()
            return True
        return False


# --------------------------------------------------------------------------
# Library
# --------------------------------------------------------------------------

THUMB_W, THUMB_H = 240, 150


class Library(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.win = win
        add_class(self, "mwb-lib")
        self.thumbs = {}       # path -> cairo surface
        self.thumb_queue = []
        self.thumb_job = 0
        # the night scene behind everything (drawn before the children)
        self.connect("draw", self._paint_bg)
        self.twinkle = Twinkle(self, self)
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                      margin_start=32, margin_end=32, margin_top=22)

        # header window: logo · search · Open a PDF… · + New notebook
        head = add_class(Gtk.Box(spacing=14), "glass", "lib-head")
        logo = Gtk.Box(spacing=0, valign=Gtk.Align.CENTER)
        icon = pixel_icon("book", 24)
        add_class(icon, "tab")      # gold
        logo.pack_start(icon, False, False, 0)
        logo.pack_start(add_class(Gtk.Label(label="MyWhite", margin_start=10), "logo"), False, False, 0)
        logo.pack_start(add_class(Gtk.Label(label="Board"), "logo-chip"), False, False, 0)
        head.pack_start(logo, False, False, 0)
        self.search = add_class(Gtk.SearchEntry(placeholder_text="Search notebooks", width_chars=30,
                                                valign=Gtk.Align.CENTER), "mwb-search")
        self.search.connect("search-changed", lambda _e: self._apply_filter())
        self.search.connect("activate", lambda _e: self.open_first())
        head.pack_start(self.search, False, False, 10)

        new = add_class(Gtk.MenuButton(can_focus=False, label="+ New notebook", valign=Gtk.Align.CENTER), "btn-p")
        new.set_tooltip_text("Ctrl+N makes a grid notebook straight away")
        pop = Gtk.Popover(relative_to=new)
        box = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), "menu")
        box.set_size_request(240, -1)
        for label, bg, ph in (("Grid paper, endless", "grid", None), ("Lined paper, endless", "lined", None),
                              ("Dotted paper, endless", "dotted", None), ("Plain paper, endless", "plain", None),
                              ("Grid paper, A4 pages", "grid", 1123), ("Blank 16:9 slides", "plain", 447)):
            box.pack_start(menu_item(pop, label, lambda bg=bg, ph=ph: self.new_blank(bg, ph),
                                     "Ctrl+N" if (bg, ph) == ("grid", None) else None), False, False, 0)
        box.show_all()
        pop.add(box)
        new.set_popover(pop)
        head.pack_end(new, False, False, 0)
        pdf = add_class(Gtk.Button(label="Open a PDF…", can_focus=False, valign=Gtk.Align.CENTER), "btn")
        pdf.set_tooltip_text("Make a new notebook from a PDF (slides, worksheets)")
        pdf.connect("clicked", lambda _b: self.new_from_pdf())
        head.pack_end(pdf, False, False, 0)
        top.pack_start(head, False, False, 0)

        # title window: "Library", what's in it, and the keys
        title = add_class(Gtk.Box(spacing=24), "glass", "lib-title-box")
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER)
        titles.pack_start(add_class(Gtk.Label(label="Library", xalign=0), "mwb-lib-title"), False, False, 0)
        self.sub = add_class(Gtk.Label(label="", xalign=0), "mwb-lib-sub")
        titles.pack_start(self.sub, False, False, 0)
        title.pack_start(titles, False, False, 0)
        keys = Gtk.Grid(column_spacing=24, row_spacing=8, valign=Gtk.Align.CENTER, halign=Gtk.Align.END)
        for i, (cap, text) in enumerate( (("Ctrl+N", "New notebook"), ("Ctrl+F", "or just type to search"),
                          ("Enter", "Opens the first match"), ("Right-click", "or ⋯ on a card: rename, export, delete"))):
            pair = Gtk.Box(spacing=8)
            pair.pack_start(add_class(Gtk.Label(label=cap), "key"), False, False, 0)
            pair.pack_start(add_class(Gtk.Label(label=text), "mwb-lib-keys"), False, False, 0)
            keys.attach(pair, i % 2, i // 2, 1, 1)
        title.pack_end(keys, True, True, 0)
        top.pack_start(title, False, False, 0)
        self.pack_start(top, False, False, 0)

        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, overlay_scrolling=False)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START,
                                homogeneous=True, column_spacing=10, row_spacing=10,
                                margin_start=26, margin_end=26, margin_bottom=32,
                                max_children_per_line=12, activate_on_single_click=True)
        self.flow.connect("child-activated", lambda _f, child: self.win.open_notebook(child.meta["path"]))
        self.flow.set_filter_func(self._filter)
        body.pack_start(self.flow, False, False, 0)
        self.empty = add_class(Gtk.Label(label="", halign=Gtk.Align.CENTER), "glass", "mwb-empty")
        self.empty.set_no_show_all(True)
        body.pack_start(self.empty, False, False, 0)
        scroll.add(body)
        self.pack_start(scroll, True, True, 0)

    # ------------------------------------------------------------ listing

    def _paint_bg(self, w, cr):
        W, H = w.get_allocated_width(), w.get_allocated_height()
        paint_night(cr, W, H, w.get_scale_factor())
        paint_twinkle(cr, W, H, self.twinkle.levels if Twinkle.enabled() else ())
        return False

    def refresh(self):
        for child in self.flow.get_children():
            self.flow.remove(child)
        metas = model.list_notebooks()
        self.sub.set_text(f"{len(metas)} notebook{'s' * (len(metas) != 1)} · newest first · saved in "
                          f"{model.NB_DIR.replace(os.path.expanduser('~'), '~')}")
        self.thumb_queue = []
        for meta in metas:
            self.flow.add(self._card(meta))
        self.flow.show_all()
        self._apply_filter()
        if not self.thumb_job and self.thumb_queue:
            self.thumb_job = GLib.idle_add(self._thumb_step)

    def _filter(self, child):
        q = self.search.get_text().strip().casefold()
        return not q or q in child.meta["title"].casefold()

    def _visible(self):
        return [c for c in self.flow.get_children() if self._filter(c)]

    def _apply_filter(self):
        self.flow.invalidate_filter()
        shown = self._visible()
        if shown:
            self.empty.hide()
        else:
            q = self.search.get_text().strip()
            self.empty.set_text(f"No notebook matches “{q}”." if q else
                                "No notebooks yet — make one with “+ New notebook” or “Open a PDF…”.")
            self.empty.show()

    def open_first(self):
        shown = self._visible()
        if shown:
            self.win.open_notebook(shown[0].meta["path"])

    def on_key(self, event):
        ctrl = event.state & Gdk.ModifierType.CONTROL_MASK
        key = Gdk.keyval_to_lower(latin_keyval(self, event))
        if ctrl and key == Gdk.KEY_n:
            self.new_blank("grid", None)
            return True
        if ctrl and key == Gdk.KEY_f:
            self.search.grab_focus()
            return True
        if key == Gdk.KEY_Escape and self.search.get_text():
            self.search.set_text("")
            return True
        if self.search.has_focus():
            return False
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.open_first()
            return True
        # type anywhere to search
        if not ctrl and Gdk.keyval_to_unicode(event.keyval) >= 0x20:
            self.search.grab_focus()
            return self.search.handle_event(event)
        return False

    # ------------------------------------------------------------ cards

    def _card(self, meta):
        child = Gtk.FlowBoxChild()
        child.meta = meta
        events = Gtk.EventBox()
        events.connect("button-press-event", self._card_press, meta)
        card = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "glass", "mwb-card")
        thumb = Gtk.Overlay()
        area = Gtk.DrawingArea()
        area.set_size_request(THUMB_W, THUMB_H)
        area.connect("draw", self._draw_thumb, meta)
        thumb.add(area)
        more = add_class(Gtk.MenuButton(can_focus=False, halign=Gtk.Align.END, valign=Gtk.Align.START,
                                        margin_top=6, margin_end=6), "mwb-card-menu")
        more.add(pixel_icon("dots", 24))
        more.set_tooltip_text("Rename, export or delete")
        more.set_popover(self._card_menu(meta, more))
        thumb.add_overlay(more)
        card.pack_start(thumb, False, False, 0)
        # long titles wrap (never "…"); the grid keeps every card the same height
        title = add_class(Gtk.Label(label=meta["title"], xalign=0, yalign=0, wrap=True, max_width_chars=22,
                                    width_chars=22, wrap_mode=2), "mwb-card-title")  # 2 = WORD_CHAR
        card.pack_start(title, True, True, 0)
        when = time.strftime("%d %b %Y · %H:%M", time.localtime(meta["updated"] / 1000))
        info = Gtk.Box(spacing=8)
        info.pack_start(add_class(Gtk.Label(label=f"{meta['pages']} page{'s' * (meta['pages'] != 1)}"), "tag"),
                        False, False, 0)
        info.pack_start(add_class(Gtk.Label(label=when, xalign=0), "mwb-card-date"), False, False, 0)
        card.pack_end(info, False, False, 0)
        events.add(card)
        child.add(events)
        key = meta["path"]
        if key not in self.thumbs:
            cached = self._thumb_file(meta)
            if os.path.exists(cached):
                try:
                    self.thumbs[key] = cairo.ImageSurface.create_from_png(cached)
                except (OSError, cairo.Error, MemoryError):
                    self.thumb_queue.append((meta, area))
            else:
                self.thumb_queue.append((meta, area))
        return child

    def _actions(self, meta):
        return (("Open", lambda: self.win.open_notebook(meta["path"])),
                ("Rename…", lambda: self.rename(meta)),
                ("Export as PDF…", lambda: self.export(meta)),
                ("Delete…", lambda: self.delete(meta)))

    def _card_menu(self, meta, relative):
        pop = Gtk.Popover(relative_to=relative)
        box = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2), "menu")
        box.set_size_request(200, -1)
        for label, handler in self._actions(meta):
            box.pack_start(menu_item(pop, label, handler, danger=label.startswith("Delete")), False, False, 0)
        box.show_all()
        pop.add(box)
        return pop

    @staticmethod
    def _thumb_file(meta):
        return os.path.join(THUMB_DIR, f"{meta['id']}-{meta['updated']}.png")

    def _thumb_step(self):
        if not self.thumb_queue:
            self.thumb_job = 0
            return False
        meta, area = self.thumb_queue.pop(0)
        try:
            surf = R.render_thumbnail(meta["first_page"], THUMB_W * 2, R.Cache())
            self.thumbs[meta["path"]] = surf
            os.makedirs(THUMB_DIR, exist_ok=True)
            surf.write_to_png(self._thumb_file(meta))
        except Exception:  # noqa: BLE001 — a bad page just keeps the placeholder
            pass
        area.queue_draw()
        return True

    def _draw_thumb(self, area, cr, meta):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgba(*pal()["well"])
        cr.rectangle(0, 0, w, h)
        cr.fill()
        surf = self.thumbs.get(meta["path"])
        if not surf:
            return
        sw, sh = surf.get_width(), surf.get_height()
        k = min(w / sw, h / sh)
        cr.save()
        cr.translate((w - sw * k) / 2, (h - sh * k) / 2)
        cr.scale(k, k)
        cr.set_source_surface(surf, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.paint()
        cr.restore()

    def _card_press(self, widget, event, meta):
        if event.button != 3:
            return False
        menu = add_class(Gtk.Menu(), "context-menu")
        for label, handler in self._actions(meta):
            item = Gtk.MenuItem(label=label)
            item.connect("activate", lambda _i, h=handler: GLib.idle_add(lambda: h() and False))
            menu.append(item)
        menu.show_all()
        menu.attach_to_widget(widget, None)
        menu.popup_at_pointer(event)
        return True

    # ------------------------------------------------------------ actions

    def rename(self, meta):
        title = self.win.dialog("Rename", "Notebook name", "Enter renames · the file in "
                                f"{model.NB_DIR.replace(os.path.expanduser('~'), '~')} is renamed too",
                                ok="Rename", entry=meta["title"])
        if title and title != meta["title"]:
            try:
                model.rename(meta["path"], title)
            except (OSError, ValueError) as e:
                self.win.error("Could not rename", str(e))
            self.refresh()

    def export(self, meta):
        dialog = Gtk.FileChooserNative.new("Export PDF", self.win, Gtk.FileChooserAction.SAVE, "Export", "Cancel")
        dialog.set_do_overwrite_confirmation(True)
        dialog.set_current_name(meta["title"] + ".pdf")
        if dialog.run() != Gtk.ResponseType.ACCEPT:
            return
        out = dialog.get_filename()
        if not out.lower().endswith(".pdf"):
            out += ".pdf"
        try:
            R.export_pdf(out, model.load(meta["path"])["notebook"]["pages"], R.Cache())
        except (OSError, ValueError, cairo.Error) as e:
            self.win.error("Could not export", str(e))

    def delete(self, meta):
        trash = os.path.join(model.NB_DIR, ".trash").replace(os.path.expanduser("~"), "~")
        if self.win.dialog("Delete", f"Delete “{meta['title']}”?",
                           f"It moves to {trash}, so you can get it back by hand.",
                           ok="Delete notebook", danger=True):
            try:
                model.delete(meta["path"])
            except OSError as e:
                self.win.error("Could not delete", str(e))
            self.refresh()

    def new_blank(self, bg, ph):
        """One click: create "Untitled" and open it; rename later from the title in the top bar."""
        path = model.create("Untitled", [model.blank_page(bg, ph)])
        self.win.open_notebook(path)
        self.win.editor.show_toast("New notebook · click its name at the top left to rename it", 3000)

    def new_from_pdf(self):
        pdf = self.win.choose_pdf()
        if not pdf:
            return
        title = os.path.splitext(os.path.basename(pdf))[0]
        self.win.run_pdf_import(pdf, lambda pages: self.win.open_notebook(model.create(title, pages)))


# --------------------------------------------------------------------------
# Window + app
# --------------------------------------------------------------------------

class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="MyWhiteBoard")
        self.set_default_size(1280, 820)
        add_class(self, "mwb-root")
        self.set_icon_name("mywhiteboard")
        self.is_fullscreen = False
        self.connect("window-state-event", self._on_state)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self.library = Library(self)
        self.editor = Editor(self)
        self.stack.add_named(self.library, "library")
        self.stack.add_named(self.editor, "editor")
        self.add(self.stack)
        self.connect("key-press-event", self._on_key)
        self.connect("key-release-event", self._on_key_release)
        self.connect("delete-event", self._on_delete)
        self.connect("map-event", lambda *_: self.set_focus(None))
        self.show_all()
        self.maximize()
        self.show_library()

    def dialog(self, tab, title, detail="", ok=None, danger=False, entry=None, cancel="Cancel"):
        """Themed modal dialog: an undecorated window holding one blue window with a
        name tab. Enter = the default button, Esc = cancel. Returns True / False, or the
        entry text (None when cancelled) when entry is given."""
        dlg = Gtk.Dialog(transient_for=self, modal=True, decorated=False, resizable=False,
                         window_position=Gtk.WindowPosition.CENTER_ON_PARENT)
        add_class(dlg, "mwb-dialog")
        visual = dlg.get_screen().get_rgba_visual()
        if visual and dlg.get_screen().is_composited():
            dlg.set_visual(visual)      # rounded corners + shadow over the app
        else:
            add_class(dlg, "solid")
        area = dlg.get_content_area()
        area.set_border_width(0)
        box = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "mwb-dialog-box")
        box.set_size_request(420, -1)
        box.pack_start(add_class(Gtk.Label(label=tab.upper(), xalign=0), "tab", *(["bad"] if danger else [])),
                       False, False, 0)
        box.pack_start(add_class(Gtk.Label(label=title, xalign=0, wrap=True, max_width_chars=44), "dialog-title"),
                       False, False, 0)
        field = None
        if entry is not None:
            field = add_class(Gtk.Entry(text=entry, activates_default=True, width_chars=36, margin_top=6), "field")
            box.pack_start(field, False, False, 0)
        if detail:
            box.pack_start(add_class(Gtk.Label(label=detail, xalign=0, wrap=True, max_width_chars=52),
                                     "dim" if entry is not None else "dialog-text"), False, False, 0)
        buttons = Gtk.Box(spacing=10, halign=Gtk.Align.END, margin_top=14)
        if cancel:
            b = add_class(Gtk.Button(label=cancel), "btn")
            b.connect("clicked", lambda _b: dlg.response(Gtk.ResponseType.CANCEL))
            buttons.pack_start(b, False, False, 0)
        if ok:
            b = add_class(Gtk.Button(label=ok, can_default=True), "btn-del" if danger else "btn-p")
            b.connect("clicked", lambda _b: dlg.response(Gtk.ResponseType.OK))
            buttons.pack_start(b, False, False, 0)
            dlg.set_default(b)
        box.pack_start(buttons, False, False, 0)
        area.pack_start(box, True, True, 0)
        dlg.show_all()
        if field:
            field.grab_focus()
            field.select_region(0, -1)
        res = dlg.run() == Gtk.ResponseType.OK
        text = field.get_text().strip() if field else None
        dlg.destroy()
        self.set_focus(None)
        if entry is not None:
            return text if res and text else None
        return res

    def _on_state(self, _w, event):
        self.is_fullscreen = bool(event.new_window_state & Gdk.WindowState.FULLSCREEN)

    def toggle_fullscreen(self):
        (self.unfullscreen if self.is_fullscreen else self.fullscreen)()
        GLib.timeout_add(250, lambda: self.editor.fit() and False)

    def _on_key(self, _w, event):
        if self.stack.get_visible_child() is self.editor:
            return self.editor.on_key(event)
        if latin_keyval(self, event) == Gdk.KEY_F11:
            self.toggle_fullscreen()
            return True
        return self.library.on_key(event)

    def _on_key_release(self, _w, event):
        if self.stack.get_visible_child() is self.editor:
            return self.editor.on_key_release(event)
        return False

    def _on_delete(self, *_):
        self.editor.close()
        return False

    def show_library(self):
        self.editor.close()
        self.set_title("MyWhiteBoard")
        self.library.refresh()
        self.stack.set_visible_child(self.library)

    def open_notebook(self, path):
        try:
            self.editor.open(path)
        except (OSError, ValueError) as e:
            self.error("Could not open notebook", f"{os.path.basename(path)}: {e}")
            self.show_library()
            return
        self.stack.set_visible_child(self.editor)
        # GTK hands focus to the first focusable widget (the size box) when the page
        # appears; clear it so single keys stay shortcuts (QuickInk had the same bug).
        self.set_focus(None)
        GLib.idle_add(lambda: self.set_focus(None) or self.editor.fit() and False)
        GLib.timeout_add(300, lambda: self.set_focus(None) and False)

    def error(self, title, detail):
        self.dialog("Error", title, detail, danger=True, cancel="Close")

    def choose_pdf(self):
        dialog = Gtk.FileChooserNative.new("Choose a PDF", self, Gtk.FileChooserAction.OPEN, "Open", "Cancel")
        filt = Gtk.FileFilter()
        filt.set_name("PDF documents")
        filt.add_mime_type("application/pdf")
        filt.add_pattern("*.pdf")
        dialog.add_filter(filt)
        return dialog.get_filename() if dialog.run() == Gtk.ResponseType.ACCEPT else None

    def run_pdf_import(self, pdf, on_done):
        """Rasterize in a worker thread with a progress dialog; on_done(pages) on the main thread."""
        dialog = Gtk.Dialog(transient_for=self, modal=True, deletable=False, decorated=False, resizable=False,
                            window_position=Gtk.WindowPosition.CENTER_ON_PARENT)
        add_class(dialog, "mwb-dialog")
        visual = dialog.get_screen().get_rgba_visual()
        if visual and dialog.get_screen().is_composited():
            dialog.set_visual(visual)
        else:
            add_class(dialog, "solid")
        box = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "mwb-dialog-box")
        box.set_size_request(380, -1)
        box.pack_start(add_class(Gtk.Label(label="IMPORTING", xalign=0), "tab"), False, False, 0)
        row = Gtk.Box(spacing=12)
        row.pack_start(add_class(Gtk.Label(label=os.path.basename(pdf), xalign=0, ellipsize=2,
                                           max_width_chars=30), "dialog-text"), True, True, 0)
        status = add_class(Gtk.Label(label="starting…", xalign=1), "dim")
        row.pack_end(status, False, False, 0)
        box.pack_start(row, False, False, 0)
        bar = Gtk.ProgressBar(margin_top=4)
        box.pack_start(bar, False, False, 0)
        dialog.get_content_area().set_border_width(0)
        dialog.get_content_area().pack_start(box, True, True, 0)
        dialog.show_all()

        def progress(done, total):
            GLib.idle_add(lambda: (bar.set_fraction(done / total),
                                   status.set_text(f"page {done} / {total}")) and False)

        def finish(pages, err):
            dialog.destroy()
            if err:
                self.error("Could not import that PDF", err)
            else:
                on_done(pages)
            return False

        def work():
            try:
                pages = model.pdf_to_pages(pdf, progress)
                GLib.idle_add(finish, pages, None)
            except Exception as e:  # noqa: BLE001 — shown to the user
                GLib.idle_add(finish, None, str(e) or e.__class__.__name__)
        threading.Thread(target=work, daemon=True).start()


class App(Gtk.Application):
    def __init__(self):
        flags = Gio.ApplicationFlags.HANDLES_OPEN
        if os.environ.get("MWB_NON_UNIQUE"):
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=APP_ID, flags=flags)
        self.win = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def _window(self):
        if not self.win:
            self.win = MainWindow(self)
        return self.win

    def do_activate(self):
        self._window().present()

    def do_open(self, files, _n, _hint):
        win = self._window()
        path = files[0].get_path() if files else None
        if path and path.endswith(".whiteboard"):
            win.open_notebook(path)
        elif path and path.lower().endswith(".pdf"):
            title = os.path.splitext(os.path.basename(path))[0]
            win.run_pdf_import(path, lambda pages: win.open_notebook(model.create(title, pages)))
        win.present()


def main():
    # WM_CLASS "mywhiteboard" (same as the old app's StartupWMClass) so the panel
    # groups the window under the launcher.
    GLib.set_prgname("mywhiteboard")
    if "--help" in sys.argv or "-h" in sys.argv:
        print(help_text())
        return 0
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
