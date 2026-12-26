"""Privacy Shield: keeps confidential windows out of every screenshot.

The OpenSkydive engine captures the whole display. Before a frame is encoded
or sent to a model, ShieldBackend paints opaque privacy panels over:

* windows whose titles look confidential (banks, password managers, wallets,
  incognito windows, tax/medical records, ...), and
* Jarvis's own main window while it is visible.

Keywords are user-editable. The panels are part of the frame itself, so the
model only ever receives a dark rectangle, never the pixels underneath.
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Any

from PIL import Image, ImageDraw

from openskydive.capture.backends import MSSBackend  # type: ignore

from .config import load_settings

from . import winshim  # 1.0.47: Mac-safe
_user32 = winshim.WinDLL("user32", use_last_error=True)
_ENUMPROC = winshim.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_ENUMPROC, wintypes.LPARAM]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]

DEFAULT_OWN_TITLES = ("Jarvis Console", "Jarvis Camera", "Jarvis Overlay", "Jarvis Command Bar")


def list_visible_windows() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def collect(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
                return True
            n = _user32.GetWindowTextLengthW(hwnd)
            if n <= 0 or n > 300:
                return True
            buf = ctypes.create_unicode_buffer(n + 2)
            _user32.GetWindowTextW(hwnd, buf, n + 2)
            title = buf.value.strip()
            if not title:
                return True
            rect = wintypes.RECT()
            if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w < 40 or h < 30:
                return True
            out.append({"hwnd": int(hwnd), "title": title, "x": int(rect.left), "y": int(rect.top), "w": int(w), "h": int(h)})
        except Exception:
            pass
        return True

    cb = _ENUMPROC(collect)
    try:
        _user32.EnumWindows(cb, 0)
    except Exception:
        pass
    return out


def _is_own_app(title: str) -> bool:
    low = title.lower()
    if "jarvis command bar" in low or "skydive command bar" in low:
        return True
    for prefix in ("jarvis console", "jarvis camera"):
        if low.startswith(prefix):
            return True
    return False


def _is_confidential(title: str, keywords: list[str]) -> bool:
    low = title.casefold()
    return any(k and k in low for k in keywords)


class ShieldBackend:
    """MSS capture backend with privacy masking applied before encoding."""

    name = "mss+shield"

    def __init__(self) -> None:
        self._inner = MSSBackend()
        self._last_scan = 0.0
        self._windows: list[dict[str, Any]] = []
        self.last_masked = 0
        self.last_own_masked = 0
        self._font = None
        try:
            from PIL import ImageFont

            self._font = ImageFont.load_default(size=16)
        except Exception:
            self._font = None

    def _refresh(self) -> None:
        now = time.monotonic()
        if now - self._last_scan < 0.35:
            return
        self._last_scan = now
        try:
            self._windows = list_visible_windows()
        except Exception:
            self._windows = []

    def grab(self, display, max_edge: int) -> Image.Image:
        img = self._inner.grab(display, max_edge)
        s = load_settings()
        if not s.get("privacy_shield", True):
            self.last_masked = 0
            self.last_own_masked = 0
            return img
        self._refresh()
        keywords = [str(k).strip().casefold() for k in (s.get("sensitive_keywords") or []) if str(k).strip()]
        private_windows = bool(s.get("private_windows", True))
        sx = img.width / max(1.0, float(display.width_pt))
        sy = img.height / max(1.0, float(display.height_pt))
        draw = ImageDraw.Draw(img)
        masked = 0
        own_masked = 0
        for win in self._windows:
            title = win["title"]
            if "jarvis overlay" in title.lower() or "skydivestudio overlay" in title.lower():
                continue
            if "command bar" in title.lower():
                continue  # 1.0.40: Windows already hides the small bar from screenshots
            own = _is_own_app(title)
            conf = private_windows and _is_confidential(title, keywords)
            if not (own or conf):
                continue
            x0 = int((win["x"] - display.x) * sx)
            y0 = int((win["y"] - display.y) * sy)
            x1 = int((win["x"] + win["w"] - display.x) * sx)
            y1 = int((win["y"] + win["h"] - display.y) * sy)
            x0, x1 = max(0, x0), min(img.width, x1)
            y0, y1 = max(0, y0), min(img.height, y1)
            if x1 - x0 < 12 or y1 - y0 < 12:
                continue
            # Completely replace the pixels: the original region is never encoded.
            draw.rectangle([x0, y0, x1, y1], fill=(9, 13, 24))
            draw.rectangle([x0 + 2, y0 + 2, x1 - 2, y1 - 2], outline=(34, 211, 238), width=2)
            label = "PRIVATE \u2022 SHIELDED" if conf else "JARVIS \u2022 NOT CAPTURED"
            if self._font is not None and y1 - y0 > 36 and x1 - x0 > 150:
                try:
                    draw.text((x0 + 16, y0 + 14), label, fill=(148, 163, 184), font=self._font)
                except Exception:
                    pass
            masked += 1
            if own and not conf:
                own_masked += 1
        self.last_masked = masked
        self.last_own_masked = own_masked
        return img
