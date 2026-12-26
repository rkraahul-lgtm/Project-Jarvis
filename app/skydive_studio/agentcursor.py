"""Visible agent cursor for Jarvis.

* A separate glowing cursor (drawn by the overlay process) glides to every target.
* The real mouse is moved only for the click itself, then put back where the user left it.
* Typing is done one letter at a time, so it can be watched.

Switch it off by creating the file  data\\plain_input.flag  (fast, invisible input).
"""
from __future__ import annotations

import math
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable

_sender: Callable[[dict], Any] | None = None
_installed = False
_lock = threading.RLock()
_last: tuple[float, float] | None = None      # where the glowing cursor is now
_saved: tuple[float, float] | None = None     # where the user's own mouse was
_button_down = False
_restore_timer: threading.Timer | None = None

GLIDE_KINDS = {"mouse_move", "mouse_down", "scroll"}
POS_KINDS = {"mouse_move", "mouse_down", "mouse_up", "mouse_drag", "scroll"}


def set_sender(fn: Callable[[dict], Any] | None) -> None:
    global _sender
    _sender = fn


def _enabled() -> bool:
    try:
        from .config import DATA_DIR
        return not (DATA_DIR / "plain_input.flag").exists()
    except Exception:
        return True


def _send(msg: dict) -> None:
    try:
        if _sender:
            _sender(msg)
    except Exception:
        pass


def glide_plan(dist: float) -> float:
    """Seconds the glide takes. 1.0.56: slow enough to be seen (it was 0.16 to 0.42 s)."""
    return max(0.35, min(0.75, 0.35 + dist / 3000.0))


_click_t = [0.0]
_key_t = [0.0]


def type_delay(n_chars: int) -> float:
    """Seconds between letters. Capped so a long text never takes more than about 3 s."""
    if n_chars <= 0:
        return 0.0
    return min(0.022, 1.4 / n_chars)


def install() -> bool:
    """Patch the upstream Windows input backend. Safe to call twice."""
    global _installed
    if _installed or sys.platform != "win32":
        return _installed
    try:
        import ctypes
        from ctypes import wintypes
        from openskydive.act import windows as W  # type: ignore
    except Exception:
        return False

    original = W.WindowsBackend.post

    def real_pos(self) -> tuple[float, float] | None:
        try:
            pt = wintypes.POINT()
            if self._user32.GetCursorPos(ctypes.byref(pt)):
                return float(pt.x), float(pt.y)
        except Exception:
            pass
        return None

    def restore_now(self) -> None:
        global _saved, _restore_timer
        with _lock:
            if _restore_timer is not None:
                _restore_timer.cancel()
                _restore_timer = None
            pos, _saved = _saved, None
        if pos is not None:
            try:
                self._dispatch(self._move_inputs(pos[0], pos[1]))  # tagged as our own input
            except Exception:
                pass

    def arm_restore(self) -> None:
        global _restore_timer
        with _lock:
            if _restore_timer is not None:
                _restore_timer.cancel()
            t = threading.Timer(0.7, lambda: (None if _button_down else restore_now(self)))
            t.daemon = True
            _restore_timer = t
            t.start()

    def post(self, e) -> None:  # noqa: ANN001
        global _last, _saved, _button_down
        if not _enabled():
            return original(self, e)
        kind = getattr(e, "kind", "")
        # ---- typing: letter by letter ----------------------------------------
        if kind == "unicode":
            text = getattr(e, "text", "") or ""
            # a click that opens a window or field needs a moment before typing
            gap = 0.9 - (time.monotonic() - _click_t[0])
            if 0 < gap <= 0.9:
                time.sleep(gap)
            if len(text) <= 1:
                return original(self, e)
            _send({"type": "agent_cursor", "fx": "type", "dur_ms": 0})
            delay = type_delay(len(text))
            for ch in text:
                original(self, SimpleNamespace(kind="unicode", text=ch, x=None, y=None, ms=0, key=None,
                                               button=None, dx=0, dy=0))
                time.sleep(delay)
            return
        if kind == "key_down":  # shortcut keys and pasted text: show that the agent is at work
            try:
                pos = _last or real_pos(self)
                if pos and time.monotonic() - _key_t[0] > 0.5:
                    _key_t[0] = time.monotonic()
                    _send({"type": "agent_cursor", "fx": "type", "dur_ms": 0, "from_x": pos[0], "from_y": pos[1]})
            except Exception:
                pass
        # ---- mouse: glide the glowing cursor first ---------------------------
        try:
            x, y = getattr(e, "x", None), getattr(e, "y", None)
            if kind in POS_KINDS and x is not None and y is not None:
                with _lock:
                    if _saved is None:
                        _saved = real_pos(self)
                    start = _last or _saved or (x, y)
                dist = math.hypot(x - start[0], y - start[1])
                if kind in GLIDE_KINDS and dist > 3:
                    dur = glide_plan(dist)
                    _send({"type": "agent_cursor", "x": x, "y": y, "from_x": start[0], "from_y": start[1],
                           "dur_ms": int(dur * 1000)})
                    time.sleep(dur + (0.04 if kind == "mouse_down" else 0.0))
                elif kind == "mouse_drag":
                    _send({"type": "agent_cursor", "x": x, "y": y, "from_x": start[0], "from_y": start[1], "dur_ms": 30})
                elif kind == "mouse_down":
                    time.sleep(0.05)
                _last = (float(x), float(y))
            if kind == "mouse_down":
                _send({"type": "agent_cursor", "fx": "click", "dur_ms": 0})
        except Exception:
            pass
        # ---- the real input happens exactly once ------------------------------
        if kind == "mouse_down":
            _button_down = True
        try:
            original(self, e)
        except Exception:
            if kind == "mouse_down":
                _button_down = False
            raise
        try:
            if kind == "mouse_up":
                _click_t[0] = time.monotonic()
                _button_down = False
                restore_now(self)
            elif kind in POS_KINDS:
                arm_restore(self)
        except Exception:
            pass

    W.WindowsBackend.post = post
    _installed = True
    try:
        from .config import flog
        flog("AGENTCURSOR installed")
    except Exception:
        pass
    return True
