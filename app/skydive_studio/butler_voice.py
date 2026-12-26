"""Jarvis's voice.

Fish Audio (online, the user's own key and own designed voice) -> Deep (Kokoro, on this computer) -> the Windows voice.
Only the words that are spoken go to Fish. The Deep voice is a mix of Kokoro's stock British voices; no person is copied.
"""
from __future__ import annotations

import hashlib
import json
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import BUNDLED_MODELS_DIR, DATA_DIR, MODELS_DIR, flog, load_settings

RATE = 24000
FISH = "https://api.fish.audio"
FISH_MODELS = ("s3-pro-free", "s3-pro")
BLEND = (("bm_lewis", 0.65), ("bm_daniel", 0.35))
LOWER = 0.944  # about one semitone deeper
READY = ["Yes, sir.", "One moment, sir.", "Done, sir.", "Certainly, sir.", "At once, sir.", "Good morning, sir.", "Good afternoon, sir.",
         "Good evening, sir.", "I am listening, sir.", "Volume up, sir.", "Volume down, sir.", "Noted, sir.",
         "Your hand moves the mouse now, sir.", "Pinch to click.", "Close your fist and move it to turn the globe, sir.", "Say Hey Jarvis when you need me.", "Yes, sir?", "At your service, sir.", "Everything is ready.", "I am still here, sir.", "I shall remember that, sir.", "The camera is off, sir.", "The globe is closed, sir.", "Shall I go ahead, sir?", "I could not do that, sir.",
         "Working on this laptop only, sir.", "Gemini Live is my main mode again, sir.", "Your time is up, sir.",
         "Scrolled down.", "Scrolled up.", "New tab.", "Tab closed.", "Copied.", "Pasted.", "Saved.", "Undone."]


def sentences(text: str) -> tuple[list[str], str]:
    """Finished sentences, and the rest that is still growing."""
    out, start = [], 0
    for m in re.finditer(r"(?<=[.!?\u0964])[\"\u201d']?\s+|\n+", text):
        part = text[start:m.end()].strip()
        if re.search(r"\b(?:Mr|Mrs|Ms|Dr|Rs|No|St|vs|approx)\.$", part):
            continue
        if part:
            out.append(part)
        start = m.end()
    return out, text[start:]


# ------------------------------------------------------------------ Fish
class FishError(RuntimeError):
    pass


def _fish_key() -> str:
    from .vault import vault

    try:
        return vault.get("fish") or ""
    except Exception:
        return ""


def _fish_why(code: int) -> str:
    return {401: "Fish did not accept the key.", 402: "Fish says the credit or the spending limit is used up.",
            429: "Fish is busy or the free limit is reached."}.get(code, f"Fish answered with error {code}.")


def fish_voices() -> list[dict]:
    """Only the voices the user made in his own Fish account."""
    import httpx

    key = _fish_key()
    if not key:
        raise FishError("Add your Fish key first.")
    try:
        r = httpx.get(FISH + "/model", params={"self": "true", "page_size": 30}, headers={"Authorization": f"Bearer {key}"}, timeout=15)
    except httpx.HTTPError as exc:
        raise FishError("Fish could not be reached. Check the internet.") from exc
    if r.status_code != 200:
        raise FishError(_fish_why(r.status_code))
    return [{"id": str(v.get("_id") or v.get("id")), "name": str(v.get("title") or "Voice")[:60]} for v in (r.json().get("items") or [])]


def fish_pcm(text: str, voice: str, model: str) -> bytes:
    import httpx

    key = _fish_key()
    if not key or not voice:
        raise FishError("Fish is not set up.")
    try:
        r = httpx.post(FISH + "/v1/tts", headers={"Authorization": f"Bearer {key}", "model": model if model in FISH_MODELS else FISH_MODELS[0]},
                       json={"text": text, "reference_id": voice, "format": "pcm", "sample_rate": RATE, "latency": "balanced"}, timeout=httpx.Timeout(12, connect=5))
    except httpx.HTTPError as exc:
        raise FishError("Fish could not be reached.") from exc
    if r.status_code != 200:
        raise FishError(_fish_why(r.status_code))
    return r.content[: len(r.content) // 2 * 2]


# ------------------------------------------------------------------ Deep (Kokoro)
def deep_dir() -> Path | None:
    for d in (BUNDLED_MODELS_DIR / "kokoro", MODELS_DIR / "kokoro", Path(__file__).resolve().parents[2] / "models" / "kokoro"):
        if (d / "kokoro-v1.0.int8.onnx").is_file() and (d / "voices-v1.0.bin").is_file():
            return d
    return None


class Deep:
    def __init__(self) -> None:
        self._k: Any = None
        self._style: Any = None
        self._lock = threading.Lock()

    def pcm(self, text: str) -> bytes:
        import numpy as np

        with self._lock:
            if self._k is None:
                d = deep_dir()
                if d is None:
                    raise RuntimeError("the Deep voice files are missing")
                from kokoro_onnx import Kokoro

                self._k = Kokoro(str(d / "kokoro-v1.0.int8.onnx"), str(d / "voices-v1.0.bin"))
                self._style = sum(w * self._k.get_voice_style(n) for n, w in BLEND).astype(np.float32)
            a, sr = self._k.create(text, voice=self._style, speed=1.0, lang="en-gb")
        n = int(len(a) / LOWER * RATE / sr)
        b = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a)
        top = float(np.abs(b).max() or 1.0)
        return (b / top * 0.8 * 32767).astype("<i2").tobytes()


DEEP = Deep()


def _name(kind: str, text: str) -> str:
    return hashlib.sha1(f"{kind}|{text}".encode()).hexdigest()[:20] + ".pcm"


class Butler:
    """One voice for the whole app. say() never blocks. While he talks, the microphone sends silence."""

    TAIL_S = 0.35

    def __init__(self, on_state: Callable[[bool], None] | None = None, notice: Callable[[str], None] | None = None) -> None:
        self.on_state, self.notice = on_state, notice or (lambda t: None)
        self._q: "queue.Queue[tuple[int, str]]" = queue.Queue()
        self._gen, self._pending = 0, 0
        self._buf, self._lock = bytearray(), threading.Lock()
        self._out: Any = None
        self._last, self._fish_off, self._said = 0.0, 0.0, False
        self.level, self.used, self.muted = 0.0, "", False
        self._grow = ""
        self._worker: threading.Thread | None = None
        self._speaking = False
        self.sink: Callable[[bytes], None] | None = None  # tests

    # ---- what to say
    def say(self, text: str) -> None:
        from .voice import clean_for_speech

        t = clean_for_speech(text)
        if not t or self.muted:
            return
        done, rest = sentences(t)
        for part in done + ([rest] if rest.strip() else []):
            self._put(part.strip())

    def grow(self, piece: str) -> None:
        """Words that arrive bit by bit from Gemini: speak each sentence as soon as it is complete."""
        self._grow += piece
        done, self._grow = sentences(self._grow)
        for part in done:
            self.say(part)

    def flush(self) -> None:
        rest, self._grow = self._grow, ""
        if rest.strip():
            self.say(rest)

    def _put(self, text: str) -> None:
        with self._lock:
            self._pending += 1
            gen = self._gen
        self._q.put((gen, text))
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, name="jarvis-voice", daemon=True)
            self._worker.start()

    def hush(self) -> None:
        self._grow = ""
        with self._lock:
            self._gen += 1
            self._buf.clear()

    # ---- making the sound
    def make(self, text: str) -> bytes:
        s = load_settings()
        want = str(s.get("voice_engine") or "auto")
        voice, model = str(s.get("fish_voice") or ""), str(s.get("fish_model") or FISH_MODELS[0])
        if want in ("auto", "fish", "gemini") and voice and time.monotonic() > self._fish_off and _fish_key():
            f = DATA_DIR / "voice-cache" / _name("fish" + voice, text)
            if f.is_file():
                self.used = "fish"
                return f.read_bytes()
            try:
                pcm = fish_pcm(text, voice, model)
                self.used = "fish"
                if len(text) <= 60:
                    f.parent.mkdir(exist_ok=True)
                    f.write_bytes(pcm)
                return pcm
            except FishError as exc:
                self._fish_off = time.monotonic() + 300
                flog(f"VOICE fish off for 5 minutes: {exc}")
                self.notice(f"{exc} I am using the voice on this laptop for now.")
        d = deep_dir()
        if d is not None:
            f = d / "ready" / _name("deep", text)
            if f.is_file():
                self.used = "deep"
                return f.read_bytes()
        try:
            pcm = DEEP.pcm(text)
            self.used = "deep"
            return pcm
        except Exception as exc:
            flog(f"VOICE deep failed: {type(exc).__name__}: {str(exc)[:160]}")
            self.used = "windows"
            return _windows_pcm(text)

    def _run(self) -> None:
        while True:
            try:
                gen, text = self._q.get(timeout=20)
            except queue.Empty:
                return
            pcm = b""
            try:
                if gen == self._gen:
                    t = time.monotonic()
                    pcm = self.make(text)
                    flog(f"VOICE {self.used} letters={len(text)} made in {time.monotonic() - t:.2f}s")
            except Exception as exc:
                flog(f"VOICE failed: {type(exc).__name__}: {str(exc)[:160]}")
            if pcm and gen == self._gen:
                self.play(pcm + b"\0" * (RATE // 6 * 2))
            with self._lock:
                self._pending = max(0, self._pending - 1)

    # ---- playing
    def _open(self) -> Any:
        import sounddevice as sd  # type: ignore

        out = sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=1200, callback=self._fill)
        out.start()
        return out

    def _fill(self, data, frames, t=None, status=None) -> None:
        n = frames * 2
        with self._lock:
            part = bytes(self._buf[:n])
            del self._buf[:n]
        if part:
            self._last = time.monotonic()
            m = memoryview(part[: len(part) // 2 * 2]).cast("h")
            self.level = min(1.0, max(map(abs, m[::8]), default=0) / 26000)
        else:
            self.level = 0.0
        data[:] = part + b"\0" * (n - len(part))

    def play(self, pcm: bytes) -> None:
        if self.sink is not None:
            self.sink(pcm)
            return
        if self._out is None:
            self._out = self._open()
        self._last = time.monotonic()
        with self._lock:
            self._buf += pcm
        if not self._speaking:
            self._speaking = True
            threading.Thread(target=self._watch, name="jarvis-voice-state", daemon=True).start()

    def _watch(self) -> None:
        if self.on_state:
            self.on_state(True)
        while self.talking:
            time.sleep(0.05)
        self._speaking = False
        if self.on_state:
            self.on_state(False)

    @property
    def talking(self) -> bool:
        with self._lock:
            waiting = bool(self._buf)
        return self._out is not None and (waiting or time.monotonic() - self._last < self.TAIL_S)

    @property
    def busy(self) -> bool:
        return self.talking or self._pending > 0

    def close(self) -> None:
        self.hush()
        out, self._out = self._out, None
        if out is not None:
            try:
                out.close()
            except Exception:
                pass


def _windows_pcm(text: str) -> bytes:
    """Last way: the voice that comes with Windows."""
    if sys.platform != "win32":
        return b""
    import tempfile
    import wave

    import pythoncom  # type: ignore
    import win32com.client  # type: ignore

    pythoncom.CoInitialize()
    p = Path(tempfile.gettempdir()) / "jarvis-say.wav"
    try:
        fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
        fmt.Type = 26  # 24 kHz, 16 bit, mono
        st = win32com.client.Dispatch("SAPI.SpFileStream")
        st.Format = fmt
        st.Open(str(p), 3)
        v = win32com.client.Dispatch("SAPI.SpVoice")
        v.AudioOutputStream = st
        v.Speak(text)
        st.Close()
        with wave.open(str(p)) as w:
            return w.readframes(w.getnframes())
    finally:
        p.unlink(missing_ok=True)
        pythoncom.CoUninitialize()


class Speaker:
    """The part of voice.Speaker the engine uses, with Jarvis's voice behind it."""

    def __init__(self, butler: Butler) -> None:
        self.b = butler
        self.last_error: str | None = None

    @property
    def speaking(self) -> bool:
        return self.b.busy

    def speak(self, text: str, voice: str | None = None, rate: float = 1.0, volume: int = 100) -> None:
        if load_settings().get("voice", {}).get("tts_enabled", True):
            self.b.say(text)

    def stop(self) -> None:
        self.b.hush()


def prepare(folder: Path) -> int:
    """Make the short everyday answers once, so that they come at once."""
    out = folder / "ready"
    out.mkdir(exist_ok=True)
    for t in READY:
        (out / _name("deep", t)).write_bytes(DEEP.pcm(t))
    (out / "list.json").write_text(json.dumps(READY, indent=1), encoding="utf-8")
    return len(READY)
