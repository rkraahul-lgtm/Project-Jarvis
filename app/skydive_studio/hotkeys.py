"""Global talk shortcuts for Jarvis (work from any app).

Default shortcuts
    Ctrl + Alt + Space            (requested first; may be owned by another app)
    Ctrl + Shift + Space          ("Shift + Control")
    Ctrl + Windows + Alt + Space  (plain Ctrl + Windows + Space is reserved by Windows)
    Ctrl + Alt + V                (alternative if the Space shortcuts are taken)

Behaviour
    * Tap a shortcut            -> starts listening; tap again to stop and send.
    * Hold a shortcut, speak    -> releasing the key stops and sends.
    * Press again while live    -> stops the current phrase and sends it.

Windows only lets one program own a global hotkey at a time.  Registration is
attempted for every shortcut in the list; taken ones are reported in the UI
with a clear reason, and the remaining shortcuts still work.  When the Studio
window itself is focused, the web UI also handles any shortcut that could not
be registered globally.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import re
import threading
import time
from typing import Any, Callable

try:
    from . import winshim  # 1.0.47: Mac-safe
except ImportError:  # run as a plain module
    import winshim  # type: ignore
_user32 = winshim.WinDLL("user32", use_last_error=True)
_kernel32 = winshim.WinDLL("kernel32", use_last_error=True)

_user32.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
_user32.RegisterHotKey.restype = wt.BOOL
_user32.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.UnregisterHotKey.restype = wt.BOOL
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
_user32.GetMessageW.restype = ctypes.c_int
_user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
_user32.PeekMessageW.restype = wt.BOOL
_user32.PostThreadMessageW.argtypes = [wt.DWORD, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
_user32.PostThreadMessageW.restype = wt.BOOL
_kernel32.GetCurrentThreadId.restype = wt.DWORD

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
WM_RELOAD = 0x8000 + 1

MODIFIER_KEYS = {
    "ctrl": ("Control", MOD_CONTROL, 0x11),
    "control": ("Control", MOD_CONTROL, 0x11),
    "shift": ("Shift", MOD_SHIFT, 0x10),
    "alt": ("Alt", MOD_ALT, 0x12),
    "win": ("Windows", MOD_WIN, 0x5B),
    "windows": ("Windows", MOD_WIN, 0x5B),
    "super": ("Windows", MOD_WIN, 0x5B),
}

KEY_ALIASES = {
    "space": ("Space", 0x20), "spacebar": ("Space", 0x20),
    "enter": ("Enter", 0x0D), "return": ("Enter", 0x0D),
    "tab": ("Tab", 0x09), "backspace": ("Backspace", 0x08), "esc": ("Esc", 0x1B),
    "escape": ("Esc", 0x1B),
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    KEY_ALIASES[_c] = (_c.upper(), ord(_c.upper()))
for _d in "0123456789":
    KEY_ALIASES[_d] = (_d, ord(_d))
for _n in range(1, 25):
    KEY_ALIASES[f"f{_n}"] = (f"F{_n}", 0x6F + _n)

DEFAULT_LABELS = {
    "ctrl+alt+space": "Ctrl + Alt + Space",
    "ctrl+shift+space": "Ctrl + Shift + Space",
    "ctrl+win+alt+space": "Ctrl + Windows + Alt + Space",
    "ctrl+win+space": "Ctrl + Windows + Space",
    "ctrl+alt+v": "Ctrl + Alt + V",
}


class ComboError(ValueError):
    pass


def parse_combo(spec: str) -> dict[str, Any]:
    """Parse ``ctrl+shift+space`` into modifiers, labels and key info."""
    raw = str(spec or "").strip().lower()
    parts = [p for p in re.split(r"[\s+]+", raw) if p]
    if not parts:
        raise ComboError("Empty shortcut")
    mods = 0
    mod_labels: list[str] = []
    mod_vks: list[int] = []
    key: tuple[str, int] | None = None
    seen_win = False
    for p in parts:
        if p in MODIFIER_KEYS:
            label, bit, vk = MODIFIER_KEYS[p]
            if not (mods & bit):
                mods |= bit
                mod_labels.append(label)
                mod_vks.append(vk)
            if bit == MOD_WIN:
                seen_win = True
        elif p in KEY_ALIASES:
            if key is not None:
                raise ComboError("Use only one main key (for example space or v).")
            key = KEY_ALIASES[p]
        else:
            raise ComboError(f"Unknown key: {p}")
    if key is None:
        raise ComboError("Add a main key, for example Space or V.")
    if mods == 0:
        raise ComboError("Add at least one modifier (Ctrl, Alt, Shift or Windows).")
    return {
        "spec": raw,
        "mods": mods,
        "vk": key[1],
        "key_label": key[0],
        "mod_labels": mod_labels,
        "mod_vks": mod_vks,
        "label": DEFAULT_LABELS.get(raw) or (" + ".join(mod_labels + [key[0]])),
        "has_win": seen_win,
    }


def combo_is_down(combo: str) -> bool:
    """True while every key of ``combo`` is physically held down."""
    try:
        info = parse_combo(combo)
    except Exception:
        return False
    for vk in info["mod_vks"] + [info["vk"]]:
        try:
            if not (_user32.GetAsyncKeyState(vk) & 0x8000):
                return False
        except Exception:
            return False
    return True


class HotkeyManager:
    """Registers global hotkeys on a dedicated Win32 message-loop thread."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._started_ev = threading.Event()
        self._reload_ev = threading.Event()
        self._callback: Callable[[str], None] | None = None
        self._combos: list[dict[str, Any]] = []
        self._by_id: dict[int, dict[str, Any]] = {}
        self._pending: list[str] | None = None
        self._running = False

    # ------------------------------------------------------------ lifecycle
    def set_callback(self, callback: Callable[[str], None] | None) -> None:
        with self._lock:
            self._callback = callback

    def start(self, specs: list[str] | None = None, callback: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
        if not winshim.IS_WIN:
            return []  # 1.0.47: Windows shortcut keys only; on a Mac use the bar's talk button
        with self._lock:
            if callback is not None:
                self._callback = callback
            clean = self._clean_specs(specs)
            if self._thread is not None and self._thread.is_alive():
                return self.apply(clean)
            self._pending = clean
            self._started_ev.clear()
            self._running = True
            self._thread = threading.Thread(target=self._run, name="jarvis-hotkeys", daemon=True)
            self._thread.start()
        self._started_ev.wait(3.0)
        return self.snapshot()

    def apply(self, specs: list[str] | None) -> list[dict[str, Any]]:
        clean = self._clean_specs(specs)
        with self._lock:
            th = self._thread
            tid = self._thread_id
            if th is None or not th.is_alive():
                return self.start(clean)
            self._pending = clean
            self._reload_ev.clear()
        if tid:
            _user32.PostThreadMessageW(tid, WM_RELOAD, 0, 0)
            self._reload_ev.wait(3.0)
        return self.snapshot()

    def stop(self) -> None:
        with self._lock:
            th = self._thread
            tid = self._thread_id
            self._running = False
            self._thread = None
        if th is not None and th.is_alive():
            if tid:
                _user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            th.join(timeout=1.5)
        with self._lock:
            self._combos = []
            self._by_id = {}
            self._thread_id = 0

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(c, active_keys=list(c.get("active_keys") or [])) for c in self._combos]

    def active(self) -> list[str]:
        return [c["label"] for c in self.snapshot() if c.get("registered")]

    @staticmethod
    def _clean_specs(specs: list[str] | None) -> list[str]:
        out: list[str] = []
        for s in specs or []:
            raw = str(s or "").strip().lower()
            if not raw or raw in out:
                continue
            out.append(raw)
            if len(out) >= 8:
                break
        return out

    # ------------------------------------------------------------- thread
    def _run(self) -> None:
        try:
            self._thread_id = int(_kernel32.GetCurrentThreadId())
            # Make sure this thread has a message queue before anyone posts to it.
            probe = wt.MSG()
            _user32.PeekMessageW(ctypes.byref(probe), None, 0, 0, 0)
            with self._lock:
                specs = list(self._pending or [])
                self._pending = None
            self._register_all(specs)
            self._started_ev.set()
            msg = wt.MSG()
            while True:
                ret = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_RELOAD:
                    with self._lock:
                        specs = list(self._pending or [])
                        self._pending = None
                    self._unregister_all()
                    self._register_all(specs)
                    self._reload_ev.set()
                elif msg.message == WM_HOTKEY:
                    with self._lock:
                        combo = self._by_id.get(int(msg.wParam))
                        cb = self._callback
                    if combo and cb:
                        spec = combo["combo"]
                        threading.Thread(target=self._fire, args=(cb, spec), name="jarvis-hotkey-fire", daemon=True).start()
        finally:
            self._unregister_all()
            self._started_ev.set()
            self._reload_ev.set()

    def _fire(self, cb: Callable[[str], None], spec: str) -> None:
        try:
            cb(spec)
        except Exception:
            pass

    def _unregister_all(self) -> None:
        with self._lock:
            items = list(self._by_id.values())
            self._by_id = {}
            self._combos = []
        for item in items:
            try:
                _user32.UnregisterHotKey(None, int(item["id"]))
            except Exception:
                pass

    def _register_all(self, specs: list[str]) -> None:
        combos: list[dict[str, Any]] = []
        by_id: dict[int, dict[str, Any]] = {}
        for i, spec in enumerate(specs):
            hidden_id = 1000 + i
            entry: dict[str, Any] = {
                "combo": spec, "spec": spec, "label": spec, "registered": False, "error": None, "id": hidden_id,
            }
            try:
                info = parse_combo(spec)
                entry["label"] = info["label"]
                key = int(info["vk"])
                active_id = 100 + i
                ok = bool(_user32.RegisterHotKey(None, active_id, int(info["mods"]) | MOD_NOREPEAT, key))
                err = ctypes.get_last_error() if not ok else 0
                if ok:
                    entry["registered"] = True
                    entry["id"] = active_id
                    entry["active_keys"] = info["mod_vks"] + [key]
                    entry["modifiers"] = info["mods"]
                    entry["vk"] = key
                    by_id[active_id] = entry
                else:
                    if err == 1409:
                        entry["error"] = "In use by another app"
                    elif err == 5:
                        entry["error"] = "Blocked by Windows"
                    elif info["has_win"]:
                        entry["error"] = "Reserved by Windows — try adding Alt"
                    else:
                        entry["error"] = f"Unavailable (Windows error {err})"
            except ComboError as exc:
                entry["error"] = str(exc)
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {str(exc)[:60]}"
            combos.append(entry)
        with self._lock:
            self._combos = combos
            self._by_id = by_id


# ============================================================================
# Tap-or-hold voice controller
# ============================================================================
class TalkShortcutController:
    """Turns hotkey presses into push-to-talk start / stop commands."""

    def __init__(self, engine, publish: Callable[[str, dict], None] | None = None) -> None:
        self.engine = engine
        self.publish = publish or engine.bus.publish
        self._lock = threading.Lock()
        self._gen = 0
        self._last_fire = 0.0
        self.on_press: Callable[[], None] | None = None  # 1.0.39: launcher brings the small bar back

    def __call__(self, combo: str) -> None:
        now = time.monotonic()
        try:
            if self.on_press is not None:
                self.on_press()
        except Exception:
            pass
        try:
            if now - self._last_fire >= 0.28 and self.engine.live_key():
                self._last_fire = now
                return
        except Exception:
            pass
        with self._lock:
            # Guard against a duplicate event reaching us twice in one tap
            # (for example a global hotkey and the in-page fallback).
            if now - self._last_fire < 0.28:
                return
            self._last_fire = now
            voice = self.engine.voice
            if voice._ptt_active:
                self._gen += 1
                voice.ptt_stop()
                self.publish("hotkey.ptt", {"combo": combo, "phase": "stop", "mode": "toggle", "label": self._label(combo)})
                return
            self._gen += 1
            gen = self._gen
            voice.ptt_start(source="hotkey")
        self.publish("hotkey.ptt", {"combo": combo, "phase": "start", "mode": "tap-or-hold", "label": self._label(combo)})
        threading.Thread(target=self._watch, args=(combo, gen), name="jarvis-hotkey-watch", daemon=True).start()

    @staticmethod
    def _label(combo: str) -> str:
        return DEFAULT_LABELS.get(combo) or combo

    def _watch(self, combo: str, gen: int) -> None:
        time.sleep(0.36)
        with self._lock:
            if self._gen != gen:
                return
        if not combo_is_down(combo):
            try:
                self.engine.voice.ptt_set_latched(True)
            except Exception:
                pass
            self.publish("hotkey.ptt", {"combo": combo, "phase": "latched", "mode": "toggle", "label": self._label(combo)})
            return
        self.publish("hotkey.ptt", {"combo": combo, "phase": "holding", "mode": "hold", "label": self._label(combo)})
        started = time.monotonic()
        while time.monotonic() - started < 25.0:
            with self._lock:
                if self._gen != gen:
                    return
            if not combo_is_down(combo):
                break
            time.sleep(0.035)
        with self._lock:
            if self._gen != gen:
                return
            self._gen += 1
            voice = self.engine.voice
            if voice._ptt_active:
                voice.ptt_stop()
        self.publish("hotkey.ptt", {"combo": combo, "phase": "stop", "mode": "hold", "label": self._label(combo)})

    def release_watch(self) -> None:
        """Cancel any active watcher (used on shutdown)."""
        with self._lock:
            self._gen += 1


# Process-wide manager used by the launcher + server.
hotkeys = HotkeyManager()
