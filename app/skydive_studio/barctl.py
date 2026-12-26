"""One small command bar for the whole app (1.0.39).

The launcher, the tray icon, the talk shortcut and the "Open command bar" button
all use this module, so only one bar ever runs and closing it is never final.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

from .config import DATA_DIR, child_command, child_cwd, flog

BAR: dict = {"proc": None, "port": None}
_LOCK = threading.Lock()


def _port_from_runtime() -> int | None:
    try:
        return int(json.loads((DATA_DIR / "runtime.json").read_text(encoding="utf-8")).get("port"))
    except Exception:
        return None


def _spawn(port: int) -> subprocess.Popen | None:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        return subprocess.Popen(
            child_command("skydive_studio.bar", "--url", f"http://127.0.0.1:{port}"),
            cwd=child_cwd(), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        return None


def bar_alive() -> bool:
    p = BAR.get("proc")
    return p is not None and p.poll() is None


def _find_main_window() -> int | None:
    try:
        from .engine import find_studio_window
        return find_studio_window()
    except Exception:
        return None


def minimize_main_window(wait_s: float = 0.0) -> bool:
    """Send the big Jarvis window down to the taskbar (waits up to wait_s for it to appear)."""
    end = time.monotonic() + max(0.0, wait_s)
    while True:
        hwnd = _find_main_window()
        if hwnd and sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.ShowWindow(int(hwnd), 6)  # SW_MINIMIZE
                flog("WINDOW main minimised (small bar in front)")
                return True
            except Exception:
                return False
        if time.monotonic() >= end:
            return False
        time.sleep(0.3)


def show_bar(port: int | None = None, *, minimize_main: bool = True) -> subprocess.Popen | None:
    """Show the small command bar (start it again if it was closed). Only one bar ever runs."""
    with _LOCK:
        port = port or BAR.get("port") or _port_from_runtime() or 47800
        BAR["port"] = port
        if not bar_alive():
            BAR["proc"] = _spawn(int(port))
            flog("BAR started" if BAR["proc"] is not None else "BAR could not start")
        proc = BAR["proc"]
    if minimize_main:
        threading.Thread(target=minimize_main_window, kwargs={"wait_s": 2.0}, daemon=True).start()
    return proc
