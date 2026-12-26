"""System-tray icon: closing the window keeps Jarvis alive in the background (hidden icons list)."""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Callable


def _icon_image():
    from PIL import Image, ImageDraw
    cands = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        cands.append(Path(base) / "assets" / "jarvis.ico")
    here = Path(__file__).resolve()
    cands += [here.parents[2] / "assets" / "jarvis.ico", here.parent / "assets" / "jarvis.ico"]
    for p in cands:
        try:
            if p.is_file():
                im = Image.open(p)
                try:
                    im.size  # noqa: B018
                    best = max(im.ico.sizes()) if hasattr(im, "ico") else im.size
                    im.size = best
                except Exception:
                    pass
                return im.convert("RGBA")
        except Exception:
            continue
    im = Image.new("RGBA", (64, 64), (20, 20, 24, 255))
    d = ImageDraw.Draw(im)
    d.polygon([(36, 6), (14, 36), (30, 36), (24, 58), (50, 24), (34, 24)], fill=(63, 210, 255, 255))
    return im


class Tray:
    def __init__(self, *, open_window: Callable[[], None], stop_voice: Callable[[], None], quit_app: Callable[[], None],
                 stop_task: Callable[[], None] | None = None, open_logs: Callable[[], None] | None = None,
                 version: str = '', log: Callable[[str], None] | None = None,
                 show_bar: Callable[[], None] | None = None) -> None:
        self._show_bar = show_bar
        self._stop_task = stop_task or (lambda: None)
        self._open_logs = open_logs or (lambda: None)
        self._version = version
        self._open = open_window
        self._stop_voice = stop_voice
        self._quit = quit_app
        self._log = log or (lambda m: None)
        self._icon = None

    def start(self) -> bool:
        try:
            import pystray
            from pystray import Menu, MenuItem as Item
        except Exception as exc:  # pystray missing: the app still runs, just without an icon
            self._log(f"tray unavailable: {type(exc).__name__}")
            return False

        def _run(fn):
            def inner(icon=None, item=None):
                try:
                    fn()
                except Exception as exc:
                    self._log(f"tray action failed: {type(exc).__name__}")
            return inner

        menu = Menu(
            Item("Open Jarvis", _run(self._open), default=True),
            Item("Show the small ball", _run(self._show_bar or self._open)),
            Menu.SEPARATOR,
            Item("Stop current task", _run(self._stop_task)),
            Item("Stop voice (stop asking)", _run(self._stop_voice)),
            Item("Open logs folder", _run(self._open_logs)),
            Menu.SEPARATOR,
            Item(f"Jarvis {self._version} - running in background", None, enabled=False),
            Item("Exit (close completely)", _run(self._quit)),
        )
        try:
            self._icon = pystray.Icon("Jarvis", _icon_image(), "Jarvis (running in background)", menu)
            threading.Thread(target=self._icon.run, name="jarvis-tray", daemon=True).start()
            return True
        except Exception as exc:
            self._log(f"tray failed: {type(exc).__name__}")
            return False

    def stop(self) -> None:
        try:
            if self._icon is not None:
                self._icon.stop()
        except Exception:
            pass
