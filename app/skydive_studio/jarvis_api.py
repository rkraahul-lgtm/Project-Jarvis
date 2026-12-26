"""The addresses the Jarvis console uses, on this computer only."""
from __future__ import annotations

import threading
import time
from typing import Any

from . import butler_voice, skills
from .config import flog, load_settings, save_settings
from .vault import VaultError, vault


def status(eng) -> dict[str, Any]:
    from .engine import _is_studio_foreground

    s = load_settings()
    live = eng.gemini_live
    return {
        "now": time.time(), **skills.power(), "weather": eng.skills.sky(), "city": s.get("city") or "",
        "timers": sorted([{"at": t["at"], "text": t["text"]} for t in eng.skills.timers], key=lambda t: t["at"])[:4],
        "brain": s.get("brain"), "live": bool(live is not None and live.on), "paused": bool(live is not None and live.paused),
        "listening": bool(live is not None and live.on) or eng.voice._ptt_active or eng.voice._mode == "continuous",
        "wake": eng.wake.on, "notes": eng.skills.notes(), "listen_error": eng.listen_error or (eng.wake.error if eng.wake.wanted() else ""), "starting": eng.listen_starting, "label": eng.state.get("live_label") or "", "level": round(eng.butler.level, 3), "talking": eng.butler.talking, "voice_used": eng.butler.used,
        "hand": eng.hands.mode, "globe_ready": eng.globe.installed, "globe_open": eng.globe.open_, "front": _is_studio_foreground(),
        "allowed": not eng.missing_permissions("drive"), "gemini_key": vault.has("gemini"), "fish_key": vault.has("fish"),
        "deep": butler_voice.deep_dir() is not None, "call_me": s.get("call_me") or "sir",
    }


def get(eng, name: str, qs: dict) -> tuple[dict, int]:
    if name == "status":
        eng.page_seen = time.monotonic()
        return {"ok": True, **status(eng)}, 200
    if name == "level":
        return {"ok": True, "level": round(eng.butler.level, 3), "mic": round(float(eng.voice._level), 3)}, 200
    if name == "fish":
        try:
            return {"ok": True, "voices": butler_voice.fish_voices()}, 200
        except butler_voice.FishError as exc:
            return {"ok": False, "error": str(exc)}, 400
    return {"ok": False, "error": "Not found"}, 404


def post(eng, name: str, body: dict) -> tuple[dict, int]:
    try:
        if name == "tell":
            return {"ok": True, **eng.tell(str(body.get("text") or ""))}, 200
        if name == "listen":
            ok, msg = eng.listen(bool(body.get("on")))
            return {"ok": ok, "message": msg, "error": "" if ok else msg}, 200
        if name == "brain":
            return {"ok": True, "message": eng.set_brain("local" if body.get("to") == "local" else "gemini")}, 200
        if name == "skill":
            say = eng.skills.run(str(body.get("action") or ""), str(body.get("value") or ""))
            eng.answer(say)
            return {"ok": True, "say": say}, 200
        if name == "hand":
            return {"ok": True, "moved": eng.hands.feed(body)}, 200
        if name == "note":
            flog("HAND " + str(body.get("text") or "")[:200])
            return {"ok": True}, 200
        if name == "pilot":
            who = str(body.get("flight") or "")[:12]
            eng.answer((f"I cannot find flight {who} in the air now" if who else "I could not find a plane there just now") + f", {eng.skills.sir()}.")
            return {"ok": True}, 200
        if name == "handmode":
            return {"ok": True, "mode": eng.hands.set(str(body.get("mode") or "off"))}, 200
        if name == "fishkey":
            key = str(body.get("key") or "").strip()
            if key:
                vault.set("fish", key, label="Fish Audio")
            else:
                vault.delete("fish")
                save_settings({"fish_voice": "", "fish_voice_name": ""})
            eng.butler._fish_off = 0.0
            return {"ok": True}, 200
        if name == "hear":
            eng.butler._fish_off = 0.0
            threading.Thread(target=eng.answer, args=(f"At your service, {eng.skills.sir()}. Everything is ready.",), daemon=True).start()
            return {"ok": True}, 200
        if name == "quit":
            ev = getattr(eng, "shutdown_event", None)
            if ev is not None:
                ev.set()
            return {"ok": True}, 200
    except skills.SkillError as exc:
        eng.answer(str(exc))
        return {"ok": False, "error": str(exc)}, 200
    except (ValueError, VaultError, RuntimeError, LookupError) as exc:
        return {"ok": False, "error": str(exc)}, 400
    return {"ok": False, "error": "Not found"}, 404
