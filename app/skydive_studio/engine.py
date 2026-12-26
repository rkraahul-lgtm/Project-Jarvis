"""Task engine: runs OpenSkydive's Brain on a private event loop and turns it
into a live, observable, permission-gated, two-way voice experience.

This module owns:
  * continuous screen capture with Privacy Shield masking,
  * the native annotation overlay subprocess,
  * a StudioExecutor (draw verbs, speech, clipboard copy, action events),
  * the safety gate's UI confirmations and the Esc-twice kill switch,
  * replay recordings and task history,
  * the voice service (wake word, push-to-talk, TTS).
"""
from __future__ import annotations

import asyncio
import ctypes
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import compat

compat.install_upstream_fixes()

from .config import (  # noqa: E402
    DATA_DIR, REPLAYS_DIR, ROOT, TASKS_FILE, TMP_DIR, child_command, child_cwd, default_provider, load_settings, python_exe, save_settings,
)
from . import providers as prov  # noqa: E402
from .overlay import COLORS as OVERLAY_COLORS, DEFAULT_COLOR as OVERLAY_DEFAULT_COLOR  # noqa: E402
from .privacy import ShieldBackend, _is_confidential, _is_own_app  # noqa: E402
from . import uia  # noqa: E402
from . import fastai  # noqa: E402
from . import action_policy  # noqa: E402
try:  # 1.0.46: repair half-written AI lines instead of refusing them
    from . import linefix as _linefix  # noqa: E402
    _linefix.install()
except Exception:  # never stop the app over this
    pass
from openskydive.commands import Command  # noqa: E402
from openskydive.elements import ElementStore, parse_table  # noqa: E402
from .providers import looks_like_secret, redact_secrets  # noqa: E402
from .voice import VoiceService  # noqa: E402

from openskydive.act.backend import make_input_backend  # noqa: E402
from openskydive.act.executor import ExecResult, Executor  # noqa: E402
from openskydive.act.mapping import Mapping  # noqa: E402
from openskydive.brain import Brain, BrainConfig  # noqa: E402
from openskydive.capture.capturer import Capturer  # noqa: E402
from openskydive.capture.displays import cursor_position, pick_display  # noqa: E402
from openskydive.capture.gate import ChangeGate  # noqa: E402
from openskydive.capture.ring import FrameRing  # noqa: E402
from openskydive.clock import SessionClock  # noqa: E402
from openskydive.commands import MUTATING, describe_command, element_text  # noqa: E402
from openskydive.decide.local import LocalDecider  # noqa: E402
from openskydive.safety.gate import SafetyGate, Verdict  # noqa: E402
from openskydive.safety.killswitch import KillSwitch  # noqa: E402
from openskydive.tasks import TaskStore  # noqa: E402
from openskydive.types import Frame  # noqa: E402
from openskydive import draw as draw_mod  # noqa: E402

MODES = ("drive", "guide", "dry-run")
MODE_LABELS = {"drive": "Drive", "guide": "Guide", "dry-run": "Plan (simulate)", "background": "Drive (no global shortcuts)"}
MODE_ICONS = {"drive": "⚡", "guide": "🧭", "dry-run": "👁"}

DRAW_TTL_MS = 9000
KEEP_TTL_MS = 60000
CONFIRM_TIMEOUT_S = 90.0


# ============================================================================
# Event bus (SSE fan-out, thread-safe)
# ============================================================================
class EventBus:
    def __init__(self) -> None:
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._history: list[dict[str, Any]] = []

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=600)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, type_: str, data: dict[str, Any] | None = None, **kw: Any) -> None:
        ev: dict[str, Any] = {"type": type_, "ts": time.time()}
        if data:
            ev.update(data)
        ev.update(kw)
        text_type = str(type_)
        if text_type not in ("voice.level", "screen.frame", "screen.cursor"):
            try:
                from .config import flog as _flog
                _bits = []
                for _k, _v in ev.items():
                    if _k in ("type", "ts"):
                        continue
                    _t = str(_v).replace("\n", " ")
                    _bits.append(f"{_k}={_t[:160]}")
                _flog("EVENT " + text_type + " " + " ".join(_bits)[:600])
            except Exception:
                pass
        if text_type not in ("voice.level", "screen.frame"):
            with self._lock:
                self._history.append(ev)
                if len(self._history) > 260:
                    del self._history[:120]
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(ev)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(ev)
                except Exception:
                    pass

    def recent(self, limit: int = 60) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history[-limit:])

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)


# ============================================================================
# Win32 helpers
# ============================================================================
from . import winshim  # noqa: E402  (1.0.47: Mac-safe)
_user32 = winshim.WinDLL("user32", use_last_error=True)
_EnumProc = winshim.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetForegroundWindow.restype = wintypes.HWND


def _window_title(hwnd: int) -> str:
    try:
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 2)
        _user32.GetWindowTextW(hwnd, buf, n + 2)
        return buf.value
    except Exception:
        return ""


def find_studio_window() -> int | None:
    """The Edge app window that shows the main Studio UI."""
    found: list[int] = []

    def cb(hwnd, _lp):
        try:
            if not _user32.IsWindowVisible(hwnd):
                return True
            title = _window_title(hwnd).strip()
            low = title.lower()
            # 1.0.36: same rule as the privacy shield, so a window the shield blanks is also the one we hide.
            if (_is_own_app(title) or "mission control" in low) and "overlay" not in low and "command bar" not in low and "camera" not in low:
                found.append(int(hwnd))
        except Exception:
            pass
        return True

    try:
        _user32.EnumWindows(_EnumProc(cb), 0)
    except Exception:
        return None
    return found[0] if found else None


def foreground_title() -> str:
    try:
        return _window_title(int(_user32.GetForegroundWindow()) or 0)
    except Exception:
        return ""


def _is_studio_foreground() -> bool:
    low = foreground_title().strip().lower()
    return low.startswith(("jarvis console", "jarvis camera", "jarvis overlay", "jarvis command bar"))


# ============================================================================
# Task history
# ============================================================================
_history_lock = threading.RLock()


def load_tasks() -> list[dict[str, Any]]:
    with _history_lock:
        try:
            data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def _save_task(meta: dict[str, Any]) -> None:
    with _history_lock:
        items = load_tasks()
        items = [t for t in items if t.get("id") != meta.get("id")]
        items.insert(0, meta)
        items = items[:80]
        tmp = TASKS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(TASKS_FILE)


def delete_task(task_id: str) -> bool:
    with _history_lock:
        items = load_tasks()
        keep = [t for t in items if t.get("id") != task_id]
        if len(keep) == len(items):
            return False
        tmp = TASKS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(keep, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(TASKS_FILE)
    try:
        d = (REPLAYS_DIR / task_id).resolve()
        if d.parent == REPLAYS_DIR.resolve() and d.is_dir():
            import shutil

            shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass
    return True


# ============================================================================
# Overlay bridge (native Tk process)
# ============================================================================
class OverlayBridge:
    def __init__(self, publish: Callable[..., None]) -> None:
        self.publish = publish
        self.proc: subprocess.Popen | None = None
        self.ready = threading.Event()
        self.info: dict[str, Any] = {}
        self.last_error: str | None = None
        self.on_panel_closed: Callable[[], None] | None = None  # 1.0.56
        self._lock = threading.Lock()
        self._enabled = True

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> bool:
        if self.alive():
            return True
        if sys.platform != "win32":
            return False  # 1.0.47: the drawing overlay is Windows-only for now
        self.ready.clear()
        try:
            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            self.proc = subprocess.Popen(
                child_command("skydive_studio.overlay"),
                cwd=child_cwd(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
            ok = self.ready.wait(6.0)
            if not ok:
                self.last_error = "Overlay did not become ready in time."
            return ok and self.alive()
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            return False

    def _reader(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stdout or []:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if msg.get("type") == "ready":
                    self.info = msg
                    self.ready.set()
                elif msg.get("type") == "panel_closed":
                    if self.on_panel_closed is not None:
                        self.on_panel_closed()
                elif msg.get("type") == "error":
                    self.last_error = str(msg.get("message") or "")[:200]
        except Exception:
            pass
        finally:
            if self.proc is proc:
                self.ready.clear()

    def _send(self, msg: dict[str, Any]) -> bool:
        if not self.alive():
            if not self.start():
                return False
        try:
            with self._lock:
                assert self.proc is not None and self.proc.stdin is not None
                self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            return False

    def draw(self, cmd: dict[str, Any], ttl_ms: int = DRAW_TTL_MS) -> bool:
        if not self._enabled:
            return False
        return self._send({"type": "cmd", "cmd": cmd, "ttl_ms": int(ttl_ms)})

    def panel(self, **kw: Any) -> bool:
        """1.0.55: a separate window with a list or a plan. panel(hide=True) closes it."""
        return self.alive() and self._send({"type": "panel", **kw})

    def caption(self, text: str, kind: str = "say", hold_ms: int = 0) -> None:
        """1.0.54: one line in the middle of the screen that fades away by itself."""
        if self.alive():
            self._send({"type": "caption", "text": text, "kind": kind, "hold_ms": hold_ms})

    def clear(self) -> None:
        if self.alive():
            self._send({"type": "clear"})

    def stop(self) -> None:
        if self.alive():
            try:
                self._send({"type": "quit"})
            except Exception:
                pass
            try:
                if self.proc:
                    self.proc.wait(timeout=1.5)
            except Exception:
                try:
                    if self.proc:
                        self.proc.kill()
                except Exception:
                    pass
        self.proc = None


# ============================================================================
# StudioExecutor: the Brain's hands, with speech, drawings and replay steps
# ============================================================================
def _fmt_event(ev) -> str:
    try:
        return ev.describe()
    except Exception:
        return str(getattr(ev, "kind", "event"))


class StudioExecutor(Executor):
    """Executor subclass that turns draw/say/answer/note/copy lines into real
    side effects (native overlay, speech, clipboard, UI events)."""

    def __init__(
        self,
        backend,
        clock: SessionClock,
        killswitch: KillSwitch,
        *,
        live: bool,
        on_action: Callable[..., None],
        on_draw: Callable[..., None],
        on_say: Callable[..., None],
        on_copy: Callable[..., str | None],
    ) -> None:
        super().__init__(backend, clock, killswitch, live=live)
        self.task_text = ""
        self._typed: dict[str, list] = {}  # 1.0.36: text -> [count, field signature]
        self._loop_hist: list[str] = []  # 1.0.46: recent step signatures (loop guard)
        self.on_loop = None  # 1.0.46: called when the loop guard stops a task
        self.on_action = on_action
        self.on_draw = on_draw
        self.on_say = on_say
        self.on_copy = on_copy

    async def execute(self, cmd, frame: Frame | None, *, wait_for_app: bool = True) -> ExecResult:  # type: ignore[override]
        verb = cmd.verb
        a = cmd.args

        # 1.0.44: text checks moved to StudioSafetyGate (card instead of a silent skip).

        if verb == "say":
            text = str(a.get("text") or "")
            self.on_say("say", text, cmd)
            res = ExecResult(cmd, posted_t=self.clock.now())
            self.on_action(cmd, "ok", None, [], frame)
            return res

        if verb in ("answer", "el_answer"):
            text = str(a.get("text") or "")
            self.on_say("answer", text, cmd)
            self.on_draw(cmd, frame)
            res = ExecResult(cmd, posted_t=self.clock.now())
            self.on_action(cmd, "ok", None, [], frame)
            return res

        if verb == "done":
            res = ExecResult(cmd, posted_t=self.clock.now())
            self.on_action(cmd, "ok", None, [], frame)
            return res

        if verb in draw_mod.ALL_DRAW_VERBS:
            err = self.on_draw(cmd, frame)
            res = ExecResult(cmd, posted_t=self.clock.now(), error=err)
            self.on_action(cmd, "ok" if not err else "error", err, [], frame)
            return res

        if verb in ("point_at", "el_point"):
            self.on_draw(cmd, frame)
            res = ExecResult(cmd, posted_t=self.clock.now())
            self.on_action(cmd, "ok", None, [], frame)
            return res

        if verb == "copy":
            err = None
            try:
                err = self.on_copy(cmd, frame)
            except Exception as exc:
                err = f"copy failed: {type(exc).__name__}: {str(exc)[:120]}"
            res = ExecResult(cmd, posted_t=self.clock.now(), error=err, injected=err is None)
            self.on_action(cmd, "ok" if not err else "error", err, [], frame)
            return res

        if verb in ("note", "task", "inspect"):
            res = ExecResult(cmd, posted_t=self.clock.now())
            self.on_action(cmd, "ok", None, [], frame)
            return res

        # 1.0.46 loop guard (idea from iCode Dive): the same click or key three
        # times in the last eight steps means the AI is going round in circles
        # (log 21 Dec 14:50: Compose / "Save draft" pressed 10 times). Stop and ask.
        if self.live and verb in ("click", "double", "el_press", "press", "type", "el_type", "el_focus"):
            sig = self._loop_sig(cmd)
            if sig:
                hist = self._loop_hist
                hist.append(sig)
                del hist[:-8]
                if hist.count(sig) >= 3:
                    why = "Stopped: the same step was repeating with no progress."
                    res = ExecResult(cmd, posted_t=self.clock.now(), error=why)
                    self.on_action(cmd, "skipped", why, "", frame)
                    try:
                        if self.on_loop is not None:
                            self.on_loop(cmd, sig)
                    except Exception:
                        pass
                    return res

        # 1.0.36: act on a control by its number from the UI Automation list.
        if verb in ("el_press", "el_focus", "el_type"):
            return await self._element_cmd(cmd, frame, wait_for_app)

        if verb == "press" and re.search(r"backspace|delete|ctrl\s*\+\s*[axz]\b|ctrl\+backspace", cmd.raw, re.I):
            self._typed.clear()  # the model cleared or undid text: typing it again is allowed

        if verb == "type" and self.live:
            why = await self._type_guard(str(a.get("text") or ""))
            if why:
                res = ExecResult(cmd, posted_t=self.clock.now(), error=why)
                self.on_action(cmd, "skipped", why, "", frame)
                return res

        # 1.0.56: windows, Word and Excel jobs are done by the app itself, on one exact window.
        if self.live and verb in ("open", "close", "press"):
            from . import doit
            line = ""
            if verb == "press":
                line = doit.key_command(a.get("keys", []))
            elif doit.works_here():
                said = str(a.get("text") or "").strip()
                line = doit.from_worker(said[3:]) if verb == "open" and said.casefold().startswith("do:") else f'{verb} "{said}"'
            if line:
                from .livemode import _KEEP_IT, _NO_SAVE
                ask = str(self.task_text or "")
                r = await asyncio.to_thread(doit.run, line, may_discard=bool(_NO_SAVE.search(ask)) and not _KEEP_IT.search(ask))
                res = ExecResult(cmd, posted_t=self.clock.now(), error=None if r["ok"] else r["error"], injected=r["ok"])
                try:
                    from .config import flog as _fl
                    _fl(f"APP {line[:90]!r} -> {str(r.get('error') or r.get('done'))[:160]}")
                except Exception:
                    pass
                self.on_action(cmd, "ok" if r["ok"] else "error", res.error, "", frame)
                return res

        # Real input verbs + wait + open/close use the upstream executor.
        if verb == "type" and self.live:
            res = await self._send_text(cmd, str(a.get("text") or ""), frame, wait_for_app)
        else:
            res = await super().execute(cmd, frame, wait_for_app=wait_for_app)
        if verb == "type" and self.live and res.error is None:
            await self._note_typed(str(a.get("text") or ""))
        detail = " ".join(_fmt_event(e) for e in res.events if getattr(e, "kind", "") != "sleep")
        status = "ok" if res.error is None else "error"
        if not self.live and verb in ("move", "click", "double", "drag", "scroll", "type", "press", "hold", "release"):
            status = "simulated"
        self.on_action(cmd, status, res.error, detail, frame)
        return res


    # ----------------------------------------------------------- 1.0.46 helpers
    # 1.0.47: Ctrl+A and Backspace are also free: clearing several fields one after another
    # was stopped by mistake (log 21 Dec 15:42, "delete the subject").
    # 1.0.56: selecting cells with Shift+arrow is not a loop (log 23 Dec 06:53).
    _NAV_KEYS = re.compile(r"^press\s+(?:(?:ctrl\+)?(?:shift\+)?(?:up|down|left|right|home|end)|tab|shift\+tab|pagedown|pageup|page_down|page_up|backspace|delete|space|ctrl\+a|cmd\+a|ctrl\+backspace)\s*$", re.I)

    def _loop_sig(self, cmd) -> str:
        """What makes two steps 'the same step'. Moving keys and scrolling may repeat freely."""
        verb = cmd.verb
        a = cmd.args
        raw = str(getattr(cmd, "raw", "") or "")
        if verb == "press" and (self._NAV_KEYS.match(raw) or re.match(r"^press\s+(?:enter|return)\s*$", raw, re.I)):
            return ""
        if verb in ("click", "double"):
            return f"{verb}:{int(a.get('x', 0)) // 25}:{int(a.get('y', 0)) // 25}"
        if verb.startswith("el_"):
            el = a.get("element") or {}
            return f"{verb}:{el.get('title') or ''}:{int(el.get('x', 0)) // 25}:{int(el.get('y', 0)) // 25}:{str(a.get('text') or '')[:40]}"
        if verb == "type":
            return f"type:{str(a.get('text') or '')[:60]}"
        return f"{verb}:{raw[:60]}"

    async def _send_text(self, cmd, text: str, frame, wait_for_app: bool):
        """1.0.46 (idea from Opensky): type by pasting. Falls back to key-by-key typing
        when pasting is turned off, the text is one character, or the clipboard holds
        something that is not plain text (we could not put it back)."""
        # 1.0.57: short plain text goes in by keys: no clipboard, and half a second faster.
        use = (len(text) > 12 or not text.isascii()) and bool(load_settings().get("paste_typing", True))
        saved = None
        if use:
            try:
                from . import clip
                ok, saved = await asyncio.to_thread(clip.save)
                use = ok and await asyncio.to_thread(clip.put, text)
            except Exception:
                use = False
        if not use:
            return await super().execute(cmd, frame, wait_for_app=wait_for_app)
        from openskydive import commands as _C
        pv = _C.parse_line("press ctrl+v")
        try:
            res = await super().execute(pv, frame, wait_for_app=wait_for_app)
            res.command = cmd
        finally:
            await asyncio.sleep(0.35)  # let the app read the clipboard before we restore it
            try:
                from . import clip
                await asyncio.to_thread(clip.put, saved)
            except Exception:
                pass
        try:
            from .config import flog as _fl
            _fl(f"PASTE typed {len(text)} chars by Ctrl+V; clipboard restored")
        except Exception:
            pass
        return res

    # ----------------------------------------------------------- 1.0.36 helpers
    @staticmethod
    def _norm(t: str) -> str:
        return " ".join(str(t or "").casefold().split())

    async def _focus_info(self) -> tuple[str | None, str]:
        v = await asyncio.to_thread(uia.focused_value)
        return v, ""

    async def _type_guard(self, text: str) -> str | None:
        """Refuse to type the same text twice into the same place (the 1.0.35 double typing)."""
        n = self._norm(text)
        if len(n) < 3:
            return None
        fv, _sig = await self._focus_info()
        if fv is not None and n in self._norm(fv):
            return ("Not typed again: the field already holds this text. It is done. "
                    "Do not type it again; go on with the next part of the task.")
        rec = self._typed.get(n)
        allowed = max(1, self._norm(self.task_text).count(n))
        if rec and rec[0] >= allowed and fv is None:
            return ("Not typed again: this exact text was already typed in this task. Look at the screen: "
                    "it is most likely there already. Go on with the next part of the task.")
        return None

    async def _note_typed(self, text: str) -> None:
        n = self._norm(text)
        if len(n) < 3:
            return
        rec = self._typed.setdefault(n, [0, ""])
        rec[0] += 1
        try:
            await asyncio.sleep(0.15)
            fv = await asyncio.to_thread(uia.focused_value)
            from .config import flog as _fl
            _fl(f"TYPECHECK {'verified' if (fv is not None and n in self._norm(fv)) else ('unknown' if fv is None else 'not-seen')} len={len(n)}")
        except Exception:
            pass

    async def _element_cmd(self, cmd, frame, wait_for_app: bool) -> ExecResult:
        a = cmd.args
        el = a.get("element") or {}
        n = int(a.get("el") or 0)
        table = a.get("table")
        name = str(el.get("title") or "")
        cx = int(el.get("x", 0)) + int(el.get("w", 1)) // 2
        cy = int(el.get("y", 0)) + int(el.get("h", 1)) // 2
        if not self.live:
            res = ExecResult(cmd, posted_t=self.clock.now())
            self.on_action(cmd, "simulated", None, f"#{n} {name}", frame)
            return res
        why = await asyncio.to_thread(uia.check, table, n, name)
        if why and "list is old" in why and int(el.get("w", 0)) > 0:
            # 1.0.44: the list expired (for example while an approval card was
            # open). The control's place is known from that same screen, so
            # click it there instead of failing.
            try:
                from .config import flog as _fl
                _fl(f"STALE list -> click by position #{n} {name[:40]!r} at {cx},{cy}")
            except Exception:
                pass
            click = Command("click", {"x": cx, "y": cy, "button": "left", "count": 1}, f"click {cx} {cy}", cmd.index)
            res = await super().execute(click, frame, wait_for_app=wait_for_app)
            if res.error is None and cmd.verb == "el_type":
                tcmd = Command("type", {"text": str(a.get("text") or "")}, "type", cmd.index)
                res = await self._send_text(tcmd, str(a.get("text") or ""), frame, wait_for_app)
            res.command = cmd
            self.on_action(cmd, "ok" if res.error is None else "error", res.error, f"#{n} {name} (by position)", frame)
            return res
        if why:
            res = ExecResult(cmd, posted_t=self.clock.now(), error=why)
            self.on_action(cmd, "error", why, "", frame)
            return res
        click = Command("click", {"x": cx, "y": cy, "button": "left", "count": 1}, f"click {cx} {cy}", cmd.index)
        if cmd.verb == "el_press":
            res = await super().execute(click, frame, wait_for_app=wait_for_app)
            if res.error:
                err = await asyncio.to_thread(uia.invoke, table, n, name)
                res = ExecResult(cmd, posted_t=self.clock.now(), error=err or None, injected=not err)
            res.command = cmd
            self.on_action(cmd, "ok" if res.error is None else "error", res.error,
                           " ".join(_fmt_event(e) for e in res.events if getattr(e, "kind", "") != "sleep"), frame)
            return res
        # focus / type: put the cursor in the field (keyboard focus first, a click if that fails)
        err = await asyncio.to_thread(uia.focus, table, n, name)
        if err:
            res = await super().execute(click, frame, wait_for_app=wait_for_app)
            if res.error:
                res.command = cmd
                self.on_action(cmd, "error", res.error, "", frame)
                return res
        if cmd.verb == "el_focus":
            res = ExecResult(cmd, posted_t=self.clock.now(), injected=True)
            self.on_action(cmd, "ok", None, f"focus #{n} {name}", frame)
            return res
        text = str(a.get("text") or "")
        nt = self._norm(text)
        cur = await asyncio.to_thread(uia.value_of, table, n)
        if cur is not None and len(nt) >= 3 and nt in self._norm(cur):
            why = f"Not typed again: #{n} {name!r} already holds this text. It is done; go on with the next part."
            res = ExecResult(cmd, posted_t=self.clock.now(), error=why)
            self.on_action(cmd, "skipped", why, "", frame)
            return res
        typ = Command("type", {"text": text}, f"type {json.dumps(text)}", cmd.index)
        res = await self._send_text(typ, text, frame, wait_for_app)
        res.command = cmd
        if res.error is None:
            await self._note_typed(text)
        self.on_action(cmd, "ok" if res.error is None else "error", res.error,
                       " ".join(_fmt_event(e) for e in res.events if getattr(e, "kind", "") != "sleep"), frame)
        return res


class _SlowElementStore(ElementStore):
    """Waits a little longer than upstream (1.2 s, not 0.3 s) for the control list of the new
    screen, because reading a browser window through UI Automation can take most of a second."""

    async def wait_for(self, seq, width, height, timeout: float = 0.3):  # type: ignore[override]
        return await super().wait_for(seq, width, height, timeout=max(float(timeout), 1.2))


# ============================================================================
# Engine
# ============================================================================
_GUIDE = ("(Work guide: do every part of the request, not only the first part. You can work in any app: browsers, Office, "
          "design, video or music tools, games. Look at the screen first, then act. Prefer keyboard shortcuts and menus. "
          "To change text or fonts, select the text first, then change it. "
          "BE FAST: every answer you give costs several seconds. Put ALL the steps you are sure of in one answer, one command per line, "
          "and use a shortcut key instead of a click whenever there is one. Look again only when you need to see the new screen. "
          "Only ask a question if you truly cannot continue. Say done only after you saw the result.) ")


_BUSY_NOTE = ("The AI connection was busy. Look at the screen now and continue this task from where it stands, "
              "without repeating steps that are already done: ")


def _is_busy_error(err) -> bool:
    low = str(err or "").lower()
    return "http 503" in low or "high demand" in low or "overloaded" in low


def _live_hints(text: str, local: bool) -> list[str]:
    """1.0.57: for a job from Live the guide goes in once, as a hint. As part of the task it was sent twice."""
    from . import doit
    from .shortcuts import for_apps

    out = ["This is one spoken request. Do exactly it, with as few answers as possible. Put all steps you are sure of in one answer. "
           "After the last step, look once and write done."]
    if doit.works_here():
        out.append(doit.WORKER.strip())
    if not local:
        out.append("Shortcut keys. " + for_apps(foreground_title() + " " + str(text or ""), limit=1))
    return out


def _with_guide(text: str) -> str:
    t = str(text or "")
    if t.startswith("(Work guide:"):
        return t
    try:
        from .shortcuts import for_apps
        keys = "(Shortcut keys. " + for_apps(foreground_title() + " " + t) + ") "
    except Exception:
        keys = ""
    from . import doit
    return _GUIDE + (doit.WORKER.strip() + " " if doit.works_here() else "") + keys + t


def _site_tips(label: str) -> str:
    """Short, plain hints that stop common mistakes after a site is opened for the user."""
    tips = (" Fill one field at a time. Before you say done, look at the screen again and check that every field "
            "holds the text that was asked. If one is wrong, fix it. Never say done unless you saw it on screen.")
    if (label or "").lower() in ("gmail", "mail", "google mail"):
        tips += (" In Gmail, after you click Compose the cursor starts in the To field, not in Subject. "
                 "After you click Compose, stop commands for that turn (do not say done), look at the new screen, and type only when the New Message window is visible. "
                 "Do not type the subject or body before you click the Subject field. "
                 "Leave To empty unless an address was given. Click the Subject field and type the subject. "
                 "Then press the Tab key once: this moves into the body, at the top, above the signature. "
                 "Type the body there. Do not click in the body, because a click can land inside the signature "
                 "(the lines that start with 'Thanks & Regards'). Check that the body text is on its own line "
                 "above the signature and is not mixed into it. Do not press Send.")
    return tips


class StudioSafetyGate(SafetyGate):
    """1.0.44: decisions come from action_policy (allow / card / never).
    `request_text` may be a function so that follow-up words said during the
    task (steering) also count as the user's words. When the user answers No
    on a card, `on_user_no` stops the task so the AI does not try again."""

    def __init__(self, *args, request_text, on_user_no=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.request_text = request_text
        self.on_user_no = on_user_no

    def _request(self) -> str:
        r = self.request_text
        try:
            return str(r() if callable(r) else r or "")
        except Exception:
            return ""

    async def assess(self, cmd, frame=None, context="", under=""):
        existing = self.rule_check(cmd)
        if existing is not None and existing.action == "deny":
            return existing
        from . import office
        if cmd.verb not in ("say", "answer", "done", "wait", "note"):
            word = office.blocked(foreground_title(), str(cmd.args.get("text") or "") if cmd.verb == "open" else "")
            if word:
                return Verdict("deny", f"The office has blocked {word!r}.")
        target = element_text(cmd) or under
        if cmd.verb in ("click", "double", "el_press"):
            if office.load()["never_send"] and action_policy._SEND.search(target or ""):
                return Verdict("deny", "The office does not allow sending by the app.")
            if office.load()["never_delete"] and action_policy._DELETE.search(target or ""):
                return Verdict("deny", "The office does not allow deleting by the app.")
        if cmd.verb == "press":
            keys = {str(k).lower() for k in cmd.args.get("keys", [])}
            if office.load()["never_send"] and keys & {"return", "enter"} and keys & {"ctrl", "control", "cmd"}:
                return Verdict("deny", "The office does not allow sending by the app.")
            if office.load()["never_delete"] and "forwarddelete" in keys:
                return Verdict("deny", "The office does not allow deleting by the app.")
        try:
            every = bool(load_settings().get("confirm_every_action", False))
        except Exception:
            every = False
        decision, reason = action_policy.action_decision(
            cmd.verb, cmd.args, element_text(cmd) or under, self._request(), every_step=every
        )
        return Verdict(decision, reason)

    async def finalize(self, cmd, v):
        v = await super().finalize(cmd, v)
        if v.action == "deny" and self.on_user_no is not None:
            try:
                self.on_user_no(cmd, v.reason)
            except Exception:
                pass
        return v


class QuietLocalDecider(LocalDecider):
    """Local risk check that ignores 'do not send it' wording, and always asks for
    OTP codes, passwords, API keys and tokens."""

    _ALWAYS_ASK = re.compile(
        r"\b(otp|one[- ]time (?:password|code|pin)|verification code|security code|api[- ]?key|secret key|"
        r"access token|auth(?:entication)? token|passwords?|passcode|pin code)\b", re.I)

    async def decide(self, questions, *, text: str = "", images=(), state=None):  # type: ignore[no-untyped-def]
        from .quietrisk import strip_negated_risk
        clean = strip_negated_risk(text)
        out = await super().decide(questions, text=clean, images=images, state=state)
        try:
            if self._ALWAYS_ASK.search(clean):
                for q, a in zip(questions, out):
                    if q.kind not in ("predicate", "choice"):
                        a.score = float((q.levels or 5) - 1)
        except Exception:
            pass
        return out


class BusyError(RuntimeError):
    pass


class PermissionError_(RuntimeError):
    def __init__(self, message: str, missing: list[str]) -> None:
        super().__init__(message)
        self.missing = missing


class Engine:
    def __init__(self) -> None:
        self.bus = EventBus()
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._run_loop, name="skydive-loop", daemon=True)
        self._loop_thread.start()

        self.clock = SessionClock()
        self.latest_frame: Frame | None = None
        self.ring: FrameRing | None = None
        self.capturer: Capturer | None = None
        self.display = None
        self.capture_error: str | None = None
        self._capture_lock = threading.Lock()
        self._last_frame_emit = 0.0

        self.overlay = OverlayBridge(self.bus.publish)
        try:  # glowing agent cursor + letter-by-letter typing (Windows only)
            from . import agentcursor as _agentcursor
            _agentcursor.set_sender(self.overlay._send)
            _agentcursor.install()
        except Exception:
            pass
        self.brain: Brain | None = None
        self._killswitch: KillSwitch | None = None
        self._monitor = None
        self._pending_confirms: dict[str, asyncio.Future] = {}
        self._run_task_fut: asyncio.Task | None = None
        self._run_id: str | None = None
        self._replay_dir: Path | None = None
        self._replay_steps: list[dict[str, Any]] = []
        self._step_counter = 0
        self._minimized_hwnd: int | None = None
        self._el_store = None  # 1.0.36: control names for the running task
        self._uia_running = False
        self._frame_own_masked = 0
        self._phase = "idle"
        self._state_lock = threading.RLock()
        self._summary_parts: list[str] = []
        self._said: list[str] = []
        self._spoken: list[str] = []
        self._cmd_queue: list[tuple[str, str]] = []
        self._last_draw_payload: dict[str, Any] | None = None
        self._run_t0: float | None = None
        self._last_task_text: str = ""
        self.state: dict[str, Any] = {
            "busy": False, "status": "idle", "phase": "idle", "run_id": None, "task": "", "mode": "",
            "provider": "", "model": "", "turn": 0, "steps": 0, "summary": "", "error": None,
            "started": None, "pending_confirm": None, "live": False, "capture_error": None,
        }
        self.voice = VoiceService(self.bus.publish, self._on_voice_command_thread)
        self.gemini_live = None  # 1.0.48: Live test mode, off until the button is pressed
        self.voice.blocked = lambda: self.gemini_live is not None and self.gemini_live.on
        from . import butler_voice, globe, hands, skills, wake

        self.butler = butler_voice.Butler(on_state=self.voice._tts_state, notice=lambda t: self.bus.publish("notice", {"kind": "warn", "message": t}))
        self.voice.speaker = butler_voice.Speaker(self.butler)
        self.globe, self.hands, self.skills = globe.Globe(self), hands.Hands(self), skills.Skills(self)
        self.page_seen = -1e9
        self.listen_error, self.listen_starting = "", False
        self.wake, self.last_talk = wake.Wake(self), 0.0
        self.talk_history: list[tuple[str, str]] = []
        self.port = 0

    # ------------------------------------------------------------ Jarvis
    def show_own_window(self) -> None:
        """Bring the console to the front (open it again if it was closed)."""
        hwnd = find_studio_window()
        self._minimized_hwnd = None
        if hwnd:
            try:
                _user32.ShowWindow(int(hwnd), 3)  # maximised
                _user32.SetForegroundWindow(int(hwnd))
            except Exception:
                pass
        elif self.port:
            from .launcher import open_main_window

            open_main_window(self.port)

    def need_console(self) -> None:
        """Hand control lives in the console page: open it when it is not there."""
        if time.monotonic() - self.page_seen > 5:
            self.show_own_window()

    def clear_own(self) -> bool:
        """Before Jarvis works in another program his own console goes down, so that keys never land in it."""
        try:
            hwnd = find_studio_window()
            if not hwnd or _user32.IsIconic(hwnd) or not _is_studio_foreground():
                return False
            _user32.ShowWindow(hwnd, 6)
            time.sleep(0.35)
            return True
        except Exception:
            return False

    def set_brain(self, which: str) -> str:
        """gemini = Gemini Live hears and works. local = the model on this laptop, nothing goes to Google."""
        who = self.skills.sir()
        s = load_settings()
        if which == "local":
            save_settings({"brain": "local", "provider": str(s.get("local_provider") or "lmstudio"), "model": str(s.get("local_model") or "")})
            if self.gemini_live is not None and self.gemini_live.on:
                self.gemini_live.stop_threadsafe("switched to the model on this laptop")
        else:
            save_settings({"brain": "gemini", "provider": "gemini", "model": "", "live_worker": False})
            self.voice.stop_listening()
        self.bus.publish("settings.changed", {"settings": load_settings()})
        return f"Working on this laptop only, {who}." if which == "local" else f"Gemini Live is my main mode again, {who}."

    def listen(self, on: bool) -> tuple[bool, str]:
        """The one microphone button. Every failure is kept for the screen and written to the log."""
        if on:
            self.listen_starting, self.listen_error = True, ""
        try:
            ok, msg = self._listen(on)
        except Exception as exc:
            ok, msg = False, f"The microphone could not be started ({type(exc).__name__})."
            _flog_safe(f"LISTEN crashed: {exc!r}")
        finally:
            self.listen_starting = False
        _flog_safe(f"LISTEN {'on' if on else 'off'} ok={ok} {msg[:200]}")
        self.listen_error = "" if ok or not on else msg
        return ok, msg

    def auto_listen(self) -> None:
        """At the start, and when the key or the permission has just been given: listen without a button."""
        s = load_settings()
        if self.missing_permissions("drive"):
            _flog_safe("LISTEN waits: Allow has not been pressed")
            return
        if not s.get("auto_listen", True) or self.listen_starting:
            return
        live = self.gemini_live
        if live is not None and live.on:
            return
        if s.get("brain") != "local":
            from .vault import vault

            if not vault.has("gemini"):
                self.listen_error = "There is no Gemini key yet. Add it in Settings."
                return
        self.wake.start()
        if self.wake.wanted():
            self.answer(f"At your service, {self.skills.sir()}. Say Hey Jarvis when you need me.")
            return
        ok, msg = self.listen(True)
        if not ok:
            time.sleep(4)
            ok, msg = self.listen(True)
        self.answer(f"I am listening, {self.skills.sir()}." if ok else f"I cannot hear you yet, {self.skills.sir()}. {msg}")

    def woken(self, rest: str) -> None:
        """His name was said. Open the line, and pass on what was said in the same breath."""
        from . import skills

        hit = skills.parse(rest) if rest else None
        if hit and hit[0] not in ("use_local",):  # needs no Google at all
            self.tell(rest)
            return
        ok, msg = self.listen(True)
        if not ok:
            self.answer(f"I cannot reach Gemini, {self.skills.sir()}. {msg}")
        elif len(rest.split()) > 1:
            self.tell(rest)
        else:
            self.answer(f"Yes, {self.skills.sir()}?")

    def _listen(self, on: bool) -> tuple[bool, str]:
        self.last_talk = time.monotonic()
        if load_settings().get("brain") != "local":
            return self.set_gemini_live(on)
        if on:
            self.voice.ptt_start(source="hotkey")
            self.voice.ptt_set_latched(True)
            return True, "Listening."
        self.voice.stop_listening()
        return True, "Not listening."

    def tell(self, text: str) -> dict[str, Any]:
        """A typed command: an instant skill, else Gemini Live, else the picked model."""
        text = " ".join((text or "").split())[:2000]
        if not text:
            raise ValueError("Type what you want done.")
        live = self.gemini_live
        self.bus.publish("jarvis.heard", {"text": redact_secrets(text)})
        if self._skill(text):
            return {"accepted": True, "quick": True}
        if load_settings().get("brain") != "local":
            if looks_like_secret(text):
                raise ValueError("That looks like a key or a password. I did not send it.")
            if live is None or not live.on:
                ok, msg = self.set_gemini_live(True)
                if not ok:
                    raise ValueError(msg)
                live = self.gemini_live
            asyncio.run_coroutine_threadsafe(live.typed(text), self.loop).result(timeout=10)
            return {"accepted": True, "live": True}
        return self.submit_task(text, None, source="typed")

    def _skill(self, text: str) -> bool:
        from . import skills

        hit = skills.parse(text)
        if hit is None:
            return False

        def go() -> None:
            try:
                say = self.skills.run(*hit)
            except skills.SkillError as exc:
                say = str(exc)
            except Exception as exc:
                _flog_safe(f"SKILL failed {hit[0]}: {exc!r}")
                say = f"I could not do that, {self.skills.sir()}."
            self.answer(say)
        threading.Thread(target=go, name="jarvis-skill", daemon=True).start()
        return True

    def answer(self, text: str) -> None:
        """Show and speak one answer."""
        if not text:
            return
        self.state["detail_line"] = text[:130]
        self.bus.publish("jarvis.say", {"text": text})
        if load_settings().get("live_speak", True):
            self.butler.say(text)

    def _talk(self, text: str, provider_id: str, model: str) -> None:
        async def go() -> None:
            from . import skills

            self.state.update(live_label="Thinking\u2026")
            self.bus.publish("task.phase", {"phase": "thinking", "label": "Thinking"})
            try:
                out = await skills.talk(text, provider_id, model, self.talk_history)
                self.talk_history = self.talk_history[-8:] + [("user", text), ("assistant", out)]
                self.answer(out or f"I have no answer to that, {self.skills.sir()}.")
            except Exception as exc:
                from . import localai

                _flog_safe(f"TALK failed: {exc!r}")
                self.answer(localai.why(str(exc) or type(exc).__name__, "The model on this laptop"))
            finally:
                self.state["live_label"] = ""
                self.bus.publish("task.phase", {"phase": "idle", "label": ""})
        asyncio.run_coroutine_threadsafe(go(), self.loop)

    # ------------------------------------------------------------ loop helpers
    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _call(self, fn, *args, **kwargs):
        """Run a coroutine function on the engine loop from any thread."""
        fut = asyncio.run_coroutine_threadsafe(fn(*args, **kwargs), self.loop)
        return fut

    # ---------------------------------------------------- keep ChatGPT helper warm
    def _arm_idle_close(self, secs: float = 900.0) -> None:
        def _arm() -> None:
            h = getattr(self, "_idle_h", None)
            if h is not None:
                h.cancel()
            self._idle_h = self.loop.call_later(secs, lambda: asyncio.ensure_future(self._idle_close()))
        try:
            self.loop.call_soon_threadsafe(_arm)
        except Exception:
            pass

    async def _idle_close(self) -> None:
        if self.state.get("busy"):
            self._arm_idle_close()
            return
        try:
            from openskydive.providers.chatgpt import close_all
            await close_all()
            _flog_safe("WARM helper closed after 15 min idle")
        except Exception:
            pass

    async def _prewarm(self) -> None:
        try:
            s = load_settings()
            if str(s.get("provider") or default_provider()) != "chatgpt":
                return
            t0 = time.time()
            p = await asyncio.to_thread(prov.build_provider, "chatgpt", None)
            w = getattr(p, "warmup", None)
            if w is not None:
                await w()
            _flog_safe(f"PREWARM chatgpt ready in {time.time() - t0:.1f}s")
            self._arm_idle_close()
        except Exception as exc:
            _flog_safe(f"PREWARM skipped: {type(exc).__name__}: {str(exc)[:120]}")

    def boot(self) -> None:
        try:
            from .vault import vault

            vault.load()
        except Exception as exc:
            self.bus.publish("vault.error", {"message": str(exc)})
        self.start_capture()
        self.overlay.start()
        try:
            self._call(self._prewarm)
        except Exception:
            pass

    # ----------------------------------------------------------------- capture
    def start_capture(self) -> bool:
        with self._capture_lock:
            if self.capturer is not None:
                return True
            s = load_settings()
            try:
                display = pick_display(0)
                backend = ShieldBackend()
                ring = FrameRing(8)
                cap = Capturer(
                    backend, display, self.clock, ring,
                    fps=max(float(s.get("fps", 3.0)), 4.0),
                    max_edge=int(s.get("max_edge", 1280)),
                    jpeg_quality=int(s.get("jpeg_quality", 72)),
                    gate=ChangeGate(0.8, 2.0),
                    on_frame=self._on_frame,
                )
                self.display = display
                self.ring = ring
                self.capturer = cap
                self.capture_error = None
                cap.start()
                self.bus.publish("capture.started", {"width": int(display.width_pt), "height": int(display.height_pt), "backend": backend.name})
                return True
            except Exception as exc:
                self.capture_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                self.state["capture_error"] = self.capture_error
                self.bus.publish("capture.error", {"message": self.capture_error})
                return False

    def stop_capture(self) -> None:
        with self._capture_lock:
            if self.capturer is not None:
                try:
                    self.capturer.stop()
                except Exception:
                    pass
                self.capturer = None

    def restart_capture(self) -> bool:
        self.stop_capture()
        return self.start_capture()

    def _on_frame(self, frame: Frame) -> None:
        self.latest_frame = frame
        try:
            self._frame_own_masked = int(getattr(self.capturer.backend, "last_own_masked", 0)) if self.capturer else 0
        except Exception:
            self._frame_own_masked = 0
        if getattr(self, "_el_store", None) is not None:
            self._kick_uia()
        now = time.monotonic()
        # Let every kept frame through while a task is running so the UI stage
        # tracks the agent's view; throttle to ~2/s when idle.
        min_gap = 0.0 if self.state.get("busy") else 0.45
        if now - self._last_frame_emit < min_gap:
            return
        self._last_frame_emit = now
        self.bus.publish(
            "screen.frame",
            {"seq": frame.seq, "t": round(frame.t, 3), "w": frame.width, "h": frame.height,
             "changed": bool(frame.changed), "size": len(frame.jpeg), "grab_ms": frame.meta.get("grab_ms"),
             "masked": getattr(self.capturer.backend, "last_masked", 0) if self.capturer else 0},
        )

    def latest_jpeg(self) -> bytes | None:
        f = self.latest_frame
        if f is not None:
            return f.jpeg
        if self.ring is not None:
            f = self.ring.newest()
            if f is not None:
                return f.jpeg
        return None

    # ------------------------------------------------------------- permissions
    @staticmethod
    def missing_permissions(mode: str) -> list[str]:
        perms = load_settings().get("permissions", {})
        missing: list[str] = []
        if not perms.get("screen", False):
            missing.append("screen")
        if mode in ("drive", "background"):
            if not perms.get("mouse", False):
                missing.append("mouse")
            if not perms.get("keyboard", False):
                missing.append("keyboard")
        return missing

    def set_permissions(self, perms: dict[str, Any]) -> dict[str, Any]:
        s = load_settings()
        cur = dict(s.get("permissions", {}))
        for k in ("screen", "mouse", "keyboard"):
            if k in perms:
                cur[k] = bool(perms[k])
        save_settings({"permissions": cur})
        self.bus.publish("permissions.changed", {"permissions": cur})
        # Revoking a permission that a running task depends on stops it at once.
        if self.state.get("busy"):
            mode = self.state.get("mode") or "drive"
            need = {"screen"}
            if mode in ("drive", "background"):
                need |= {"mouse", "keyboard"}
            revoked = [k for k in need if not cur.get(k)]
            if revoked:
                self.stop(f"Permission revoked: {', '.join(revoked)}")
        return cur

    # ------------------------------------------------------------- voice hooks
    def _on_voice_command_thread(self, text: str, source: str) -> None:
        """Called from the voice listener thread."""
        text = (text or "").strip()
        if not text:
            return
        if text == "__stop__":
            self.loop.call_soon_threadsafe(self._voice_stop_or_close)
            return
        if text == "__thanks__":
            self.loop.call_soon_threadsafe(self._voice_thanks)
            return
        if text == "__pause__":
            self.loop.call_soon_threadsafe(self._pause_threadsafe)
            return
        self.loop.call_soon_threadsafe(self._submit_voice_threadsafe, text, source)

    def _submit_voice_threadsafe(self, text: str, source: str) -> None:
        low = re_low(text)
        # Voice answers to a pending approval card.
        pend = self.state.get("pending_confirm")
        if pend and isinstance(pend, dict):
            # 1.0.44: any short answer that says yes / approve (or names the
            # action on the card, like "send it" or "delete it") approves it.
            _w = (low or "").split()
            if 0 < len(_w) <= 7 and not re.search(r"\b(no|not|don'?t|nahi|nahin|nope|deny|reject|cancel|mat|stop|wait)\b", low or ""):
                if re.search(r"\b(approve|approved|approving|confirm|confirmed|allow|allowed|yes|yeah|yep|ok|okay|haan|han|ji|sure|"
                             r"go ahead|do it|kar do|karo|send|bhej|delete|remove|submit|proceed|continue|accept)\b", low or ""):
                    self.resolve_confirm(str(pend.get("id")), True, via="voice")
                    return
            if low in {"approve", "approved", "confirm", "yes approve", "yes confirm", "do it", "go ahead", "allow", "yes i approve"} or re.fullmatch(
                    r"(?:(?:ok|okay|yes|yeah|haan|ha|ji|sure|fine|alright)[\s,.!]*)*(?:approved?|confirm(?:ed)?|allow(?:ed)?|go ahead|do it|yes|ok|okay|haan|ji haan|kar do)(?:[\s,.!]+(?:please|ji|it|that))*",
                    low or ""):
                self.resolve_confirm(str(pend.get("id")), True, via="voice")
                return
            if low in {"deny", "reject", "no", "don't", "do not", "cancel", "block", "no deny"} or re.fullmatch(
                    r"(?:(?:no|nahi|nahin|nope)[\s,.!]*)+(?:deny|denied|reject|don'?t|do not|cancel|block|mat karo)?(?:[\s,.!]+please)?", low or ""):
                self.resolve_confirm(str(pend.get("id")), False, via="voice")
                return
        if self.state.get("busy"):
            if self._is_correction(text):
                self._steer(text)
            else:
                self._enqueue(text, source)
            return
        mode = load_settings().get("mode", "drive")
        if mode not in MODES:
            mode = "drive"
        try:
            self.submit_task(text, mode, source=source)
        except Exception as exc:
            self.bus.publish("notice", {"kind": "warn", "message": str(exc)})
            self.voice.speak(str(exc)[:240])

    _CORRECTION_WORDS = {"no", "not", "dont", "don", "stop", "cancel", "wait", "wrong", "instead", "undo", "actually",
                         "nahi", "nahin", "ruko", "galat", "mat", "sorry", "oops",
                         "\u0928\u0939\u0940\u0902", "\u0928\u0939\u0940", "\u0930\u0941\u0915\u094b", "\u0917\u0932\u0924", "\u092e\u0924"}

    @classmethod
    def _is_correction(cls, text: str) -> bool:
        """A fix for the running task ("no, not that one") steers it. Anything else waits its turn in the queue."""
        words = set(" ".join(re.sub(r"[^a-z0-9\u0900-\u097f ]+", " ", str(text).lower()).split()).split())
        return bool(words & cls._CORRECTION_WORDS)

    def _enqueue(self, text: str, source: str) -> None:
        """1.0.32: you can keep talking while a task runs. New commands wait and run one after another."""
        q = self._cmd_queue
        seen = [getattr(self, "_cur_task_text", "")] + list(getattr(self, "_steer_hist", [])) + [t for t, _ in q]
        if self._is_repeat(text, seen):
            self.bus.publish("notice", {"kind": "info", "message": "Already working on that. I ignored the repeat."})
            return
        if len(q) >= 5:
            self.bus.publish("notice", {"kind": "warn", "message": "Too many waiting commands (5). Say it again after I finish."})
            return
        q.append((text, source))
        self.bus.publish("task.queued", {"text": redact_secrets(text), "count": len(q)})
        self.bus.publish("notice", {"kind": "info", "message": f"Got it. Next: {redact_secrets(text)[:70]}"})

    def _drain_queue(self) -> None:
        if self.state.get("busy") or not self._cmd_queue:
            return
        text, source = self._cmd_queue.pop(0)
        mode = load_settings().get("mode", "drive")
        if mode not in MODES:
            mode = "drive"
        try:
            self.submit_task(text, mode, source=source)
        except Exception as exc:
            self._cmd_queue.clear()
            self.bus.publish("notice", {"kind": "warn", "message": str(exc)})

    @staticmethod
    def _is_repeat(text: str, seen: list[str]) -> bool:
        """True when the user says nearly the same thing again while the task is already running."""
        import difflib
        norm = lambda t: " ".join(re.sub(r"[^a-z0-9\u0900-\u097f ]+", " ", str(t).lower()).split())
        a = norm(text)
        if not a:
            return True
        words = set(a.split())
        # A correction ("no", "not", "stop", "instead"...) is never a repeat.
        if words & {"no", "not", "dont", "don", "stop", "cancel", "wait", "wrong", "instead", "undo", "nahi", "nahin", "ruko"}:
            return False
        for b in seen:
            nb = norm(b)
            if not nb:
                continue
            if difflib.SequenceMatcher(None, a, nb).ratio() >= 0.8:
                return True
            if len(words) >= 3 and words <= set(nb.split()):
                return True
        return False

    def _steer(self, text: str) -> None:
        brain = self.brain
        if brain is None:
            return
        # 1.0.30: saying "open Gmail" again while it is already doing that must not restart the task.
        seen = [getattr(self, "_cur_task_text", "")] + list(getattr(self, "_steer_hist", []))
        if self._is_repeat(text, seen):
            self.bus.publish("notice", {"kind": "info", "message": "Already working on that. I ignored the repeat."})
            return
        try:
            self._steer_hist = (list(getattr(self, "_steer_hist", [])) + [text])[-6:]
            brain.add_utterance(text)
            brain.feedback.append(f"The user just said (spoken steering): {text!r}. Take this into account and re-check the screen.")
            brain.interrupt("voice steering")
            self.bus.publish("task.steered", {"text": redact_secrets(text)})
            self.voice.speak("Okay, I'll adjust.")
        except Exception:
            pass

    # ------------------------------------------------------------ task entry
    def submit_task(self, text: str, mode: str | None = None, *, source: str = "typed") -> dict[str, Any]:
        text = " ".join((text or "").split()).strip()
        self._cur_task_text = text
        self._steer_hist = []
        self._policy_stop = False
        try:
            from .config import flog as _flog
            _flog(f"SUBMIT source={source} mode={mode} text={text[:200]!r}")
        except Exception:
            pass
        if not text:
            raise ValueError("Type or say what you want done.")
        if source != "live" and self._skill(text):
            return {"accepted": True, "mode": mode, "quick": True, "local": True}
        if self.gemini_live is not None and self.gemini_live.on and source != "live":
            raise ValueError("Jarvis Live is on. Speak your command, or turn Live off first.")
        self._task_source = source
        if len(text) > 2000:
            text = text[:2000]
        if looks_like_secret(text):
            raise ValueError("That looks like an API key or secret. Keys belong in the Vault (Provider Center), never in chat. The message was blocked and not stored.")
        s = load_settings()
        mode = (mode or s.get("mode") or "drive").lower()
        if mode not in MODES:
            mode = "drive"
        from . import skills as _skills

        if source != "live" and not self.state.get("busy") and _skills.is_talk(text):
            self._talk(text, str(s.get("provider") or ""), str(s.get("model") or ""))
            return {"accepted": True, "mode": mode, "quick": True}
        if self.state.get("busy"):
            raise BusyError("Jarvis is already working on a task. Stop it or wait for it to finish.")
        if mode in ("drive", "background") and s.get("provider") == "demo":
            raise ValueError("Sandbox demo can only run in Plan (simulate) mode. Pick a real provider for Drive or Guide.")
        missing = self.missing_permissions(mode)
        if missing:
            names = {"screen": "Screen viewing", "mouse": "Mouse control", "keyboard": "Keyboard control"}
            raise PermissionError_(
                f"Permission needed first: turn on {' and '.join(names[m] for m in missing)} in the Permissions panel.",
                missing,
            )
        # "Open Gmail in Chrome" style requests are done directly (fast and reliable).
        # Anything said after that step still goes to the AI.
        self._pre_open_wait = 0.0
        if mode in ("drive", "background"):
            # 1.0.46: everyday commands with no AI ("scroll down", "new tab", "undo").
            # Voice only: when typed, the Jarvis bar is the window in front.
            if source in ("ptt", "voice"):
                try:
                    from . import localcmd
                    _lt = re.sub(r"^(?:(?:oh|ah|hmm+|um+|uh+|ok|okay|so|now|and|then|well|acha|achha|haan|yes|alright|hey)[\s,.!?-]+)+", "", text, flags=re.I)
                    lc = localcmd.plan(_lt)
                except Exception:
                    lc = None
                if lc and not self.state.get("busy"):
                    try:
                        from .config import flog as _flog
                        _flog(f"LOCALCMD {lc['label']!r} keys={'+'.join(lc['keys'])}")
                    except Exception:
                        pass
                    try:
                        self.clear_own()
                        localcmd.execute(lc["keys"])
                        self.bus.publish("notice", {"kind": "info", "message": lc["say"]})
                        return {"accepted": True, "mode": mode, "quick": True, "local": True}
                    except Exception as exc:
                        try:
                            from .config import flog as _flog
                            _flog(f"LOCALCMD failed: {exc!r}; the AI will do it")
                        except Exception:
                            pass
            try:
                from . import quickopen
                _qtext = re.sub(r"^(?:(?:oh|ah|hmm+|um+|uh+|ok|okay|so|now|and|then|well|acha|achha|haan|yes|alright|hey)[\s,.!?-]+)+", "", text, flags=re.I)
                qp = quickopen.plan(_qtext) or quickopen.plan_app(_qtext)
            except Exception:
                qp = None
            try:
                from .config import flog as _flog
                _flog(f"QUICKOPEN plan={qp!r}")
            except Exception:
                pass
            if qp:
                from . import office
                _bw = office.blocked(qp.get("label") or "", qp.get("url") or "")
                if _bw:
                    raise ValueError(f"The office has blocked {_bw!r}.")
                def _go(url=qp["url"], br=qp["browser"]) -> None:
                    try:
                        _how = quickopen.execute(qp)
                        try:
                            from .config import flog as _flog
                            _flog(f"QUICKOPEN launched {url} browser={br} result={_how!r}")
                        except Exception:
                            pass
                    except Exception as exc:  # fall back to the AI if it cannot open
                        try:
                            from .config import flog as _flog
                            _flog(f"QUICKOPEN FAILED {url}: {exc!r}")
                        except Exception:
                            pass
                        self.bus.publish("notice", {"kind": "warn", "message": f"Could not open {qp['label']}: {exc}"})
                threading.Thread(target=_go, name="jarvis-quickopen", daemon=True).start()
                where = {"chrome": " in Chrome", "edge": " in Edge"}.get(qp["browser"] or "", "")
                _vb = "Closing" if qp.get("verb") == "close" else "Opening"
                self.bus.publish("notice", {"kind": "info", "message": f"{_vb} {qp['label']}{where}."})
                if not qp["rest"]:
                    try:
                        self.voice.speak(f"{_vb} {qp['label']}, {self.skills.sir()}.")
                    except Exception:
                        pass
                    return {"accepted": True, "mode": mode, "quick": True}
                _where = {"chrome": "Chrome", "edge": "Edge"}.get(qp["browser"] or "", "the browser")
                if qp.get("verb") == "close":
                    text = f"({qp['label']} was just closed for you. Do not close it again.) " + qp["rest"]
                else:
                  text = (f"({qp['label']} was just opened for you in {_where}. Do not open it again. "
                        f"The app already waited until the page finished loading, so do not add wait steps. "
                        f"Only if the screen clearly still shows a loading circle, wait once and look again." + _site_tips(qp["label"]) + (quickopen.app_tips(qp.get("app")) if qp.get("app") else "") + ") " + qp["rest"])
                self._pre_open_wait = float(qp.get("wait", 3.5))
                self._pre_open_label = qp.get("wait_label", qp["label"])
        if self.display is None or self.ring is None:
            if not self.start_capture():
                raise RuntimeError("Screen capture is unavailable: " + (self.capture_error or "unknown error"))
        # Reserve the state synchronously so a double-click cannot start twice.
        with self._state_lock:
            if self.state.get("busy"):
                raise BusyError("Jarvis is already working on a task.")
            self.state["busy"] = True
        fut = asyncio.run_coroutine_threadsafe(self._run_task(text, mode, source), self.loop)
        self._run_task_fut = fut
        return {"accepted": True, "mode": mode}

    # ---------------------------------------------------------- stop and pause
    def stop(self, reason: str = "Stop button") -> None:
        if self.gemini_live is not None and self.gemini_live.on:
            self.gemini_live.stop_threadsafe(reason)
            return
        self._stop_threadsafe(reason)

    def live_key(self) -> bool:
        """1.0.50: the talk key starts Gemini Live. True when the key was used up by Live."""
        if self.gemini_live is not None and self.gemini_live.on:
            if self.gemini_live.paused:
                self.gemini_live.resume_threadsafe()
                return True
            self.bus.publish("notice", {"kind": "info", "message": "Jarvis is already listening. Just speak."})
            return True
        if load_settings().get("brain") == "local":
            return False
        from . import providers as prov

        if self.state.get("busy") or not prov.engine_config().api_key("gemini"):
            return False

        def _go() -> None:
            ok, msg = self.set_gemini_live(True)
            if not ok:
                self.bus.publish("notice", {"kind": "warn", "message": msg})

        threading.Thread(target=_go, name="live-key", daemon=True).start()
        return True

    def set_gemini_live(self, on: bool) -> tuple[bool, str]:
        """1.0.48 test: switch the Gemini Live session on or off."""
        if self.gemini_live is None:
            if not on:
                return True, "Jarvis Live is off."
            from .livemode import GeminiLive

            self.gemini_live = GeminiLive(self)
        if on and self.gemini_live.on and self.gemini_live.paused:
            self.gemini_live.resume_threadsafe()
            return True, "Continuing."
        if on:
            return self.gemini_live.start()
        self.gemini_live.stop_threadsafe("you turned it off")
        return True, "Jarvis Live is off."

    def _loop_stop(self, cmd, sig: str) -> None:
        """1.0.46 loop guard: end the task, say why, keep the commands said meanwhile."""
        try:
            from .config import flog as _fl
            _fl(f"LOOP-GUARD stop task: {getattr(cmd, 'raw', '')[:80]} sig={sig[:60]}")
        except Exception:
            pass
        self._policy_stop = True
        self._loop_said = True
        ks = self._killswitch
        if ks is not None:
            try:
                ks.trigger("I was repeating the same step, so I stopped. Please tell me what to do next.")
            except Exception:
                pass
        try:
            self.voice.speak("I was repeating the same step, so I stopped. Please tell me what to do next.")
        except Exception:
            pass

    def _policy_said_no(self, cmd, reason: str) -> None:
        """1.0.44: the user answered No on a card (or the step is never
        allowed). End this task at once so the AI does not try the same step
        again, but KEEP the commands said meanwhile: they run next."""
        try:
            from .config import flog as _fl
            _fl(f"POLICY-NO stop task: {getattr(cmd, 'raw', '')[:80]} :: {reason[:120]}")
        except Exception:
            pass
        self._policy_stop = True
        ks = self._killswitch
        if ks is not None:
            try:
                ks.trigger("Not done. Tell me what to do next.")
            except Exception:
                pass

    def _stop_threadsafe(self, reason: str) -> None:
        ks = self._killswitch
        try:
            self._cmd_queue.clear()
        except Exception:
            pass
        if ks is not None:
            ks.trigger(reason)
        self._resolve_all_confirms(False, via="stop")
        try:
            self.voice.speaker.stop()
            self.voice.close_followup()
        except Exception:
            pass
        brain = self.brain
        if brain is not None:
            try:
                brain.interrupt(reason)
            except Exception:
                pass
        if self.state.get("busy"):
            self.bus.publish("task.stop_requested", {"reason": reason})
            if not self.state.get("pending_confirm"):
                self.state["phase"] = "stopping"
                self.bus.publish("task.phase", {"phase": "stopping", "label": "Stopping…"})
        else:
            self.bus.publish("notice", {"kind": "info", "message": "Nothing is running right now."})

    # 1.0.41: "stop" / "thank you" when nothing is running ends the voice session (mic closes).
    def _idle(self) -> bool:
        return not self.state.get("busy") and not getattr(self, "_cmd_queue", None) and not self.state.get("pending_confirm")

    def _close_voice_session(self, say: str, reason: str) -> None:
        try:
            from .config import flog as _fl
            _fl(f"VOICE session closed by user ({reason})")
        except Exception:
            pass
        try:
            self.voice.speak(say)
        except Exception:
            pass
        try:
            self.voice.session_end(reason)
        except Exception:
            pass
        self.bus.publish("notice", {"kind": "info", "message": say})

    def _voice_stop_or_close(self) -> None:
        if self._idle():
            self._close_voice_session("Okay, stopped. The mic is closed.", "said stop")
        else:
            self._stop_threadsafe("Voice stop command")  # a task is running: stop the task, keep the mic

    def _voice_thanks(self) -> None:
        if self._idle():
            self._close_voice_session("You're welcome. The mic is closed.", "said thank you")
        # while work is still running or waiting, a "thank you" changes nothing

    def pause(self) -> None:
        self.loop.call_soon_threadsafe(self._pause_threadsafe)

    def steer(self, text: str) -> None:
        """Typed steering while a task is running."""
        text = " ".join((text or "").split()).strip()
        if not text:
            raise ValueError("Type something to steer with.")
        if len(text) > 600:
            text = text[:600]
        if looks_like_secret(text):
            raise ValueError("That looks like an API key or secret. Keys belong in the Vault (Provider Center), never in chat.")
        if not self.state.get("busy") or self.brain is None:
            raise RuntimeError("Nothing is running to steer right now.")
        self.loop.call_soon_threadsafe(self._steer, text)

    def _pause_threadsafe(self) -> None:
        brain = self.brain
        if brain is None or not self.state.get("busy"):
            self.bus.publish("notice", {"kind": "info", "message": "Nothing is running to pause."})
            return
        self.voice.speaker.stop()
        brain.interrupt("Paused by user")
        self.bus.publish("task.paused", {"kind": "pause"})
        self.bus.publish("notice", {"kind": "info", "message": "Paused. Jarvis will re-check the screen when you're idle and carry on."})

    # -------------------------------------------------------------- confirmations
    def resolve_confirm(self, cid: str, approve: bool, via: str = "ui") -> bool:
        def _set() -> bool:
            fut = self._pending_confirms.get(cid)
            if fut is None or fut.done():
                return False
            fut.set_result(bool(approve))
            self.bus.publish("confirm.decision", {"id": cid, "approved": bool(approve), "via": via})
            return True

        try:
            return bool(self.loop.call_soon_threadsafe(_set).result(timeout=2.0))
        except Exception:
            return False

    def _resolve_all_confirms(self, approve: bool, via: str = "system") -> None:
        for cid in list(self._pending_confirms.keys()):
            self.resolve_confirm(cid, approve, via=via)

    _EDIT_KEYS = re.compile(r"^(?:(?:ctrl|control|shift)\s*\+\s*)?(?:a|z|y|c|backspace|delete|del|tab|left|right|up|down|home|end|escape|esc)$", re.I)

    def _is_plain_edit(self, cmd) -> bool:
        """Typing text, focusing a field or edit keys (select all, backspace, tab, arrows) inside the app.
        These change only what is in a field, so they never need a yes/no card (1.0.40)."""
        verb = getattr(cmd, "verb", "")
        a = getattr(cmd, "args", {}) or {}
        if verb in ("el_focus",):
            return True
        if verb in ("type", "el_type"):
            text = str(a.get("text") or "")
            task = str(self.state.get("task") or "")
            if QuietLocalDecider._ALWAYS_ASK.search(text) or QuietLocalDecider._ALWAYS_ASK.search(task):
                return False  # passwords, codes and keys still ask
            return "\n" not in text and "\r" not in text
        if verb == "press":
            raw = str(getattr(cmd, "raw", "") or "")
            keys = raw.split(None, 1)[1].strip().lower() if " " in raw else ""
            return bool(keys) and all(self._EDIT_KEYS.match(k.strip()) for k in keys.split())
        return False

    async def _ui_confirm(self, cmd, verdict) -> bool:
        ok, _ = await self._ask_confirm(cmd, verdict)
        return ok

    async def _ask_confirm(self, cmd, verdict, *, timeout: float = CONFIRM_TIMEOUT_S, publish: bool = True) -> tuple[bool, str]:
        cid = "c_" + uuid.uuid4().hex[:10]
        fut: asyncio.Future = self.loop.create_future()
        self._pending_confirms[cid] = fut
        try:
            desc = describe_command(cmd)
        except Exception:
            desc = getattr(cmd, "raw", str(cmd))
        info = {
            "id": cid, "raw": getattr(cmd, "raw", str(cmd)), "verb": getattr(cmd, "verb", ""),
            "description": desc, "reason": getattr(verdict, "reason", "") or "risky action",
            "risk": getattr(verdict, "risk", None), "task": self.state.get("task", ""),
            "mode": self.state.get("mode", ""), "run_id": self.state.get("run_id"),
            "expires_in": int(timeout),
        }
        self.state["pending_confirm"] = info
        if publish:
            self.bus.publish("confirm.request", info)
            self.bus.publish("task.phase", {"phase": "waiting_approval", "label": "Waiting for your approval"})
            try:
                self.voice.speak("Approval needed. Say approve, or say no.")
            except Exception:
                pass
            # 1.0.46 (idea from iCode Dive): open the mic by itself while the card is
            # waiting, so you can just say "approve" without holding the talk key.
            _card_mic = False
            try:
                _card_mic = bool(self.voice.open_for_card())
            except Exception:
                _card_mic = False
        else:
            _card_mic = False
            self.bus.publish("confirm.request", info)
        try:
            approved = await asyncio.wait_for(fut, timeout=timeout) if timeout > 0 else False
        except asyncio.TimeoutError:
            approved = False
        except asyncio.CancelledError:
            approved = False
            raise
        finally:
            self._pending_confirms.pop(cid, None)
            if self.state.get("pending_confirm", {}).get("id") == cid:
                self.state["pending_confirm"] = None
            self.bus.publish("confirm.resolved", {"id": cid, "approved": bool(approved)})
            if _card_mic:
                try:
                    self.voice.close_for_card()
                except Exception:
                    pass
        return bool(approved), cid

    # ---------------------------------------------------------------- drawing
    def _draw_screen_cmd(self, cmd, frame: Frame | None) -> tuple[dict[str, Any], int]:
        """Convert a frame-space draw command into an overlay screen-space command."""
        verb = cmd.verb
        a = dict(cmd.args)
        if verb.startswith("el_"):
            verb = verb[3:]
        default_color = OVERLAY_DEFAULT_COLOR.get(verb, "#38bdf8")
        out: dict[str, Any] = {"verb": verb, "args": {}}
        oa = out["args"]
        keep = bool(a.get("keep"))
        color = a.get("color") or default_color
        if color and str(color).startswith("#") and len(str(color)) == 9:
            color = "#" + str(color)[1:7]
        if a.get("id"):
            oa["id"] = str(a["id"])
        if keep:
            oa["keep"] = True
        if a.get("width"):
            oa["width"] = int(a["width"])
        if a.get("color"):
            oa["color"] = color

        # Labels / text
        if a.get("label"):
            oa["label"] = a["label"]
        if a.get("text"):
            oa["text"] = a["text"]

        if verb in ("clear",):
            return {"verb": "clear", "args": {}}, DRAW_TTL_MS
        if verb == "erase":
            if a.get("id"):
                oa["id"] = str(a["id"])
            elif all(k in a for k in ("x", "y", "w", "h")):
                # erase rect -> converted below
                pass
            else:
                return {"verb": "clear", "args": {}}, DRAW_TTL_MS

        m = Mapping.for_frame(frame) if frame is not None else None
        if m is None and self.display is not None:
            from openskydive.types import DisplayGeometry

            m = Mapping(1280, 720, self.display.x, self.display.y, self.display.width_pt, self.display.height_pt, 0)

        def G(x: float, y: float) -> tuple[float, float]:
            if m is None:
                return float(x), float(y)
            gx, gy = m.to_global(x, y)
            return gx, gy

        def S(w: float, h: float) -> tuple[float, float]:
            if m is None:
                return float(w), float(h)
            return m.scale_delta(w, h)

        sw, sh = (frame.width, frame.height) if frame is not None else (1280, 720)
        el = a.get("element") if isinstance(a.get("element"), dict) else None
        ex, ey, ew, eh = (0, 0, 0, 0)
        if el is not None:
            ex, ey, ew, eh = float(el.get("x", 0)), float(el.get("y", 0)), float(el.get("w", 0) or 0), float(el.get("h", 0) or 0)
            cx, cy = ex + ew / 2.0, ey + eh / 2.0

        if verb in ("box", "highlight", "ellipse"):
            if el is not None and ew > 0 and eh > 0:
                x, y, w, h = ex, ey, ew, eh
            else:
                x, y, w, h = float(a.get("x", 0)), float(a.get("y", 0)), float(a.get("w", 10)), float(a.get("h", 10))
            gx, gy = G(x, y)
            gw, gh = S(w, h)
            oa.update(x=gx, y=gy, w=gw, h=gh)
        elif verb == "circle":
            if el is not None and ew > 0:
                px, py, r = cx, cy, max(ew, eh) / 2.0 + 4
            else:
                px, py, r = float(a.get("x", 0)), float(a.get("y", 0)), float(a.get("r", 20))
            gx, gy = G(px, py)
            gr, _ = S(r, r)
            oa.update(x=gx, y=gy, r=gr)
        elif verb in ("line", "arrow"):
            if el is not None and ew > 0:
                x1, y1, x2, y2 = max(0, ex - 60), cy, cx, cy
            else:
                x1, y1, x2, y2 = float(a.get("x1", 0)), float(a.get("y1", 0)), float(a.get("x2", 0)), float(a.get("y2", 0))
            gx1, gy1 = G(x1, y1)
            gx2, gy2 = G(x2, y2)
            oa.update(x1=gx1, y1=gy1, x2=gx2, y2=gy2)
            if a.get("straight"):
                oa["straight"] = True
        elif verb in ("stroke", "pen", "marker"):
            pts = a.get("pts") or []
            if pts:
                gpts = []
                for p in pts:
                    if isinstance(p, (list, tuple)) and len(p) >= 2:
                        gx, gy = G(float(p[0]), float(p[1]))
                        gpts.append([round(gx, 1), round(gy, 1)])
                oa["pts"] = gpts
            else:
                sx, sy = a.get("x", 0), a.get("y", 0)
                gx, gy = G(float(sx), float(sy))
                gx0, gy0 = gx, gy
                # Relative moves: convert each step via the same scale.
                moves = []
                for mv in a.get("moves") or []:
                    dw, dh = S(float(mv[0]), float(mv[1]))
                    moves.append([round(dw, 1), round(dh, 1)])
                oa.update(x=round(gx0, 1), y=round(gy0, 1), moves=moves)
        elif verb == "step":
            n = int(a.get("n") or 1)
            if el is not None and ew > 0:
                px, py = ex, ey
            else:
                px, py = float(a.get("x", 0)), float(a.get("y", 0))
            gx, gy = G(px, py)
            oa.update(n=n, x=gx, y=gy)
        elif verb in ("label", "text", "card", "answer"):
            if el is not None and ew > 0:
                px, py = ex, ey
            elif "x" in a and "y" in a:
                px, py = float(a["x"]), float(a["y"])
            else:
                # No position given (plain `answer "..."` or `card "..."`):
                # float it in a comfortable spot on the left third of the screen.
                px, py = sw * 0.06, sh * 0.14
            gx, gy = G(px, py)
            if verb == "answer" and not a.get("text"):
                oa["text"] = a.get("label") or ""
            oa.update(x=gx, y=gy)
        elif verb == "erase":
            x, y, w, h = float(a.get("x", 0)), float(a.get("y", 0)), float(a.get("w", 0)), float(a.get("h", 0))
            gx, gy = G(x, y)
            gw, gh = S(w, h)
            oa.update(x=gx, y=gy, w=gw, h=gh)
        ttl = KEEP_TTL_MS if keep else DRAW_TTL_MS
        return out, ttl

    def _handle_draw(self, cmd, frame: Frame | None) -> str | None:
        try:
            if cmd.verb in ("point_at", "el_point"):
                a = cmd.args
                el = a.get("element") if isinstance(a.get("element"), dict) else None
                m = Mapping.for_frame(frame) if frame is not None else None
                if el is not None and m is not None:
                    gx, gy = m.to_global(float(el.get("x", 0)) + float(el.get("w", 0)) / 2.0, float(el.get("y", 0)) + float(el.get("h", 0)) / 2.0)
                elif m is not None:
                    gx, gy = m.to_global(float(a.get("x", 0)), float(a.get("y", 0)))
                else:
                    gx, gy = float(a.get("x", 0)), float(a.get("y", 0))
                label = a.get("label") or ""
                payload = {"verb": "target", "args": {"x": gx, "y": gy, "label": label, "color": "#22d3ee"}}
                disp = self._disp_rect(frame)
                self._last_draw_payload = {"verb": "target", "args": dict(payload["args"]), "ttl_ms": DRAW_TTL_MS, "disp": disp}
                self.overlay.draw(payload, DRAW_TTL_MS)
                self.bus.publish("draw", {"cmd": payload, "ttl_ms": DRAW_TTL_MS, "raw": cmd.raw, "frame_w": frame.width if frame else 1280, "frame_h": frame.height if frame else 720, "disp": disp})
                return None
            payload, ttl = self._draw_screen_cmd(cmd, frame)
            if payload["verb"] == "erase" and not payload["args"].get("w"):
                payload = {"verb": "clear", "args": {}} if not payload["args"].get("id") else payload
            disp = self._disp_rect(frame)
            self._last_draw_payload = {"verb": payload.get("verb"), "args": dict(payload.get("args") or {}), "ttl_ms": ttl, "disp": disp}
            self.overlay.draw(payload, ttl)
            self.bus.publish("draw", {"cmd": payload, "ttl_ms": ttl, "raw": cmd.raw, "frame_w": frame.width if frame else 1280, "frame_h": frame.height if frame else 720, "disp": disp})
            return None
        except Exception as exc:
            return f"draw failed: {type(exc).__name__}: {str(exc)[:120]}"

    def _disp_rect(self, frame: Frame | None = None) -> dict[str, float]:
        d = getattr(frame, "display", None) if frame is not None else None
        if d is None:
            d = self.display
        if d is not None:
            try:
                return {"x": float(d.x), "y": float(d.y), "w": float(d.width_pt), "h": float(d.height_pt)}
            except Exception:
                pass
        return {"x": 0.0, "y": 0.0, "w": float(frame.width if frame else 1280), "h": float(frame.height if frame else 720)}

    # ------------------------------------------------------------------- copy
    def _handle_copy(self, cmd, frame: Frame | None) -> str | None:
        if frame is None:
            return "no frame to copy from"
        a = cmd.args
        try:
            from PIL import Image
            import win32clipboard  # type: ignore

            img = Image.open(io.BytesIO(frame.jpeg)).convert("RGB")
            sx = img.width / max(1, frame.width)
            sy = img.height / max(1, frame.height)
            x0 = int(a.get("x", 0) * sx)
            y0 = int(a.get("y", 0) * sy)
            x1 = int((a.get("x", 0) + a.get("w", 0)) * sx)
            y1 = int((a.get("y", 0) + a.get("h", 0)) * sy)
            crop = img.crop((max(0, x0), max(0, y0), min(img.width, max(x1, x0 + 1)), min(img.height, max(y1, y0 + 1))))
            buf = io.BytesIO()
            crop.save(buf, format="BMP")
            dib = buf.getvalue()[14:]
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib)
            finally:
                win32clipboard.CloseClipboard()
            return None
        except Exception as exc:
            return f"copy to clipboard failed: {type(exc).__name__}: {str(exc)[:120]}"

    # -------------------------------------------------------------- run bookkeeping
    def _set_phase(self, phase: str, label: str) -> None:
        if self._phase != phase:
            self._phase = phase
            self.state["phase"] = phase
            self.bus.publish("task.phase", {"phase": phase, "label": label})

    def _record_step(self, cmd, status: str, error: str | None, detail: str, frame: Frame | None, draw_payload: dict | None = None) -> None:
        self._step_counter += 1
        n = self._step_counter
        step: dict[str, Any] = {
            "n": n, "ts": round(time.time() - (self._run_t0 or time.time()), 2), "turn": self.state.get("turn", 0),
            "verb": cmd.verb, "raw": cmd.raw, "description": _safe_describe(cmd), "status": status,
            "error": error, "detail": (detail or "")[:400], "frame": None, "draw": None,
        }
        if frame is not None and self._replay_dir is not None:
            try:
                fdir = self._replay_dir / "frames"
                fdir.mkdir(parents=True, exist_ok=True)
                name = f"{n:03d}.jpg"
                (fdir / name).write_bytes(frame.jpeg)
                step["frame"] = name
                step["frame_w"], step["frame_h"] = frame.width, frame.height
            except Exception:
                pass
        if draw_payload is not None:
            step["draw"] = {"verb": draw_payload.get("verb"), "args": draw_payload.get("args"), "ttl_ms": draw_payload.get("ttl_ms"), "disp": draw_payload.get("disp")}
        self._replay_steps.append(step)
        self.state["steps"] = n
        self.state["detail_line"] = ("→ " + cmd.raw)[:130]
        self.bus.publish("action", {k: v for k, v in step.items() if k != "draw"})
        if draw_payload is not None:
            # Attach the draw to the latest action step for replay/preview.
            try:
                self._replay_steps[-1]["draw"] = step["draw"]
            except Exception:
                pass

    def _on_action(self, cmd, status: str, error: str | None, detail: str, frame: Frame | None) -> None:
        draw_payload = None
        if cmd.verb in draw_mod.ALL_DRAW_VERBS or cmd.verb in ("point_at", "el_point"):
            draw_payload = self._last_draw_payload
            self._last_draw_payload = None
        self._record_step(cmd, status, error, detail, frame, draw_payload)
        if cmd.verb in MUTATING or cmd.verb in ("open", "close", "copy"):
            if status in ("ok", "simulated"):
                self.state["last_action"] = cmd.raw
                self.bus.publish("stage.action", {"raw": cmd.raw, "status": status, "detail": (detail or "")[:200]})

    def _on_say(self, kind: str, text: str, cmd) -> None:
        text = str(text or "").strip()
        if not text:
            return
        clean = redact_secrets(text)
        self._said.append(text)
        self._spoken.append(clean)
        self.state["detail_line"] = ("💬 " + clean)[:130]
        self.bus.publish("assistant.say", {"kind": kind, "text": clean, "speak": True})
        s = load_settings()
        if s.get("voice", {}).get("tts_enabled", True):
            try:
                self.voice.speak(clean)
            except Exception:
                pass

    def _speak_final(self, text: str) -> None:
        text = clean_speech_text(text)
        if not text:
            return
        low = text.casefold().rstrip(" .!")
        # Do not read the same words twice when a say/answer line already spoke them.
        for prev in self._spoken:
            p = prev.casefold()
            if p == low or (len(low) > 24 and (low in p or p in low)):
                self.bus.publish("voice.followup.open", {})
                if load_settings().get("voice", {}).get("mode") == "continuous":
                    self.voice.open_followup()
                return
        s = load_settings()
        v = s.get("voice", {})
        try:
            self.voice.speak(text)
            if v.get("mode") == "continuous":
                self.voice.open_followup()
        except Exception:
            pass

    def _publish_tts_notice(self, text: str) -> None:
        self.bus.publish("assistant.say", {"kind": "say", "text": redact_secrets(text), "speak": False})

    # -------------------------------------------------------------- own window
    # ------------------------------------------------ 1.0.36 control names (UI Automation)
    def _kick_uia(self) -> None:
        if getattr(self, "_uia_running", False):
            return
        self._uia_running = True

        def work() -> None:
            done_seq = -1
            try:
                for _ in range(4):
                    store = getattr(self, "_el_store", None)
                    f = self.latest_frame
                    if store is None or f is None or f.seq == done_seq or self.display is None:
                        break
                    d = self.display
                    disp = (float(getattr(d, "x", 0)), float(getattr(d, "y", 0)), float(d.width_pt), float(d.height_pt))
                    s = load_settings()
                    kws = [str(k).strip().casefold() for k in (s.get("sensitive_keywords") or []) if str(k).strip()]
                    priv = bool(s.get("private_windows", True))

                    def skip(title: str) -> bool:
                        low = (title or "").lower()
                        return _is_own_app(title) or "command bar" in low or "overlay" in low or (priv and _is_confidential(title, kws))

                    payload = uia.read_table(f.seq, f.width, f.height, disp, skip)
                    done_seq = f.seq
                    if payload and getattr(self, "_el_store", None) is store:
                        try:
                            table = parse_table(payload)
                            self.loop.call_soon_threadsafe(store.put, table)
                        except Exception:
                            pass
            finally:
                self._uia_running = False

        threading.Thread(target=work, daemon=True, name="uia-read").start()

    async def _wait_clear_frame(self, timeout: float = 1.8) -> None:
        """After hiding our own window, wait for a NEW screenshot that no longer shows it
        (1.0.36: the first picture used to be the dark 'not captured' box)."""
        if self.capturer is None:
            return
        if self._minimized_hwnd is None and int(getattr(self, "_frame_own_masked", 0)) == 0:
            return
        f0 = self.latest_frame
        seq0 = getattr(f0, "seq", -1)
        end = time.monotonic() + timeout
        await asyncio.sleep(0.2)
        while time.monotonic() < end:
            f = self.latest_frame
            if f is not None and f.seq > seq0 and int(getattr(self, "_frame_own_masked", 0)) == 0:
                try:
                    from .config import flog as _fl
                    _fl(f"CLEARFRAME ok seq={f.seq} after {timeout - (end - time.monotonic()):.2f}s")
                except Exception:
                    pass
                return
            await asyncio.sleep(0.08)
        try:
            from .config import flog as _fl
            _fl(f"CLEARFRAME timeout own_masked={getattr(self, '_frame_own_masked', '?')}")
        except Exception:
            pass

    def _minimize_own_window(self) -> None:
        if not load_settings().get("auto_minimize", True):
            return
        try:
            hwnd = find_studio_window()
            if hwnd and _user32.IsIconic(hwnd):
                return  # 1.0.57: it is down already. Waiting for a new picture cost 1 to 2 s for every job
            if hwnd:
                self._minimized_hwnd = hwnd
                _user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        except Exception:
            pass

    def _restore_own_window(self) -> None:
        hwnd = self._minimized_hwnd
        self._minimized_hwnd = None
        if not hwnd:
            return
        try:
            _user32.ShowWindow(int(hwnd), 9)  # SW_RESTORE
        except Exception:
            pass

    # ------------------------------------------------------------ the task run
    async def _run_task(self, text: str, mode: str, source: str) -> None:
        s = load_settings()
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        t_start = time.time()
        self._run_id = run_id
        self._run_t0 = t_start
        self._replay_steps = []
        self._step_counter = 0
        self._said = []
        self._spoken = []
        self._summary_parts = []
        self._last_draw_payload = None
        self._last_task_text = text
        self._replay_dir = REPLAYS_DIR / run_id
        try:
            (self._replay_dir / "frames").mkdir(parents=True, exist_ok=True)
        except Exception:
            self._replay_dir = None

        provider_id = str(s.get("provider") or default_provider())
        model = str(s.get("model") or "")
        live = mode in ("drive", "background")
        guide = mode == "guide"
        meta: dict[str, Any] = {
            "id": run_id, "task": redact_secrets(text), "mode": mode, "mode_label": MODE_LABELS.get(mode, mode),
            "provider": provider_id, "provider_name": provider_id, "model": model, "source": source,
            "status": "running", "summary": "", "error": None, "started": t_start, "ended": None,
            "turns": 0, "commands": 0, "steps": 0, "live": live,
        }
        with self._state_lock:
            self.state.update(
                busy=True, status="running", phase="starting", run_id=run_id, task=redact_secrets(text),
                mode=mode, provider=provider_id, model=model, turn=0, steps=0, summary="", error=None,
                started=t_start, pending_confirm=None, live=live, detail_line="",
            )
        self._phase = "starting"
        self.bus.publish("task.started", {"id": run_id, "task": meta["task"], "mode": mode, "mode_label": meta["mode_label"], "provider": provider_id, "model": model, "source": source, "started": t_start})
        self.bus.publish("task.phase", {"phase": "starting", "label": "Getting ready"})

        killswitch = KillSwitch()
        self._killswitch = killswitch
        executor = None
        store = None
        monitor = None
        brain = None
        provider = None
        result_status, result_summary, result_error = "error", "", None
        try:
            # ---- provider
            try:
                provider = await asyncio.to_thread(prov.build_provider, provider_id, model or None)
            except Exception as exc:
                raise RuntimeError(_provider_error_text(exc)) from exc
            from . import localai as _lai
            if provider_id in _lai.LOCAL:
                _lai.patient()
                provider = _lai.Lite(provider, (await asyncio.to_thread(_lai.info, provider_id))["vision"])
            meta["provider_name"] = getattr(provider, "name", provider_id)
            self.state["provider"] = meta["provider_name"]
            self.bus.publish("task.provider", {"provider": meta["provider_name"], "provider_id": provider_id, "model": model})

            if self.capture_error or self.ring is None or self.latest_frame is None:
                if not self.start_capture():
                    raise RuntimeError("Screen capture is unavailable: " + (self.capture_error or "no frames"))

            self._set_phase("thinking", "Looking at your screen")
            cfg = prov.engine_config()
            decider = QuietLocalDecider()
            fast = None
            if live and s.get("fast_checker", True) and fastai.opencode_key():
                fast = fastai.OpenCodeDecider()
            self._el_store = _SlowElementStore() if (live and sys.platform == "win32" and s.get("use_control_names", True)) else None
            exec_backend = make_input_backend(live)
            executor = StudioExecutor(
                exec_backend, self.clock, killswitch, live=live,
                on_action=self._on_action, on_draw=self._handle_draw, on_say=self._on_say, on_copy=self._handle_copy,
            )
            executor.task_text = str(getattr(self, "_cur_task_text", "") or "")
            executor.on_loop = self._loop_stop
            gate = StudioSafetyGate(
                decider, threshold=0.6, timeout_s=2.5, mode="mutating",
                confirm=self._ui_confirm, live=live, confirmations=True,
                confirm_every_action=False, platform="windows",
                # 1.0.50: a job relayed by Gemini Live is not your own typed words, so Send / Delete still show a card.
                request_text=lambda: "" if getattr(self, "_task_source", "") == "live" else " ".join(
                    [str(getattr(self, "_cur_task_text", "") or "")] + [str(x) for x in getattr(self, "_steer_hist", [])]
                ),
                on_user_no=self._policy_said_no,
            )
            store = TaskStore(":memory:", session=run_id)

            def printer(msg: str) -> None:
                self._on_printer(msg)

            bcfg = BrainConfig(
                max_turns=int(s.get("max_turns", 12)),
                max_seconds=float(s.get("max_seconds", 240)),
                max_tokens=int(s.get("max_tokens", 700)),
                frames_per_turn=1,
                app_response_timeout_s=0.7,
                dry_run=not live,
                # 1.0.42: the fast checker may only END a task early when it is sure (p >= 0.9).
                # It may never refuse the AI's "done" (on 21 Dec it wrongly refused a correct
                # "Chrome is maximized" 26 times in a row and looped the task).
                verify_done=False,
                early_done_threshold=0.9 if fast is not None else None,
                check_steps=False,
                show_events=False,
                coordinate_space="auto",
                language=str(s.get("voice", {}).get("language") or "en"),
                guide=guide,
                platform="windows",
                draw=True,
                draw_visible=False,
                app_client=True,
                background=False,
            )
            brain = Brain(
                provider=provider, decider=fast or decider, ring=self.ring, executor=executor, gate=gate,
                clock=self.clock, telemetry=None, tasks=store, killswitch=killswitch, printer=printer,
                cursor=cursor_position, config=bcfg, elements=self._el_store,
            )
            try:
                from .config import flog as _fl
                _fl(f"BRAIN control_names={'on' if self._el_store is not None else 'off'} checker={fast.name if fast else 'off'}")
            except Exception:
                pass
            if self._el_store is not None:
                self._kick_uia()
            memory_text = str(s.get("memory_text") or "").strip()
            if s.get("memory_enabled", True) and memory_text:
                brain.private_hints = [f"Saved user memory (private context): {memory_text[:1500]}"]
                brain.hints = list(brain.private_hints)
            from . import localai
            is_live, is_local = source == "live", provider_id in localai.LOCAL
            if is_live:
                brain.hints += _live_hints(text, is_local)
            _guided = (lambda t: str(t or "")) if is_live else _with_guide
            brain.hints.append(
                "Speed: do not add wait steps; the app already waits for the screen to react after each turn. "
                "For Hindi or mixed Hindi and English, follow the user's request as stated; never invent text. "
                "Only type exact words supplied by the user, and never send unless explicitly instructed to send. "
                "If the user spells an email address (for example 'n a m e at example dot com'), type it joined as an "
                "address (name@example.com). If a step you need is refused or the user says no, do not try it again: "
                "say one short sentence asking what to do, then stop. Keep every say text on one line, with no line breaks, "
                "backslashes or double quotes inside it. Click a button only once; never click a second button in the same "
                "turn after Compose, New, Reply or Forward. "
                "But after a click that opens a window, dialog or new page, stop your commands for this turn right after "
                "that click (do NOT say done) and look at the new screen in the next turn. Type only when you can see the field. "
                "Never put typing in the same turn as the click that opens what you type into. "
                "Say done only after every asked item is typed and you read the real text in a screenshot taken after your last typing; "
                "if fields are empty or wrong, do it again."
            )
            self.brain = brain

            # ---- input monitor / kill switch (live modes only)
            if live:
                try:
                    from openskydive.act.interrupt import UserInputMonitor

                    _mon_t0 = time.monotonic()

                    def _on_user_input(kind: str) -> None:
                        if time.monotonic() - _mon_t0 < 2.5:
                            return  # the Enter key that sent the command is not a takeover
                        if self._pending_confirms:
                            return  # clicking Approve/Deny in the Studio is not a takeover
                        if _is_studio_foreground():
                            return
                        self.loop.call_soon_threadsafe(self._interrupt_from_user, kind)

                    def _on_kill() -> None:
                        self.loop.call_soon_threadsafe(self._on_kill_fired)

                    monitor = UserInputMonitor(killswitch, on_user_input=_on_user_input, on_kill=_on_kill)
                    monitor.start()
                    if monitor.error:
                        self.bus.publish("notice", {"kind": "warn", "message": f"Input monitor warning: {monitor.error}"})
                    else:
                        self.bus.publish("monitor.on", {"kill_window_s": killswitch.window_s})
                    brain.user_idle = monitor.idle_for
                    self._monitor = monitor
                except Exception as exc:
                    self.bus.publish("notice", {"kind": "warn", "message": f"Input monitor failed to start: {exc}"})

            if live:
                self._minimize_own_window()
                await self._wait_clear_frame()

            _wait = float(getattr(self, "_pre_open_wait", 0.0) or 0.0)
            self._pre_open_wait = 0.0
            if _wait:
                from . import quickopen as _qo
                _lab = str(getattr(self, "_pre_open_label", "") or "")
                if _lab.startswith("app:"):
                    _seen = await asyncio.to_thread(_qo.wait_app, _lab[4:], 10.0)
                else:
                    _seen = await asyncio.to_thread(_qo.wait_ready, _lab, 14.0)
                try:
                    from .config import flog as _flog
                    _flog(f"QUICKOPEN wait_ready label={_lab!r} seen={_seen} info={_qo.last_info}")
                except Exception:
                    pass

            # ---- run
            self._set_phase("thinking", "Thinking")
            for _try in range(3):  # 1.0.49: Google "too busy" (503) usually passes in a few seconds
                _busy = False
                try:
                    result = await brain.run(_guided(text) if not _try else _BUSY_NOTE + _guided(text))
                    _busy = result.status == "error" and _is_busy_error(result.error)
                    _exc0 = None
                except Exception as _exc:
                    result, _exc0 = None, _exc
                    _busy = _is_busy_error(_exc)
                if not _busy or _try == 2 or getattr(killswitch, "reason", None):
                    break
                self._set_phase("thinking", "The AI is busy - trying again")
                await asyncio.sleep(3 + 4 * _try)
                if getattr(killswitch, "reason", None):
                    break
            try:
                if _exc0 is not None:
                    raise _exc0
                _slow = (result.status == "error" and "took longer" in str(result.error or "").lower())
            except Exception as _exc:
                if "took longer" not in str(_exc).lower():
                    raise
                result, _slow = None, True
            if _slow and not getattr(killswitch, "reason", None):
                # The AI connection stalled once: look at the screen again and carry on (one retry only).
                try:
                    from .config import flog as _flog2
                    _flog2("RETRY provider was slow; trying once more")
                except Exception:
                    pass
                self._set_phase("thinking", "Slow answer - trying again")
                result = await brain.run("The AI connection was slow. Look at the screen now and continue this task from where it stands, without repeating steps that are already done: " + _guided(text))
            result_status = result.status or "done"
            result_summary = result.summary or ""
            result_error = result.error
            meta["turns"] = int(result.turns or 0)
            meta["commands"] = int(result.commands or 0)
            if not result_summary:
                if result_status == "stopped":
                    result_summary = "Stopped: " + (killswitch.reason or "stopped by you")
                elif result_status == "timeout":
                    result_summary = f"I hit the time limit ({int(bcfg.max_seconds)} seconds) before finishing."
                elif result_status == "max_turns":
                    result_summary = f"I used all {bcfg.max_turns} turns without finishing."
                elif result_status == "asked":
                    result_summary = self._said[-1] if self._said else "I need more information."
                elif result_status == "error":
                    result_summary = "Something went wrong: " + (result_error or "unknown error")
        except asyncio.CancelledError:
            result_status, result_summary, result_error = "stopped", "Stopped.", "cancelled"
        except Exception as exc:
            result_status = "error"
            result_error = f"{type(exc).__name__}: {str(exc)[:400]}"
            result_summary = _friendly_error(str(exc))
        finally:
            # ---- cleanup
            try:
                if executor is not None:
                    executor.release_all()
            except Exception:
                pass
            try:
                if monitor is not None:
                    monitor.stop()
            except Exception:
                pass
            self._monitor = None
            try:
                if store is not None:
                    store.close()
            except Exception:
                pass
            try:
                if provider_id in ("chatgpt", "codex"):
                    if result_status == "error":
                        from openskydive.providers.chatgpt import close_all
                        await close_all()  # a failed run may leave a broken helper: start fresh next time
                    else:
                        self._arm_idle_close()  # keep the helper warm for the next task
                from openskydive.providers._http import aclose_all

                await aclose_all()
            except Exception:
                pass
            self._el_store = None
            if source in ("ptt", "voice", "live", "wake", "queue", "followup", "steer"):
                self._minimized_hwnd = None  # voice session: stay out of the way (open again from the tray)
            else:
                self._restore_own_window()
            self._resolve_all_confirms(False, via="finished")
            self._killswitch = None
            self.brain = None

            ended = time.time()
            duration = round(ended - t_start, 1)

            # Final frame for the replay.
            final_name = None
            try:
                lf = self.latest_frame
                if lf is not None and self._replay_dir is not None:
                    final_name = "final.jpg"
                    (self._replay_dir / final_name).write_bytes(lf.jpeg)
            except Exception:
                final_name = None

            status_msg = _result_message(result_status, result_summary, result_error)
            meta.update(
                status=result_status, summary=redact_secrets(result_summary or ""), error=redact_secrets(result_error or "") if result_error else None,
                ended=ended, duration=duration, turns=meta.get("turns", 0), commands=meta.get("commands", 0),
                steps=self._step_counter, final_frame=final_name,
                provider_name=meta.get("provider_name") or provider_id,
            )
            try:
                if self._replay_dir is not None:
                    replay_meta = {
                        "id": run_id, "task": meta["task"], "mode": mode, "mode_label": meta["mode_label"],
                        "status": result_status, "summary": meta["summary"], "error": meta["error"],
                        "started": t_start, "ended": ended, "duration": duration,
                        "provider": meta.get("provider", provider_id), "provider_name": meta.get("provider_name") or provider_id,
                        "turns": meta["turns"], "commands": meta["commands"],
                        "steps": self._replay_steps, "final_frame": final_name,
                    }
                    (self._replay_dir / "meta.json").write_text(json.dumps(replay_meta, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            try:
                persisted = dict(meta)
                persisted["replay"] = bool(self._replay_dir is not None)
                _save_task(persisted)
            except Exception:
                pass

            with self._state_lock:
                self.state.update(
                    busy=False, status=result_status, phase="idle", summary=meta["summary"], error=meta["error"],
                    pending_confirm=None, turns=meta["turns"], steps=self._step_counter, ended=ended,
                    duration=duration, last_finished=_finish_label(result_status, meta["summary"]),
                    detail_line=_finish_label(result_status, meta["summary"]),
                )
            self._phase = "idle"
            self._run_id = None
            self._replay_dir = None
            self._pending_confirms.clear()
            self.bus.publish("task.finished", {**meta, "message": status_msg, "duration": duration})
            from . import office
            office.record("task", str(meta.get("task") or ""), str(result_status))
            if self.gemini_live is not None and self.gemini_live.on and source == "live":
                asyncio.ensure_future(self.gemini_live.work_done(str(result_status), str(meta["summary"] or status_msg)))

            # Speak the outcome (and open the conversational follow-up window).
            try:
                spoken = status_msg if result_status not in ("asked",) or not self._said else self._said[-1]
                if getattr(self, "_loop_said", False):
                    self._loop_said = False  # the loop guard already said why it stopped
                elif not (self._cmd_queue and result_status == "done"):
                    self._speak_final(spoken)
            except Exception:
                pass
            # Voice conversation loop: ask for the next task until the user says they are done.
            try:
                if (str(meta.get("source") or "") in ("ptt", "voice") and result_status not in ("stopped", "error")
                        and not self._cmd_queue and int(getattr(self, "ui_clients", 1)) > 0):
                    self.voice.converse_after_task(ask=(result_status != "asked"))
            except Exception:
                pass
            # 1.0.32: commands you said while it was busy run next, one after another.
            try:
                _pstop = bool(getattr(self, "_policy_stop", False))
                self._policy_stop = False
                if self._cmd_queue and (_pstop or result_status in ("done", "unverified", "max_turns", "stuck")):
                    self.loop.call_later(0.4, self._drain_queue)
                else:
                    _dropped = len(self._cmd_queue)
                    self._cmd_queue.clear()
                    if _dropped:
                        self.bus.publish("notice", {"kind": "warn", "message": f"Dropped {_dropped} waiting command(s) because the task ended with: {result_status}. Please say them again."})
            except Exception:
                pass
            # Clear transient drawings a moment after finishing.
            try:
                threading.Timer(2.5, self.overlay.clear).start()
            except Exception:
                pass

    def _on_kill_fired(self) -> None:
        ks = self._killswitch
        reason = (ks.reason if ks is not None else None) or "Esc pressed twice"
        self.bus.publish("task.kill", {"reason": reason})
        brain = self.brain
        if brain is not None:
            try:
                brain.interrupt(reason)
            except Exception:
                pass
        self._resolve_all_confirms(False, via="kill")
        try:
            self.voice.speaker.stop()
        except Exception:
            pass

    def _interrupt_from_user(self, kind: str) -> None:
        brain = self.brain
        if brain is None or not self.state.get("busy"):
            return
        if kind == "mouse_move":
            return
        brain.interrupt(f"user {kind}")
        self.bus.publish("task.takeover", {"kind": kind, "message": "You took over — Jarvis will re-check the screen and continue."})

    def _on_printer(self, msg: str) -> None:
        m = (msg or "").rstrip()
        if not m:
            return
        try:
            if m.startswith("turn "):
                # "turn 2: frame #12 age 120 ms, 1280x720, 90 KB -> chatgpt"
                parts = m.split(":", 1)[0].split()
                if len(parts) >= 2 and parts[1].isdigit():
                    turn = int(parts[1])
                    self.state["turn"] = turn
                    self._turn_t = time.monotonic()  # 1.0.57: words said after this were not read yet
                    self._set_phase("thinking", "Working")
                    self.bus.publish("turn.started", {"turn": turn, "text": m})
                return
            if m.startswith("cmd "):
                # "cmd 1.3  click 10 20"
                head = m[4:].split("  ", 1)
                raw = head[1].strip() if len(head) > 1 else m[4:].strip()
                self._set_phase("acting", "Taking action")
                self.bus.publish("engine.command", {"raw": raw})
                return
            if m.startswith("  DENIED"):
                self.bus.publish("notice", {"kind": "warn", "message": "Blocked: " + m.strip()[6:].strip()[:220]})
                return
            if m.startswith("  REFUSED"):
                self.bus.publish("notice", {"kind": "info", "message": m.strip()[:220]})
                return
            if m.startswith("  NOT DRAWN"):
                return
            if m.startswith("provider error:"):
                self.bus.publish("notice", {"kind": "error", "message": m[:300]})
                return
            if m.startswith("not done yet") or m.startswith("interrupted:"):
                self.bus.publish("notice", {"kind": "info", "message": m[:220]})
                return
            if m.startswith("rejected:"):
                self.bus.publish("engine.rejected", {"text": m[:240]})
                return
            if m.startswith(("  gate:", "  posted:", "  would post:")):
                return
            if load_settings().get("events_verbose"):
                self.bus.publish("engine.log", {"text": m[:300]})
        except Exception:
            pass

    # ---------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        try:
            self.stop("Application closing")
        except Exception:
            pass
        try:
            from openskydive.providers.chatgpt import close_all as _ca
            asyncio.run_coroutine_threadsafe(_ca(), self.loop).result(timeout=2.5)
        except Exception:
            pass
        try:
            self.wake.stop()
            self.voice.shutdown()
            self.butler.close()
            self.globe.stop()
        except Exception:
            pass
        try:
            self.stop_capture()
        except Exception:
            pass
        try:
            self.overlay.stop()
        except Exception:
            pass


def _flog_safe(msg: str) -> None:
    try:
        from .config import flog
        flog(msg)
    except Exception:
        pass


# ============================================================================
# small text helpers
# ============================================================================
def re_low(text: str) -> str:
    return " ".join(str(text or "").lower().replace("’", "'").split()).strip(" .!?,;")


def _safe_describe(cmd) -> str:
    try:
        return describe_command(cmd)
    except Exception:
        return getattr(cmd, "raw", str(cmd))


def clean_speech_text(text: str) -> str:
    t = redact_secrets(str(text or ""))
    return " ".join(t.split())[:900]


def _provider_error_text(exc: Exception) -> str:
    msg = str(exc)
    name = type(exc).__name__
    if "ProviderError" in name:
        return msg
    if isinstance(exc, ValueError):
        return msg
    return f"Could not start the AI provider: {msg[:300]}"


def _friendly_error(msg: str) -> str:
    low = msg.lower()
    if "no frames captured" in low or "screen capture" in low:
        return "I couldn't see the screen. Check that screen viewing is turned on and the display is available."
    if "provider" in low or "sign" in low or "api key" in low or "vault" in low or "claude" in low or "codex" in low or "gemini" in low or "not installed" in low:
        return "The AI provider isn't ready: " + msg[:300]
    if "timed out" in low or "timeout" in low:
        return "The AI provider took too long to answer. " + msg[:200]
    return "I couldn't finish that: " + msg[:300]


def _finish_label(status: str, summary: str) -> str:
    text = " ".join(str(summary or "").split())
    if status == "done":
        return text[:90] if text else "Done"
    if status == "asked":
        return "Waiting for your answer"
    if status in ("error", "stopped", "unverified", "stuck", "timeout", "max_turns"):
        return status.title() + (": " + text[:70] if text else "")
    return text[:90] or status.title()


def _result_message(status: str, summary: str, error: str | None) -> str:
    summary = (summary or "").strip()
    if status == "done":
        return summary or "Done."
    if status == "unverified":
        return "I finished the steps, but couldn't verify the result: " + (summary or "")
    if status == "asked":
        return summary or "I need a bit more information."
    if status == "stopped":
        return summary or "Stopped."
    if status == "timeout":
        return summary or "I hit the time limit before finishing."
    if status == "max_turns":
        return summary or "I reached the turn limit before finishing."
    if status == "stuck":
        return "I got stuck repeating the same action, so I stopped. " + (error or summary or "")
    if status == "error":
        return _friendly_error(error or summary or "unknown error")
    return summary or status
