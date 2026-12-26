"""Launcher for Jarvis.

Starts the engine + local server, opens the Studio in a clean Edge/Chrome app
window and starts the always-on-top native Command Bar.

    python -m skydive_studio.launcher              # normal start
    python -m skydive_studio.launcher --no-bar     # without the floating bar
    python -m skydive_studio.launcher --headless --port 8799   # tests / automation
    python -m skydive_studio.launcher --open-main --port 47800  # just show the Studio window
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

# ---------------------------------------------------------------------------
# Resolve config and hotkeys imports for both development and frozen modes
# ---------------------------------------------------------------------------

# PyInstaller sets sys._MEIPASS when running from a bundled EXE (_MEIPASS is the
# extraction directory).  When it is set we use top-level imports after ensuring
# the bundle root is on sys.path.  Otherwise we fall back to relative imports
# which work when the package is installed or run from the source tree.

if getattr(sys, "frozen", False):
    from skydive_studio.config import (
        DATA_DIR, LOGS_DIR, ROOT, TMP_DIR,
        child_command, child_cwd, ensure_utf8_stdio, python_exe, save_settings, load_settings, flog, install_crash_logging,
    )
    from skydive_studio.hotkeys import hotkeys, TalkShortcutController
    from skydive_studio.barctl import show_bar, bar_alive, minimize_main_window, BAR as _BAR
else:
    from .config import (
        DATA_DIR, LOGS_DIR, ROOT, TMP_DIR,
        child_command, child_cwd, ensure_utf8_stdio, python_exe, save_settings, load_settings, flog, install_crash_logging,
    )
    from .hotkeys import hotkeys, TalkShortcutController
    from .barctl import show_bar, bar_alive, minimize_main_window, BAR as _BAR

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


MAC_BROWSERS = [  # 1.0.47
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
]


def find_browser() -> str | None:
    if sys.platform == "darwin":
        for c in MAC_BROWSERS:
            if os.path.isfile(c):
                return c
        return None  # Safari has no app-window mode: the default browser is used
    for c in EDGE_CANDIDATES:
        if os.path.isfile(c):
            return c
    for name in ("msedge", "chrome"):
        hit = shutil.which(name)
        if hit:
            return hit
    return None


def open_main_window(port: int, *, wait: bool = False) -> bool:
    """Open (or re-focus) the Studio main window as a dedicated app window."""
    url = f"http://127.0.0.1:{port}/?app=1"
    browser = find_browser()
    profile = DATA_DIR / "browser-profile"
    profile.mkdir(parents=True, exist_ok=True)
    if browser:
        args = [
            browser,
            f"--app={url}",
            "--start-maximized",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate,msEdgeSplitScreen,CalculateNativeWinOcclusion",
            "--disable-sync",
            # hand control must go on while the window is minimised
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
            "--autoplay-policy=no-user-gesture-required",
        ]
        try:
            creation = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS
            proc = subprocess.Popen(args, creationflags=creation, close_fds=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass
    try:
        webbrowser.open(url)
        return True
    except Exception:
        return False


def start_bar(port: int) -> subprocess.Popen | None:
    """Kept for older callers; the shared manager in barctl does the work."""
    return show_bar(port, minimize_main=False)


def _port_from_runtime() -> int | None:
    p = DATA_DIR / "runtime.json"
    try:
        return int(json.loads(p.read_text(encoding="utf-8")).get("port"))
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    from skydive_studio.config import enable_fault_log
    enable_fault_log()
    ensure_utf8_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if len(raw_argv) >= 2 and raw_argv[0] == "--child":
        mod_name = raw_argv[1]
        install_crash_logging("child:" + mod_name)
        sys.argv = [mod_name, *raw_argv[2:]]
        if mod_name == "skydive_studio.bar":
            from skydive_studio.bar import main as _bar_main
            return int(_bar_main(raw_argv[2:]) or 0)
        if mod_name == "skydive_studio.overlay":
            from skydive_studio.overlay import main as _overlay_main
            _overlay_main()
            return 0
        import runpy
        runpy.run_module(mod_name, run_name="__main__")
        return 0

    if raw_argv[:1] == ["--selftest"]:
        from skydive_studio.selfcheck import finished
        return finished(raw_argv[1] if len(raw_argv) > 1 else "")

    install_crash_logging("main")
    if load_settings().get("auto_clean"):
        from skydive_studio.config import clean_old
        threading.Thread(target=clean_old, name="clean-old", daemon=True).start()
    ap = argparse.ArgumentParser(prog="skydive-studio", description="Jarvis - voice-first desktop copilot")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--headless", action="store_true", help="server only: no window, no bar")
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("--no-bar", action="store_true")
    ap.add_argument("--open-main", action="store_true", help="open the main window for an already running server")
    args = ap.parse_args(argv)

    if args.open_main:
        port = args.port or _port_from_runtime() or 47800
        open_main_window(port)
        return 0

    if getattr(sys, "frozen", False):
        from skydive_studio.engine import Engine
        from skydive_studio.server import make_server, pick_port
    else:
        from .engine import Engine
        from .server import make_server, pick_port

    shutdown_event = threading.Event()
    engine = Engine()
    engine.boot()
    talk_ctrl = TalkShortcutController(engine)
    try:
        cur_settings = load_settings()
        hotkeys.start(cur_settings.get("hotkeys") or [], talk_ctrl)
    except Exception:
        pass
    port = args.port or pick_port()
    srv, port = make_server(engine, port, shutdown_event=shutdown_event)
    (DATA_DIR / "runtime.json").write_text(json.dumps({"port": port, "pid": os.getpid(), "started": time.time()}), encoding="utf-8")
    srv_thread = threading.Thread(target=srv.serve_forever, name="skydive-http", daemon=True)
    srv_thread.start()
    print(f"Jarvis {getattr(__import__('skydive_studio'), '__version__', '1.0.0')} running at http://127.0.0.1:{port}", flush=True)

    web = f"http://127.0.0.1:{port}"
    _BAR["port"] = port
    engine.shutdown_event = shutdown_event
    if not args.headless:
        if not args.no_bar:
            show_bar(port, minimize_main=False)
        if not args.no_window:
            open_main_window(port)
        threading.Timer(3.0, engine.auto_listen).start()
        # The talk shortcut also brings the small bar back if it was closed.
        talk_ctrl.on_press = lambda: (None if bar_alive() else show_bar(port, minimize_main=False))

    stop_signal = {"stop": False}

    tray = None
    if not args.headless and sys.platform == "win32":  # 1.0.47: tray icon is Windows-only for now
        try:
            from skydive_studio.tray import Tray
        except Exception:
            try:
                from .tray import Tray  # type: ignore
            except Exception:
                Tray = None  # type: ignore
        if Tray is not None:
            def _tray_open() -> None:
                open_main_window(port)

            def _tray_stop_voice() -> None:
                try:
                    engine.voice.conv_stop()
                except Exception:
                    pass

            def _tray_stop_task() -> None:
                try:
                    engine.stop("Stopped from the tray icon")
                except Exception:
                    pass

            def _tray_logs() -> None:
                try:
                    d = DATA_DIR / "logs"
                    d.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(d))  # type: ignore[attr-defined]
                except Exception:
                    pass

            tray = Tray(open_window=_tray_open, stop_voice=_tray_stop_voice, quit_app=shutdown_event.set,
                        show_bar=lambda: show_bar(port, minimize_main=False),
                        stop_task=_tray_stop_task, open_logs=_tray_logs,
                        version=str(getattr(__import__("skydive_studio"), "__version__", "")),
                        log=lambda m: print(m, flush=True))
            tray.start()

    def _watch_runtime() -> None:
        while not shutdown_event.is_set():
            time.sleep(0.7)
            try:
                data = json.loads((DATA_DIR / "runtime.json").read_text(encoding="utf-8"))
                if int(data.get("pid") or 0) != os.getpid():
                    # Another launch took over (or runtime was cleared): stop quietly.
                    shutdown_event.set()
                    break
            except Exception:
                pass

    if not args.headless:
        threading.Thread(target=_watch_runtime, daemon=True).start()
    try:
        while not shutdown_event.is_set():
            shutdown_event.wait(0.5)
    except KeyboardInterrupt:
        print("\nShutting down…", flush=True)
    finally:
        shutdown_event.set()
        try:
            if tray is not None:
                tray.stop()
        except Exception:
            pass
        try:
            talk_ctrl.release_watch()
            hotkeys.stop()
        except Exception:
            pass
        try:
            engine.bus.publish("server.shutdown", {})
        except Exception:
            pass
        try:
            engine.shutdown()
        except Exception:
            pass
        if _BAR.get("proc") is not None:
            try:
                _BAR["proc"].terminate()
            except Exception:
                pass
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        try:
            rt = json.loads((DATA_DIR / "runtime.json").read_text(encoding="utf-8"))
            if int(rt.get("pid") or 0) == os.getpid():
                (DATA_DIR / "runtime.json").unlink(missing_ok=True)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())