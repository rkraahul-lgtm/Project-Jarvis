"""The name "Jarvis", listened for on this computer only. Google hears nothing until it is said."""
from __future__ import annotations

import queue
import re
import threading
import time

from .config import flog, load_settings

RATE = 16000
NAME = re.compile(r"\b(?:(?:hey|hi|hello|ok|okay|a)[\s,]+)?(?:j[aeou]r?v[aeiou]+[sc]e?|jarvish|jar ?vis|javis|travis|service|chavis|jervis)\b[\s,.:;!?-]*", re.I)
IDLE_S = 60.0


def heard(text: str) -> str | None:
    """What was said after the name, or None when the name was not said near the start."""
    m = NAME.search(text or "")
    if not m or len(text[: m.start()].split()) > 2:
        return None
    if re.search(r"service", m.group(0), re.I) and not re.match(r"\s*(?:hey|hi|hello|ok|okay)", m.group(0), re.I):
        return None
    return text[m.end():].strip(" .,!?")


class Wake:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.on = False
        self.error = ""
        self._t: threading.Thread | None = None
        self._quit = False

    def wanted(self) -> bool:
        s = load_settings()
        return bool(s.get("wake_on", True)) and s.get("brain") != "local"

    def start(self) -> None:
        if self._t is None or not self._t.is_alive():
            self._quit = False
            self._t = threading.Thread(target=self._run, name="jarvis-wake", daemon=True)
            self._t.start()

    def stop(self) -> None:
        self._quit = True

    def _live(self) -> bool:
        live = self.engine.gemini_live
        return self.engine.listen_starting or (live is not None and live.on)

    def _run(self) -> None:
        while not self._quit:
            try:
                if self._live():
                    self.on = False
                    self._idle()
                    time.sleep(1)
                elif not self.wanted() or self.engine.missing_permissions("drive"):
                    self.on = False
                    time.sleep(1)
                else:
                    self._ear()
            except Exception as exc:
                self.on, self.error = False, "The microphone could not be opened."
                flog(f"WAKE {type(exc).__name__}: {exc}")
                time.sleep(8)
        self.on = False

    def _idle(self) -> None:
        """After a quiet minute the line to Google is closed again."""
        e, live = self.engine, self.engine.gemini_live
        if self.wanted() and live is not None and live.on and not live.paused and not e.state.get("busy") and not e.state.get("pending_confirm") \
                and not e.butler.busy and not e.listen_starting and time.monotonic() - e.last_talk > IDLE_S:
            flog("WAKE quiet for a minute, line to Google closed")
            e.listen(False)

    def _ear(self) -> None:
        import numpy as np
        import sounddevice as sd

        q: queue.Queue = queue.Queue(maxsize=200)

        def cb(data, n, t, st) -> None:
            try:
                q.put_nowait(np.frombuffer(bytes(data), dtype=np.int16).astype(np.float32) / 32768)
            except queue.Full:
                pass
        whisper = self.engine.voice.whisper
        whisper.load()
        with sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=RATE // 20, callback=cb):
            self.on, self.error = True, ""
            flog("WAKE listening on this computer")
            floor, pre, seg, quiet = 0.004, [], [], 0
            while not self._quit and self.wanted() and not self._live():
                try:
                    b = q.get(timeout=1)
                except queue.Empty:
                    continue
                if self.engine.butler.talking:
                    pre, seg, quiet = [], [], 0
                    continue
                lvl = float(np.sqrt(np.mean(b * b)))
                loud = lvl > max(0.008, floor * 2.6)
                if not loud and not seg:
                    floor = floor * 0.97 + lvl * 0.03
                    pre = (pre + [b])[-8:]
                    continue
                if not seg:
                    seg, pre = pre + [], []
                seg.append(b)
                quiet = 0 if loud else quiet + 1
                if quiet >= 12 or len(seg) >= 160:  # 0.6 s of quiet, or 8 s of talk
                    audio, seg, quiet = np.concatenate(seg), [], 0
                    if len(audio) < RATE * 0.6:
                        continue
                    rest = heard(whisper.transcribe(audio, "en"))
                    if rest is None:
                        continue
                    break
            else:
                self.on = False
                return
        self.on = False
        flog("WAKE name heard")
        self.engine.woken(rest)
