"""Two-way voice: local speech recognition, natural TTS and continuous listening.

* Speech-to-text: faster-whisper ``tiny.en`` running on this PC (CPU). Audio
  never leaves the machine.
* Text-to-speech: Windows SAPI voices (Zira, David or any installed voice).
* Listening: energy-based voice activity detection with wake word, a short
  follow-up window after each answer (so the conversation flows naturally),
  push-to-talk, and stop/pause voice commands.
"""
from __future__ import annotations

import queue
import re
import sys
import threading
import time
import warnings
from typing import Any, Callable

from .config import BUNDLED_MODELS_DIR, MODELS_DIR, default_voice_settings, load_settings

warnings.filterwarnings("ignore")

_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n+")


# ---------------------------------------------------------------------------
# 1.0.29: spelled-out email addresses.
# Speech-to-text writes "R, K, R, W, H, L, at the rate gmail dot com". Typed as it is, that is not an
# email address. This joins the spelled letters into name@example.com before the task text is used.
# It only acts when a domain follows ("gmail.com" or "gmail dot com"), so "interest at the rate of 12
# percent" is left alone, and an address that is already written correctly is never touched.
# ---------------------------------------------------------------------------
_EM_DIGITS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
              "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_EM_SPECIAL = {"dot": ".", "underscore": "_", "dash": "-", "hyphen": "-"}
_EM_DOMAIN = r"[A-Za-z0-9][A-Za-z0-9-]*(?:(?:\s+dot\s+|\.)[A-Za-z]{2,})+"
_EM_PROVIDERS = r"(?:gmail|googlemail|yahoo|outlook|hotmail|rediffmail|icloud|protonmail|proton|live|msn)"
# "at the rate" / "at sign" always mean @ when a domain follows. A bare "at" counts only before a known
# mail provider, and then the letters before it must clearly be spelled out (checked later).
_EM_AT_RE = re.compile(
    r"\bat\s+(?:the\s+)?rate(?:\s+of)?[\s,]+(?=" + _EM_DOMAIN + r")"
    r"|\bat\s+(?:the\s+)?(?:sign|symbol)[\s,]+(?=" + _EM_DOMAIN + r")"
    r"|(?P<bare>\bat\s+)(?=" + _EM_PROVIDERS + r"(?:\s+dot\s+|\.)[A-Za-z]{2,})",
    re.I,
)
_EM_WORD = re.compile(r"[A-Za-z0-9]+")
_EM_GAP = re.compile(r"^[\s,.\-]*$")
_EM_DOM_AT = re.compile(r"\s*(" + _EM_DOMAIN + r")", re.I)


def _em_join(work: str, start: int, end: int, bare: bool) -> tuple[str, int] | None:
    """Try to turn the spelled letters before work[start:end] (the "@" or "at the rate") into one address."""
    dm = _EM_DOM_AT.match(work, end)
    if not dm:
        return None
    left = work[:start]
    toks = list(_EM_WORD.finditer(left))
    if not toks or not _EM_GAP.match(left[toks[-1].end():]):
        return None
    accepted: list[tuple[int, str, str]] = []   # (start, kind, value), collected from the right
    right_special = False
    for n in range(len(toks) - 1, -1, -1):
        t = toks[n]
        if n < len(toks) - 1 and not _EM_GAP.match(left[t.end():toks[n + 1].start()]):
            break
        w = t.group(0)
        lw = w.lower()
        if lw in _EM_SPECIAL:
            accepted.append((t.start(), "special", _EM_SPECIAL[lw]))
            right_special = True
        elif lw in _EM_DIGITS:
            accepted.append((t.start(), "single", _EM_DIGITS[lw]))
            right_special = False
        elif len(w) == 1:
            accepted.append((t.start(), "single", lw))
            right_special = False
        elif not accepted or right_special:
            # a longer word counts only right before "@", or when it sits next to dot / underscore / dash
            accepted.append((t.start(), "word", lw))
            right_special = False
        else:
            break
    if not accepted:
        return None
    accepted.reverse()
    # a lone lowercase "a" in front of spelled letters is the English word, not a letter
    if len(accepted) > 2 and accepted[0][1] == "single" and left[accepted[0][0]] == "a":
        accepted = accepted[1:]
    if accepted and accepted[0][1] == "special":
        accepted = accepted[1:]
    if not accepted:
        return None
    spelled = sum(1 for _, k, _v in accepted if k == "single") >= 2 or any(k == "special" for _, k, _v in accepted)
    if bare and not spelled:
        return None
    local = "".join(v for _, _k, v in accepted)
    if not re.search(r"[a-z0-9]", local):
        return None
    domain = re.sub(r"\s+dot\s+", ".", dm.group(1), flags=re.I).lower()
    out = work[: accepted[0][0]] + local + "@" + domain + work[dm.end():]
    return out, accepted[0][0] + len(local) + 1 + len(domain)


def fix_spoken_email(text: str) -> str:
    """Turn a spelled-out spoken email address into a real one. Safe to call twice."""
    if not text or ("@" not in text and not _EM_AT_RE.search(text)):
        return text
    work = text
    pos = 0
    guard = 0
    while guard < 20:
        guard += 1
        m = _EM_AT_RE.search(work, pos)
        i = work.find("@", pos)
        # A literal "@" counts only after a space or comma, so a finished address such as
        # first.last@example.com is never changed.
        while i >= 0 and not (i > 0 and (work[i - 1].isspace() or work[i - 1] == ",")):
            i = work.find("@", i + 1)
        if m is None and i < 0:
            break
        if m is not None and (i < 0 or m.start() <= i):
            start, end, bare = m.start(), m.end(), bool(m.group("bare"))
        else:
            start, end, bare = i, i + 1, False
        res = _em_join(work, start, end, bare)
        if res is None:
            pos = end
        else:
            work, pos = res
    return work


def clean_for_speech(text: str) -> str:
    t = str(text or "")
    t = re.sub(r"```.*?```", " ", t, flags=re.S)
    t = re.sub(r"[*_`#>|]+", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "link", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:1200]


def split_for_speech(text: str) -> list[str]:
    t = clean_for_speech(text)
    if not t:
        return []
    parts = [p.strip() for p in _SENTENCE_BREAK.split(t) if p.strip()]
    out: list[str] = []
    for p in parts:
        if len(p) > 320:
            words = p.split()
            cur = ""
            for w in words:
                if len(cur) + len(w) + 1 > 300:
                    out.append(cur)
                    cur = w
                else:
                    cur = (cur + " " + w).strip()
            if cur:
                out.append(cur)
        else:
            out.append(p)
    return out


# ------------------------------------------------------------------ TTS
class Speaker:
    """Serialized SAPI text-to-speech on a dedicated COM thread."""

    def __init__(self, on_state: Callable[[bool], None] | None = None) -> None:
        self.q: "queue.Queue[tuple[int, str, dict]]" = queue.Queue()
        self._gen = 0
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self.speaking = False
        self.on_state = on_state
        self.last_error: str | None = None

    def _ensure(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, name="skydive-tts", daemon=True)
            self._worker.start()

    def speak(self, text: str, voice: str | None = None, rate: float = 1.0, volume: int = 100) -> None:
        s = load_settings().get("voice", {})
        if s.get("tts", "sapi") == "none" or not s.get("tts_enabled", True):
            return
        chunks = split_for_speech(text)
        if not chunks:
            return
        self._ensure()
        with self._lock:
            gen = self._gen
        pick = voice or s.get("voice") or "Microsoft Zira Desktop"
        if not voice and s.get("voice_auto", True):
            try:  # 1.0.30: speak in an Indian English / Hindi voice when Windows has one installed
                ind = pick_indian_voice(text, _cached_voices())
                if ind:
                    pick = ind
            except Exception:
                pass
        if str(s.get("language") or "en").lower() != "en" and _DEVANAGARI.search(text or ""):
            try:  # Hindi text needs a Hindi voice, if Windows has one installed
                for v in list_sapi_voices():
                    if any(k in v["name"].lower() for k in ("hindi", "hemant", "kalpana")):
                        pick = v["name"]
                        break
            except Exception:
                pass
        opts = {"voice": pick, "rate": rate, "volume": volume, "tts": s.get("tts", "sapi")}
        for c in chunks:
            self.q.put((gen, c, dict(opts)))

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
        # Drop queued lines that belong to older generations.
        keep: list[tuple[int, str, dict]] = []
        try:
            while True:
                item = self.q.get_nowait()
                if item[0] == self._gen:
                    keep.append(item)
        except queue.Empty:
            pass
        for item in keep:
            self.q.put(item)
        if not keep and not self.speaking:
            self._set_state(False)

    def _set_state(self, value: bool) -> None:
        if self.speaking != value:
            self.speaking = value
            if self.on_state:
                try:
                    self.on_state(value)
                except Exception:
                    pass

    def _run_mac(self) -> None:
        """1.0.47: speech on a Mac with the built-in "say" command (Veena / Rishi are Indian voices)."""
        import subprocess
        while True:
            try:
                gen, text, opts = self.q.get(timeout=0.25)
            except queue.Empty:
                self._set_state(False)
                continue
            with self._lock:
                if gen != self._gen:
                    continue
            rate = max(90, min(400, int(round(185 * float(opts.get("rate", 1.0) or 1.0)))))
            args = ["/usr/bin/say", "-r", str(rate)]
            v = str(opts.get("voice") or "")
            if v and not v.lower().startswith("microsoft"):
                args += ["-v", v]
            self._set_state(True)
            try:
                p = subprocess.Popen(args + [text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                while p.poll() is None:
                    with self._lock:
                        stale = gen != self._gen
                    if stale:
                        p.terminate()
                        break
                    time.sleep(0.05)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                time.sleep(0.05)

    def _run(self) -> None:
        if sys.platform == "darwin":
            try:
                self._run_mac()
            finally:
                self._set_state(False)
            return
        try:
            import pythoncom  # type: ignore
            import win32com.client  # type: ignore

            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            tokens = voice.GetVoices()
            token_list = [tokens.Item(i) for i in range(tokens.Count)]
            while True:
                try:
                    gen, text, opts = self.q.get(timeout=0.25)
                except queue.Empty:
                    self._set_state(False)
                    continue
                with self._lock:
                    if gen != self._gen:
                        continue
                # Select voice by description.
                for tok in token_list:
                    try:
                        if tok.GetDescription().strip().casefold() == str(opts["voice"]).strip().casefold():
                            voice.Voice = tok
                            break
                    except Exception:
                        continue
                try:
                    voice.Rate = max(-10, min(10, int(round((float(opts["rate"]) - 1.0) * 5))))
                    voice.Volume = max(0, min(100, int(opts["volume"])))
                except Exception:
                    pass
                self._set_state(True)
                try:
                    voice.Speak(text, 1)  # asynchronous, queued
                    while True:
                        with self._lock:
                            stale = gen != self._gen
                        if stale:
                            try:
                                voice.Speak("", 3)  # purge this voice's queue
                            except Exception:
                                pass
                            break
                        try:
                            running = voice.Status.RunningState
                        except Exception:
                            running = 1
                        if running in (0, 1):  # finished / not speaking
                            break
                        time.sleep(0.045)
                except Exception as exc:
                    self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                    time.sleep(0.05)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
        finally:
            self._set_state(False)
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


_VOICES_CACHE: list[dict[str, str]] | None = None
_VOICES_LOGGED = False


def _cached_voices() -> list[dict[str, str]]:
    global _VOICES_CACHE, _VOICES_LOGGED
    if _VOICES_CACHE is None:
        _VOICES_CACHE = list_sapi_voices()
        if not _VOICES_LOGGED:
            _VOICES_LOGGED = True
            try:
                from .config import flog as _flog
                _flog("TTS voices installed: " + " | ".join(v["name"] for v in _VOICES_CACHE))
            except Exception:
                pass
    return _VOICES_CACHE


def pick_indian_voice(text: str, voices: list[dict[str, str]]) -> str | None:
    """Choose an Indian English or Hindi voice that is installed in Windows (None if there is none)."""
    names = [str(v.get("name") or "") for v in voices]
    hindi = [n for n in names if any(k in n.lower() for k in ("hindi", "hemant", "kalpana"))]
    en_in = [n for n in names if n not in hindi and ("english (india)" in n.lower() or any(k in n.lower() for k in ("heera", "neerja", "prabhat", "ravi")))]
    if _DEVANAGARI.search(text or "") and hindi:
        return hindi[0]
    for pref in ("heera", "neerja", "prabhat", "ravi"):
        for n in en_in:
            if pref in n.lower():
                return n
    return en_in[0] if en_in else None


def list_sapi_voices() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore

        pythoncom.CoInitialize()
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        tokens = voice.GetVoices()
        for i in range(tokens.Count):
            try:
                d = tokens.Item(i).GetDescription()
                out.append({"name": d, "label": d.replace("Microsoft ", "").replace(" Desktop", "")})
            except Exception:
                continue
        voice = tokens = None  # 1.0.58: free them here. COM stays open in this thread: closing it first broke memory (crash.log)
    except Exception:
        pass
    if not out:
        out = [{"name": "Microsoft Zira Desktop", "label": "Zira"}, {"name": "Microsoft David Desktop", "label": "David"}]
    return out


def synth_test_wav(text: str, path: str, voice_name: str | None = None) -> bool:
    """Synthesize a WAV file with SAPI (used for self-tests)."""
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore

        pythoncom.CoInitialize()
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        if voice_name:
            tokens = voice.GetVoices()
            for i in range(tokens.Count):
                if tokens.Item(i).GetDescription().strip().casefold() == voice_name.strip().casefold():
                    voice.Voice = tokens.Item(i)
                    break
        stream = win32com.client.Dispatch("SAPI.SpFileStream")
        stream.Open(path, 3, False)
        voice.AudioOutputStream = stream
        voice.Speak(text, 0)
        stream.Close()
        return True
    except Exception:
        return False
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


# ------------------------------------------------------------------ STT
# Speech-to-text models the user can choose. Sizes are the real download sizes (model.bin) from the model pages.
STT_MODELS = [
    {"id": "tiny.en", "label": "Tiny English - built in, fastest (English only)", "size": "about 75 MB, built in", "langs": ["en"]},
    {"id": "small.en", "label": "Small English - better for Indian accents (English only)", "size": "about 0.5 GB download", "langs": ["en"]},
    {"id": "small", "label": "Small - English + Hindi, balanced", "size": "about 0.5 GB download", "langs": ["en", "hi"]},
]
_STT_IDS = [m["id"] for m in STT_MODELS]
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
HINDI_NEEDS_MODEL = "Hindi needs a bigger voice model. Open Settings > Voice, choose 'Small', and press Download."


def _repo_dirname(name: str) -> str:
    try:
        from faster_whisper.utils import _MODELS  # type: ignore

        repo = _MODELS.get(name) or ""
    except Exception:
        repo = {"tiny.en": "Systran/faster-whisper-tiny.en", "small.en": "Systran/faster-whisper-small.en", "small": "Systran/faster-whisper-small",
                "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo"}.get(name, "")
    return "models--" + repo.replace("/", "--") if repo else ""


def _model_present(cache_dir, name: str) -> bool:
    d = _repo_dirname(name)
    if not d:
        return False
    try:
        return any((cache_dir / d / "snapshots").glob("*/model.bin"))
    except Exception:
        return False


class LocalWhisper:
    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()
        self.load_error: str | None = None
        self.model_name = "tiny.en"
        self.dl: dict[str, Any] = {"id": "", "state": "idle", "message": ""}

    # -- which folder holds a model
    def _cache_for(self, name: str):
        cache_dir = MODELS_DIR / "whisper"
        if name == "tiny.en":
            bundled = BUNDLED_MODELS_DIR / "whisper"
            try:
                has_local = any(cache_dir.glob("models--*"))
                if not has_local and any(bundled.glob("models--*")):
                    cache_dir = bundled
            except Exception:
                pass
        return cache_dir

    def wanted(self) -> str:
        v = load_settings().get("voice", {})
        lang = str(v.get("language") or "en").lower().strip()
        want = str(v.get("stt_model") or "tiny.en")
        have_small_en = _model_present(self._cache_for("small.en"), "small.en")
        have_small = _model_present(self._cache_for("small"), "small")
        if lang == "en":
            # 1.0.30: plain English uses Small English when it is downloaded (it copes with Indian accents much
            # better than Tiny). Otherwise the built-in Tiny English. English never goes through the Hindi model.
            return "small.en" if (want in ("small.en", "small") and have_small_en) else "tiny.en"
        # Hindi or English+Hindi needs the multilingual Small model.
        if have_small:
            return "small"
        return "tiny.en"  # not downloaded: Tiny answers with a clear "please download" message

    def load(self):
        with self._lock:
            want = self.wanted()
            if self._model is not None and self.model_name == want:
                return self._model
            from faster_whisper import WhisperModel  # type: ignore

            cache = str(self._cache_for(want))
            ctype = "float32" if want == "tiny.en" else "int8"
            self._model = WhisperModel(want, device="cpu", compute_type=ctype, download_root=cache, cpu_threads=max(4, min(8, (__import__("os").cpu_count() or 4) - 2)),
                                       local_files_only=(want != "tiny.en"))
            self.model_name = want
            return self._model

    def models_info(self) -> dict:
        cur = str(load_settings().get("voice", {}).get("stt_model") or "tiny.en")
        out = []
        for m in STT_MODELS:
            ok = True if m["id"] == "tiny.en" else _model_present(self._cache_for(m["id"]), m["id"])
            out.append({**m, "downloaded": ok})
        return {"models": out, "current": cur, "download": dict(self.dl)}

    def download(self, name: str, publish: Callable[[str, dict], None]) -> tuple[bool, str]:
        if name not in _STT_IDS or name == "tiny.en":
            return False, "Unknown voice model."
        if self.dl.get("state") == "downloading":
            return False, "A download is already running. Please wait."
        self.dl = {"id": name, "state": "downloading", "message": "Downloading... this can take several minutes. Keep Jarvis open."}

        def _run() -> None:
            try:
                from faster_whisper.utils import download_model  # type: ignore

                cache = MODELS_DIR / "whisper"
                cache.mkdir(parents=True, exist_ok=True)
                download_model(name, cache_dir=str(cache))
                if not _model_present(cache, name):
                    raise RuntimeError("The download finished but the model file was not found.")
                v = dict(load_settings().get("voice", {}))
                v["stt_model"] = name
                from .config import save_settings as _save  # local import keeps module start light

                _save({"voice": v})
                with self._lock:
                    self._model = None  # reload with the new model on next use
                self.dl = {"id": name, "state": "done", "message": "Downloaded and selected."}
                publish("voice.model", {"id": name, "state": "done"})
            except Exception as exc:
                self.dl = {"id": name, "state": "error", "message": "Download failed: %s. Check the internet and try again." % str(exc)[:120]}
                publish("voice.error", {"message": self.dl["message"]})

        threading.Thread(target=_run, daemon=True, name="stt-download").start()
        return True, "Download started."

    def transcribe(self, audio, language: str = "en") -> str:
        import numpy as np  # type: ignore

        model = self.load()
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        # Normalize quiet speech a little; Whisper likes ~ -20 dBFS.
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak > 0.001:
            audio = audio * min(4.0, 0.85 / max(peak, 0.2))
        setting = (language or "en").lower().strip()
        english_only = self.model_name.endswith(".en")
        if setting in ("auto", "en-hi", "hi-en"):
            if english_only:
                raise RuntimeError(HINDI_NEEDS_MODEL)
            lang = "en"
            try:  # pick the more likely of English / Hindi (stops Hindi being mistaken for Urdu)
                _l, _p, probs = model.detect_language(audio)
                d = dict(probs)
                # Indian-accent English is often scored as Hindi: pick Hindi only when it is clearly ahead.
                lang = "hi" if float(d.get("hi", 0.0)) > 2.0 * float(d.get("en", 0.0)) else "en"
            except Exception:
                lang = "en"
        else:
            lang = setting.split("-")[0] or "en"
            if lang != "en" and english_only:
                raise RuntimeError(HINDI_NEEDS_MODEL)
        segs, _info = model.transcribe(audio, language=lang, beam_size=5, best_of=2, vad_filter=False, condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segs if s.text).strip()
        return re.sub(r"\s+", " ", text)


# ------------------------------------------------------------------ voice service
class VoiceService:
    _session_live = False  # 1.0.32: True while the always-open mic session is on
    def __init__(self, publish: Callable[[str, dict], None], on_command: Callable[[str, str], None], *, on_followup_end: Callable[[], None] | None = None) -> None:
        self.publish = publish
        self.on_command = on_command
        self.on_followup_end = on_followup_end
        self.whisper = LocalWhisper()
        self.speaker = Speaker(on_state=self._tts_state)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ptt_active = False
        self._ptt_release = threading.Event()
        self._ptt_source = "ptt"
        self._ptt_audio: list[Any] = []
        # Latched talk (tap the shortcut once): we end each phrase on a pause
        # and run it, so the user never has to tap again to make work start.
        self._ptt_latched = False
        self._pe: dict[str, Any] = {"speaking": False, "sil": 0, "speech": 0, "since": 0.0}
        self._seg_lock = threading.Lock()
        self._mode = "off"
        self._listener_state = "off"
        self._level = 0.0
        self._last_level_emit = 0.0
        self._followup_until = 0.0
        self._tts_speaking = False
        self._tts_cooldown_until = 0.0
        self._conv_on = False
        self._conv_silent = 0
        self._session_live = False
        self._held = None
        self._hold_timer = None
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self.last_heard: str = ""
        self.device_name: str = ""
        self.sample_rate = 16000
        self.block = 1600

    # ---------------------------------------------------------- events/state
    def snapshot(self) -> dict[str, Any]:
        s = load_settings().get("voice", {})
        return {
            "mode": self._mode,
            "listener": self._listener_state,
            "state": "speaking" if self._tts_speaking else self._listener_state,
            "tts_speaking": self._tts_speaking,
            "level": round(float(self._level), 3),
            "followup_s": max(0.0, round(self._followup_until - time.monotonic(), 1)),
            "ptt_active": self._ptt_active,
            "ptt_source": self._ptt_source,
            "whisper_loaded": self.whisper._model is not None,
            "device": self.device_name,
            "error": self.last_error,
            "last_heard": self.last_heard,
            "wake_word": s.get("wake_word", "jarvis"),
            "require_wake": bool(s.get("require_wake", False)),
            "tts_enabled": bool(s.get("tts_enabled", True)),
            "tts_voice": s.get("voice", "Microsoft Zira Desktop"),
        }

    def _emit(self) -> None:
        snap = self.snapshot()
        self.publish("voice.status", snap)

    def _set_listener_state(self, value: str) -> None:
        if value != self._listener_state:
            self._listener_state = value
            self._emit()

    def _tts_state(self, speaking: bool) -> None:
        self._tts_speaking = speaking
        if not speaking:
            self._tts_cooldown_until = time.monotonic() + 0.35
        self._emit()

    # 1.0.49: only one listener. While Gemini Live is on, the normal voice stays off.
    blocked: Callable[[], bool] = staticmethod(lambda: False)

    def _is_blocked(self, tell: bool) -> bool:
        try:
            if not self.blocked():
                return False
        except Exception:
            return False
        if tell:
            self.publish("notice", {"kind": "info", "message": "Jarvis is already listening. Just speak."})
        return True

    # ---------------------------------------------------------- public controls
    def start(self, mode: str | None = None) -> dict[str, Any]:
        s = load_settings()
        mode = (mode or s.get("voice", {}).get("mode") or "continuous").lower()
        if mode == "off":
            return self.stop_listening()
        if mode not in ("continuous", "ptt"):
            raise ValueError("voice mode must be continuous, ptt or off")
        if self._is_blocked(True):
            return self.snapshot()
        self._mode = mode
        self._stop.clear()
        self._ptt_active = False
        self._ptt_release.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="skydive-voice", daemon=True)
            self._thread.start()
        # Preload Whisper in the background so the first phrase is quick.
        threading.Thread(target=self._preload, daemon=True).start()
        self._emit()
        return self.snapshot()

    def models_info(self) -> dict:
        return self.whisper.models_info()

    def download_model(self, name: str) -> tuple[bool, str]:
        return self.whisper.download(name, self.publish)

    def _preload(self) -> None:
        try:
            self.whisper.load()
            self._emit()
        except Exception as exc:
            self.last_error = f"Speech model failed to load: {exc}"
            self.publish("voice.error", {"message": self.last_error})

    def stop_listening(self) -> dict[str, Any]:
        self._conv_on = False
        self._mode = "off"
        self._stop.set()
        self._ptt_active = False
        self._ptt_release.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None
        self._listener_state = "off"
        self._level = 0.0
        self._emit()
        return self.snapshot()

    def shutdown(self) -> None:
        self.stop_listening()
        self.speaker.stop()

    def ptt_start(self, source: str = "ptt") -> dict[str, Any]:
        if self._is_blocked(source not in ("live", "converse", "card")):
            return self.snapshot()
        self.speaker.stop()
        if self._mode == "off":
            self._mode = "ptt"
            self._stop.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="skydive-voice", daemon=True)
                self._thread.start()
            threading.Thread(target=self._preload, daemon=True).start()
        self._ptt_release.clear()
        self._ptt_audio = []
        self._ptt_latched = False
        self._pe = {"speaking": False, "sil": 0, "speech": 0, "since": time.monotonic()}
        self._ptt_active = True
        self._ptt_source = (source or "ptt")[:16]
        self._listener_state = "hearing"
        self._emit()
        return self.snapshot()

    def ptt_set_latched(self, value: bool) -> None:
        """Called when a tap (not a hold) of the shortcut keeps the mic open."""
        if self._is_blocked(False):
            return
        self._ptt_latched = bool(value)
        self._pe["since"] = time.monotonic()
        if value and bool(load_settings().get("voice", {}).get("live_session", True)):
            if not self._session_live:
                self._beep("open")
            self._session_live = True

    def _beep(self, kind: str) -> None:
        """Very short sound so you know the mic opened or closed (no talking)."""
        if not bool(load_settings().get("voice", {}).get("earcons", True)):
            return

        def run() -> None:
            if sys.platform == "darwin":  # 1.0.47: Mac system sounds
                try:
                    import subprocess
                    snd = "Tink" if kind == "open" else "Pop"
                    subprocess.run(["/usr/bin/afplay", f"/System/Library/Sounds/{snd}.aiff"], timeout=3)
                except Exception:
                    pass
                return
            try:
                import winsound  # type: ignore
                if kind == "open":
                    winsound.Beep(880, 70)
                    winsound.Beep(1175, 70)
                else:
                    winsound.Beep(660, 70)
                    winsound.Beep(440, 110)
            except Exception:
                pass
        threading.Thread(target=run, name="jarvis-beep", daemon=True).start()

    def session_end(self, reason: str = "") -> None:
        """End the live (always-open) mic session without talking."""
        was = self._session_live
        self._session_live = False
        self._conv_on = False
        self._conv_silent = 0
        self._cancel_hold()
        if self._ptt_active:
            self._ptt_release.set()
        if was:
            self._beep("close")
        self.publish("voice.converse_end", {"silent": True, "reason": reason})

    def _spawn_segment(self, audio) -> None:
        """Transcribe one finished phrase on its own thread so the mic keeps listening."""
        def work() -> None:
            with self._seg_lock:
                try:
                    self._transcribe_and_handle(audio, "ptt")
                finally:
                    if self._ptt_active:
                        self._listener_state = "hearing"
                        self._emit()
        threading.Thread(target=work, name="jarvis-segment", daemon=True).start()

    def ptt_stop(self) -> dict[str, Any]:
        if self._ptt_active:
            if self._session_live:
                self._session_live = False
                self._beep("close")
            self._ptt_release.set()
        return self.snapshot()

    def mic_probe(self, duration: float = 1.2) -> dict[str, Any]:
        """Quick microphone check: record a moment and report its loudness."""
        try:
            import numpy as np  # type: ignore
            import sounddevice as sd  # type: ignore
        except Exception as exc:
            return {"ok": False, "message": f"Audio libraries unavailable: {exc}"}
        if self._mode != "off":
            return {"ok": True, "message": "Voice is already listening — speak and watch the waveform in the Studio.", "busy": True}
        try:
            info = sd.query_devices(kind="input")
            dev = str(info.get("name") or "default microphone")
            sr = 16000
            frames = sd.rec(int(duration * sr), samplerate=sr, channels=1, dtype="float32")
            sd.wait()
            audio = np.asarray(frames, dtype=np.float32).reshape(-1)
            rms = float(np.sqrt(np.mean(audio * audio))) if audio.size else 0.0
            peak = float(np.max(np.abs(audio))) if audio.size else 0.0
            if peak < 0.002:
                msg = f"Microphone ({dev}) is connected but heard only silence. Check that it is not muted."
                ok = False
            else:
                msg = f"Microphone works ({dev}): input level {'strong' if peak > 0.08 else 'good' if peak > 0.02 else 'quiet but audible'}."
                ok = True
            return {"ok": ok, "message": msg, "peak": round(peak, 4), "rms": round(rms, 4), "device": dev}
        except Exception as exc:
            return {"ok": False, "message": f"Microphone check failed: {type(exc).__name__}: {str(exc)[:140]}"}

    def open_followup(self, seconds: float | None = None) -> None:
        s = load_settings().get("voice", {})
        if seconds is None:
            seconds = float(s.get("followup_seconds", 25))
        if self._mode == "continuous" and seconds > 0 and self._thread and self._thread.is_alive():
            self._followup_until = time.monotonic() + seconds
            self._emit()

    def close_followup(self) -> None:
        self._followup_until = 0.0

    # 1.0.46 (idea from iCode Dive): while an approval card waits, the mic opens
    # by itself so "approve" / "no" can be said without holding the talk key.
    def open_for_card(self) -> bool:
        if self._ptt_active or self._mode == "continuous":
            return False  # already hearing you
        if not bool(load_settings().get("voice", {}).get("card_mic", True)):
            return False
        gate = threading.Event()
        self._card_gate = gate

        def _go() -> None:
            t0 = time.monotonic()
            time.sleep(0.3)
            # wait until "Approval needed..." has been spoken, so the mic does not cut it off
            while (self._tts_speaking or time.monotonic() < getattr(self, "_tts_cooldown_until", 0.0)) and time.monotonic() - t0 < 8:
                if gate.is_set():
                    return
                time.sleep(0.1)
            if gate.is_set() or self._ptt_active:
                return
            self._card_mic_on = True
            self.ptt_start("card")
            self.ptt_set_latched(True)

        threading.Thread(target=_go, name="jarvis-card-mic", daemon=True).start()
        return True

    def close_for_card(self) -> None:
        gate = getattr(self, "_card_gate", None)
        if gate is not None:
            gate.set()
        if getattr(self, "_card_mic_on", False):
            self._card_mic_on = False
            try:
                self.ptt_stop()
            except Exception:
                pass

    def speak(self, text: str, *, followup: bool = False) -> None:
        if self._is_blocked(False):
            return  # Gemini Live would hear the app's own voice as a command
        s = load_settings().get("voice", {})
        self.speaker.speak(text, voice=s.get("voice"), rate=float(s.get("rate", 1.0)), volume=int(s.get("volume", 100)))
        if followup:
            self.open_followup()

    def mute_toggle(self) -> bool:
        s = load_settings()
        v = dict(s.get("voice", {}))
        v["tts_enabled"] = not bool(v.get("tts_enabled", True))
        from .config import save_settings

        save_settings({"voice": v})
        if not v["tts_enabled"]:
            self.speaker.stop()
        self._emit()
        return bool(v["tts_enabled"])

    def wake_matches(self, text: str) -> tuple[bool, str]:
        s = load_settings().get("voice", {})
        wake = str(s.get("wake_word") or "jarvis").strip()
        if not wake:
            return True, text
        words = [re.escape(w) for w in wake.split()]
        phrase = r"[\s-]*".join(words)
        if wake.lower() == "jarvis":
            # speech-to-text often hears this name a little differently
            phrase = r"(?:j[aeo]r?v[ie]s+|jarvish|jarvus|javis|travis)"
        m = re.search(rf"\b(?:hey\s+|ok\s+|okay\s+)?(?:{phrase})\b[\s,.:;!?-]*", text, re.I)
        if not m:
            return False, text
        rest = (text[: m.start()] + text[m.end():]).strip()
        return True, rest

    def _run(self) -> None:
        """Capture microphone blocks and apply VAD / push-to-talk."""
        try:
            import numpy as np  # type: ignore
            import sounddevice as sd  # type: ignore
        except Exception as exc:
            self.last_error = f"Microphone runtime unavailable: {exc}"
            self._listener_state = "error"
            self.publish("voice.error", {"message": self.last_error})
            self._emit()
            return

        try:
            info = sd.query_devices(kind="input")
            self.device_name = str(info.get("name") or "")
        except Exception as exc:
            self.last_error = f"No microphone found: {exc}"
            self._listener_state = "error"
            self.publish("voice.error", {"message": self.last_error})
            self._emit()
            return

        self._listener_state = "listening"
        self._emit()

        buf: list[Any] = []
        speech_frames = 0
        silence_frames = 0
        speaking = False
        followup_notified = False
        last_state_emit = 0.0

        def flush_continuous(text_audio, source: str = "voice") -> None:
            nonlocal buf, speaking, speech_frames, silence_frames, followup_notified
            buf = []
            speaking = False
            speech_frames = 0
            silence_frames = 0
            if text_audio is None:
                self._set_listener_state("listening" if self._mode != "off" else "off")
                return
            self._transcribe_and_handle(text_audio, source)
            self._set_listener_state("listening" if self._mode != "off" else "off")

        while not self._stop.is_set():
            try:
                with sd.InputStream(samplerate=self.sample_rate, channels=1, dtype="float32", blocksize=self.block) as stream:
                    while not self._stop.is_set():
                        data, _overflow = stream.read(self.block)
                        audio = np.asarray(data, dtype=np.float32).reshape(-1).copy()
                        rms = float(np.sqrt(np.mean(audio * audio) + 1e-12))
                        now = time.monotonic()
                        self._level = min(1.0, rms * 14.0)
                        if now - self._last_level_emit > 0.11:
                            self._last_level_emit = now
                            self.publish("voice.level", {"level": round(self._level, 3), "state": self._listener_state})
                        if now - last_state_emit > 0.5:
                            last_state_emit = now
                            if self._followup_until and now > self._followup_until and not followup_notified:
                                followup_notified = True
                                self._followup_until = 0.0
                                self._emit()

                        # ---- push-to-talk (works in any voice mode, even while speaking)
                        if self._ptt_active:
                            self._ptt_audio.append(audio)
                            latched = self._ptt_latched and not self._ptt_release.is_set()
                            if latched:
                                vs = load_settings().get("voice", {})
                                thr = float(vs.get("speech_threshold", 0.014))
                                live = bool(vs.get("live_session", True)) and self._session_live
                                if live:
                                    pause_need = max(1.0, min(4.0, float(vs.get("live_pause_s", 1.8))))
                                else:
                                    pause_need = max(2.2, min(4.0, float(vs.get("silence_ms", 850)) / 1000.0 + 0.25))  # give time to finish the sentence
                                bs = self.block / self.sample_rate
                                pe = self._pe
                                if live and (self._tts_speaking or now < self._tts_cooldown_until):
                                    # Do not listen to our own voice coming out of the speakers.
                                    self._ptt_audio = []
                                    self._pe = pe = {"speaking": False, "sil": 0, "speech": 0, "since": now}
                                    rms = 0.0
                                if rms >= thr:
                                    pe["speaking"] = True
                                    pe["speech"] += 1
                                    pe["sil"] = 0
                                    pe["since"] = now
                                elif pe["speaking"]:
                                    pe["sil"] += 1
                                elif len(self._ptt_audio) > 8:
                                    # Nothing said yet: keep only a short lead-in.
                                    del self._ptt_audio[: len(self._ptt_audio) - 6]
                                if pe["speaking"] and pe["sil"] * bs >= pause_need:
                                    seg = np.concatenate(self._ptt_audio) if self._ptt_audio else np.zeros(0, dtype=np.float32)
                                    self._ptt_audio = []
                                    heard = pe["speech"] * bs
                                    self._pe = {"speaking": False, "sil": 0, "speech": 0, "since": now}
                                    if heard >= 0.22 and len(seg) >= self.sample_rate * 0.25:
                                        self._spawn_segment(seg)
                                elif not pe["speaking"] and now - pe["since"] > (
                                        float(vs.get("session_idle_s", 300)) if live
                                        else (float(vs.get("converse_wait_s", 20)) if self._conv_on else 9.0)):
                                    # Nobody spoke for a long while: close the mic by itself.
                                    self._ptt_release.set()
                                    if live:
                                        self._session_live = False
                                        self._beep("close")
                                        self.publish("voice.auto_stop", {"reason": "No speech for a long time, the mic was closed. Tap the shortcut to talk again."})
                                    elif self._conv_on:
                                        threading.Thread(target=self._conv_silence, name="jarvis-conv", daemon=True).start()
                                    else:
                                        self.publish("voice.auto_stop", {"reason": "No speech heard, the mic was closed."})
                                elif len(self._ptt_audio) * bs > 45.0:
                                    if live:
                                        # Long talking: send what we have and keep the mic open.
                                        seg = np.concatenate(self._ptt_audio) if self._ptt_audio else np.zeros(0, dtype=np.float32)
                                        self._ptt_audio = []
                                        self._pe = {"speaking": False, "sil": 0, "speech": 0, "since": now}
                                        if len(seg) >= self.sample_rate * 0.25:
                                            self._spawn_segment(seg)
                                    else:
                                        self._ptt_release.set()
                            if self._ptt_release.is_set() and self._ptt_active:
                                self._ptt_active = False
                                frames = self._ptt_audio
                                self._ptt_audio = []
                                self._ptt_release.clear()
                                was_latched = self._ptt_latched
                                heard_any = self._pe.get("speech", 0) > 0 or self._pe.get("speaking")
                                self._ptt_latched = False
                                ptt = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
                                if len(ptt) >= self.sample_rate * 0.25 and (not was_latched or heard_any):
                                    self._spawn_segment(ptt) if was_latched else self._transcribe_and_handle(ptt, "ptt")
                                if self._mode == "ptt":
                                    self._listener_state = "idle"
                                else:
                                    self._listener_state = "listening"
                                self._emit()
                            continue

                        # ---- ignore microphone while our own voice is speaking or cooling down
                        if self._tts_speaking or now < self._tts_cooldown_until:
                            buf, speaking, speech_frames, silence_frames = [], False, 0, 0
                            if self._listener_state != ("speaking" if self._tts_speaking else "listening"):
                                self._set_listener_state("speaking" if self._tts_speaking else "listening")
                            continue
                        if self._followup_until and now > self._followup_until:
                            followup_notified = True
                            self._followup_until = 0.0
                            self._emit()
                        if now < self._followup_until:
                            followup_notified = False

                        if self._mode == "ptt" and not self._ptt_active:
                            # Idle until the user holds the talk button.
                            if buf or speaking:
                                buf, speaking, speech_frames, silence_frames = [], False, 0, 0
                            if self._listener_state not in ("idle", "off"):
                                self._set_listener_state("idle")
                            continue

                        s = load_settings().get("voice", {})
                        threshold = float(s.get("speech_threshold", 0.014))
                        silence_need = max(1.6, min(4.0, float(s.get("silence_ms", 850)) / 1000.0))  # give time to finish the sentence
                        if not speaking:
                            if rms >= threshold:
                                speaking = True
                                buf = [audio]
                                speech_frames = 1
                                silence_frames = 0
                                self._set_listener_state("hearing")
                        else:
                            buf.append(audio)
                            if rms >= threshold:
                                silence_frames = 0
                                speech_frames += 1
                            else:
                                silence_frames += 1
                            duration_silence = silence_frames * (self.block / self.sample_rate)
                            total_s = len(buf) * (self.block / self.sample_rate)
                            if duration_silence >= silence_need or total_s > 22.0:
                                speech_s = speech_frames * (self.block / self.sample_rate)
                                audio_all = np.concatenate(buf) if buf else np.zeros(0, dtype=np.float32)
                                if speech_s >= 0.22:
                                    flush_continuous(audio_all, "voice")
                                else:
                                    flush_continuous(None)
            except Exception as exc:
                self.last_error = f"Microphone stream stopped: {type(exc).__name__}: {str(exc)[:160]}"
                self.publish("voice.error", {"message": self.last_error})
                self._listener_state = "error"
                self._emit()
                self._stop.wait(1.2)
                if self._stop.is_set():
                    break
                self._listener_state = "listening"
                self._emit()

    def _transcribe_and_handle(self, audio, source: str) -> None:
        s = load_settings().get("voice", {})
        self._set_listener_state("transcribing")
        try:
            text = self._speech_to_text(audio, str(s.get("language") or "en"), str(s.get("speech_engine") or "auto"))
        except Exception as exc:
            self.last_error = f"Transcription failed: {type(exc).__name__}: {str(exc)[:160]}"
            self.publish("voice.error", {"message": self.last_error})
            self._set_listener_state("listening" if self._mode != "off" else "idle")
            return
        text = (text or "").strip()
        try:
            from . import dictionary as _dict
            _dict.note_heard(text)
            _say = _dict.teach_command(text)  # "remember X means Y" / "forget X"
            if _say:
                self.last_heard = text
                self.publish("voice.transcript", {"text": text, "source": source, "ts": time.time()})
                self.publish("voice.dictionary", {"message": _say})
                self._set_listener_state("listening" if self._mode != "off" else "idle")
                try:
                    self.speak(_say)
                except Exception:
                    pass
                return
            text = _dict.apply(text)
        except Exception:
            pass
        text = fix_spoken_email(text)
        self.last_heard = text
        if not text:
            # 1.0.28: never stay silent. Tell the user nothing usable was heard.
            self.publish("voice.ignored", {"text": "", "reason": "I could not make out any words. Please say it again, a little closer to the mic."})
            self._set_listener_state("listening" if self._mode != "off" else "idle")
            self._emit()
            return
        self.publish("voice.transcript", {"text": text, "source": source, "ts": time.time()})
        low = text.casefold().strip(" .!?")
        followup = time.monotonic() < self._followup_until
        live = self._session_live and not self._conv_on and bool(s.get("live_session", True))
        if live:
            # Live session: only clear "stop listening / that's all / bye" ends it. A plain "thank you" is ignored.
            if self._COURTESY_RE.fullmatch(low):
                # 1.0.41: the engine closes the mic if nothing is running; during work it is ignored.
                self.on_command("__thanks__", source)
                return
            if self._FILLER_RE.fullmatch(low):
                self._set_listener_state("hearing" if self._ptt_active else "listening")
                return
            if self._SESSION_END_RE.fullmatch(low):
                self.session_end("said goodbye")
                return
        if (not live) and (self._conv_on or self._ptt_latched):
            if self._is_end_phrase(low):
                self._conv_end()
                return
        # Always-available control words, with or without the wake word.
        if self._STOP_RE.fullmatch(low):
            if self._conv_on:
                self.conv_stop()
            self.on_command("__stop__", source)
            return
        if self._PAUSE_RE.fullmatch(low):
            self.on_command("__pause__", source)
            return
        self._cancel_hold_if_control(low)
        merged = self._merge_held(text, source)
        if merged is None:
            return  # sentence sounds unfinished: wait a little for the rest
        self._route(merged, source)

    def _speech_to_text(self, audio, language: str, engine: str) -> str:
        """1.0.36: OpenCode cloud speech (about 1 to 2 s) when a key is saved, else the model on this PC."""
        if engine != "local":
            try:
                from . import fastai
                if fastai.opencode_key():
                    t0 = time.monotonic()
                    text = fastai.cloud_transcribe(audio, language)
                    try:
                        from .config import flog as _fl
                        _fl(f"STT cloud ok {time.monotonic() - t0:.2f}s chars={len(text)}")
                    except Exception:
                        pass
                    return text
            except Exception as exc:
                try:
                    from .config import flog as _fl
                    _fl(f"STT cloud failed ({type(exc).__name__}: {str(exc)[:80]}); using this PC")
                except Exception:
                    pass
                if " 401" in str(exc) or " 403" in str(exc):
                    self.publish("voice.error", {"message": "OpenCode did not accept your key (401). Fast cloud speech is off; using the slower speech on this PC. Save a correct OpenCode key in Provider Center to switch it back on."})
        t0 = time.monotonic()
        text = self.whisper.transcribe(audio, language=language)
        try:
            from .config import flog as _fl
            _fl(f"STT local {time.monotonic() - t0:.2f}s chars={len(text)}")
        except Exception:
            pass
        return text

    _NAME = r"(?:j[aeo]r?v[ie]s+|jarvish|jarvus|javis)"
    _STOP_RE = re.compile(
        r"(?:(?:hey|ok|okay|now|so|yes|just|and|then|alright|please)[\s,.-]+)*(?:" + _NAME + r"[\s,.-]+)?(?:please\s+)?"
        r"(?:stop(?: it| now| listening| asking| please| this| that| typing| everything| the task| working)*|cancel|abort|shut up|be quiet|quiet|enough|that'?s enough|"
        r"(?:don'?t|do not) ask(?: me)?(?: again)?|"
        r"\u0930\u0941\u0915\u094b|\u0930\u0941\u0915 \u091c\u093e\u0913|\u092c\u0902\u0926 \u0915\u0930\u094b|\u092c\u0938 \u0915\u0930\u094b|\u091a\u0941\u092a|ruko|band karo|bas karo)(?:[\s,.-]+please)?"
        r"(?:[\s,.!-]+(?:thank you(?: so much| very much)?|thanks(?: a lot)?|that'?s all|ji|sir|dhanyavad))?"
    )
    _PAUSE_RE = re.compile(r"(?:hey\s+|ok\s+)?(?:" + _NAME + r"[\s,.-]+)?(?:pause|wait|hold on)")

    def conv_stop(self) -> None:
        """Stop the 'any other task?' loop at once (stop word, window closed, tray menu)."""
        self._conv_on = False
        self._conv_silent = 0
        self._cancel_hold()
        try:
            self.speaker.stop()
        except Exception:
            pass
        if self._session_live:
            self._session_live = False
            self._beep("close")
        if self._ptt_active:
            self._ptt_release.set()
        self.publish("voice.converse_end", {"silent": True})

    # ---- conversation loop: after a task, ask "any other task?" until the user says they are done
    _END_STRONG = re.compile(
        r"(?:that'?s all|that is all|that'?s it|that will be all|i'?m done|i am done|we'?re done|we are done|"
        r"done testing|(?:my|the) work (?:is )?(?:finished|done|over|complete)|work (?:is )?(?:finished|done|over|complete)|"
        r"(?:let'?s|lets|let us) wrap(?: it)? up|wrap up|no more tasks?|no (?:other|further|more) (?:tasks?|work)|"
        r"nothing else|nothing more|all done|no task left|no tasks left|thank you so much|thanks a lot|"
        r"good ?bye|see you)"
    )
    _END_WEAK = re.compile(r"(?:no|nope|nothing|done|finished|bye|thanks|thank you|no thanks|no thank you|that's all)")

    _HI_END = ("\u0927\u0928\u094d\u092f\u0935\u093e\u0926", "\u0936\u0941\u0915\u094d\u0930\u093f\u092f\u093e", "\u092c\u0938 \u0907\u0924\u0928\u093e", "\u0915\u093e\u092e \u0939\u094b \u0917\u092f\u093e",
               "\u0915\u093e\u092e \u0916\u0924\u094d\u092e", "\u0915\u094b\u0908 \u0914\u0930 \u0915\u093e\u092e \u0928\u0939\u0940\u0902", "\u0905\u0932\u0935\u093f\u0926\u093e", "dhanyavad", "shukriya", "kaam ho gaya")

    _SESSION_END_RE = re.compile(
        r"(?:(?:ok|okay|hey|now|so|yes|alright|please)[\s,.-]+)*(?:stop listening|stop the mic|close the mic|mic off|turn off the mic|"
        r"that'?s all|that is all|that'?s it|that will be all|i'?m done|i am done|we'?re done|we are done|good ?bye|bye bye|bye|"
        r"no more tasks?|no other tasks?|no more work|nothing else|nothing more|all done|work (?:is )?(?:done|finished|over)|"
        r"let'?s wrap up|wrap up|see you|thanks,? bye|thank you,? bye|"
        r"कोई और काम नहीं|काम हो गया|काम खत्म|"
        r"माइक बंद करो|माइक बंद|सुनना बंद करो|बस इतना ही|बस इतना|अलविदा|mic band karo|sunna band karo)(?:\s+(?:please|now))?"
    )
    # 1.0.33: greetings and "please repeat" are not tasks in a live session (they only waste a model turn).
    _FILLER_RE = re.compile(
        r"(?:hello|hi|hey|hmm+|um+|uh+|please repeat|repeat|say (?:it )?again|हेलो|हैलो|नमस्ते)(?:[\s,.-]+(?:flash\s*d(?:i|y)ve|sir|ji|जी))?"
    )
    _COURTESY_RE = re.compile(
        r"(?:(?:ok|okay|so|yes|alright|fine|right|hey)[\s,.-]+)*(?:thank you(?: so much| very much)?|thanks(?: a lot| so much)?|ok thanks|okay thanks|"
        r"धन्यवाद|शुक्रिया|शुक्रिया जी|dhanyavad|shukriya)(?:\s+(?:sir|ji|जी))?"
    )

    def _is_end_phrase(self, low: str, weak: bool = True) -> bool:
        if len((low or "").split()) <= 10 and any(w in (low or "") for w in self._HI_END):
            return True
        t = re.sub(r"[^a-z0-9' ]+", " ", (low or "").lower()).strip()
        t = re.sub(r"\s+", " ", t)
        if not t:
            return False
        if self._END_STRONG.search(t) and len(t.split()) <= 16:
            return True
        if not weak:
            return False
        return len(t.split()) <= 4 and bool(self._END_WEAK.fullmatch(t))

    def _conv_end(self) -> None:
        self._conv_on = False
        self._conv_silent = 0
        self._cancel_hold()
        self.publish("voice.converse_end", {})
        try:
            self.speak("Okay. Call me whenever you need me.")
        except Exception:
            pass
        if self._ptt_active:
            self._ptt_release.set()

    def converse_after_task(self, ask: bool = True) -> None:
        """A task has finished by voice: ask if there is more work and keep the mic open."""
        s = load_settings().get("voice", {})
        if bool(s.get("live_session", True)):
            # 1.0.32: no "Is there any other task?". If the session is live the mic is already open.
            if self._session_live and not self._ptt_active and self._mode != "continuous":
                threading.Thread(target=self._live_reopen, name="jarvis-live", daemon=True).start()
            return
        if not bool(s.get("converse_loop", True)):
            return
        if self._mode == "continuous":
            if ask:
                self.speak("Is there any other task?", followup=True)
            return
        self._conv_on = True
        self._conv_silent = 0
        threading.Thread(target=self._conv_ask, args=(ask,), name="jarvis-conv", daemon=True).start()

    def _live_reopen(self) -> None:
        """Safety net: the mic closed itself during a task but you never closed the session. Open it again quietly."""
        try:
            time.sleep(0.4)
            t0 = time.monotonic()
            while (self._tts_speaking or time.monotonic() < self._tts_cooldown_until) and time.monotonic() - t0 < 25:
                time.sleep(0.15)
            if not self._session_live or self._ptt_active:
                return
            self.ptt_start("live")
            self.ptt_set_latched(True)
        except Exception as exc:
            self.last_error = f"Voice loop failed: {type(exc).__name__}"

    def _conv_ask(self, ask: bool = True) -> None:
        s = load_settings().get("voice", {})
        try:
            if ask:
                self.speak("Is there any other task?")
            time.sleep(0.7)
            t0 = time.monotonic()
            while (self._tts_speaking or time.monotonic() < self._tts_cooldown_until) and time.monotonic() - t0 < 25:
                time.sleep(0.15)
            if not self._conv_on:
                return
            self.ptt_start("converse")
            self.ptt_set_latched(True)
        except Exception as exc:
            self.last_error = f"Voice loop failed: {type(exc).__name__}"

    def _conv_silence(self) -> None:
        """Nobody answered for a while: ask again, a few times, then stop politely."""
        if not self._conv_on:
            return
        rounds = int(load_settings().get("voice", {}).get("converse_rounds", 3))
        self._conv_silent += 1
        if self._conv_silent >= rounds:
            self._conv_on = False
            self.publish("voice.auto_stop", {"reason": "No answer, the mic was closed."})
            try:
                self.speak("I will stop listening now. Press the shortcut when you need me.")
            except Exception:
                pass
            return
        time.sleep(0.4)
        self._conv_ask(True)

    # ---- unfinished sentences: wait for the rest instead of acting at once
    _INCOMPLETE = re.compile(
        r"(?:\.\.\.|\u2026|,|\b(?:to|and|or|the|a|an|of|in|on|at|for|with|like|then|so|but|my|your|"
        r"can you|could you|i want you to|i want to|i need you to|i need to|go to|that is|which is|because|if|"
        r"into|search for|send to|type|write)\s*[.!?,]?|\w-)\s*$",
        re.I,
    )

    _FILLER = {"and", "or", "but", "so", "then", "the", "a", "an", "to", "of", "in", "on", "at", "for", "with",
               "like", "um", "uh", "hmm", "ok", "okay", "yes", "yeah", "please", "now", "also", "if", "because", "my", "your"}

    def _cancel_hold_if_control(self, low: str) -> None:
        if re.fullmatch(r"(?:hey\s+|ok\s+)?(?:.{0,16}\s+)?(?:stop|cancel|abort|pause|wait|hold on)", low or ""):
            self._cancel_hold()

    def _cancel_hold(self) -> None:
        t = getattr(self, "_hold_timer", None)
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
        self._hold_timer = None
        self._held = None

    def _merge_held(self, text: str, source: str):
        now = time.monotonic()
        held = getattr(self, "_held", None)
        if held and now - held[1] < 16.0:
            text = held[0].rstrip(" .\u2026,") + " " + text.lstrip()
        self._cancel_hold()
        if self._INCOMPLETE.search(text.strip()) and len(text.split()) < 40:
            self._held = (text, now, source)
            tm = threading.Timer(8.0, self._flush_hold)
            tm.daemon = True
            self._hold_timer = tm
            tm.start()
            self.publish("voice.holding", {"text": text})
            self._set_listener_state("hearing" if self._ptt_active else "listening")
            return None
        return text

    def _flush_hold(self) -> None:
        held = getattr(self, "_held", None)
        self._hold_timer = None
        self._held = None
        if not held:
            return
        if re.search(r"\b(?:type|write)\s*[.!?,]?\s*$", held[0], re.I):
            self.publish("voice.ignored", {"text": held[0], "reason": "Please say the words to type."})
            self._set_listener_state("hearing" if self._ptt_active else "listening")
            return
        words = re.findall(r"[a-z']+", held[0].lower())
        if words and len(words) <= 2 and all(w in self._FILLER for w in words) and not _DEVANAGARI.search(held[0]):
            self.publish("voice.dropped", {"text": held[0]})
            self._set_listener_state("hearing" if self._ptt_active else "listening")
            return
        try:
            self._route(held[0].rstrip(" \u2026,") , held[2])
        except Exception as exc:
            self.last_error = f"Voice hold failed: {type(exc).__name__}"

    def _route(self, text: str, source: str) -> None:
        s = load_settings().get("voice", {})
        text = fix_spoken_email(text)
        if source in ("ptt", "voice"):
            if not text.strip():
                self._set_listener_state("hearing" if self._ptt_active else "listening")
                return
        # 1.0.27: the wake word is optional (Settings > Voice > "Require wake word in Live mode", off by default).
        # Hold to talk never needs it. If the user says "Jarvis, ..." anyway, it is dropped from the task text.
        need_wake = bool(s.get("require_wake", False)) and source != "ptt"
        followup = time.monotonic() < self._followup_until
        matched, rest = self.wake_matches(text)
        if matched:
            self._followup_until = 0.0
            rest = rest.strip(" ,.:;!?-")
            if not rest:
                if need_wake:
                    self.speak("Yes?", followup=True)
                else:
                    self._set_listener_state("hearing" if self._ptt_active else "listening")
                return
            self.on_command(rest, source)
            return
        if not need_wake or followup:
            self._followup_until = 0.0
            self.on_command(text, source)
            return
        # Wake word switched on and not heard: show what was heard but do not act.
        self.publish("voice.ignored", {"text": text, "reason": "Wake word is ON in Settings > Voice. Say it, or switch it off."})
        self._emit()


# ------------------------------------------------------------------ self test helpers
def generate_sapi_wav(text: str, path: str, voice: str | None = None) -> bool:
    return synth_test_wav(text, path, voice)


def voice_defaults() -> dict[str, Any]:
    return default_voice_settings()
