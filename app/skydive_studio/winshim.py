"""1.0.47: lets the Windows-only parts load on a Mac (or Linux) without crashing.

On Windows this gives the real ctypes.WinDLL / WINFUNCTYPE. Elsewhere it gives
quiet stand-ins: every Windows call returns 0 ("nothing found"), so features
such as the privacy shield or Windows hotkeys simply do nothing on a Mac.
"""
from __future__ import annotations

import ctypes
import sys

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

try:
    from ctypes import wintypes  # noqa: F401  (works on all systems in Python 3.13)
except Exception:  # pragma: no cover
    wintypes = None  # type: ignore


class _Fn:
    argtypes = None
    restype = None
    errcheck = None

    def __call__(self, *a, **k):
        return 0


class _NoDLL:
    """Stand-in for a Windows DLL on other systems."""

    def __init__(self, name: str = "") -> None:
        self._name = name

    def __getattr__(self, attr: str):
        if attr.startswith("__"):
            raise AttributeError(attr)
        f = _Fn()
        setattr(self, attr, f)
        return f


def WinDLL(name: str, **kwargs):
    if IS_WIN:
        return ctypes.WinDLL(name, **kwargs)
    return _NoDLL(name)


def WINFUNCTYPE(*args):
    if IS_WIN:
        return ctypes.WINFUNCTYPE(*args)
    return ctypes.CFUNCTYPE(*args)


class _WindllNS:
    def __getattr__(self, name: str):
        if IS_WIN:
            return getattr(ctypes.windll, name)
        return _NoDLL(name)


windll = _WindllNS()
