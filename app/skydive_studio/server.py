"""Local-only HTTP server: REST + Server-Sent Events + static Studio UI.

Binds 127.0.0.1 only. State-changing requests must carry the custom header
``X-Skydive: 1`` (cross-site pages cannot send it without a CORS preflight,
which this server never grants), and the Host header must be loopback.
"""
from __future__ import annotations

import json
import mimetypes
import queue
import re
import socket
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import DEFAULT_HOTKEYS, LOGS_DIR, REPLAYS_DIR, STATIC_DIR, default_provider, load_settings, python_exe, save_settings
from .engine import MODE_LABELS, MODES, BusyError, Engine, PermissionError_, delete_task, load_tasks
from .hotkeys import hotkeys
from .providers import (
    invalidate_status, list_providers, login_provider, looks_like_secret, provider_status, test_provider,
    fetch_models, PROVIDER_BY_ID, redact_secrets,
)
from .vault import VaultError, vault

try:
    from . import __version__
except Exception:  # pragma: no cover
    __version__ = "1.0.47"

SERVER_PORT = 47800
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")


# ============================================================================
# State builder
# ============================================================================
def build_state(engine: Engine) -> dict[str, Any]:
    s = load_settings()
    pid = s.get("provider") or default_provider()
    pst = provider_status(pid) if pid in PROVIDER_BY_ID else {"state": "none", "label": "No AI provider chosen", "detail": "Open Provider Center, choose one, then sign in or add your own key.", "can_login": False}
    meta = PROVIDER_BY_ID.get(pid)
    tasks = load_tasks()
    st = dict(engine.state)
    st["duration_live"] = round(time.time() - float(st["started"]), 1) if st.get("busy") and st.get("started") else None
    return {
        "version": __version__,
        "engine": st,
        "settings": s,
        "voice": engine.voice.snapshot(),
        "overlay": {"alive": engine.overlay.alive(), "error": engine.overlay.last_error},
        "capture": {
            "running": engine.capturer is not None,
            "error": engine.capture_error,
            "width": int(engine.display.width_pt) if engine.display else 0,
            "height": int(engine.display.height_pt) if engine.display else 0,
            "masked": getattr(engine.capturer.backend, "last_masked", 0) if engine.capturer else 0,
        },
        "screen": {"seq": engine.latest_frame.seq if engine.latest_frame else 0, "ts": engine.latest_frame.t if engine.latest_frame else 0},
        "active_provider": {"id": pid, "name": meta.name if meta else pid, "status": pst, "model": s.get("model", "")},
        "vault": {"entries": len(vault.list())},
        "tasks_count": len(tasks),
        "modes": [{"id": m, "label": MODE_LABELS[m]} for m in MODES],
        "permissions_missing": {m: engine.missing_permissions(m) for m in MODES},
        "hotkeys": hotkeys.snapshot(),
    }


def _memory_summary() -> dict[str, Any]:
    s = load_settings()
    txt = str(s.get("memory_text") or "")
    return {"enabled": bool(s.get("memory_enabled", True)), "text": txt, "chars": len(txt)}


# ============================================================================
# Handler
# ============================================================================
class StudioHandler(BaseHTTPRequestHandler):
    server_version = "Jarvis/1.0"
    protocol_version = "HTTP/1.1"
    engine: Engine  # injected on the subclass

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet, compact log
        try:
            if "/api/events" in str(args[0] if args else ""):
                return
            if getattr(self.server, "quiet", True):
                return
        except Exception:
            pass
        sys.stderr.write("[http] " + (fmt % args) + "\n")

    # -------------------------------------------------------------- plumbing
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        return host in (f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost")

    def _read_json(self) -> dict[str, Any]:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n <= 0:
            return {}
        if n > 1_000_000:
            raise ValueError("Request too large")
        raw = self.rfile.read(n)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _sse_headers(self, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _json(self, data: Any, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _bytes(self, body: bytes, ctype: str, code: int = 200, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _error(self, message: str, status: int = 400, **extra: Any) -> None:
        self._json({"ok": False, "error": message, **extra}, status)

    # ------------------------------------------------------------- verbs
    def do_GET(self) -> None:  # noqa: N802
        try:
            if not self._host_ok():
                self._error("Forbidden host", 403)
                return
            self._handle_get()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            self._safe_500(exc)

    def do_POST(self) -> None:  # noqa: N802
        try:
            if not self._host_ok() or self.headers.get("X-Skydive") != "1":
                self._error("Forbidden", 403)
                return
            self._handle_post()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            self._safe_500(exc)

    def do_DELETE(self) -> None:  # noqa: N802
        try:
            if not self._host_ok() or self.headers.get("X-Skydive") != "1":
                self._error("Forbidden", 403)
                return
            self._handle_delete()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            self._safe_500(exc)

    def _safe_500(self, exc: Exception) -> None:
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            with (LOGS_DIR / "server-errors.log").open("a", encoding="utf-8") as fh:
                fh.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.command} {self.path}\n")
                fh.write(traceback.format_exc())
            self._error(f"Server error: {type(exc).__name__}: {str(exc)[:200]}", 500)
        except Exception:
            pass

    # --------------------------------------------------------------- GET
    def _handle_get(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        qs = urllib.parse.parse_qs(parsed.query)
        eng = self.engine

        if path == "/api/events":
            self._serve_sse()
            return
        if path.startswith("/api/jarvis/"):
            from . import jarvis_api

            self._json(*jarvis_api.get(eng, path[12:], qs))
            return
        if path == "/api/state":
            self._json({"ok": True, **build_state(eng)})
            return
        if path == "/api/hotkeys":
            cur = load_settings()
            hklist = cur.get("hotkeys", list(DEFAULT_HOTKEYS))
            hk = cur.get("voice", {}).get("mode", "off")
            self._json({
                "ok": True,
                "mode": hk,
                "config": hklist,
                "hotkeys": hotkeys.snapshot(),
            })
            return
        if path == "/api/screen/latest.jpg":
            data = eng.latest_jpeg()
            if data is None:
                self._error("No frame captured yet.", 404)
                return
            self._bytes(data, "image/jpeg")
            return
        if path == "/api/providers":
            refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true")
            self._json({"ok": True, "providers": list_providers(refresh=refresh), "active": load_settings().get("provider"), "model": load_settings().get("model", "")})
            return
        m = re.fullmatch(r"/api/providers/([a-z0-9\-]+)/models", path)
        if m:
            pid = m.group(1)
            models, err = fetch_models(pid, timeout=8.0)
            self._json({"ok": True, "models": models, "error": err})
            return
        if path == "/api/tasks":
            self._json({"ok": True, "tasks": load_tasks()})
            return
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9\-]+)", path)
        if m:
            tid = m.group(1)
            meta_file = (REPLAYS_DIR / tid / "meta.json")
            if not meta_file.is_file():
                self._error("Task not found.", 404)
                return
            self._json({"ok": True, "replay": json.loads(meta_file.read_text(encoding="utf-8"))})
            return
        m = re.fullmatch(r"/api/replays/([A-Za-z0-9\-]+)/([A-Za-z0-9_.\-]+)", path)
        if m:
            tid, name = m.group(1), m.group(2)
            if ".." in name or "/" in name or "\\" in name:
                self._error("Bad path", 400)
                return
            target = (REPLAYS_DIR / tid / "frames" / name).resolve()
            frames_root = (REPLAYS_DIR / tid / "frames").resolve()
            if frames_root not in target.parents or not target.is_file():
                self._error("Frame not found.", 404)
                return
            self._bytes(target.read_bytes(), "image/jpeg", cache="private, max-age=3600")
            return
        if path == "/api/memory":
            self._json({"ok": True, "memory": _memory_summary()})
            return
        if path == "/api/voice":
            self._json({"ok": True, "voice": eng.voice.snapshot()})
            return
        if path == "/api/voice/voices":
            from .voice import list_sapi_voices

            self._json({"ok": True, "voices": list_sapi_voices()})
            return
        if path == "/api/voice/models":
            self._json({"ok": True, **eng.voice.models_info()})
            return
        if path == "/api/voice/dictionary":
            from . import dictionary

            self._json({"ok": True, **dictionary.snapshot()})
            return
        if path == "/api/audit":
            self._json({"ok": True, "audit": vault.audit_tail(60)})
            return
        if path == "/api/vault":
            self._json({"ok": True, "entries": vault.list()})
            return
        # ---- static files
        self._serve_static(path)
        return

    def _serve_static(self, path: str) -> None:
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        if rel.startswith("static/"):
            rel = rel[len("static/"):]
        target = (STATIC_DIR / rel).resolve()
        root = STATIC_DIR.resolve()
        if root not in target.parents and target != root:
            self._error("Not found", 404)
            return
        if not target.is_file():
            # SPA fallback for unknown non-API paths
            if not path.startswith("/api/"):
                target = root / "index.html"
            else:
                self._error("Not found", 404)
                return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        data = target.read_bytes()
        cache = "no-cache" if target.suffix in (".html", ".js", ".css") else "public, max-age=86400"
        self._bytes(data, ctype, cache=cache)

    def _serve_sse(self) -> None:
        eng = self.engine
        q = eng.bus.subscribe()
        self.close_connection = True
        eng.ui_clients = int(getattr(eng, "ui_clients", 0)) + 1
        try:
            self._sse_headers(200)
            self.wfile.write(b"retry: 1500\n\n")
            self.wfile.write(f"event: hello\ndata: {json.dumps({'ts': time.time()})}\n\n".encode("utf-8"))
            self.wfile.flush()
            last_ping = time.time()
            while True:
                if getattr(self.server, "_shutdown_event", None) is not None and self.server._shutdown_event.is_set():
                    break
                try:
                    ev = q.get(timeout=1.0)
                except queue.Empty:
                    if time.time() - last_ping > 2.5:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = time.time()
                    continue
                if ev.get("type") == "server.shutdown":
                    break
                try:
                    payload = json.dumps(ev, ensure_ascii=False, default=str)
                except Exception:
                    continue
                msg = f"event: {ev.get('type', 'message')}\ndata: {payload}\n\n".encode("utf-8")
                self.wfile.write(msg)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            eng.bus.unsubscribe(q)
            eng.ui_clients = max(0, int(getattr(eng, "ui_clients", 1)) - 1)
            if eng.ui_clients == 0:
                def _window_gone() -> None:
                    time.sleep(3.0)  # a page reload reconnects within this time
                    if int(getattr(eng, "ui_clients", 0)) == 0:
                        try:
                            eng.voice.conv_stop()
                        except Exception:
                            pass
                threading.Thread(target=_window_gone, daemon=True).start()

    # --------------------------------------------------------------- POST
    def _handle_post(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        body = self._read_json()
        eng = self.engine

        if path.startswith("/api/jarvis/"):
            from . import jarvis_api

            self._json(*jarvis_api.post(eng, path[12:], body))
            return
        if path == "/api/task":
            text = str(body.get("text") or "").strip()
            mode = body.get("mode") or None
            try:
                res = eng.submit_task(text, mode, source="typed")
                self._json({"ok": True, **res})
            except PermissionError_ as exc:
                self._json({"ok": False, "error": str(exc), "missing": exc.missing, "code": "permission"}, 403)
            except BusyError as exc:
                self._error(str(exc), 409, code="busy")
            except ValueError as exc:
                self._error(str(exc), 400, code="invalid")
            except Exception as exc:
                self._error(str(exc), 500)
            return

        if path == "/api/office":
            from . import office
            try:
                if body.get("open_records"):
                    office.open_records()
                if body.get("delete_task"):
                    office.delete_task(str(body["delete_task"]))
                if isinstance(body.get("save"), dict):
                    office.save(body["save"], str(body.get("pin") or ""))
                self._json({"ok": True, **office.public()})
            except (office.OfficeError, OSError) as exc:
                self._error(str(exc))
            return

        if path == "/api/livespeak":
            s = save_settings({"live_speak": bool(body.get("on"))})
            if eng.gemini_live is not None:
                eng.gemini_live.set_speak(s["live_speak"])
            eng.bus.publish("settings.changed", {"settings": s})
            self._json({"ok": True, "on": s["live_speak"]})
            return

        if path == "/api/liveworker":
            if "strict" in body:  # 1.0.57: my model also does the simple steps
                s = save_settings({"live_strict": bool(body["strict"])})
                eng.bus.publish("settings.changed", {"settings": s})
                self._json({"ok": True, "strict": s["live_strict"], "on": bool(s.get("live_worker"))})
                return
            s = load_settings()
            s = save_settings({"live_worker": bool(body.get("on")),
                               "live_worker_choice": {**(s.get("live_worker_choice") or {}), str(s.get("provider") or ""): bool(body.get("on"))}})
            eng.bus.publish("settings.changed", {"settings": s})
            if eng.gemini_live is not None and eng.gemini_live.on:  # 1.0.56: use it at once
                eng.gemini_live.stop_threadsafe("changing the worker")

                def _again() -> None:
                    for _ in range(40):
                        time.sleep(0.15)
                        if not eng.gemini_live.on:
                            break
                    ok, msg = eng.set_gemini_live(True)
                    if not ok:
                        eng.bus.publish("notice", {"kind": "warn", "message": msg})
                threading.Thread(target=_again, name="live-worker", daemon=True).start()
            self._json({"ok": True, "on": s["live_worker"], "message": ""})
            return

        if path == "/api/gmail":
            from . import gmailauth
            try:
                if isinstance(body.get("client"), dict):
                    gmailauth.save_client(body["client"])
                if body.get("open"):
                    gmailauth.open_page(str(body["open"]))
                if body.get("disconnect"):
                    gmailauth.disconnect()
                elif body.get("connect"):
                    gmailauth.connect()
                self._json({"ok": True, **gmailauth.status()})
            except (gmailauth.GmailError, VaultError) as exc:
                self._error(str(exc))
            return

        if path == "/api/geminilive":
            ok, msg = eng.set_gemini_live(bool(body.get("on")))
            if ok:
                self._json({"ok": True, "message": msg})
            else:
                self._error(msg)
            return

        if path == "/api/stop":
            eng.stop(str(body.get("reason") or "Stop button"))
            self._json({"ok": True})
            return

        if path == "/api/pause":
            eng.pause()
            self._json({"ok": True})
            return

        if path == "/api/steer":
            text = str(body.get("text") or "").strip()
            try:
                eng.steer(text)
                self._json({"ok": True})
            except ValueError as exc:
                self._error(str(exc), 400, code="invalid")
            except RuntimeError as exc:
                self._error(str(exc), 409, code="idle")
            return

        m = re.fullmatch(r"/api/confirm/([A-Za-z0-9_\-]+)", path)
        if m:
            cid = m.group(1)
            approve = bool(body.get("approve"))
            ok = eng.resolve_confirm(cid, approve, via="ui")
            self._json({"ok": ok, "error": None if ok else "This approval request has already ended."})
            return

        if path == "/api/permissions":
            cur = eng.set_permissions(body)
            threading.Thread(target=eng.auto_listen, daemon=True).start()
            self._json({"ok": True, "permissions": cur})
            return

        if path == "/api/settings":
            patch = body.get("patch") if isinstance(body.get("patch"), dict) else {}
            patch = _sanitize_settings_patch(patch)
            if not patch:
                self._error("Nothing to update.")
                return
            s = save_settings(patch)
            # Restart capture when capture-related tuning changed.
            if any(k in patch for k in ("fps", "max_edge", "jpeg_quality")):
                threading.Thread(target=eng.restart_capture, daemon=True).start()
            if "provider" in patch and "model" not in patch:
                s = save_settings({"model": ""})
            eng.bus.publish("settings.changed", {"settings": s})
            self._json({"ok": True, "settings": s})
            return

        # ---- providers
        if path == "/api/startkey":
            key = str(body.get("key") or "").strip()
            try:
                if len(key) < 20 or " " in key:
                    raise VaultError("Paste the full key from Google AI Studio.")
                meta = PROVIDER_BY_ID["gemini"]
                vault.set("gemini", key, label=meta.name, env_var=meta.env_var)
            except VaultError as exc:
                self._error(str(exc))
                return
            invalidate_status("gemini")
            eng.bus.publish("vault.changed", {"changed": "gemini"})
            import asyncio

            try:
                result = asyncio.run_coroutine_threadsafe(test_provider("gemini", None), eng.loop).result(timeout=60)
            except Exception as exc:
                result = {"ok": False, "message": type(exc).__name__}
            low = str(result.get("message") or "").casefold()
            good = bool(result.get("ok")) or "429" in low or "free limit" in low
            if good:
                threading.Thread(target=eng.auto_listen, daemon=True).start()
            self._json({"ok": True, "connected": good, "message": "Google accepted the key." if good else "Google did not accept this key. Copy it again from Google AI Studio."})
            return

        m = re.fullmatch(r"/api/providers/([a-z0-9\-]+)/key", path)
        if m:
            pid = m.group(1)
            meta = PROVIDER_BY_ID.get(pid)
            if not meta or not (meta.kind == "api-key" or meta.env_var):
                self._error("This provider does not take an API key here.")
                return
            key = str(body.get("key") or "").strip()
            try:
                if looks_like_secret(key) is False and len(key) < 8:
                    raise VaultError("That key looks too short. Paste the full key.")
                d = vault.set(pid, key, label=meta.name, env_var=meta.env_var)
            except VaultError as exc:
                self._error(str(exc))
                return
            invalidate_status(pid)
            eng.bus.publish("vault.changed", {"changed": pid})
            self._json({"ok": True, "entry": d})
            return

        m = re.fullmatch(r"/api/providers/([a-z0-9\-]+)/test", path)
        if m:
            pid = m.group(1)
            model = str(body.get("model") or "") or None
            # Tests may take a while (CLI round-trips); run in a thread pool via asyncio.
            import asyncio

            fut = asyncio.run_coroutine_threadsafe(test_provider(pid, model), eng.loop)
            try:
                result = fut.result(timeout=100)
            except Exception as exc:
                result = {"ok": False, "message": f"Test failed: {type(exc).__name__}: {str(exc)[:200]}"}
            try:
                from .config import flog as _fl
                _fl(f"PROVIDER_TEST {pid} model={model or '-'} ok={result.get('ok')} msg={redact_secrets(str(result.get('message') or ''))[:240]}")
            except Exception:
                pass
            self._json({"ok": True, "result": result, "status": provider_status(pid, refresh=True)})
            return

        m = re.fullmatch(r"/api/providers/([a-z0-9\-]+)/login", path)
        if m:
            pid = m.group(1)
            res = login_provider(pid)
            self._json(res)
            return

        m = re.fullmatch(r"/api/providers/([a-z0-9\-]+)/select", path)
        if m:
            pid = m.group(1)
            meta = PROVIDER_BY_ID.get(pid)
            if not meta:
                self._error("Unknown provider.")
                return
            model = str(body.get("model") or "")
            s = save_settings({"provider": pid, "model": model})
            if pid.startswith("gemini") and s.get("live_worker"):
                s = save_settings({"live_worker": False})
            eng.bus.publish("provider.selected", {"provider": pid, "model": model, "name": meta.name})
            self._json({"ok": True, "settings": s})
            return

        # ---- voice
        if path == "/api/voice/model/download":
            ok, msg = eng.voice.download_model(str(body.get("id") or ""))
            if ok:
                self._json({"ok": True, "message": msg})
            else:
                self._error(msg)
            return
        if path == "/api/voice/start":
            mode = str(body.get("mode") or "continuous")
            snap = eng.voice.start(mode)
            s = load_settings()
            v = dict(s.get("voice", {}))
            v["mode"] = mode
            save_settings({"voice": v})
            self._json({"ok": True, "voice": snap})
            return
        if path == "/api/voice/stop":
            snap = eng.voice.stop_listening()
            s = load_settings()
            v = dict(s.get("voice", {}))
            v["mode"] = "off"
            save_settings({"voice": v})
            self._json({"ok": True, "voice": snap})
            return
        if path == "/api/voice/ptt/start":
            self._json({"ok": True, "voice": eng.voice.ptt_start()})
            return
        if path == "/api/voice/ptt/stop":
            self._json({"ok": True, "voice": eng.voice.ptt_stop()})
            return

        # ---- voice
        if path == "/api/voice/mute":
            enabled = eng.voice.mute_toggle()
            self._json({"ok": True, "tts_enabled": enabled, "voice": eng.voice.snapshot()})
            return
        if path == "/api/voice/speak":
            text = str(body.get("text") or "Hi, I am Jarvis. Your voice is working.")
            eng.voice.speaker.stop()
            eng.voice.speak(text[:500])
            self._json({"ok": True, "voice": eng.voice.snapshot()})
            return
        if path == "/api/voice/dictionary":
            from . import dictionary

            try:
                ent = dictionary.learn(str(body.get("heard") or ""), str(body.get("say") or ""))
            except ValueError as exc:
                self._error(str(exc))
                return
            self._json({"ok": True, "entry": ent, **dictionary.snapshot()})
            return
        if path == "/api/voice/dictionary/delete":
            from . import dictionary

            dictionary.forget(str(body.get("heard") or ""))
            self._json({"ok": True, **dictionary.snapshot()})
            return
        if path == "/api/voice/test":
            text = str(body.get("text") or "Hi, I am Jarvis. Your voice is working.")
            eng.voice.speaker.stop()
            eng.voice.speak(text[:300])
            self._json({"ok": True})
            return

        # ---- hotkeys
        if path == "/api/hotkeys":
            raw = body.get("hotkeys")
            if isinstance(raw, str):
                combos = [x.strip() for x in raw.split(",") if x.strip()]
            elif isinstance(raw, list):
                combos = [str(x).strip() for x in raw if str(x).strip()]
            else:
                combos = list(DEFAULT_HOTKEYS)
            if not combos:
                self._error("Provide at least one hotkey combination.")
                return
            save_settings({"hotkeys": combos})
            status = hotkeys.apply(combos)
            eng.bus.publish("hotkeys.changed", {"config": combos, "hotkeys": status})
            self._json({"ok": True, "config": combos, "hotkeys": status})
            return
        if path == "/api/voice/interrupt":
            eng.voice.speaker.stop()
            self._json({"ok": True})
            return
        if path == "/api/voice/micprobe":
            res = eng.voice.mic_probe()
            self._json({"ok": True, "result": res})
            return

        # ---- command bar window
        if path == "/api/commandbar":
            from .barctl import show_bar

            proc = show_bar(int(self.server.server_address[1]), minimize_main=True)
            alive = False
            if proc is not None:
                time.sleep(0.4)
                alive = proc.poll() is None
            self._json({"ok": proc is not None, "alive": alive, "error": None if proc is not None else "Could not start the Command Bar process."})
            return

        # ---- overlay
        if path == "/api/overlay/test":
            ok = self._overlay_demo()
            self._json({"ok": ok, "alive": eng.overlay.alive(), "error": eng.overlay.last_error})
            return
        if path == "/api/show":
            from .engine import _user32, find_studio_window

            hwnd = find_studio_window()
            opened = False
            if hwnd:
                try:
                    _user32.ShowWindow(int(hwnd), 9)
                    _user32.SetForegroundWindow(int(hwnd))
                except Exception:
                    pass
            else:
                from .launcher import open_main_window

                opened = open_main_window(int(self.server.server_address[1]))
            self._json({"ok": True, "opened": opened, "hwnd": bool(hwnd)})
            return
        if path == "/api/overlay/clear":
            eng.overlay.clear()
            self._json({"ok": True})
            return
        if path == "/api/overlay/restart":
            eng.overlay.stop()
            ok = eng.overlay.start()
            self._json({"ok": ok, "alive": eng.overlay.alive(), "error": eng.overlay.last_error})
            return

        # ---- memory
        if path == "/api/memory":
            text = str(body.get("text") or "")[:4000]
            enabled = bool(body.get("enabled", True))
            save_settings({"memory_text": text, "memory_enabled": enabled})
            eng.bus.publish("memory.changed", _memory_summary())
            self._json({"ok": True, "memory": _memory_summary()})
            return

        # ---- capture restart
        if path == "/api/capture/restart":
            ok = eng.restart_capture()
            self._json({"ok": ok, "error": eng.capture_error})
            return

        if path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        self._error("Not found", 404)

    def _overlay_demo(self) -> bool:
        eng = self.engine
        ok = eng.overlay.start()
        if not ok:
            return False
        time.sleep(0.05)
        eng.overlay.clear()
        eng.overlay.draw({"verb": "box", "args": {"x": 340, "y": 220, "w": 420, "h": 140, "label": "Jarvis overlay is live", "color": "#22d3ee", "id": "demo_box"}}, 4500)
        eng.overlay.draw({"verb": "circle", "args": {"x": 900, "y": 400, "r": 46, "label": "I can point here", "color": "#fb7185"}}, 4500)
        eng.overlay.draw({"verb": "step", "args": {"n": 1, "x": 300, "y": 520, "label": "Step badges guide you", "color": "#f97316"}}, 4500)
        return True

    # ------------------------------------------------------------- DELETE
    def _handle_delete(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        eng = self.engine
        m = re.fullmatch(r"/api/providers/([a-z0-9\-]+)/key", path)
        if m:
            pid = m.group(1)
            removed = vault.delete(pid)
            invalidate_status(pid)
            eng.bus.publish("vault.changed", {"changed": pid})
            self._json({"ok": True, "removed": removed})
            return
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9\-]+)", path)
        if m:
            ok = delete_task(m.group(1))
            self._json({"ok": ok})
            return
        if path == "/api/memory":
            save_settings({"memory_text": ""})
            eng.bus.publish("memory.changed", _memory_summary())
            self._json({"ok": True, "memory": _memory_summary()})
            return
        self._error("Not found", 404)


def _sanitize_settings_patch(patch: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "provider", "model", "mode", "theme", "auto_minimize", "start_minimized", "use_control_names", "fast_checker", "auto_command_bar", "confirm_risky",
        "confirm_every_action", "paste_typing", "confirm_enter_always", "privacy_shield", "private_windows", "private_log", "auto_clean", "sensitive_keywords",
        "max_turns", "max_seconds", "max_tokens", "fps", "max_edge", "jpeg_quality", "custom_base_url", "provider_base_urls",
        "live_speak", "local_provider", "local_model", "city", "call_me", "voice_engine", "fish_voice", "fish_voice_name", "fish_model", "auto_listen", "wake_on",
        "voice", "memory_enabled", "memory_text", "onboarded", "events_verbose", "hotkeys",
    }
    out: dict[str, Any] = {}
    for k, v in patch.items():
        if k not in allowed:
            continue
        if k in ("max_turns",):
            v = max(1, min(40, int(v)))
        elif k in ("max_seconds",):
            v = max(10, min(1200, float(v)))
        elif k in ("max_tokens",):
            v = max(150, min(4000, int(v)))
        elif k == "fps":
            v = max(0.5, min(8.0, float(v)))
        elif k in ("max_edge",):
            v = max(640, min(1920, int(v)))
        elif k == "jpeg_quality":
            v = max(40, min(95, int(v)))
        elif k == "sensitive_keywords":
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            elif isinstance(v, list):
                v = [str(x).strip() for x in v if str(x).strip()]
            else:
                continue
            v = v[:120]
        elif k == "voice":
            if not isinstance(v, dict):
                continue
        elif k == "custom_base_url":
            v = str(v or "").strip()
            if v and not v.startswith(("http://", "https://")):
                continue
        elif k == "provider_base_urls":
            if not isinstance(v, dict):
                continue
            clean: dict[str, str] = {}
            for pk, pv in v.items():
                pv = str(pv or "").strip()
                if pk not in PROVIDER_BY_ID:
                    continue
                if pv and not pv.startswith(("http://", "https://")):
                    continue
                clean[pk] = pv  # empty string = go back to the built-in address
            v = clean
        out[k] = v
    return out


# ============================================================================
# Server factory / main
# ============================================================================
class StudioServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, engine: Engine, shutdown_event: threading.Event | None = None, quiet: bool = True):
        super().__init__(addr, handler)
        self._shutdown_event = shutdown_event
        self.quiet = quiet

    def handle_error(self, request, client_address) -> None:  # noqa: D401
        """Ignore normal browser disconnects; log anything else to the error log."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            with (LOGS_DIR / "server-errors.log").open("a", encoding="utf-8") as fh:
                fh.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] request from {client_address}\n")
                fh.write(traceback.format_exc())
        except Exception:
            pass


def pick_port(preferred: int = SERVER_PORT) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def make_server(engine: Engine, port: int | None = None, *, shutdown_event: threading.Event | None = None, quiet: bool = True) -> tuple[StudioServer, int]:
    port = port or pick_port()

    class Handler(StudioHandler):
        pass

    Handler.engine = engine
    engine.port = engine.globe.app_port = port
    srv = StudioServer(("127.0.0.1", port), Handler, engine, shutdown_event=shutdown_event, quiet=quiet)
    return srv, int(srv.server_address[1])
