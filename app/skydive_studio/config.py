"""Workspace / installed-app paths, settings and small shared helpers for Jarvis."""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

# When packaged with PyInstaller, ``sys.frozen`` is True and ``sys._MEIPASS``
# points at the bundled resources (``_internal`` for a onedir build).  User
# data then lives under %LOCALAPPDATA%\Jarvis so it survives upgrades and
# never needs admin rights to write.
FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(__file__).resolve().parent

if FROZEN:
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    if sys.platform == "darwin":  # 1.0.47: Mac keeps app data in Library/Application Support
        _local = str(Path.home() / "Library" / "Application Support")
    else:
        _local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    ROOT = Path(os.environ.get("JARVIS_HOME") or (Path(_local) / "Jarvis"))
    STATIC_DIR = BUNDLE_DIR / "static"
    ASSETS_DIR = BUNDLE_DIR / "assets"
    BUNDLED_MODELS_DIR = BUNDLE_DIR / "models"
    DATA_DIR = ROOT / "data"
else:
    BUNDLE_DIR = APP_DIR
    ROOT = APP_DIR.parents[1]
    STATIC_DIR = ROOT / "app" / "static"
    ASSETS_DIR = ROOT / "assets"
    BUNDLED_MODELS_DIR = ROOT / "app" / "models"
    DATA_DIR = ROOT / "data"

MODELS_DIR = DATA_DIR / "models"
REPLAYS_DIR = DATA_DIR / "replays"
TMP_DIR = DATA_DIR / "tmp"
LOGS_DIR = DATA_DIR / "logs"
for _d in (DATA_DIR, MODELS_DIR, REPLAYS_DIR, TMP_DIR, LOGS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

SETTINGS_FILE = DATA_DIR / "settings.json"
TASKS_FILE = DATA_DIR / "tasks.json"
VAULT_FILE = DATA_DIR / "vault.dat"
AUDIT_FILE = DATA_DIR / "vault-audit.jsonl"
RUNTIME_FILE = DATA_DIR / "runtime.json"
APP_ICON_ICO = (ASSETS_DIR / "jarvis.ico") if (ASSETS_DIR / "jarvis.ico").is_file() else (ROOT / "assets" / "jarvis.ico")
UPSTREAM_SRC = ROOT / "upstream" / "open-skydive-main" / "src"

DEFAULT_SENSITIVE_KEYWORDS = [
    "bank", "banking", "netbanking", "wallet", "paypal", "upi", "credit card", "debit card",
    "password", "passwords", "1password", "bitwarden", "keepass", "lastpass", "dashlane",
    "authenticator", "2fa", "otp", "incognito", "inprivate", "private browsing", "secret",
    "aadhaar", "pan card", "tax", "irda", "medical", "health record", "confidential",
]

# Global talk shortcuts.  Ctrl+Alt+Space is requested first; if another app
# already owns it, the shortcut list still gives working alternatives
# (Ctrl+Shift+Space, Ctrl+Windows+Alt+Space, Ctrl+Alt+V).
DEFAULT_HOTKEYS = ["ctrl+alt+j", "ctrl+alt+space", "ctrl+shift+space"]

def default_provider() -> str:
    """Gemini does the listening and the work, until the user picks another model."""
    return "gemini"


DEFAULT_SETTINGS: dict = {
    "provider": default_provider(),
    "model": "",
    "mode": "drive",  # drive | guide | dry-run | background
    "theme": "midnight",
    "permissions": {"screen": False, "mouse": False, "keyboard": False},
    "auto_minimize": True,
    "start_minimized": False,    # 1.0.39: big window starts in the taskbar; the small bar is the control
    "use_control_names": True,   # 1.0.36: read button and field names (Windows UI Automation)
    "fast_checker": True,        # 1.0.36: OpenCode fast "did it work?" check (only with an OpenCode key)
    "auto_command_bar": True,
    "confirm_risky": True,
    "confirm_every_action": False,
    "paste_typing": True,  # 1.0.46: type by pasting (clipboard is put back)
    "confirm_enter_always": True,
    "privacy_shield": True,
    "private_windows": True,
    "private_log": False,  # 1.0.1: customer copy: no spoken or typed words, names or numbers in the log
    "auto_clean": False,   # 1.0.1: customer copy: screen recordings and old logs go after 7 days
    "sensitive_keywords": list(DEFAULT_SENSITIVE_KEYWORDS),
    "max_turns": 30,
    "max_seconds": 600,
    "max_tokens": 700,
    "fps": 3.0,
    "max_edge": 1280,
    "jpeg_quality": 72,
    "custom_base_url": "",
    "provider_base_urls": {},  # per-provider base URL overrides: {"nvidia": "https://..."}
    "hotkeys": list(DEFAULT_HOTKEYS),
    "voice": {
        "mode": "off",  # off | continuous | ptt
        "language": "en",
        "voice": "Microsoft Zira Desktop",
        "voice_auto": True,  # 1.0.30: use an Indian English / Hindi voice if Windows has one installed
        "rate": 1.0,
        "volume": 100,
        "wake_word": "jarvis",
        "require_wake": False,  # 1.0.27: Live acts on every phrase (wake word optional)
        "followup_seconds": 25,
        "live_session": True,  # 1.0.32: tap the shortcut once, the mic stays open until you tap again or say "stop listening"
        "session_idle_s": 300,  # close the open mic after this many seconds of silence
        "speech_engine": "auto",  # 1.0.36: auto = OpenCode cloud speech when a key is saved, else this PC | local
        "live_pause_s": 1.8,  # silence that ends one spoken command in a live session
        "earcons": True,  # short beep when the mic opens / closes
        "speech_threshold": 0.014,
        "silence_ms": 850,
        "tts": "sapi",  # sapi | edge | none
        "tts_enabled": True,
    },
    "live_speak": True,
    "brain": "gemini",          # gemini | local
    "local_provider": "lmstudio",
    "local_model": "",
    "city": "",                 # for the weather
    "call_me": "sir",
    "voice_engine": "auto",      # auto (Fish, else Deep) | fish | deep | gemini
    "fish_voice": "", "fish_voice_name": "", "fish_model": "s3-pro-free",
    "auto_listen": True,
    "wake_on": True,
    "memory_enabled": True,
    "memory_text": "",
    "onboarded": False,
    "events_verbose": False,
}

_lock = threading.RLock()
_settings: dict | None = None


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_settings() -> dict:
    global _settings
    with _lock:
        if _settings is None:
            raw = {}
            if SETTINGS_FILE.is_file():
                try:
                    raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                except Exception:
                    raw = {}
            _settings = _merge(DEFAULT_SETTINGS, raw if isinstance(raw, dict) else {})
            # One-time upgrade (1.0.24): older installs saved the old defaults (8 turns, 180 s). Raise only those.
            try:
                if isinstance(raw, dict) and not raw.get("_limits_v35"):
                    # 1.0.35: long jobs (design, video, Office) need more steps. Raise only the old defaults.
                    if int(_settings.get("max_turns", 12)) <= 12:
                        _settings["max_turns"] = 30
                    if float(_settings.get("max_seconds", 240)) <= 240:
                        _settings["max_seconds"] = 600
                    _settings["_limits_v35"] = True
                    if SETTINGS_FILE.is_file():
                        _t = SETTINGS_FILE.with_suffix(".tmp")
                        _t.write_text(json.dumps(_settings, indent=2, ensure_ascii=False), encoding="utf-8")
                        _t.replace(SETTINGS_FILE)
                if isinstance(raw, dict) and not raw.get("_limits_v24"):
                    if int(_settings.get("max_turns", 12)) == 8:
                        _settings["max_turns"] = 12
                    if float(_settings.get("max_seconds", 240)) == 180:
                        _settings["max_seconds"] = 240
                    _settings["_limits_v24"] = True
                    if SETTINGS_FILE.is_file():
                        tmp = SETTINGS_FILE.with_suffix(".tmp")
                        tmp.write_text(json.dumps(_settings, indent=2, ensure_ascii=False), encoding="utf-8")
                        tmp.replace(SETTINGS_FILE)
            except Exception:
                pass
            # One-time upgrade (1.0.27): Live mode no longer needs the wake word, and the slow
            # Large Turbo voice model is retired (too slow on this laptop). Applied once only.
            try:
                if isinstance(raw, dict) and not raw.get("_voice_v27"):
                    v = _settings.setdefault("voice", {})
                    v["require_wake"] = False
                    if str(v.get("stt_model") or "") == "large-v3-turbo":
                        v["stt_model"] = "small"
                    _settings["_voice_v27"] = True
                    if SETTINGS_FILE.is_file():
                        tmp = SETTINGS_FILE.with_suffix(".tmp")
                        tmp.write_text(json.dumps(_settings, indent=2, ensure_ascii=False), encoding="utf-8")
                        tmp.replace(SETTINGS_FILE)
            except Exception:
                pass
        return _settings


def enable_fault_log() -> None:
    """1.0.57: a hard crash leaves its reason in data\\logs\\crash.log (on 23 Dec 15:00 the log just ended)."""
    global _fault_file
    try:
        import faulthandler
        _fault_file = open(LOGS_DIR / "crash.log", "a", encoding="utf-8")
        faulthandler.enable(_fault_file)
    except Exception:
        pass


_fault_file = None


def save_settings(patch: dict | None = None) -> dict:
    global _settings
    with _lock:
        cur = load_settings()
        if patch:
            cur = _merge(cur, patch)
        _settings = cur
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)
        return cur


def reset_settings_cache() -> None:
    global _settings
    with _lock:
        _settings = None


def default_voice_settings() -> dict:
    return copy.deepcopy(DEFAULT_SETTINGS["voice"])


def python_exe() -> str:
    return sys.executable


def child_command(module: str, *args: str) -> list[str]:
    """Command line that starts one of Jarvis's helper processes.

    In development that is ``python -m skydive_studio.<name>``; inside the
    packaged EXE it re-invokes the same EXE with ``--child <name>`` (handled by
    ``skydive_studio.launcher``).
    """
    if FROZEN:
        return [sys.executable, "--child", module, *args]
    return [sys.executable, "-m", module, *args]


def child_cwd() -> str:
    if FROZEN:
        return str(ROOT)
    return str(ROOT / "app")


def log_line(message: str, *, file: str | None = None) -> None:
    """Print safely (a windowed EXE has no stdout) and optionally mirror to a log file."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        if sys.stdout is not None:
            print(message, flush=True)
    except Exception:
        pass
    if file:
        try:
            with (LOGS_DIR / file).open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass


_FLOG_LOCK = threading.Lock()
_FLOG_NAME = "jarvis.log"


_STEP = re.compile(r"[\[{\"'\u201c]*(?:lines.{0,5}\[.)?['\"]?(click|double|type|press|wait|scroll|open|close|go|cell|formula|sort|put|move|copy|clear|delete|change|new|font|search|read)\b", re.I)


def _short(q: str) -> str:
    """'press ctrl+x (ok)' -> 'press ... (ok)': which kind of step, not what was in it."""
    m = _STEP.match(q)
    return "'" + (m.group(1).lower() + " " if m else "") + "..." + (" (ok)" if "(ok)" in q else " (not done)" if "(error" in q or "(denied" in q else "") + "'"


_LOG_CUTS = (
    (re.compile(r"\bsig=\S+"), "sig=(hidden)"),
    (re.compile(r"(You said:|Jarvis:|card heard|LIVE names:|LIVE late request goes on:|LIVE edit ->)\s?.*", re.S), r"\1 (hidden)"),
    (re.compile(r"\b((?:message|text|task|summary|raw|description|reason|name|last_\w+)=)(?:(?!\s\w+=).)*", re.S), r"\1(hidden)"),
    (re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|\u201c[^\u201d]*\u201d", re.S), lambda m: _short(m.group())),
    (re.compile(r"[^\s@]+@[^\s@]+\.\w+"), "(mail)"),
    (re.compile(r"\+?\d[\d ()-]{6,}\d"), "(number)"),
)
_private = [False, 0.0]  # hide words in the log; looked at again every few seconds


def hide_words(message: str) -> str:
    """Keeps what the app did and how long it took. Takes out what the user said, typed or saw."""
    if message.startswith(("START[", "CRASH[", "THREAD-CRASH[", "LIVE worker", "LIVE on", "LIVE off")):
        return message
    for rx, to in _LOG_CUTS:
        message = rx.sub(to, message)
    return message[:300]


def _log_is_private() -> bool:
    now = time.monotonic()
    if now - _private[1] > 5 or not _private[1]:
        _private[1] = now  # first, so that a message from load_settings cannot come back here
        try:
            _private[0] = bool(load_settings().get("private_log"))
        except Exception:
            _private[0] = True
    return _private[0]


def clean_old(days: int = 7) -> int:
    """Delete screen recordings and rotated logs older than `days`. Only in the app's own data folder."""
    import shutil

    n, limit = 0, time.time() - days * 86400
    try:
        for p in list(REPLAYS_DIR.iterdir()):
            if p.is_dir() and not p.is_symlink() and p.stat().st_mtime < limit:
                shutil.rmtree(p, ignore_errors=True)
                n += 1
        for p in list(LOGS_DIR.glob("*.1")) + [x for x in TMP_DIR.iterdir() if x.is_file()]:
            if p.stat().st_mtime < limit:
                p.unlink(missing_ok=True)
                n += 1
    except OSError:
        pass
    return n


def flog(message: str) -> None:
    """Write one line to data/logs/jarvis.log (never raises; rotates at 2 MB)."""
    try:
        if _log_is_private():
            message = hide_words(str(message))
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {message}"
        path = LOGS_DIR / _FLOG_NAME
        with _FLOG_LOCK:
            try:
                if path.is_file() and path.stat().st_size > 2_000_000:
                    old = LOGS_DIR / (_FLOG_NAME + ".1")
                    old.unlink(missing_ok=True)
                    path.replace(old)
            except Exception:
                pass
            with path.open("a", encoding="utf-8", errors="replace") as fh:
                fh.write(line + "\n")
    except Exception:
        pass


def install_crash_logging(tag: str) -> None:
    """Log uncaught errors (main thread and worker threads) to the log file."""
    import traceback

    def _hook(exc_type, exc, tb):  # type: ignore[no-untyped-def]
        flog(f"CRASH[{tag}] " + "".join(traceback.format_exception(exc_type, exc, tb)).replace("\n", " | "))

    def _thread_hook(args):  # type: ignore[no-untyped-def]
        flog(f"THREAD-CRASH[{tag}] {getattr(args.thread, 'name', '?')}: " + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)).replace("\n", " | "))

    sys.excepthook = _hook
    try:
        threading.excepthook = _thread_hook
    except Exception:
        pass
    flog(f"START[{tag}] frozen={FROZEN} python={sys.version.split()[0]} argv={sys.argv[1:]}")


def ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# No flashing black console windows.
# Helper programs (npm, node, the Claude/Gemini CLIs ...) are console programs.
# Started from a windowed app, Windows opens a black window for each one. Hide
# them all, except where a visible console is wanted on purpose (sign-in).
# ---------------------------------------------------------------------------
if os.name == "nt":
    import subprocess as _sp

    _CREATE_NEW_CONSOLE = 0x00000010
    _DETACHED_PROCESS = 0x00000008
    _CREATE_NO_WINDOW = 0x08000000
    _orig_popen_init = _sp.Popen.__init__

    def _quiet_popen_init(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        flags = int(kwargs.get("creationflags", 0) or 0)
        if not (flags & (_CREATE_NEW_CONSOLE | _DETACHED_PROCESS)):
            kwargs["creationflags"] = flags | _CREATE_NO_WINDOW
        _orig_popen_init(self, *args, **kwargs)

    _sp.Popen.__init__ = _quiet_popen_init  # type: ignore[method-assign]
