"""OpenCode helpers for Jarvis (1.0.36): cloud speech-to-text and the fast checker.

Both use the OpenCode key the user saved in Provider Center > OpenCode.
The key is read from the environment (the vault puts it there); it is never
logged. Both are optional: on any error Jarvis falls back to the local
speech model and to the normal AI model.

Endpoints (from OpenCode's Console models page, 21 Dec 2026):
  speech:  POST https://opencode.ai/inference/openai/v1/audio/transcriptions  (whisper-large-v3-turbo)
  checker: POST https://opencode.ai/inference/systemone/v1/systemone          (gemini-decision-1)
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import struct
import time
from typing import Any

OPENCODE_ROOT = "https://opencode.ai/inference"
SPEECH_URL = OPENCODE_ROOT + "/openai/v1/audio/transcriptions"
SPEECH_MODEL = "whisper-large-v3-turbo"
DECIDE_URL = OPENCODE_ROOT + "/systemone/v1/systemone"
DECIDE_MODEL = "gemini-decision-1"

last_speech: dict[str, Any] = {}


_refused_hash: str | None = None  # 1.0.38: a key OpenCode refused (401/403) is not tried again until it changes


def _hash(k: str) -> str:
    return hashlib.sha256(k.encode("utf-8")).hexdigest()


def opencode_key() -> str | None:
    k = (os.environ.get("OPENCODE_API_KEY") or "").strip()
    if not k or (_refused_hash is not None and _hash(k) == _refused_hash):
        return None
    return k


def key_refused() -> bool:
    k = (os.environ.get("OPENCODE_API_KEY") or "").strip()
    return bool(k) and _refused_hash is not None and _hash(k) == _refused_hash


def _mark_refused(key: str) -> None:
    global _refused_hash
    _refused_hash = _hash(key)
    try:
        from .config import flog
        flog("OPENCODE key refused (401/403): fast speech and checker are off until a new key is saved")
    except Exception:
        pass


def _wav_bytes(audio, rate: int = 16000) -> bytes:
    """16-bit mono WAV from float samples (-1..1)."""
    import numpy as np  # type: ignore

    a = np.asarray(audio, dtype=np.float32).reshape(-1)
    a = np.clip(a, -1.0, 1.0)
    pcm = (a * 32767.0).astype("<i2").tobytes()
    head = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(pcm))
    return head + pcm


def cloud_transcribe(audio, language: str = "en", timeout: float = 8.0) -> str:
    """Speech to text through OpenCode. Raises on any problem (caller falls back)."""
    import httpx  # type: ignore

    key = opencode_key()
    if not key:
        raise RuntimeError("no OpenCode key")
    lang = (language or "en").lower().split("-")[0]
    data = {"model": SPEECH_MODEL, "response_format": "json", "temperature": "0"}
    if lang in ("en", "hi"):
        data["language"] = lang  # "auto" and mixed: let the model detect
    t0 = time.monotonic()
    files = {"file": ("speech.wav", io.BytesIO(_wav_bytes(audio)), "audio/wav")}
    r = httpx.post(SPEECH_URL, headers={"Authorization": f"Bearer {key}"}, data=data, files=files,
                   timeout=httpx.Timeout(timeout, connect=4.0))
    last_speech.update(status=r.status_code, ms=int((time.monotonic() - t0) * 1000))
    if r.status_code in (401, 403):
        _mark_refused(key)
    if r.status_code >= 400:
        raise RuntimeError(f"OpenCode speech returned HTTP {r.status_code}")
    try:
        body = r.json()
        text = body.get("text") if isinstance(body, dict) else None
    except Exception:
        text = r.text
    if not isinstance(text, str):
        raise RuntimeError("OpenCode speech gave no text")
    text = " ".join(text.split())
    # 1.0.44: with "auto", the speech model sometimes guessed Portuguese or Urdu
    # script for English speech (log 21 Dec 14:16-14:17). If the words are not
    # plain English letters or Hindi (Devanagari), hear it again as English.
    if lang not in ("en", "hi") and _wrong_script(text):
        data["language"] = "en"
        files = {"file": ("speech.wav", io.BytesIO(_wav_bytes(audio)), "audio/wav")}
        r2 = httpx.post(SPEECH_URL, headers={"Authorization": f"Bearer {key}"}, data=data, files=files,
                        timeout=httpx.Timeout(timeout, connect=4.0))
        if r2.status_code < 400:
            try:
                t2 = r2.json().get("text")
            except Exception:
                t2 = None
            if isinstance(t2, str) and t2.strip():
                text = " ".join(t2.split())
    return text


def _wrong_script(text: str) -> bool:
    """True when a letter is neither plain English (A-Z) nor Hindi (Devanagari)."""
    for ch in text or "":
        if ch.isalpha() and not (ch.isascii() or "\u0900" <= ch <= "\u097f"):
            return True
    return False


# ------------------------------------------------------------------ fast checker
class OpenCodeDecider:
    """Upstream `Decider` interface (decide(questions, text, images, state)) on
    OpenCode's System One endpoint. Answers yes/no, choice and score questions
    such as "did the last step work?" in a fraction of a normal AI turn."""

    def __init__(self, model: str = DECIDE_MODEL, key: str | None = None, url: str = DECIDE_URL) -> None:
        self.model = model
        self.key = key
        self.url = url
        self.name = f"opencode:{model}"

    async def decide(self, questions, *, text: str = "", images=(), state=None):
        if not questions:
            return []
        import httpx  # type: ignore
        from openskydive.decide.structured import answers, levels, validate  # type: ignore

        validate(questions)
        key = self.key or opencode_key()
        if not key:
            raise RuntimeError("no OpenCode key")
        items: dict[str, dict] = {}
        for q in questions:
            if q.kind == "predicate":
                items[q.name] = {"type": "noul", "instructions": q.instructions}
            elif q.kind == "choice":
                items[q.name] = {"type": "choice", "instructions": q.instructions,
                                 "criteria": {o: o for o in q.options}}
            else:
                items[q.name] = {"type": "score", "instructions": q.instructions, "criteria": levels(q)}
        evidence = json.dumps({"text": text, "context": state or {}})
        st: list[Any] = [{"type": "text", "text": evidence}]
        for f in list(images)[:2]:
            st.append({"type": "image_url",
                       "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f.jpeg).decode("ascii")}})
        body = {"model": self.model, "state": st, "questions": items}
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=3.0)) as client:
            r = await client.post(self.url, json=body, headers={"Authorization": f"Bearer {key}"})
        if r.status_code in (401, 403):
            _mark_refused(key)
        if r.status_code >= 400:
            raise RuntimeError(f"OpenCode checker returned HTTP {r.status_code}")
        rows = []
        for name, row in (r.json().get("answers") or {}).items():
            if not isinstance(row, dict):
                continue
            if row.get("type") == "noul":
                row = {"type": "predicate", "probability": row.get("noul")}
            rows.append(dict(row, name=name))
        return answers(questions, rows, self.name, t0)
