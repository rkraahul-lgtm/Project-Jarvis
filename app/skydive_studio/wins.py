"""Windows control (1.0.56): find an app that is already open (also when it is down in the taskbar),
show it, make it big or small, and close exactly one window.

The older code skipped minimised windows, always started a new copy, and used "restore", which makes a
maximised window small (log 23 Dec 06:47, 06:50, 13:56).
"""
from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass

IS_WIN = sys.platform == "win32"

# spoken name -> program files
APPS: dict[str, tuple[str, ...]] = {
    "notepad": ("notepad.exe",), "calculator": ("calculatorapp.exe", "calculator.exe", "applicationframehost.exe"),
    "paint": ("mspaint.exe",), "file explorer": ("explorer.exe",), "google chrome": ("chrome.exe",),
    "microsoft edge": ("msedge.exe",), "firefox": ("firefox.exe",), "brave": ("brave.exe",),
    "word": ("winword.exe",), "excel": ("excel.exe",), "powerpoint": ("powerpnt.exe",),
    "outlook": ("outlook.exe", "olk.exe"), "visual studio code": ("code.exe",), "spotify": ("spotify.exe",),
    "whatsapp": ("whatsapp.exe", "whatsapp.root.exe"), "teams": ("ms-teams.exe", "teams.exe"),
    "telegram": ("telegram.exe",), "lm studio": ("lm studio.exe",), "vlc": ("vlc.exe",),
}
ALIAS = {
    "chrome": "google chrome", "browser": "google chrome", "chrome browser": "google chrome", "google chrome browser": "google chrome",
    "edge": "microsoft edge", "microsoft word": "word", "ms word": "word", "word doc": "word", "word document": "word", "word file": "word",
    "microsoft excel": "excel", "ms excel": "excel", "excel sheet": "excel", "excel file": "excel", "excel workbook": "excel", "spreadsheet": "excel",
    "microsoft powerpoint": "powerpoint", "ms powerpoint": "powerpoint", "power point": "powerpoint", "calc": "calculator", "explorer": "file explorer", "files": "file explorer",
    "vs code": "visual studio code", "vscode": "visual studio code", "whats app": "whatsapp", "microsoft teams": "teams", "mspaint": "paint",
}
BIG = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "winword.exe", "excel.exe", "powerpnt.exe", "notepad.exe", "outlook.exe",
       "olk.exe", "acrobat.exe", "acrord32.exe"}
OWN = re.compile(r"^\s*(?:jarvis (?:console|camera|overlay|command))", re.I)
_DROP = re.compile(r"\b(?:the|my|this|that|window|windows|app|application|tab|please|existing|already|opened|open|current)\b", re.I)


@dataclass
class Win:
    hwnd: int
    title: str
    exe: str
    minimized: bool = False
    maximized: bool = False


def key(name: str) -> str:
    """'the Excel sheet window' -> 'excel'."""
    n = " ".join(re.sub(r"\.exe$", "", (name or "").strip().casefold()).split())
    if n in ALIAS or n in APPS:
        return ALIAS.get(n, n)
    n = " ".join(_DROP.sub(" ", n).split())
    return ALIAS.get(n, n)


def match(name: str, wins: list[Win]) -> list[Win]:
    """Windows that fit a spoken app name or a title, best group only, front-most first."""
    n = key(name)
    if not n:
        return []
    wins = [w for w in wins if not OWN.match(w.title)]
    exes = APPS.get(n)
    if exes:
        hit = [w for w in wins if w.exe in exes and (w.exe != "applicationframehost.exe" or n in w.title.casefold())]
        return hit
    raw = " ".join((name or "").casefold().split())
    for test in (lambda t: t == raw or t == n, lambda t: raw in t, lambda t: n in t):
        hit = [w for w in wins if test(" ".join(w.title.casefold().split()))]
        if hit:
            return hit
    words = [w for w in re.findall(r"[\w.]+", n) if len(w) > 2]
    # "sales report excel": the app word picks the program, the other words the file
    app = next((a for a in (ALIAS.get(w, w) for w in words) if a in APPS), None)
    rest = [w for w in words if ALIAS.get(w, w) != app]
    if rest:
        return [w for w in wins if (not app or w.exe in APPS[app]) and all(r in w.title.casefold() for r in rest)]
    return []


# ---------------------------------------------------------------- talking to Windows
if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _u = ctypes.WinDLL("user32", use_last_error=True)
    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _H = wintypes.HWND
    for _f, _a, _r in (
        ("GetForegroundWindow", [], _H), ("IsWindow", [_H], wintypes.BOOL), ("IsWindowVisible", [_H], wintypes.BOOL),
        ("IsIconic", [_H], wintypes.BOOL), ("IsZoomed", [_H], wintypes.BOOL), ("ShowWindow", [_H, ctypes.c_int], wintypes.BOOL),
        ("SetForegroundWindow", [_H], wintypes.BOOL), ("BringWindowToTop", [_H], wintypes.BOOL),
        ("GetWindowTextLengthW", [_H], ctypes.c_int), ("GetWindowTextW", [_H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetClassNameW", [_H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetWindowThreadProcessId", [_H, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        ("PostMessageW", [_H, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t], wintypes.BOOL),
        ("GetWindow", [_H, wintypes.UINT], _H), ("GetAncestor", [_H, wintypes.UINT], _H),
        ("AttachThreadInput", [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL], wintypes.BOOL),
        ("GetWindowLongW", [_H, ctypes.c_int], ctypes.c_long),
    ):
        getattr(_u, _f).argtypes, getattr(_u, _f).restype = _a, _r
    _k.OpenProcess.argtypes, _k.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    _k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _k.CloseHandle.argtypes = [wintypes.HANDLE]
    _CB = ctypes.WINFUNCTYPE(wintypes.BOOL, _H, wintypes.LPARAM)


def _exe(hwnd) -> str:
    pid = wintypes.DWORD()
    _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = _k.OpenProcess(0x1000, False, pid.value)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        ok = _k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return buf.value.replace("/", "\\").rsplit("\\", 1)[-1].casefold() if ok else ""
    finally:
        _k.CloseHandle(h)


def _title(hwnd) -> str:
    n = _u.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    _u.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _cloaked(hwnd) -> bool:
    """Store apps keep hidden windows that still count as visible."""
    try:
        v = ctypes.c_int(0)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(_H(hwnd), 14, ctypes.byref(v), 4)
        return bool(v.value)
    except Exception:
        return False


def listing() -> list[Win]:
    """All normal windows, front-most first, minimised ones too."""
    if not IS_WIN:
        return []
    out: list[Win] = []

    def cb(hwnd, _):
        try:
            if not _u.IsWindowVisible(hwnd) or _u.GetWindow(hwnd, 4):  # owned windows are dialogs
                return True
            if _u.GetWindowLongW(hwnd, -20) & 0x80 or _cloaked(hwnd):  # tool window
                return True
            title = _title(hwnd)
            if not title.strip():
                return True
            exe = _exe(hwnd)
            if exe == "explorer.exe":
                c = ctypes.create_unicode_buffer(64)
                _u.GetClassNameW(hwnd, c, 64)
                if c.value not in ("CabinetWClass", "ExploreWClass"):
                    return True
            out.append(Win(int(hwnd), title, exe, bool(_u.IsIconic(hwnd)), bool(_u.IsZoomed(hwnd))))
        except Exception:
            pass
        return True

    _u.EnumWindows(_CB(cb), 0)
    return out


def front_id() -> int:
    return int(_u.GetForegroundWindow() or 0) if IS_WIN else 0


def front_window() -> Win | None:
    """The normal window in front (for a dialog: the window it belongs to)."""
    if not IS_WIN:
        return None
    h = _u.GetAncestor(_u.GetForegroundWindow(), 3)  # GA_ROOTOWNER
    return None if not h else Win(int(h), _title(h), _exe(h), bool(_u.IsIconic(h)), bool(_u.IsZoomed(h)))


def exists(hwnd: int) -> bool:
    return bool(IS_WIN and _u.IsWindow(hwnd) and _u.IsWindowVisible(hwnd))


def _root_front(hwnd: int) -> bool:
    f = _u.GetForegroundWindow()
    return bool(f) and int(_u.GetAncestor(f, 3) or 0) == int(hwnd)


def show(hwnd: int, big: bool = True) -> bool:
    """Bring a window to the front. `big`: full size. Never makes a maximised window small."""
    if not IS_WIN:
        return False
    if _u.IsIconic(hwnd):
        _u.ShowWindow(hwnd, 9)  # restore is right only for a minimised window
    if big and not _u.IsZoomed(hwnd) and _u.GetWindowLongW(hwnd, -16) & 0x00010000:  # it has a maximise button
        _u.ShowWindow(hwnd, 3)
    for n in range(6):
        if _root_front(hwnd):
            return True
        # Windows lets a program change the front window only right after it sent some input.
        # A mouse move of zero does that. (Alt was used before; in Word it opens the key tips.)
        _u.mouse_event(1, 0, 0, 0, 0)
        if n >= 2:
            me, other = _k.GetCurrentThreadId(), _u.GetWindowThreadProcessId(_u.GetForegroundWindow(), None)
            _u.AttachThreadInput(me, other, True)
            _u.BringWindowToTop(hwnd)
            _u.SetForegroundWindow(hwnd)
            _u.AttachThreadInput(me, other, False)
        else:
            _u.SetForegroundWindow(hwnd)
        time.sleep(0.12)
    return _root_front(hwnd)


def size(hwnd: int, how: str) -> bool:
    """how: maximize, minimize, restore. True when it really happened."""
    if not IS_WIN:
        return False
    _u.ShowWindow(hwnd, {"maximize": 3, "minimize": 6, "restore": 9}[how])
    t = time.monotonic()
    while time.monotonic() - t < 1.0:
        big, small = bool(_u.IsZoomed(hwnd)), bool(_u.IsIconic(hwnd))
        if {"maximize": big and not small, "minimize": small, "restore": not big and not small}[how]:
            return True
        time.sleep(0.05)
    return False


def ask_close(hwnd: int, wait: float = 1.6) -> str:
    """Press this window's own X, once. 'closed', or 'open' when it still stands (usually it asks to save)."""
    if not IS_WIN:
        return "open"
    _u.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE goes to this window only, never to the one in front
    t = time.monotonic()
    while time.monotonic() - t < wait:
        time.sleep(0.1)
        if not exists(hwnd):
            return "closed"
    return "open"


# ---------------------------------------------------------------- what the app calls
class NeedChoice(RuntimeError):
    """More than one window fits: the user must say which."""


def bring(name: str) -> Win | None:
    """Show an open window. None when nothing with this name is open."""
    hit = match(name, listing())
    if not hit:
        return None
    w = hit[0]
    if not show(w.hwnd, big=w.exe in BIG or w.maximized):
        raise RuntimeError(f"{w.title!r} is open, but Windows did not let me bring it to the front")
    return w


def wait_new(name: str, before: set[int], limit: float = 9.0) -> Win | None:
    """After starting an app: wait for its new window, then show it in full size."""
    t = time.monotonic()
    while time.monotonic() - t < limit:
        new = [w for w in match(name, listing()) if w.hwnd not in before]
        if new:
            time.sleep(0.35)  # let it finish drawing, or it sets its own size again
            show(new[0].hwnd, big=new[0].exe in BIG)
            return new[0]
        time.sleep(0.15)
    return None


def pick(name: str) -> Win:
    """Exactly one window for closing. The one in front wins; otherwise two fits are a question."""
    f = front_window()
    if not key(name) or key(name) in ("it", "file", "document", "doc"):
        if f is None or OWN.match(f.title):
            raise RuntimeError("I do not know which window. Ask the user for its name")
        return f
    hit = match(name, listing())
    if not hit:
        raise RuntimeError(f"no open window named {name!r}")
    if len(hit) > 1 and not (f and any(w.hwnd == f.hwnd for w in hit)):
        raise NeedChoice("More than one window fits: " + "; ".join(w.title[:60] for w in hit[:5]) + ". Ask the user which one")
    return next((w for w in hit if f and w.hwnd == f.hwnd), hit[0])
