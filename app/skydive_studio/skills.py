"""Things Jarvis does at once, with no AI: volume, music, timers, weather, notes, globe, hand control.
The same list is given to Gemini Live as one tool, and is matched by simple words for typed and local commands."""
from __future__ import annotations

import ctypes
import json
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from . import persona
from .config import DATA_DIR, flog, load_settings, save_settings

ACTIONS = ["volume_up", "volume_down", "volume_set", "mute", "play_pause", "next_track", "previous_track", "time", "date", "battery", "weather",
           "timer", "reminder", "cancel_timers", "note", "read_notes", "remember", "lock_screen", "screenshot", "briefing", "show_globe", "move_globe", "pilot_view", "close_globe",
           "hand_globe", "hand_mouse", "hand_off", "use_gemini", "use_local", "show_screen", "hide_screen", "quiet"]
HELP = """- jarvis(action, value): your own instant skills. Use it, never the mouse, for:
  volume_up, volume_down, volume_set (value 0 to 100), mute, play_pause, next_track, previous_track, time, date, battery,
  weather (value: place, or empty for home), timer (value like "10 minutes tea"), reminder (value like "10 minutes call Mohan" or "18:30 call Mohan"), cancel_timers,
  note (value: the words), read_notes, remember (value: a lasting fact the user told you to remember), lock_screen, screenshot, briefing,
  show_globe: opens the globe with real satellite pictures and flies to any place, close enough for one building or monument.
    Value is only the place for an aerial view ("Delhi", "India Gate", "Allahabad High Court"). Add a subject only when the user asks for it ("flights over Delhi", "ships near Mumbai", "earthquakes").
    It shows pictures from above. It has no street view, no 3D buildings. Never say that it cannot show a place; try it.
  move_globe (value: "zoom in", "zoom out", "much closer", "left", "right", "north" or "south"), close_globe,
  pilot_view: the view forward from a real plane in the air now, drawn from its live position. It is not a real camera; say so if asked for the cockpit itself.
    Value: a place ("Delhi"), or a flight number ("6E 2114"). It takes up to a minute. To leave it, use show_globe with a place.
  hand_globe / hand_mouse / hand_off (hand control through the camera: hand_mouse for the pointer, hand_globe for the globe), use_local (work with the model on this laptop), show_screen, hide_screen.
  It returns the sentence to say. Say it in your own manner, briefly.
"""
_VK = {"mute": 0xAD, "down": 0xAE, "up": 0xAF, "next": 0xB0, "prev": 0xB1, "play": 0xB3}
_NUM = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_NUM |= {"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "a": 1, "an": 1, "half": 0.5}
_UNIT = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600}
_SKY = [(0, "clear"), (3, "partly cloudy"), (48, "foggy"), (57, "drizzling"), (67, "raining"), (77, "snowing"), (82, "with showers"), (86, "with snow showers"), (99, "stormy")]


class SkillError(RuntimeError):
    pass


def key(name: str, times: int = 1) -> None:
    if sys.platform != "win32":
        return
    for _ in range(times):
        ctypes.windll.user32.keybd_event(_VK[name], 0, 0, 0)
        ctypes.windll.user32.keybd_event(_VK[name], 0, 2, 0)
        time.sleep(0.008)


def number(s: str) -> float:
    s = s.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    words = re.split(r"[\s-]+", s)
    if "half" in words:
        return 0.5
    return float(sum(_NUM.get(w, 0) for w in words))


def when(text: str, now: datetime | None = None) -> tuple[float, str]:
    """'10 minutes tea' -> (600, 'tea');  '18:30 call Mohan' -> (seconds until then, 'call Mohan')"""
    now = now or datetime.now()
    t = " ".join(text.split())
    words = "|".join(sorted(_NUM, key=len, reverse=True))
    m = re.search(rf"\b(\d+(?:\.\d+)?|(?:{words})(?:[\s-](?:{words}))?)\s*(?:an? )?(second|sec|minute|min|hour|hr)s?\b(?:\s+and a half)?", t, re.I)
    if m:
        secs = number(m.group(1)) * _UNIT[m.group(2).lower()]
        if "and a half" in m.group(0).lower():
            secs += _UNIT[m.group(2).lower()] / 2
    else:
        m = re.search(r"\b(?:at )?(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.?|p\.m\.?)?\b", t, re.I)
        if not m or not (m.group(2) or m.group(3)):
            raise SkillError("Tell me for how long, or at what time.")
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()[:1]
        if ap:
            h = h % 12 + (12 if ap == "p" else 0)
        if h > 23 or mi > 59:
            raise SkillError("That time does not exist.")
        secs = (h * 3600 + mi * 60) - (now.hour * 3600 + now.minute * 60 + now.second)
        if secs <= 0:
            secs += 86400
    rest = (t[: m.start()] + " " + t[m.end():]).strip()
    rest = re.sub(r"^(?:in|for|at|to|about|that|me|set|a|timer|reminder|remind me)\b\s*", "", rest, flags=re.I)
    rest = re.sub(r"^(?:to|about|that|for)\s+|\s+(?:in|for|at)$", "", rest.strip(), flags=re.I).strip(" .,")
    if not 1 <= secs <= 7 * 86400:
        raise SkillError("I can do from one second to seven days.")
    return secs, rest


def spell(secs: float) -> str:
    secs = int(round(secs))
    h, m, s = secs // 3600, secs % 3600 // 60, secs % 60
    out = [f"{n} {u}{'' if n == 1 else 's'}" for n, u in ((h, "hour"), (m, "minute"), (s, "second")) if n]
    return " ".join(out[:2]) or "0 seconds"


def notes_file() -> Path:
    d = Path.home() / "Documents" / "Jarvis"
    d.mkdir(parents=True, exist_ok=True)
    return d / "Notes.txt"


def power() -> dict:
    """Battery and memory, straight from Windows."""
    if sys.platform != "win32":
        return {"battery": None, "charging": None, "memory": None}

    class P(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("pct", ctypes.c_ubyte), ("r", ctypes.c_byte), ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]

    class M(ctypes.Structure):
        _fields_ = [("n", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(f"x{i}", ctypes.c_ulonglong) for i in range(7)]

    p, m = P(), M()
    m.n = ctypes.sizeof(M)
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(p))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return {"battery": p.pct if p.pct <= 100 else None, "charging": p.ac == 1, "memory": int(m.load)}


def weather(place: str) -> dict:
    from . import globe

    p = globe.find(place)
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({"latitude": p["lat"], "longitude": p["lon"], "timezone": "auto", "forecast_days": 1,
          "current": "temperature_2m,weather_code", "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max"})
    with urllib.request.urlopen(url, timeout=8) as r:
        d = json.load(r)
    code = int(d["current"]["weather_code"])
    return {"place": p["name"], "now": round(d["current"]["temperature_2m"]), "sky": next(n for c, n in _SKY if code <= c), "high": round(d["daily"]["temperature_2m_max"][0]),
            "low": round(d["daily"]["temperature_2m_min"][0]), "rain": d["daily"]["precipitation_probability_max"][0]}


class Skills:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.timers: list[dict] = []
        self._n = 0
        self._load()
        self._sky: tuple = (0.0, "", None)

    def sir(self) -> str:
        return persona.call_me()

    # ---- weather for the screen, asked at most every 20 minutes
    def sky(self) -> dict | None:
        city = str(load_settings().get("city") or "").strip()
        if not city:
            return None
        t, c, w = self._sky
        if c != city or time.monotonic() - t > 1200:
            self._sky = (time.monotonic(), city, w if c == city else None)

            def go() -> None:
                try:
                    self._sky = (time.monotonic(), city, weather(city))
                except Exception as exc:
                    flog(f"SKILL weather: {type(exc).__name__}")
            threading.Thread(target=go, daemon=True).start()
        return self._sky[2]

    # ---- reminders outlive a restart
    def _save(self) -> None:
        try:
            (DATA_DIR / "reminders.json").write_text(json.dumps(self.timers), encoding="utf-8")
        except OSError as exc:
            flog(f"SKILL reminders not saved: {exc}")

    def _load(self) -> None:
        try:
            rows = json.loads((DATA_DIR / "reminders.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for r in rows:
            if r.get("text") and time.time() - 43200 < float(r.get("at") or 0):
                self._arm(max(20.0, r["at"] - time.time()), str(r["text"]))

    def notes(self) -> list[str]:
        try:
            return [r[19:] for r in (Path.home() / "Documents" / "Jarvis" / "Notes.txt").read_text(encoding="utf-8").splitlines()[-3:]][::-1]
        except OSError:
            return []

    def _fire(self, item: dict) -> None:
        if item not in self.timers:
            return
        self.timers.remove(item)
        self._save()
        words = f"{self.sir().capitalize()}, a reminder: {item['text']}." if item["text"] else "Your time is up, sir." if self.sir() == "sir" else f"Your time is up, {self.sir()}."
        self.engine.bus.publish("jarvis.timer", {"text": words})
        self.engine.bus.publish("notice", {"kind": "warn", "message": words})
        self.engine.butler.say(words)

    def add_timer(self, value: str) -> dict:
        secs, text = when(value)
        self._arm(secs, text)
        self._save()
        return {"secs": secs, "text": text}

    def _arm(self, secs: float, text: str) -> None:
        self._n += 1
        item = {"id": self._n, "at": time.time() + secs, "text": text[:120]}
        self.timers.append(item)
        t = threading.Timer(secs, self._fire, [item])
        t.daemon = True
        t.start()

    def run(self, action: str, value: str = "") -> str:
        """Do it and return the sentence to say."""
        e, v, sir = self.engine, " ".join(str(value or "").split())[:300], self.sir()
        flog(f"SKILL {action}")
        if action == "volume_up":
            key("up", 5)
            return f"Volume up, {sir}."
        if action == "volume_down":
            key("down", 5)
            return f"Volume down, {sir}."
        if action == "volume_set":
            m = re.search(r"\d+", v)
            n = min(100, int(m.group())) if m else int(number(v))
            key("down", 50)
            key("up", round(n / 2))
            return f"Volume at {n} percent, {sir}."
        if action == "mute":
            key("mute")
            return f"Done, {sir}."
        if action in ("play_pause", "next_track", "previous_track"):
            key({"play_pause": "play", "next_track": "next", "previous_track": "prev"}[action])
            return f"Certainly, {sir}."
        if action == "time":
            return f"It is {datetime.now().strftime('%I:%M %p').lstrip('0')}, {sir}."
        if action == "date":
            return f"It is {datetime.now().strftime('%A, %d %B %Y').replace(' 0', ' ')}, {sir}."
        if action == "battery":
            p = power()
            if p["battery"] is None:
                raise SkillError("I cannot read the battery on this computer.")
            return f"The battery is at {p['battery']} percent" + (" and charging" if p["charging"] else "") + f", {sir}."
        if action == "weather":
            city = v or str(load_settings().get("city") or "")
            if not city:
                raise SkillError("Which city? You can also set your home city in Settings.")
            try:
                w = weather(city)
            except LookupError as exc:
                raise SkillError(str(exc)) from exc
            except Exception as exc:
                raise SkillError("The weather service did not answer.") from exc
            return f"{w['place']} is {w['sky']} at {w['now']} degrees, {sir}. Today, {w['low']} to {w['high']}" + (f", with a {w['rain']} percent chance of rain." if w["rain"] else ".")
        if action in ("timer", "reminder"):
            t = self.add_timer(v)
            return f"I will remind you in {spell(t['secs'])}, {sir}." if t["text"] else f"{spell(t['secs']).capitalize()}, starting now, {sir}."
        if action == "cancel_timers":
            n = len(self.timers)
            self.timers.clear()
            self._save()
            return f"{n} timer{'' if n == 1 else 's'} cancelled, {sir}." if n else f"No timers are running, {sir}."
        if action == "note":
            if not v:
                raise SkillError("What shall I write down?")
            with notes_file().open("a", encoding="utf-8") as fh:
                fh.write(datetime.now().strftime("%d %b %Y %H:%M  ") + v + "\n")
            return f"Noted, {sir}."
        if action == "read_notes":
            f = notes_file()
            rows = f.read_text(encoding="utf-8").splitlines()[-5:] if f.is_file() else []
            return "Your last notes: " + ". ".join(r[19:] for r in rows) + "." if rows else f"There are no notes yet, {sir}."
        if action == "remember":
            if not v:
                raise SkillError("What shall I remember?")
            old = str(load_settings().get("memory_text") or "").strip()
            save_settings({"memory_text": (old + "\n- " + v).strip()[-4000:]})
            return f"I shall remember that, {sir}."
        if action == "lock_screen":
            if sys.platform == "win32":
                ctypes.windll.user32.LockWorkStation()
            return f"Locked, {sir}."
        if action == "screenshot":
            data = e.latest_jpeg()
            if data is None:
                raise SkillError("I cannot see the screen yet.")
            p = notes_file().parent / datetime.now().strftime("Screen %Y-%m-%d %H.%M.%S.jpg")
            p.write_bytes(data)
            return f"The picture is in Documents, folder Jarvis, {sir}."
        if action == "briefing":
            h = datetime.now().hour
            out = [f"Good {'morning' if h < 12 else 'afternoon' if h < 17 else 'evening'}, {sir}. " + self.run("date").replace(f", {sir}.", ".")]
            for a in ("weather", "battery"):
                try:
                    out.append(self.run(a).replace(f", {sir}", ""))
                except SkillError:
                    pass
            n = len(self.timers)
            out.append(f"You have {n} reminder{'' if n == 1 else 's'} set." if n else "There are no reminders set.")
            return " ".join(out)
        if action == "show_globe":
            try:
                e.show_own_window()
                return e.globe.show(v) + f", {sir}."
            except LookupError as exc:
                raise SkillError(str(exc)) from exc
            except OSError as exc:
                raise SkillError("The globe needs the internet, and I could not reach it.") from exc
        if action == "pilot_view":
            try:
                e.show_own_window()
                if e.hands.mode == "globe":
                    e.hands.set("off")
                return e.globe.pilot(v) + f", {sir}. It may take a minute."
            except LookupError as exc:
                raise SkillError(str(exc)) from exc
            except OSError as exc:
                raise SkillError("The globe needs the internet, and I could not reach it.") from exc
        if action == "move_globe":
            try:
                e.globe.nudge(v)
            except LookupError as exc:
                raise SkillError(str(exc)) from exc
            return f"Certainly, {sir}."
        if action == "close_globe":
            e.globe.close()
            if e.hands.mode == "globe":
                e.hands.set("off")
            return f"The globe is closed, {sir}."
        if action in ("hand_globe", "hand_mouse", "hand_off"):
            mode = action[5:]
            if mode == "globe" and not e.globe.open_:
                self.run("show_globe")
            e.hands.set(mode)
            if mode == "mouse":
                e.need_console()
            return {"off": f"The camera is off, {sir}.", "globe": f"Close your fist and move it to turn the globe, {sir}.",
                    "mouse": f"Your hand moves the mouse now, {sir}. Pinch to click."}[mode]
        if action in ("use_gemini", "use_local"):
            return e.set_brain("local" if action == "use_local" else "gemini")
        if action == "show_screen":
            e.show_own_window()
            return f"At your service, {sir}."
        if action == "quiet":
            e.butler.hush()
            return ""
        if action == "hide_screen":
            e._minimize_own_window()
            return f"I am still here, {sir}."
        raise SkillError("I do not have that skill.")


_G = "|".join(rx for rx, _l, _n in __import__("skydive_studio.globe", fromlist=["LAYERS"]).LAYERS)
_RULES: list[tuple[str, str]] = [
    (r"(?:(?:show|give|get)(?: me)? )?(?:the |a )?(?:pilot'?s?(?: eye)? view|cockpit(?: view)?)((?: (?:of|over|from|in|near) .+)?)", "pilot_view"),
    (r"(?:stop talking|be quiet|quiet|enough|silence|that will do)", "quiet"),
    (r"(?:turn |set |make )?(?:the )?volume (?:to |at )?(\d{1,3})(?: ?percent| ?%)?|set (?:the )?volume (?:to|at) (.+?)(?: percent)?", "volume_set"),
    (r"(?:turn (?:the )?(?:volume|sound) up|(?:increase|raise) (?:the )?(?:volume|sound)|volume up|louder|awaaz badhao)", "volume_up"),
    (r"(?:turn (?:the )?(?:volume|sound) down|(?:decrease|reduce|lower) (?:the )?(?:volume|sound)|volume down|quieter|awaaz kam karo)", "volume_down"),
    (r"(?:un)?mute(?: (?:the )?(?:sound|volume|computer))?", "mute"),
    (r"(?:play|pause|resume)(?: (?:the )?(?:music|song|video))?", "play_pause"),
    (r"next (?:song|track)|skip (?:this )?(?:song|track)", "next_track"), (r"previous (?:song|track)|last (?:song|track)", "previous_track"),
    (r"what(?:'s| is)? (?:the )?time(?: is it)?(?: now)?|time kya hua(?: hai)?", "time"), (r"what(?:'s| is)? (?:the |today'?s )?(?:date|day)(?: today)?|what day is it(?: today)?", "date"),
    (r"(?:how much |what(?:'s| is) (?:the |my )?)?battery(?: (?:level|left|status))?(?: (?:is|do i have)(?: left)?)?", "battery"),
    (r"(?:what(?:'s| is)|how(?:'s| is)|tell me|show me)? ?(?:the )?weather(?: like)?(?: today| now)?(?: (?:in|for|at) (.+?))?(?: today| now)?", "weather"),
    (r"(?:cancel|stop|clear) (?:all )?(?:the |my )?(?:timers?|reminders?|alarms?)", "cancel_timers"),
    (r"(?:set|start) (?:a |an )?(?:timer|alarm) (?:for |at )?(.+)|(.+?) timer", "timer"),
    (r"remind me (.+)|set (?:a )?reminder (.+)", "reminder"),
    (r"(?:take|make|write|add) (?:a )?note(?: that| saying|:)? (.+)|note (?:down )?(?:that )?(.+)", "note"), (r"(?:read|show)(?: me)? (?:my |the )?(?:last )?notes", "read_notes"),
    (r"remember (?:that )?(.+)", "remember"), (r"lock (?:the |my |this )?(?:screen|computer|laptop|pc)", "lock_screen"),
    (r"take (?:a )?screen ?shot|screen ?shot", "screenshot"), (r"(?:good morning|(?:morning |daily )?briefing|brief me|give me (?:my |the |a )?(?:morning |daily )?briefing)", "briefing"),
    (r"(?:close|hide) (?:the )?(?:globe|god'?s eye(?: view)?|earth|map)", "close_globe"),
    (rf"(?:show|open|find|track|see)(?: me)?(?: all| the| live)* ((?:{_G})\b(?: (?:over|in|near|around|above|at|of|on) .+)?)", "show_globe"),
    (r"(?:(?:show|give|get)(?: me)? )?(?:an? |the )?((?:aerial|satellite|top|bird'?s eye) (?:view|picture|image|photo)s? (?:of|over) .+)", "show_globe"),
    (r"(?:show|open|start)(?: me)? (?:the )?(?:globe|god'?s eye(?: view)?|earth)(?: (?:and|with|to) .+)?|(?:show|take|fly)(?: me)?(?: to)? (.+) on the (?:globe|map|earth)", "show_globe"),
    # speech to text often hears "head" or "hands" for "hand"
    (r"(?:turn on |start |use )?(?:hands?|head|finger|gesture) (?:control|tracking)?(?: for| on| with)? ?(?:the )?globe(?: on)?|(?:move|turn|control) the globe with my (?:hands?|fingers?)", "hand_globe"),
    (r"(?:turn off |stop )(?:the )?(?:hands?|head|finger|gesture) (?:control|tracking|mouse)|(?:hands?|head|finger|gesture) (?:control|tracking|mouse) off|camera off|(?:turn|switch) off the camera", "hand_off"),
    (r"(?:turn on |start |use )?(?:the )?(?:hands?|head|finger|gesture) (?:control|tracking|mouse)(?: on)?|(?:move|control) the mouse with my (?:hands?|fingers?)|camera on|(?:turn|switch) on the camera", "hand_mouse"),
    (r"(?:go|switch to|use) (?:the )?(?:local|offline)(?: model| mode)?|work offline", "use_local"), (r"(?:go|switch to|use) (?:gemini|online)(?: live)?(?: mode)?", "use_gemini"),
    (r"(?:come back|show yourself|show (?:the )?(?:console|dashboard)|open (?:the )?(?:console|dashboard))", "show_screen"), (r"(?:hide yourself|go away|hide (?:the )?(?:console|dashboard))", "hide_screen"),
]
GLOBE = {"open": False}  # "zoom in" and "left" belong to the globe only while it is on the screen
_CLEAN = r"(?:jarvis|hey|hello|hi|ok|okay|please|now|can you|could you|would you|will you|and|so|well|kindly)"


def parse(text: str) -> tuple[str, str] | None:
    """(action, value) when the whole sentence is one skill. Anything longer goes to the AI."""
    t = " ".join(re.sub(r"[?!]|[.,](?=\s|$)", " ", text or "").split())
    t = re.sub(rf"^(?:{_CLEAN}\b\s*)+|(?:\s+(?:please|jarvis|sir))+$", "", t, flags=re.I).strip()
    if not t or len(t) > 220:
        return None
    from . import globe

    if GLOBE["open"] and globe.move(t):
        return "move_globe", t
    for rx, action in _RULES:
        m = re.fullmatch(rx, t, re.I)
        if not m:
            continue
        val = next((g for g in m.groups() if g), "") if m.groups() else ""
        if action == "timer" and m.group(2):  # "10 minute timer" yes, "stop the timer" no
            try:
                when(val)
            except SkillError:
                continue
        if action == "reminder":
            try:
                when(val)
            except SkillError:
                return action, val
        if action == "volume_set" and not re.search(r"\d", val) and not number(val):
            continue
        return action, val
    return None


# ------------------------------------------------------------------ talk (no screen needed)
_CHAT = re.compile(r"^(?:who|what|why|when|where|which|how|tell me|explain|define|do you|are you|is it|can you tell|give me (?:an?|some) (?:idea|joke|fact)|joke|thank|good (?:evening|night|afternoon)|hello|hi)\b", re.I)
_SCREEN = re.compile(r"\b(?:screen|this (?:page|window|mail|email|file|document|sheet)|here|open|close|click|type|press|scroll|tab|window|search|file|folder|excel|word|gmail|mail|draft|delete|send|copy|paste|save|download)\b", re.I)


def is_talk(text: str) -> bool:
    return bool(_CHAT.match(text.strip())) and not _SCREEN.search(text) and len(text) < 400


async def talk(text: str, provider_id: str, model: str, history: list) -> str:
    import asyncio

    from openskydive.types import Message

    from . import localai
    from . import providers as prov

    if provider_id in localai.LOCAL:
        localai.patient()
    p = await asyncio.to_thread(prov.build_provider, provider_id, model or None)
    msgs = [Message("system", persona.text() + f"\nIt is {datetime.now():%A, %d %B %Y, %I:%M %p}. Answer from what you know. If it needs the newest news, prices or results, say you would have to look it up. No lists, no markdown.")]
    msgs += [Message(r, t) for r, t in history[-6:]] + [Message("user", text)]
    out = ""

    async def go() -> None:
        nonlocal out
        async for part in p.stream(msgs, images=(), max_tokens=220):
            out += part
    await asyncio.wait_for(go(), 90)
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S)
    return " ".join(out.replace("*", "").split()).strip()
