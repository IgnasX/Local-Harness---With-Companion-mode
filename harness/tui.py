"""Black-terminal Traveller HUD: bulky grey type, mouse buttons, FAQ."""

from __future__ import annotations

import ctypes
import ctypes.util
import curses
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from harness.client import ChatClient, ClientError, ThinkFilter, completion_stats
from harness.config import Config, save, xdg_data_dir
from harness.library import get_chat, list_chats, save_chat as write_library_chat
from harness.hardware import detect
from harness.loop import Agent
from harness.runtime import (
    RuntimeError_,
    apply_backend,
    chat_models,
    eject_all,
    inventory,
    list_backends,
    loaded_llm,
    select_model,
)
from harness.tui_font import banner
from harness.web import chat_messages

FAQ_LINES = [
    "backend   which local server",
    "model      which weights to use",
    "Mount      load model onto GPU",
    "Eject      unload, free VRAM",
    "8 / 16 / 32  agent step budget",
    "Agent      ON = can write vault",
    "New        start a blank chat",
    "Chats      switch / rename chats",
    "Chats stay after Quit.",
    "Copy       last model reply",
    "Send       run the prompt",
    "Stop       cancel generation",
    "Quit       leave the TUI",
    "",
    "Wheel over a pane to scroll it.",
    "Chats list: wheel or arrows.",
    "Click [r] on a chat to rename.",
    "Tab switches chat / thinking.",
    "Type at the bottom. Enter sends.",
]


@dataclass
class Hit:
    x0: int
    y0: int
    x1: int
    y1: int
    name: str
    payload: str = ""


def _uid() -> str:
    return f"{int(time.time() * 1000):x}"


def _chat_title(messages: list[dict[str, Any]]) -> str:
    for msg in messages:
        if msg.get("role") == "user":
            text = str(msg.get("content") or "").strip()
            if text:
                return _short(text, 36)
    return "New chat"


def _as_ms(ts: Any) -> int:
    try:
        n = float(ts or 0)
    except (TypeError, ValueError):
        n = 0.0
    if n <= 0:
        return int(time.time() * 1000)
    if n < 1e12:
        return int(n * 1000.0)
    return int(n)


def _as_seconds(ts: Any) -> float:
    try:
        n = float(ts or 0)
    except (TypeError, ValueError):
        return 0.0
    if n > 1e12:
        return n / 1000.0
    return n


def _chat_when(chat: "Chat") -> float:
    for msg in reversed(chat.messages):
        ts = _as_seconds(msg.get("ts"))
        if ts:
            return ts
    return _as_seconds(chat.created) or time.time()


def _chat_stamp(ts: float, now: float | None = None) -> str:
    dt = datetime.fromtimestamp(float(ts or 0.0))
    current = datetime.fromtimestamp(now if now is not None else time.time())
    if dt.date() == current.date():
        return dt.strftime("%H:%M")
    if dt.year == current.year:
        return dt.strftime("%m-%d %H:%M")
    return dt.strftime("%Y-%m-%d")


def refresh_chat_title(chat: "Chat", messages: list[dict[str, Any]]) -> None:
    chat.messages = list(messages)
    if not chat.renamed:
        chat.title = _chat_title(messages)


def rename_chat(chat: "Chat", title: str) -> bool:
    name = (title or "").strip()
    if not name:
        return False
    chat.title = _short(name, 48)
    chat.renamed = True
    return True


def format_tps(tps: float) -> str:
    try:
        n = float(tps or 0)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n >= 100:
        return f"{n:.0f} tok/s"
    return f"{n:.1f} tok/s"


def last_tps(messages: list[dict[str, Any]]) -> float:
    for msg in reversed(messages):
        if msg.get("role") != "assistant":
            continue
        speed = msg.get("speed") or {}
        try:
            return float(speed.get("tps") or 0)
        except (TypeError, ValueError, AttributeError):
            return 0.0
    return 0.0


def chat_copy_text(messages: list[dict[str, Any]]) -> str:
    """Last model reply, or the whole chat if there isn't one yet."""
    for msg in reversed(messages):
        if msg.get("role") == "assistant":
            text = str(msg.get("content") or "").strip()
            if text:
                return text
    parts: list[str] = []
    for msg in messages:
        text = str(msg.get("content") or "").strip()
        if not text:
            continue
        who = "you" if msg.get("role") == "user" else "model"
        parts.append(f"{who}:\n{text}")
    return "\n\n".join(parts)


def _copy_cli(text: str) -> bool:
    blob = text.encode("utf-8")
    for cmd in (
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
        ["pbcopy"],
    ):
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(
                cmd,
                input=blob,
                check=True,
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


_XA_ATOM = 4
_XA_STRING = 31
_XA_PRIMARY = 1
_SELECTION_REQUEST = 30
_SELECTION_NOTIFY = 31
_PROP_REPLACE = 0


class _XSelReq(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("owner", ctypes.c_ulong),
        ("requestor", ctypes.c_ulong),
        ("selection", ctypes.c_ulong),
        ("target", ctypes.c_ulong),
        ("property", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
    ]


class _XSelEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("requestor", ctypes.c_ulong),
        ("selection", ctypes.c_ulong),
        ("target", ctypes.c_ulong),
        ("property", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xselectionrequest", _XSelReq),
        ("xselection", _XSelEvent),
        ("pad", ctypes.c_long * 24),
    ]


_x11_lock = threading.Lock()
_x11_text = b""
_x11_new = False
_x11_ready = threading.Event()
_x11_ok = False
_x11_thread: threading.Thread | None = None


def _x11_clipboard_loop() -> None:
    global _x11_ok
    try:
        libname = ctypes.util.find_library("X11")
        if not libname:
            _x11_ready.set()
            return
        lib = ctypes.cdll.LoadLibrary(libname)
        lib.XInitThreads.restype = ctypes.c_int
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XCreateSimpleWindow.restype = ctypes.c_ulong
        lib.XCreateSimpleWindow.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        lib.XInternAtom.restype = ctypes.c_ulong
        lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.XSetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        lib.XGetSelectionOwner.restype = ctypes.c_ulong
        lib.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        lib.XFlush.argtypes = [ctypes.c_void_p]
        lib.XPending.restype = ctypes.c_int
        lib.XPending.argtypes = [ctypes.c_void_p]
        lib.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.XChangeProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
        try:
            lib.XInitThreads()
        except Exception:
            pass
        dpy = lib.XOpenDisplay(None)
        if not dpy:
            _x11_ready.set()
            return
        root = lib.XDefaultRootWindow(dpy)
        win = lib.XCreateSimpleWindow(dpy, root, 0, 0, 1, 1, 0, 0, 0)
        clipboard = lib.XInternAtom(dpy, b"CLIPBOARD", 0)
        utf8 = lib.XInternAtom(dpy, b"UTF8_STRING", 0)
        targets = lib.XInternAtom(dpy, b"TARGETS", 0)
        text_atom = lib.XInternAtom(dpy, b"TEXT", 0)
        payload = b""
        _x11_ok = True
        _x11_ready.set()
        while True:
            take = False
            with _x11_lock:
                if _x11_new:
                    payload = _x11_text
                    take = True
                    globals()["_x11_new"] = False
            if take:
                lib.XSetSelectionOwner(dpy, clipboard, win, 0)
                lib.XSetSelectionOwner(dpy, _XA_PRIMARY, win, 0)
                lib.XFlush(dpy)
                _x11_ok = lib.XGetSelectionOwner(dpy, clipboard) == win
            while lib.XPending(dpy):
                ev = _XEvent()
                lib.XNextEvent(dpy, ctypes.byref(ev))
                if ev.type != _SELECTION_REQUEST:
                    continue
                req = ev.xselectionrequest
                prop = req.property or req.target
                if req.target == targets:
                    atoms = (ctypes.c_uint32 * 4)(utf8, _XA_STRING, text_atom, targets)
                    lib.XChangeProperty(
                        dpy, req.requestor, prop, _XA_ATOM, 32, _PROP_REPLACE, ctypes.cast(atoms, ctypes.c_void_p), 4
                    )
                elif req.target in (utf8, _XA_STRING, text_atom):
                    buf = ctypes.create_string_buffer(payload)
                    lib.XChangeProperty(
                        dpy, req.requestor, prop, req.target, 8, _PROP_REPLACE, buf, len(payload)
                    )
                else:
                    prop = 0
                n = _XEvent()
                n.xselection.type = _SELECTION_NOTIFY
                n.xselection.display = req.display
                n.xselection.requestor = req.requestor
                n.xselection.selection = req.selection
                n.xselection.target = req.target
                n.xselection.property = prop
                n.xselection.time = req.time
                lib.XSendEvent(dpy, req.requestor, 0, 0, ctypes.byref(n))
                lib.XFlush(dpy)
            time.sleep(0.03)
    except Exception:
        _x11_ok = False
        _x11_ready.set()


def _copy_x11(text: str) -> bool:
    global _x11_thread
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    blob = text.encode("utf-8")
    with _x11_lock:
        globals()["_x11_text"] = blob
        globals()["_x11_new"] = True
    if _x11_thread is None or not _x11_thread.is_alive():
        _x11_ready.clear()
        _x11_thread = threading.Thread(target=_x11_clipboard_loop, name="clip", daemon=True)
        _x11_thread.start()
        _x11_ready.wait(timeout=1.0)
    deadline = time.time() + 0.4
    while time.time() < deadline:
        with _x11_lock:
            pending = _x11_new
        if not pending:
            break
        time.sleep(0.02)
    return bool(_x11_ok)


def _copy_osc52(text: str) -> bool:
    try:
        import base64

        b64 = base64.b64encode(text.encode("utf-8")[:60_000]).decode("ascii")
        seq = f"\033]52;c;{b64}\a".encode("ascii")
        try:
            with open("/dev/tty", "wb") as tty:
                tty.write(seq)
                tty.flush()
        except OSError:
            os.write(sys.stdout.fileno(), seq)
        return True
    except Exception:
        return False


def copy_to_clipboard(text: str) -> str:
    if not (text or "").strip():
        return "nothing to copy"
    if _copy_cli(text):
        return "copied"
    if _copy_x11(text):
        return "copied"
    if _copy_osc52(text):
        return "copied"
    return "copy failed"


def visible_slice(items: list, scroll: int, pin: bool, view_h: int) -> list:
    """Newest-at-bottom window; pin follows the end, scroll offsets upward."""
    view_h = max(1, int(view_h))
    n = len(items)
    if pin or n <= view_h:
        start = max(0, n - view_h)
    else:
        max_off = max(0, n - view_h)
        scroll = min(max(0, int(scroll)), max_off)
        start = max(0, n - view_h - scroll)
    return items[start : start + view_h]


@dataclass
class Chat:
    id: str
    title: str = "New chat"
    messages: list[dict[str, Any]] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    renamed: bool = False


def chat_to_library(chat: Chat) -> dict[str, Any]:
    messages = []
    for msg in chat.messages:
        item = dict(msg)
        if item.get("ts") is not None:
            item["ts"] = _as_ms(item.get("ts"))
        messages.append(item)
    return {
        "id": chat.id,
        "title": chat.title if chat.renamed else "",
        "created": _as_ms(chat.created),
        "messages": messages,
        "renamed": bool(chat.renamed),
    }


def chat_from_library(row: dict[str, Any]) -> Chat:
    messages: list[dict[str, Any]] = []
    for msg in row.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        item = dict(msg)
        if item.get("ts"):
            item["ts"] = _as_seconds(item.get("ts"))
        messages.append(item)
    title = str(row.get("title") or "").strip()
    renamed = bool(row.get("renamed")) or bool(title)
    if not title:
        title = _chat_title(messages)
        renamed = False
    return Chat(
        id=str(row.get("id") or _uid()),
        title=title,
        messages=messages,
        created=_as_seconds(row.get("created")) or time.time(),
        renamed=renamed,
    )


def should_persist_chat(chat: Chat) -> bool:
    if chat.renamed:
        return True
    for msg in chat.messages:
        if str(msg.get("content") or "").strip():
            return True
        if str(msg.get("thinking") or "").strip():
            return True
        if msg.get("steps"):
            return True
    return False


def load_tui_chats() -> list[Chat]:
    chats: list[Chat] = []
    try:
        rows = list_chats()
    except Exception:
        return []
    for row in reversed(rows):
        cid = str(row.get("id") or "")
        try:
            full = get_chat(cid)
        except Exception:
            continue
        if not full:
            continue
        try:
            chats.append(chat_from_library(full))
        except Exception:
            continue
    return chats


def tui_session_path() -> Path:
    return xdg_data_dir() / "tui-session.json"


def load_tui_session() -> str:
    try:
        data = json.loads(tui_session_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return ""
    if isinstance(data, dict):
        return str(data.get("chat_id") or "")
    return ""


def save_tui_session(chat_id: str) -> None:
    try:
        tui_session_path().write_text(json.dumps({"chat_id": chat_id}), encoding="utf-8")
    except OSError:
        pass


@dataclass
class TuiState:
    cfg: Config
    agent: bool = False
    input: str = ""
    cursor: int = 0
    status: str = "idle"
    messages: list[dict[str, Any]] = field(default_factory=list)
    scroll: int = 0  # 0 = follow bottom
    pin: bool = True
    menu: str = ""  # "", "backend", "model", "faq", "chats"
    backends: list[dict[str, Any]] = field(default_factory=list)
    generating: bool = False
    cancel: threading.Event = field(default_factory=threading.Event)
    events: queue.Queue = field(default_factory=queue.Queue)
    hits: list[Hit] = field(default_factory=list)
    chats: list[Chat] = field(default_factory=list)
    chat_id: str = ""
    mounted: str = ""
    mounted_at: float = 0.0
    row_count: int = 0
    view_h: int = 1
    think_scroll: int = 0
    think_pin: bool = True
    think_rows: int = 0
    think_h: int = 1
    focus: str = "chat"  # "chat" or "think"
    think_box: tuple[int, int, int, int] = (0, 0, 0, 0)  # x0,y0,x1,y1
    chat_box: tuple[int, int, int, int] = (0, 0, 0, 0)
    chats_scroll: int = 0
    chats_pin: bool = True
    chats_rows: int = 0
    chats_h: int = 1
    chats_box: tuple[int, int, int, int] = (0, 0, 0, 0)
    rename_id: str = ""
    rename_buf: str = ""
    tps: float = 0.0
    gen_t0: float = 0.0
    gen_chars: int = 0


def _short(text: str, n: int) -> str:
    text = (text or "").replace("\n", " ")
    if len(text) <= n:
        return text
    return text[: max(0, n - 1)] + "…"


def wrap_text(text: str, width: int) -> list[str]:
    """Word-wrap so lines fit the pane; long tokens are hard-broken."""
    width = max(8, int(width))
    out: list[str] = []
    paras = str(text or "").splitlines() or [""]
    for para in paras:
        if not para:
            out.append("")
            continue
        line = ""
        for word in para.split(" "):
            while len(word) > width:
                if line:
                    out.append(line)
                    line = ""
                out.append(word[:width])
                word = word[width:]
            if not line:
                line = word
            elif len(line) + 1 + len(word) <= width:
                line = f"{line} {word}"
            else:
                out.append(line)
                line = word
        out.append(line)
    return out or [""]


def apply_scroll(scroll: int, pin: bool, delta: int, rows: int, view_h: int) -> tuple[int, bool]:
    """Move the transcript: positive delta is up, 0 is the live bottom."""
    max_off = max(0, int(rows) - max(1, int(view_h)))
    if delta > 0:
        pin = False
        scroll = min(max_off, int(scroll) + int(delta))
    else:
        scroll = max(0, int(scroll) + int(delta))
        if scroll == 0:
            pin = True
    if scroll > max_off:
        scroll = max_off
    return scroll, pin


@dataclass
class Palette:
    grey: int
    white: int
    inv: int
    dim: int
    you: int
    model: int
    red: int


def _palette(stdscr: curses.window) -> Palette:
    """Grey UI, white accents, cyan you, amber model."""
    bold = curses.A_BOLD
    dim = curses.A_DIM
    rev = curses.A_REVERSE
    fallback = Palette(bold, bold, rev, dim, bold, dim, bold)
    try:
        curses.start_color()
    except curses.error:
        return fallback
    try:
        curses.use_default_colors()
    except curses.error:
        pass
    black = curses.COLOR_BLACK
    try:
        ncolors = int(curses.COLORS)
    except Exception:
        ncolors = 0
    try:
        if ncolors >= 256:
            curses.init_pair(1, 252, black)  # light grey UI
            curses.init_pair(2, 255, black)  # white
            curses.init_pair(3, black, 252)  # inverted
            curses.init_pair(4, 238, black)  # dim
            curses.init_pair(5, 81, black)  # you — cyan
            curses.init_pair(6, 186, black)  # model — amber
            curses.init_pair(7, 196, black)  # thinking dot — red
            return Palette(
                curses.color_pair(1) | bold,
                curses.color_pair(2) | bold,
                curses.color_pair(3),
                curses.color_pair(4),
                curses.color_pair(5) | bold,
                curses.color_pair(6) | bold,
                curses.color_pair(7) | bold,
            )
        if ncolors >= 8:
            curses.init_pair(1, curses.COLOR_WHITE, black)
            curses.init_pair(2, curses.COLOR_WHITE, black)
            curses.init_pair(3, black, curses.COLOR_WHITE)
            curses.init_pair(4, curses.COLOR_WHITE, black)
            curses.init_pair(5, curses.COLOR_CYAN, black)
            curses.init_pair(6, curses.COLOR_YELLOW, black)
            curses.init_pair(7, curses.COLOR_RED, black)
            return Palette(
                curses.color_pair(1) | bold,
                curses.color_pair(2) | bold,
                curses.color_pair(3),
                curses.color_pair(4) | dim,
                curses.color_pair(5) | bold,
                curses.color_pair(6) | bold,
                curses.color_pair(7) | bold,
            )
    except (curses.error, ValueError):
        pass
    return fallback


def put_bar(scr: curses.window, y: int, x: int, text: str, attr: int, width: int) -> None:
    if width <= 0:
        return
    put(scr, y, x, ((text or "") + " " * width)[:width], attr)


def put(scr: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
    h, w = scr.getmaxyx()
    if y < 0 or y >= h or x >= w or x < 0:
        return
    limit = w - x
    if y == h - 1:
        limit = max(0, limit - 1)
    text = (text or "")[:limit]
    if not text:
        return
    try:
        scr.addstr(y, x, text, attr)
    except curses.error:
        return


def add_hit(hits: list[Hit], y: int, x: int, label: str, name: str, payload: str = "") -> int:
    hits.append(Hit(x, y, x + len(label), y + 1, name, payload))
    return x + len(label) + 1


def draw_btn(scr, y, x, label, attr, hits, name, payload="", hot=False, inv=0) -> int:
    text = f"[ {label} ]"
    draw = (inv if hot else attr) | (curses.A_BOLD if hot else 0)
    put(scr, y, x, text, draw)
    return add_hit(hits, y, x, text, name, payload) + 2


def draw_bulk_btn(scr, y, x, label, attr, hits, name, payload="", hot=False, inv=0, gap=3) -> int:
    inner = f"  {label}  "
    width = len(inner)
    draw = (inv if hot else attr) | curses.A_BOLD
    put(scr, y, x, "┌" + "─" * width + "┐", draw)
    put(scr, y + 1, x, "│" + inner + "│", draw)
    put(scr, y + 2, x, "└" + "─" * width + "┘", draw)
    hits.append(Hit(x, y, x + width + 2, y + 3, name, payload))
    return x + width + 2 + gap


class TravellerTui:
    def __init__(self, cfg: Config):
        self.state = TuiState(cfg=cfg)
        loaded = load_tui_chats()
        if loaded:
            self.state.chats = loaded
            want = load_tui_session()
            chosen = next((c for c in loaded if c.id == want), loaded[-1])
            self.state.chat_id = chosen.id
            self.state.messages = list(chosen.messages)
            self.state.tps = last_tps(chosen.messages)
        else:
            first = Chat(id=_uid())
            self.state.chats = [first]
            self.state.chat_id = first.id
        self._hw = detect()
        self._refresh_backends()
        self._refresh_mounted(force=True)

    def _persist_chat(self, chat: Chat) -> None:
        if not should_persist_chat(chat):
            return
        try:
            write_library_chat(chat.id, chat_to_library(chat))
        except Exception:
            pass

    def _persist_session(self) -> None:
        self._save_current()
        try:
            save_tui_session(self.state.chat_id)
        except Exception:
            pass

    def _refresh_backends(self) -> None:
        try:
            self.state.backends = list_backends(self.state.cfg)
        except Exception:
            self.state.backends = []

    def _models(self) -> list[str]:
        cfg = self.state.cfg
        try:
            return [m.id for m in chat_models(inventory(cfg))]
        except Exception:
            hit = next((b for b in self.state.backends if b.get("provider") == cfg.provider), None)
            if hit:
                return list(hit.get("models") or [])
            return []

    def _refresh_mounted(self, force: bool = False) -> None:
        st = self.state
        now = time.time()
        if not force and now - st.mounted_at < 2.0:
            return
        st.mounted_at = now
        try:
            st.mounted = loaded_llm(inventory(st.cfg))
        except Exception:
            st.mounted = ""

    def _save_current(self) -> None:
        st = self.state
        target = None
        for chat in st.chats:
            if chat.id == st.chat_id:
                refresh_chat_title(chat, st.messages)
                target = chat
                break
        if target is None:
            target = Chat(
                id=st.chat_id or _uid(),
                title=_chat_title(st.messages),
                messages=list(st.messages),
            )
            st.chats.append(target)
        self._persist_chat(target)
        save_tui_session(st.chat_id)

    def _switch_chat(self, chat_id: str) -> None:
        st = self.state
        if chat_id == st.chat_id:
            return
        self._save_current()
        for chat in st.chats:
            if chat.id == chat_id:
                st.chat_id = chat.id
                st.messages = list(chat.messages)
                st.scroll = 0
                st.pin = True
                st.tps = last_tps(st.messages)
                st.status = chat.title
                return

    def _push(self, role: str, text: str) -> dict[str, Any]:
        msg = {
            "role": role,
            "content": text,
            "ts": time.time(),
            "thinking": "",
            "steps": [],
            "think_open": False,
        }
        self.state.messages.append(msg)
        return msg

    def run(self, stdscr: curses.window) -> None:
        stdscr.keypad(True)
        stdscr.nodelay(True)
        stdscr.timeout(80)
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
        except Exception:
            pass
        pal = _palette(stdscr)
        try:
            stdscr.bkgd(" ", pal.grey)
        except curses.error:
            pass
        self.state.status = "ready · click a choice or type"
        while True:
            self._drain()
            self._draw(stdscr, pal)
            ch = stdscr.getch()
            if ch == -1:
                continue
            if ch == curses.KEY_RESIZE:
                continue
            if ch == curses.KEY_MOUSE:
                if self._mouse(stdscr):
                    return
                continue
            if self._key(ch):
                return

    def _drain(self) -> None:
        st = self.state
        while True:
            try:
                ev = st.events.get_nowait()
            except queue.Empty:
                return
            kind = ev.get("type")
            last = st.messages[-1] if st.messages else None
            if kind == "status":
                text = str(ev.get("text") or "")
                st.status = text
                if last and last.get("role") == "assistant" and text:
                    steps = last.setdefault("steps", [])
                    if not steps or steps[-1] != text:
                        steps.append(text)
                    if st.think_pin:
                        st.think_scroll = 0
            elif kind == "token":
                text = ev.get("text") or ""
                if last and last.get("role") == "assistant":
                    last["content"] = (last.get("content") or "") + text
                if text:
                    st.gen_chars += len(str(text))
                    self._refresh_tps()
                if st.pin:
                    st.scroll = 0
            elif kind == "file":
                path = ev.get("path") or "file"
                body = ev.get("content") or ""
                blob = f"\n\nwrote {path}\n{body}\n"
                if last and last.get("role") == "assistant":
                    last["content"] = (last.get("content") or "") + blob
            elif kind == "think":
                st.status = "thinking…"
                if last and last.get("role") == "assistant":
                    last["thinking"] = (last.get("thinking") or "") + (ev.get("text") or "")
                if st.think_pin:
                    st.think_scroll = 0
            elif kind == "done":
                st.generating = False
                self._apply_speed(ev, last)
                st.status = "ready"
                self._save_current()
            elif kind == "error":
                st.generating = False
                st.status = str(ev.get("text") or "error")
                if last and last.get("role") == "assistant":
                    last["content"] = (last.get("content") or "") + "\n" + st.status
                self._save_current()
            elif kind == "stopped":
                st.generating = False
                st.status = "stopped"
                if last and last.get("role") == "assistant" and st.tps:
                    last.setdefault(
                        "speed",
                        {"tps": st.tps, "tokens": 0, "elapsed_ms": 0, "source": "est"},
                    )
                self._save_current()
            elif kind == "mounted":
                st.mounted = str(ev.get("text") or "")
                st.mounted_at = time.time()

    def _draw(self, scr: curses.window, pal: Palette) -> None:
        st = self.state
        st.hits = []
        st.think_box = (0, 0, 0, 0)
        st.chats_box = (0, 0, 0, 0)
        scr.erase()
        h, w = scr.getmaxyx()
        grey, inv = pal.grey, pal.inv

        title = banner(w)
        y = 0
        for line in title:
            put_bar(scr, y, 0, "", grey, w - 1)
            put(scr, y, max(0, (w - len(line)) // 2), line, grey)
            y += 1
        put_bar(scr, y, 0, "", grey, w - 1)
        clock = datetime.now().strftime("%Y-%m-%d  %H:%M:%S")
        put(scr, y, max(1, w - len(clock) - 2), clock, grey)
        y += 1

        cfg = st.cfg
        items = [
            (cfg.provider or "backend", "menu", "backend", st.menu == "backend"),
            (_short(cfg.model or "model", 16), "menu", "model", st.menu == "model"),
            ("Mount", "mount", "", False),
            ("Eject", "eject", "", False),
            ("FAQ", "faq", "", st.menu == "faq"),
            ("8", "steps", "8", cfg.max_steps == 8),
            ("16", "steps", "16", cfg.max_steps == 16),
            ("32", "steps", "32", cfg.max_steps == 32),
            ("Agent ON" if st.agent else "Agent OFF", "agent", "", st.agent),
            ("New", "new", "", False),
            ("Quit", "quit", "", False),
        ]
        y = self._draw_bulk_row(scr, y, w, grey, inv, items)
        menu_y = y + 1
        y += 1
        hull = (
            f"hull  ram {self._hw.ram_gb:.0f}G  vram {self._hw.vram_gb:.0f}G  "
            f"{_short(self._hw.gpu_name, 22)}  ws {Path(cfg.workspace).name}  {st.status}"
        )
        put_bar(scr, y, 0, " " + _short(hull, w - 3), grey, w - 1)
        y += 1
        put_bar(scr, y, 0, "─" * max(0, w - 1), grey, w - 1)
        y += 1

        self._refresh_mounted()
        input_y = max(y + 3, h - 2)
        mount_y = input_y - 1
        trans_h = max(2, mount_y - y)
        menu_side = 36 if st.menu in {"faq", "chats"} else 0
        want_think = self._has_thinking() and st.menu not in {"faq", "chats"}
        think_w = min(44, max(26, w // 3)) if want_think else 0
        side = menu_side or think_w
        chat_w = max(20, w - side)
        st.chat_box = (0, y, chat_w, y + trans_h)
        self._draw_transcript(scr, y, trans_h, chat_w, pal)
        if st.menu == "faq":
            self._draw_faq(scr, y, chat_w, trans_h, w, grey, inv)
        elif st.menu == "chats":
            self._draw_chats(scr, y, chat_w, trans_h, w, pal)
        elif want_think:
            self._draw_think_pane(scr, y, chat_w, trans_h, w, pal)
        self._draw_mounted(scr, mount_y, w, pal)
        self._draw_input(scr, input_y, w, grey, inv, st)
        if st.menu in {"backend", "model"}:
            self._draw_menu(scr, grey, inv, at_y=menu_y)
        scr.noutrefresh()
        curses.doupdate()

    def _has_thinking(self) -> bool:
        st = self.state
        if st.generating:
            return True
        for msg in reversed(st.messages):
            if msg.get("role") != "assistant":
                continue
            if msg.get("steps") or str(msg.get("thinking") or "").strip():
                return True
            break
        return False

    def _think_source(self) -> dict[str, Any] | None:
        st = self.state
        for msg in reversed(st.messages):
            if msg.get("role") == "assistant":
                return msg
        return None

    def _draw_bulk_row(self, scr, y, w, grey, inv, items) -> int:
        n = len(items)
        widths = [len(f"  {label}  ") + 2 for label, *_ in items]
        min_total = sum(widths)
        extra = max(0, w - 2 - min_total)
        gap = extra // max(1, n + 1)
        x = 1 + gap
        for (label, name, payload, hot), bw in zip(items, widths):
            if x + bw >= w:
                break
            x = draw_bulk_btn(scr, y, x, label, grey, self.state.hits, name, payload, hot, inv, gap=gap)
        return y + 3

    def _draw_faq(self, scr, y0: int, x0: int, height: int, width: int, grey: int, inv: int) -> None:
        box_w = max(20, width - x0 - 1)
        put(scr, y0, x0, (" FAQ ").ljust(box_w, "─"), grey)
        for i, line in enumerate(FAQ_LINES):
            if i + 1 >= height:
                break
            put_bar(scr, y0 + 1 + i, x0, " " + line, grey, box_w)
        self.state.hits.append(Hit(x0, y0, x0 + box_w, y0 + min(height, len(FAQ_LINES) + 1), "faq_panel"))

    def _draw_mounted(self, scr, y: int, w: int, pal: Palette) -> None:
        name = self.state.mounted.strip() if self.state.mounted else "—"
        speed = format_tps(self.state.tps)
        put_bar(scr, y, 0, "", pal.grey, w - 1)
        label = "mounted  "
        speed_w = len(speed) + 2 if speed else 0
        name_w = max(8, w - 1 - len(label) - speed_w)
        put(scr, y, 1, label, pal.grey)
        put(scr, y, 1 + len(label), _short(name, name_w), pal.white)
        if speed:
            put(scr, y, max(1, w - len(speed) - 2), speed, pal.model)

    def _draw_chats(self, scr, y0: int, x0: int, height: int, width: int, pal: Palette) -> None:
        st = self.state
        grey, inv, dim = pal.grey, pal.inv, pal.dim
        box_w = max(20, width - x0 - 1)
        st.chats_box = (x0, y0, x0 + box_w, y0 + height)
        st.hits.append(Hit(x0, y0, x0 + box_w, y0 + height, "chats_panel"))
        if st.rename_id:
            head = " rename  Enter · Esc "
        else:
            head = " chats "
        put(scr, y0, x0, head.ljust(box_w, "─")[:box_w], grey)
        tag = "[rename]"
        tx = x0 + max(0, box_w - len(tag) - 1)
        if not st.rename_id and tx >= x0 + len(head):
            put(scr, y0, tx, tag, grey)
            st.hits.append(Hit(tx, y0, tx + len(tag), y0 + 1, "rename_chat", st.chat_id))
            hint = "wheel"
            hx = x0 + len(head)
            if hx + len(hint) + 1 < tx:
                put(scr, y0, hx, hint, dim)
        inner_h = max(1, height - 1)
        st.chats_h = inner_h
        st.chats_rows = len(st.chats)
        if st.chats_pin:
            st.chats_scroll = 0
        rows = visible_slice(st.chats, st.chats_scroll, st.chats_pin, inner_h)
        rename_y = -1
        for i, chat in enumerate(rows):
            yy = y0 + 1 + i
            if yy >= y0 + height:
                break
            renaming = chat.id == st.rename_id
            mark = "*" if chat.id == st.chat_id else " "
            if renaming:
                buf = st.rename_buf
                put_bar(scr, yy, x0, f" > {buf}", pal.model, box_w)
                st.hits.append(Hit(x0, yy, x0 + box_w, yy + 1, "rename_field", chat.id))
                rename_y = yy
                continue
            attr = inv if chat.id == st.chat_id else grey
            title_w = max(4, box_w - 19)
            title = _short(chat.title, title_w).ljust(title_w)
            put_bar(scr, yy, x0, f" {mark} {title} ", attr, box_w)
            stamp = _chat_stamp(_chat_when(chat)).rjust(11)
            stamp_x = x0 + 4 + title_w
            rx = x0 + box_w - 3
            if stamp_x + 11 <= x0 + box_w:
                put(scr, yy, stamp_x, stamp, dim)
            if stamp_x + 11 <= rx and rx + 3 <= x0 + box_w:
                put(scr, yy, rx, "[r]", grey)
                st.hits.append(Hit(x0, yy, rx, yy + 1, "open_chat", chat.id))
                st.hits.append(Hit(rx, yy, rx + 3, yy + 1, "rename_chat", chat.id))
            else:
                st.hits.append(Hit(x0, yy, x0 + box_w, yy + 1, "open_chat", chat.id))
        if st.rename_id and rename_y >= 0:
            try:
                cursor_x = min(x0 + 3 + len(st.rename_buf), x0 + box_w - 2)
                scr.move(rename_y, max(x0 + 3, cursor_x))
            except curses.error:
                pass

    def _draw_input(self, scr, y: int, w: int, grey: int, inv: int, st: TuiState) -> None:
        buttons = (
            ("[ Chats ]", "chats"),
            ("[ Copy ]", "copy"),
            ("[ Send ]", "send"),
            ("[ Stop ]", "stop"),
        )
        pair = "  ".join(lab for lab, _n in buttons)
        pair_x = max(24, w - len(pair) - 4)
        put(scr, y, 1, "->", grey)
        field_x = 4
        field_w = max(8, pair_x - field_x - 2)
        shown = st.input
        if len(shown) > field_w:
            shown = shown[-field_w:]
        put(scr, y, field_x, "─" * field_w, grey | curses.A_DIM)
        if shown:
            put(scr, y, field_x, shown, grey)
        cx = pair_x
        for lab, name in buttons:
            put(scr, y, cx, lab, grey)
            st.hits.append(Hit(cx, y, cx + len(lab), y + 1, name))
            cx += len(lab) + 2
        st.hits.append(Hit(field_x, y, field_x + field_w, y + 1, "input"))
        if st.rename_id:
            return
        try:
            scr.move(y, min(field_x + len(shown), field_x + field_w - 1))
        except curses.error:
            pass

    def _draw_transcript(self, scr, y0: int, height: int, width: int, pal: Palette) -> None:
        st = self.state
        st.hits.append(Hit(0, y0, width, y0 + height, "chat_pane"))
        fit = max(12, width - 2)
        rows: list[tuple[str, int]] = []
        for msg in st.messages:
            user = msg.get("role") == "user"
            who = "you  " if user else "model "
            pad = " " * len(who)
            color = pal.you if user else pal.model
            paras = str(msg.get("content") or "").splitlines() or [""]
            rows.extend((ln, color) for ln in wrap_text(who + paras[0], fit))
            for para in paras[1:]:
                rows.extend((ln, color) for ln in wrap_text(pad + para, fit))
        st.view_h = height
        st.row_count = len(rows)
        if st.pin:
            st.scroll = 0
            view = rows[-height:] if len(rows) > height else rows
        else:
            max_off = max(0, len(rows) - height)
            st.scroll = min(st.scroll, max_off)
            start = max(0, len(rows) - height - st.scroll)
            view = rows[start : start + height]
        for i, (line, color) in enumerate(view):
            put_bar(scr, y0 + i, 0, " " + line, color, width - 1)

    def _draw_think_pane(self, scr, y0: int, x0: int, height: int, width: int, pal: Palette) -> None:
        st = self.state
        box_w = max(18, width - x0 - 1)
        st.think_box = (x0, y0, x0 + box_w, y0 + height)
        live = st.generating
        blink = int(time.time() * 2) % 2 == 0
        hot = st.focus == "think"
        head = pal.inv if hot else pal.model
        put_bar(scr, y0, x0, "", head, box_w)
        put(scr, y0, x0, "●" if (live and blink) else ("●" if live else "○"), pal.red)
        put(scr, y0, x0 + 2, "> think", pal.model)
        put(scr, y0, x0 + 10, "  wheel/Tab", pal.grey)
        src = self._think_source() or {}
        inner = max(10, box_w - 3)
        lines: list[str] = []
        for step in [s for s in (src.get("steps") or []) if s and s != "thinking…"]:
            wrapped = wrap_text(step, inner)
            if wrapped:
                lines.append(wrapped[0])
                lines.extend(wrapped[1:])
        think = str(src.get("thinking") or "").strip()
        if think:
            if lines:
                lines.append("")
            for para in wrap_text(think, inner):
                lines.append(para)
        st.think_h = max(1, height - 1)
        st.think_rows = len(lines)
        if st.think_pin:
            st.think_scroll = 0
            view = lines[-(height - 1) :] if len(lines) > height - 1 else lines
        else:
            max_off = max(0, len(lines) - (height - 1))
            st.think_scroll = min(st.think_scroll, max_off)
            start = max(0, len(lines) - (height - 1) - st.think_scroll)
            view = lines[start : start + (height - 1)]
        for i, line in enumerate(view):
            put(scr, y0 + 1 + i, x0, ">", pal.model)
            put_bar(scr, y0 + 1 + i, x0 + 1, " " + line, pal.grey, box_w - 1)
        st.hits.append(Hit(x0, y0, x0 + box_w, y0 + height, "think_pane"))

    def _draw_menu(self, scr, grey: int, inv: int, at_y: int = 6) -> None:
        st = self.state
        h, w = scr.getmaxyx()
        if st.menu == "backend":
            items = [(str(b.get("provider") or ""), str(b.get("provider") or "")) for b in st.backends]
            if not items:
                items = [("none live", "")]
            title = "backend"
        else:
            items = [(m, m) for m in self._models()] or [("no models", "")]
            title = "model"
        box_w = min(w - 4, max(24, max(len(a) for a, _p in items) + 4))
        box_h = min(h - at_y - 1, len(items) + 2)
        y = max(1, min(at_y, h - box_h - 1))
        x = 4
        put(scr, y, x, (" " + title + " ").ljust(box_w, "─"), grey | curses.A_BOLD)
        for i, (label, payload) in enumerate(items[: max(0, box_h - 1)]):
            hot = (st.menu == "backend" and label == st.cfg.provider) or (
                st.menu == "model" and label == st.cfg.model
            )
            row = f" {label} "
            put(scr, y + 1 + i, x, row.ljust(box_w), inv if hot else grey)
            st.hits.append(Hit(x, y + 1 + i, x + box_w, y + 2 + i, st.menu, payload or label))

    def _hit(self, y: int, x: int) -> Hit | None:
        for hit in reversed(self.state.hits):
            if hit.x0 <= x < hit.x1 and hit.y0 <= y < hit.y1:
                return hit
        return None

    def _scroll(self, delta: int, who: str | None = None) -> None:
        st = self.state
        target = who or ("chats" if st.menu == "chats" else st.focus)
        if target == "think":
            st.think_scroll, st.think_pin = apply_scroll(
                st.think_scroll, st.think_pin, delta, st.think_rows, st.think_h
            )
        elif target == "chats":
            st.chats_scroll, st.chats_pin = apply_scroll(
                st.chats_scroll, st.chats_pin, delta, st.chats_rows, st.chats_h
            )
        else:
            st.scroll, st.pin = apply_scroll(st.scroll, st.pin, delta, st.row_count, st.view_h)

    def _mouse(self, scr: curses.window) -> bool:
        try:
            _id, x, y, _z, bstate = curses.getmouse()
        except curses.error:
            return False
        wheel_up = getattr(curses, "BUTTON4_PRESSED", 0x10000)
        wheel_down = getattr(curses, "BUTTON5_PRESSED", 0x200000)
        if bstate & wheel_up or bstate & wheel_down:
            delta = 3 if bstate & wheel_up else -3
            st = self.state
            if st.menu == "chats":
                x0, y0, x1, y1 = st.chats_box
                if x0 <= x < x1 and y0 <= y < y1:
                    self._scroll(delta, "chats")
                    return False
            x0, y0, x1, y1 = st.think_box
            who = "think" if x0 <= x < x1 and y0 <= y < y1 else "chat"
            self._scroll(delta, who)
            return False
        if not (bstate & curses.BUTTON1_CLICKED or bstate & curses.BUTTON1_PRESSED):
            return False
        hit = self._hit(y, x)
        if not hit:
            self.state.menu = ""
            self.state.rename_id = ""
            self.state.rename_buf = ""
            return False
        return self._action(hit.name, hit.payload)

    def _key(self, ch: int) -> bool:
        st = self.state
        if ch in (curses.KEY_F10, 17):  # F10 / Ctrl-Q
            return True
        if st.rename_id:
            return self._rename_key(ch)
        if ch == 27:  # Esc
            if st.menu:
                st.menu = ""
                return False
            if st.generating:
                self._stop()
                return False
            return True
        if ch == 9:  # Tab
            st.focus = "think" if st.focus != "think" else "chat"
            return False
        if ch in (curses.KEY_ENTER, 10, 13):
            self._send()
            return False
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            if st.cursor > 0:
                st.input = st.input[: st.cursor - 1] + st.input[st.cursor :]
                st.cursor -= 1
            return False
        if ch == curses.KEY_LEFT:
            st.cursor = max(0, st.cursor - 1)
            return False
        if ch == curses.KEY_RIGHT:
            st.cursor = min(len(st.input), st.cursor + 1)
            return False
        if ch == curses.KEY_UP:
            self._scroll(1)
            return False
        if ch == curses.KEY_DOWN:
            self._scroll(-1)
            return False
        if ch == curses.KEY_PPAGE:
            view = st.chats_h if st.menu == "chats" else st.view_h
            self._scroll(max(4, view // 2))
            return False
        if ch == curses.KEY_NPAGE:
            view = st.chats_h if st.menu == "chats" else st.view_h
            self._scroll(-max(4, view // 2))
            return False
        if ch == curses.KEY_HOME:
            self._scroll(10_000)
            return False
        if ch == curses.KEY_END:
            if st.menu == "chats":
                st.chats_scroll = 0
                st.chats_pin = True
            else:
                st.scroll = 0
                st.pin = True
            return False
        if 32 <= ch < 127:
            st.input = st.input[: st.cursor] + chr(ch) + st.input[st.cursor :]
            st.cursor += 1
            st.menu = ""
        return False

    def _rename_key(self, ch: int) -> bool:
        st = self.state
        if ch == 27:  # Esc
            st.rename_id = ""
            st.rename_buf = ""
            return False
        if ch in (curses.KEY_ENTER, 10, 13):
            self._commit_rename()
            return False
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            st.rename_buf = st.rename_buf[:-1]
            return False
        if ch == curses.KEY_UP:
            self._scroll(1, "chats")
            return False
        if ch == curses.KEY_DOWN:
            self._scroll(-1, "chats")
            return False
        if ch == curses.KEY_PPAGE:
            self._scroll(max(4, st.chats_h // 2), "chats")
            return False
        if ch == curses.KEY_NPAGE:
            self._scroll(-max(4, st.chats_h // 2), "chats")
            return False
        if 32 <= ch < 127:
            if len(st.rename_buf) < 48:
                st.rename_buf += chr(ch)
            return False
        return False

    def _start_rename(self, chat_id: str) -> None:
        st = self.state
        for idx, chat in enumerate(st.chats):
            if chat.id == chat_id:
                st.menu = "chats"
                st.rename_id = chat.id
                st.rename_buf = "" if chat.title == "New chat" else chat.title
                view_h = max(1, st.chats_h)
                n = len(st.chats)
                if idx < n - view_h:
                    st.chats_pin = False
                    st.chats_scroll = n - view_h - idx
                return

    def _commit_rename(self) -> None:
        st = self.state
        target = st.rename_id
        buf = st.rename_buf
        st.rename_id = ""
        st.rename_buf = ""
        for chat in st.chats:
            if chat.id == target:
                if rename_chat(chat, buf):
                    self._persist_chat(chat)
                    if chat.id == st.chat_id:
                        st.status = chat.title
                return

    def _action(self, name: str, payload: str) -> bool:
        st = self.state
        if st.rename_id and name not in {"rename_chat", "rename_field", "chats_panel"}:
            st.rename_id = ""
            st.rename_buf = ""
        if name == "quit":
            return True
        if name == "faq":
            st.menu = "" if st.menu == "faq" else "faq"
            return False
        if name == "faq_panel":
            return False
        if name == "chats":
            self._save_current()
            if st.menu == "chats":
                st.menu = ""
                st.rename_id = ""
                st.rename_buf = ""
            else:
                st.menu = "chats"
                st.chats_pin = True
                st.chats_scroll = 0
            return False
        if name == "chats_panel":
            return False
        if name == "open_chat":
            st.rename_id = ""
            st.rename_buf = ""
            st.menu = "chats"
            self._switch_chat(payload)
            return False
        if name == "rename_chat":
            self._start_rename(payload or st.chat_id)
            return False
        if name == "rename_field":
            return False
        if name == "think_pane":
            st.focus = "think"
            return False
        if name == "chat_pane":
            st.focus = "chat"
            return False
        if name == "menu":
            st.menu = "" if st.menu == payload else payload
            if payload == "backend":
                self._refresh_backends()
            return False
        if name == "backend":
            st.menu = ""
            if not payload or payload == "none live":
                return False
            chosen = next(
                (
                    b
                    for b in st.backends
                    if payload in {str(b.get("provider") or ""), str(b.get("endpoint") or "")}
                ),
                None,
            )
            try:
                if chosen:
                    st.cfg = apply_backend(
                        st.cfg,
                        provider=str(chosen.get("provider") or ""),
                        endpoint=str(chosen.get("endpoint") or ""),
                    )
                    mounted = str(chosen.get("model") or "")
                    models = list(chosen.get("models") or [])
                    st.cfg.model = mounted or (models[0] if models else "")
                else:
                    st.cfg = apply_backend(st.cfg, provider=payload)
                save(st.cfg)
                st.status = f"backend {st.cfg.provider}"
                self._refresh_mounted(force=True)
            except RuntimeError_ as exc:
                st.status = str(exc)
            return False
        if name == "model":
            st.menu = ""
            if payload and payload != "no models":
                st.cfg.model = payload
                save(st.cfg)
                st.status = f"selected {payload}"
            return False
        if name == "mount":
            self._mount()
            return False
        if name == "eject":
            try:
                eject_all(st.cfg)
                st.mounted = ""
                st.mounted_at = time.time()
                st.status = "ejected"
            except RuntimeError_ as exc:
                st.status = str(exc)
            return False
        if name == "steps":
            try:
                st.cfg.max_steps = int(payload)
                save(st.cfg)
            except ValueError:
                pass
            return False
        if name == "agent":
            st.agent = not st.agent
            st.status = "agent uplink on" if st.agent else "agent uplink off"
            return False
        if name == "send":
            self._send()
            return False
        if name == "copy":
            self._copy_output()
            return False
        if name == "stop":
            self._stop()
            return False
        if name == "new":
            self._save_current()
            fresh = Chat(id=_uid())
            st.chats.append(fresh)
            st.chat_id = fresh.id
            st.messages = []
            st.scroll = 0
            st.pin = True
            st.tps = 0.0
            st.status = "new chat"
            save_tui_session(st.chat_id)
            return False
        if name == "input":
            return False
        return False

    def _stop(self) -> None:
        self.state.cancel.set()
        self.state.status = "stopping…"

    def _refresh_tps(self) -> None:
        st = self.state
        elapsed = (time.perf_counter() - st.gen_t0) if st.gen_t0 else 0.0
        if elapsed > 0.05 and st.gen_chars:
            tokens = max(1, (int(st.gen_chars) + 3) // 4)
            st.tps = round(tokens / elapsed, 1)

    def _apply_speed(self, ev: dict[str, Any], last: dict[str, Any] | None) -> None:
        st = self.state
        try:
            tps = float(ev.get("tps") or 0)
        except (TypeError, ValueError):
            tps = 0.0
        if tps <= 0:
            self._refresh_tps()
            tps = st.tps
        else:
            st.tps = tps
        if last and last.get("role") == "assistant":
            try:
                tokens = int(ev.get("tokens") or 0)
            except (TypeError, ValueError):
                tokens = 0
            try:
                elapsed_ms = int(ev.get("elapsed_ms") or 0)
            except (TypeError, ValueError):
                elapsed_ms = 0
            last["speed"] = {
                "tps": tps,
                "tokens": tokens,
                "elapsed_ms": elapsed_ms,
                "source": ev.get("source") or "est",
            }

    def _copy_output(self) -> None:
        st = self.state
        result = copy_to_clipboard(chat_copy_text(st.messages))
        st.status = "copied to clipboard" if result == "copied" else result

    def _mount(self) -> None:
        st = self.state
        model = st.cfg.model
        if not model:
            st.status = "pick a model first"
            return
        st.status = f"mounting {model}…"

        def work() -> None:
            try:
                select_model(st.cfg, model)
                st.events.put({"type": "mounted", "text": model})
                st.events.put({"type": "status", "text": f"mounted {model}"})
            except Exception as exc:
                st.events.put({"type": "error", "text": str(exc)})

        threading.Thread(target=work, daemon=True).start()

    def _send(self) -> None:
        st = self.state
        text = st.input.strip()
        if not text or st.generating:
            return
        st.input = ""
        st.cursor = 0
        st.pin = True
        st.scroll = 0
        st.tps = 0.0
        st.gen_t0 = time.perf_counter()
        st.gen_chars = 0
        self._push("user", text)
        self._push("assistant", "")
        self._save_current()
        st.generating = True
        st.cancel = threading.Event()
        st.status = "waiting on model…"
        threading.Thread(target=self._generate, args=(text,), daemon=True).start()

    def _generate(self, text: str) -> None:
        st = self.state
        emit: Callable[[dict[str, Any]], None] = st.events.put
        cfg = st.cfg
        t0 = time.perf_counter()
        try:
            if st.agent:
                agent = Agent(cfg, printer=lambda s: emit({"type": "status", "text": s}), cancel=st.cancel, live=emit)
                result = agent.run(text)
                if st.cancel.is_set() or result.error == "stopped":
                    emit({"type": "stopped"})
                    return
                if result.ok:
                    summary = result.summary or ""
                    if result.emit_summary and summary:
                        from harness.parse import looks_like_source_dump

                        if not looks_like_source_dump(summary):
                            emit({"type": "token", "text": summary})
                    stats = completion_stats(
                        out_chars=len(summary),
                        elapsed_s=time.perf_counter() - t0,
                    )
                    emit({"type": "done", **stats})
                else:
                    emit({"type": "error", "text": result.error or result.summary or "failed"})
                return
            client = ChatClient(cfg.endpoint, cfg.api_key)
            messages = chat_messages(cfg, st.messages[:-1])
            filt = ThinkFilter()
            out_chars = 0
            for event in client.stream(
                cfg.model,
                messages,
                temperature=0.7,
                max_tokens=max(cfg.max_tokens, 2048),
                cancel=st.cancel,
            ):
                if event.kind == "stopped":
                    emit({"type": "stopped"})
                    return
                if event.kind == "think" and event.text:
                    emit({"type": "think", "text": event.text})
                elif event.kind == "token" and event.text:
                    vis, thought = filt.feed(event.text)
                    if thought:
                        emit({"type": "think", "text": thought})
                    if vis:
                        out_chars += len(vis)
                        emit({"type": "token", "text": vis})
                elif event.kind == "error":
                    emit({"type": "error", "text": event.text})
                    return
                elif event.kind == "done":
                    vis, thought = filt.flush()
                    if vis:
                        out_chars += len(vis)
                        emit({"type": "token", "text": vis})
                    stats = completion_stats(
                        usage=event.usage or {},
                        timings=event.timings or {},
                        out_chars=out_chars,
                        elapsed_s=time.perf_counter() - t0,
                    )
                    emit({"type": "done", **stats})
        except ClientError as exc:
            if str(exc) == "stopped" or st.cancel.is_set():
                emit({"type": "stopped"})
            else:
                emit({"type": "error", "text": str(exc)})
        except Exception as exc:
            emit({"type": "error", "text": str(exc)})


def run_tui(cfg: Config) -> int:
    app = TravellerTui(cfg)
    stdscr = None
    try:
        stdscr = curses.initscr()
        curses.noecho()
        curses.cbreak()
        try:
            curses.start_color()
        except curses.error:
            pass
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        app.run(stdscr)
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            app._persist_session()
        except Exception:
            pass
        if stdscr is not None:
            try:
                stdscr.keypad(False)
            except curses.error:
                pass
        try:
            curses.echo()
            curses.nocbreak()
            curses.endwin()
        except curses.error:
            pass
    return 0
