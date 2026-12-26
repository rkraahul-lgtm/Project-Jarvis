"""Models on this computer (1.0.57): which one is loaded, can it see pictures, and a lighter way to ask it.

A laptop needs 40 to 60 seconds to read one screen picture and the long instructions (log 23 Dec 14:53 to
14:59). The names of the buttons and boxes come from Windows for free, so a local model gets those, and a
picture only when there are few names. This also lets models work that cannot see pictures.
"""
from __future__ import annotations

import re

from .config import flog

LOCAL = ("lmstudio", "ollama", "vllm", "custom")
_NO_PICTURE = ("\nThere is NO picture this time. Work with the numbered control list above: press #N, type #N \"text\", "
               "and shortcut keys. Do not use coordinates. The list is the newest state of the screen: use it to check your work.")


def info(pid: str) -> dict:
    """{"name", "vision": True / False / None (not known), "loaded": bool or None}. Never raises."""
    from . import providers as prov

    out: dict = {"name": "", "vision": None, "loaded": None}
    if pid != "lmstudio":
        return out
    try:
        base = prov.base_for(pid).rstrip("/").removesuffix("/v1")
        key = prov._key_for(pid)
        data = prov._http_json(base + "/api/v0/models", {"Authorization": f"Bearer {key}"} if key else None, 4.0)
        rows = [m for m in (data or {}).get("data") or [] if m.get("type") in ("llm", "vlm")]
        up = [m for m in rows if m.get("state") == "loaded"]
        out["loaded"] = bool(up)
        if up:
            out["name"], out["vision"] = str(up[0].get("id") or ""), up[0].get("type") == "vlm"
    except Exception as exc:
        flog(f"LOCAL model info not available: {type(exc).__name__}")
    return out


def why(error: str, name: str = "Your model") -> str:
    """A plain reason for a failed job."""
    low = (error or "").lower()
    if "image" in low and ("support" in low or "vision" in low):
        return f"{name} cannot see pictures, and this window gives too few button names. Load a vision model."
    if "readtimeout" in low or "took longer" in low or "timed out" in low:
        return f"{name} was too slow to answer."
    if "unloaded" in low or "terminated" in low or "no models loaded" in low or "model_not_found" in low:
        return f"{name} was closed in its program. Load it again."
    if "connect" in low:
        return f"{name} does not answer. Start its server."
    if "401" in low or "403" in low or "not signed in" in low:
        return f"{name} refused the sign-in or key."
    if "429" in low or "limit" in low:
        return f"{name}: the limit of your plan is reached."
    return f"{name} could not do it: {error[:140]}"


class Lite:
    """Around a local provider: names first, a picture only when needed."""

    def __init__(self, inner, vision: bool | None) -> None:
        self._p, self._vision = inner, vision

    def __getattr__(self, name):
        return getattr(self._p, name)

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        from openskydive.types import Message

        names = len(re.findall(r"(?m)^\s*#\d+ [a-z]", str(messages[-1].content))) if messages else 0
        if images and (names >= 6 or self._vision is False):
            last = messages[-1]
            messages = [*messages[:-1], Message(last.role, str(last.content) + _NO_PICTURE)]
            images = ()
        flog(f"LOCAL ask: names={names} picture={bool(images)} letters={sum(len(str(m.content)) for m in messages)}")
        async for part in self._p.stream(messages, images=images, tools=tools, max_tokens=max(max_tokens, 1500)):
            yield part


def patient() -> None:
    """Local servers may think longer than 60 s. Internet providers keep their limit."""
    import httpx
    from openskydive.providers import _http

    if getattr(_http, "_fd_patient", False):
        return
    real = _http.client

    def client(base_url: str = ""):
        c = real(base_url)
        try:
            if _http._is_loopback(httpx.URL(base_url).host):
                c.timeout = httpx.Timeout(connect=10.0, read=240.0, write=30.0, pool=10.0)
        except Exception:
            pass
        return c
    _http.client = client
    _http._fd_patient = True
