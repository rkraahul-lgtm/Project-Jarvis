"""1.0.46: typing by pasting (idea from Opensky's paste.js).

The text is put on the clipboard, Ctrl+V is pressed once, and the clipboard
text you had before is put back. One paste is faster than key-by-key typing,
works the same for Hindi, and cannot leave half a word behind (log 21 Dec
14:58: "oilet." typed a second time).

Safety: if the clipboard holds something that is not plain text (a picture,
copied files), we do NOT paste, because we could not put it back. Then the
normal key-by-key typing is used.
"""
from __future__ import annotations

import subprocess
import sys
import time

_MAC = sys.platform == "darwin"
_ENV = {"LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"}


def _mac_save() -> tuple[bool, str | None]:
    """1.0.47 Mac: refuse when the clipboard holds a picture or files."""
    info = subprocess.run(["/usr/bin/osascript", "-e", "clipboard info"], capture_output=True, text=True, timeout=5).stdout
    if any(t in info for t in ("PNGf", "TIFF", "JPEG", "GIFf", "PDF ", "furl", "icns")):
        return False, None
    old = subprocess.run(["/usr/bin/pbpaste"], capture_output=True, text=True, timeout=5, env=_ENV).stdout
    return True, (old if old else None)


def _mac_put(text: str | None) -> bool:
    r = subprocess.run(["/usr/bin/pbcopy"], input=text or "", text=True, timeout=5, env=_ENV)
    return r.returncode == 0

CF_UNICODETEXT = 13
_TEXT_FORMATS = {1, 7, 13, 16}  # CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE


def _open(wc) -> bool:
    for _ in range(10):
        try:
            wc.OpenClipboard()
            return True
        except Exception:
            time.sleep(0.03)
    return False


def save() -> tuple[bool, str | None]:
    """(ok_to_paste, old_text). ok_to_paste is False when the clipboard holds
    something we could not restore, or cannot be opened."""
    if _MAC:
        return _mac_save()
    import win32clipboard as wc  # type: ignore

    if not _open(wc):
        return False, None
    try:
        fmts, f = [], 0
        while True:
            f = wc.EnumClipboardFormats(f)
            if not f:
                break
            fmts.append(f)
        if any(x not in _TEXT_FORMATS for x in fmts):
            return False, None
        old = None
        if CF_UNICODETEXT in fmts:
            try:
                old = wc.GetClipboardData(CF_UNICODETEXT)
            except Exception:
                return False, None
        return True, old
    finally:
        try:
            wc.CloseClipboard()
        except Exception:
            pass


def put(text: str | None) -> bool:
    """Put text on the clipboard (None: leave it empty)."""
    if _MAC:
        return _mac_put(text)
    import win32clipboard as wc  # type: ignore

    if not _open(wc):
        return False
    try:
        wc.EmptyClipboard()
        if text is not None:
            wc.SetClipboardData(CF_UNICODETEXT, text)
        return True
    except Exception:
        return False
    finally:
        try:
            wc.CloseClipboard()
        except Exception:
            pass
