"""Hand control. The camera picture is read only inside the Jarvis window on this computer; this file gets positions and presses."""
from __future__ import annotations

import ctypes
import sys
import threading
import time

MODES = ("off", "globe", "mouse")


class Hands:
    LOST_S = 0.8  # a held button is let go when the camera page goes silent

    def __init__(self, engine) -> None:
        self.engine = engine
        self.mode = "off"
        self.down = False
        self.last = 0.0
        self._roll = 0.0
        self._lock = threading.RLock()
        self.log: list[tuple] | None = None  # tests

    def set(self, mode: str) -> str:
        if mode not in MODES:
            raise ValueError("off, globe or mouse")
        self._press(False)
        self.mode = mode
        self.engine.bus.publish("jarvis.hand", {"mode": mode})
        return mode

    def _held(self) -> bool:
        """Never pull the mouse while Jarvis himself is using it, or while he waits for a yes or no."""
        live = self.engine.gemini_live
        agent = getattr(live, "agent", None) if live is not None else None
        if self.engine.state.get("busy") or self.engine.state.get("pending_confirm"):
            return True
        try:
            return agent is not None and self.engine.clock.now() - max(agent.last_tool_t, agent.last_act_t or -1e9) < 1.0
        except Exception:
            return False

    # ---- Windows
    def _mouse(self, flag: int, data: int = 0) -> None:
        if self.log is not None:
            self.log.append((flag, data))
        if sys.platform == "win32":
            ctypes.windll.user32.mouse_event(flag, 0, 0, ctypes.c_ulong(data & 0xFFFFFFFF), 0)

    def _press(self, on: bool) -> None:
        with self._lock:
            if on == self.down:
                return
            self.down = on
            self._mouse(0x0002 if on else 0x0004)
        if on:
            threading.Thread(target=self._watch, name="jarvis-hand", daemon=True).start()

    def _watch(self) -> None:
        while self.down:
            time.sleep(0.1)
            if time.monotonic() - self.last > self.LOST_S:
                self._press(False)

    def feed(self, b: dict) -> bool:
        """One look at the hand: x, y (0 to 1), down, right, scroll."""
        self.last = time.monotonic()
        if self.mode != "mouse" or self._held():
            self._press(False)
            return False
        if "x" in b and "y" in b:
            x, y = (min(1.0, max(0.0, float(b[k]))) for k in ("x", "y"))
            if self.log is not None:
                self.log.append(("move", round(x, 3), round(y, 3)))
            if sys.platform == "win32":
                u = ctypes.windll.user32
                u.SetCursorPos(int(x * (u.GetSystemMetrics(0) - 1)), int(y * (u.GetSystemMetrics(1) - 1)))
        self._press(bool(b.get("down")))
        if b.get("right"):
            self.click("right")
        self._roll += max(-3.0, min(3.0, float(b.get("scroll") or 0))) * 220
        if abs(self._roll) >= 30:
            n, self._roll = int(self._roll), 0.0
            self._mouse(0x0800, n)
        return True

    def click(self, kind: str = "left") -> bool:
        if self.mode != "mouse":
            return False
        down, up = (0x0008, 0x0010) if kind == "right" else (0x0002, 0x0004)
        with self._lock:
            for _ in range(2 if kind == "double" else 1):
                self._mouse(down)
                time.sleep(0.03)
                self._mouse(up)
                time.sleep(0.04)
        self.engine.bus.publish("jarvis.click", {"kind": kind})
        return True
