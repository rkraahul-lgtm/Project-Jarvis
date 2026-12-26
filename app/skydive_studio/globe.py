"""God's Eye View (MIT, by Bilawal Sidhu) as a part of Jarvis. It is installed separately by SETUP_GODS_EYE.ps1 and
started only when the user asks for it. Its server answers this computer only."""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .config import BUNDLE_DIR, DATA_DIR, LOGS_DIR, ROOT, flog

PORT = 47861
LINK = DATA_DIR / "globe.json"  # written by the setup script: {"dir": ..., "node": ...}
LAYERS = [
    (r"military (?:planes?|aircraft|flights?|jets?)", ["military"], "Military aircraft"),
    (r"flights?|planes?|aircraft|aeroplanes?|air ?traffic", ["flights"], "Flights"),
    (r"ships?|vessels?|boats?|shipping", ["ais-live-vessels"], "Ships"),
    (r"satellites?|space ?station|iss", ["satellites"], "Satellites"),
    (r"earth ?quakes?", ["earthquakes"], "Earthquakes"),
    (r"fires?|wildfires?", ["fire-perimeters", "local-firms"], "Fires"),
    (r"(?:public |traffic )?cameras?|cctv", ["cctv"], "Public cameras"),
    (r"rain|radar|clouds?|weather|storms?|cyclones?", ["weather-satellite", "weather-radar", "weather-cyclones"], "Weather"),
    (r"lightning", ["weather-lightning"], "Lightning"),
    (r"air quality|pollution|aqi", ["air-quality"], "Air quality"),
    (r"wind", ["wind"], "Wind"),
    (r"trains?|railways?", ["rail"], "Trains"),
    (r"radio", ["radio"], "Radio stations"),
    (r"rockets?|launch(?:es)?", ["rocket-launches"], "Rocket launches"),
    (r"traffic", ["traffic"], "Road traffic"),
]
HEIGHT = {"PCLI": 2_600_000, "ADM1": 700_000, "ADM2": 200_000}


_WORDS = r"right now|now|today|please|the globe|globe|(?:on |from )?(?:the )?map|god'?s eye(?: view)?|live|(?:just )?like (?:in |on )?google maps?|(?:in|on) google maps?|(?:an? |the )?(?:aerial|satellite|top|bird'?s eye|close|closer|street)(?: satellite)? (?:view|picture|image|photo|look)s?(?: of)?|view|show(?: me)?|take me to|fly(?: me)? to|go to|zoom (?:in )?(?:to|on)|city|jarvis"


def parse(text: str) -> tuple[str, str]:
    """'show flights over Delhi' -> ('flights', 'Delhi');  'aerial view of India Gate' -> ('', 'India Gate')"""
    t = " ".join(re.sub(r"[?!.]", " ", text).split())
    plain = " ".join(re.sub(rf"\b(?:{_WORDS})(?!\w)", " ", t, flags=re.I).split())
    m = re.search(r"^(.*?)\b(?:over|in|near|around|above|at|of|on|to)\s+(?:the )?(.{2,80})$", plain, re.I)
    head, place = (m.group(1), m.group(2)) if m else (plain, "")
    what = next((rx for rx, _l, _n in LAYERS if re.search(rf"\b(?:{rx})\b", head, re.I)), "")
    if not what:  # no subject: all of it is the name of a place, like Statue of Liberty
        place = plain
    place = re.sub(r"^(?:\s|,|(?:the|of|over|in|at|on|to|a|an|me)\b)+|(?:\s|,|\b(?:the|of|in|on))+$", "", place, flags=re.I)
    return what, "" if place.lower() in ("world", "earth", "whole world", "planet") else place


# the places asked for most, so they need no lookup
KNOWN = {"delhi": (28.61, 77.21), "new delhi": (28.61, 77.21), "mumbai": (19.08, 72.88), "meerut": (28.98, 77.71), "prayagraj": (25.44, 81.85), "lucknow": (26.85, 80.95),
         "bengaluru": (12.97, 77.59), "bangalore": (12.97, 77.59), "hyderabad": (17.38, 78.48), "chennai": (13.08, 80.27), "kolkata": (22.57, 88.36), "pune": (18.52, 73.86),
         "london": (51.51, -0.13), "dubai": (25.20, 55.27), "new york": (40.71, -74.01), "singapore": (1.35, 103.82), "tokyo": (35.68, 139.69), "paris": (48.86, 2.35)}


MARKS = {"india gate": (28.6129, 77.2295), "taj mahal": (27.1751, 78.0421), "red fort": (28.6562, 77.2410), "qutub minar": (28.5245, 77.1855), "lotus temple": (28.5535, 77.2588),
         "gateway of india": (18.9220, 72.8347), "golden temple": (31.6200, 74.8765), "eiffel tower": (48.8584, 2.2945), "statue of liberty": (40.6892, -74.0445)}
WIDE = 160_000  # so that planes and ships have room


def _get(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "JarvisDesktop/1.3 (personal use)"}), timeout=8) as r:
        return json.load(r)


def _height(ext: list | None, kind: str) -> int:
    """From how high the whole place fits in the picture."""
    if ext and len(ext) == 4:
        lat = math.radians((ext[1] + ext[3]) / 2)
        km = max(abs(ext[2] - ext[0]) * 111 * math.cos(lat), abs(ext[1] - ext[3]) * 111)
        return int(min(6_000_000, max(600, km * 1000 * (1.3 if km > 60 else 1.0 if km < 3 else 0.6))))
    return {"country": 2_600_000, "state": 700_000, "city": 12_000, "town": 7_000, "district": 6_000, "village": 3_000}.get(kind, 600)


def find(place: str) -> dict:
    low = place.lower()
    for table, h in ((KNOWN, 12_000), (MARKS, 600)):
        if low in table:
            return {"name": place.title() if place.islower() else place, "lat": table[low][0], "lon": table[low][1], "height": h}
    if low == "india":
        return {"name": "India", "lat": 22.5, "lon": 79.0, "height": 3_600_000}
    try:  # OpenStreetMap, through Photon: knows monuments, courts, stations, streets. India first.
        f = _get("https://photon.komoot.io/api/?" + urllib.parse.urlencode({"q": place, "limit": 1, "lang": "en", "lat": 28.6, "lon": 77.2, "zoom": 5}))["features"][0]
        p, (lon, lat) = f["properties"], f["geometry"]["coordinates"]
        return {"name": p.get("name") or place, "lat": lat, "lon": lon, "height": _height(p.get("extent"), p.get("type") or p.get("osm_value") or "")}
    except (OSError, KeyError, IndexError, ValueError) as exc:
        flog(f"GLOBE place search: {type(exc).__name__}")
    hits = _get("https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode({"name": place, "count": 1, "language": "en", "format": "json"})).get("results") or []
    if not hits:
        raise LookupError(f"I could not find a place called {place}.")
    h = hits[0]
    return {"name": h["name"], "lat": h["latitude"], "lon": h["longitude"], "height": HEIGHT.get(h.get("feature_code"), 12_000)}


def view(what: str, place: str, spot=find) -> tuple[dict, str]:
    layers, name = next(((ls, n) for rx, ls, n in LAYERS if rx == what), ([], ""))
    if place:
        p = spot(place)
        cam = {"lat": p["lat"], "lon": p["lon"], "altitude_m": max(WIDE, p["height"]) if name else p["height"], "heading_deg": 0, "pitch_deg": -90}
        say = f"{name} over {p['name']}" if name else f"{p['name']} from above"
    else:
        cam = {"lat": 22.5, "lon": 79.0, "altitude_m": 11_000_000, "heading_deg": 0, "pitch_deg": -90}
        say = name or "The globe"
    return {"camera": cam, "layers": layers}, say


# spoken moves: how far across the picture, and how much closer
MOVES = [(r"(?:zoom )?(?:way |much )closer|zoom (?:way |much )in|zoom in (?:a lot|more|fully)", 0, 0, 2.0), (r"zoom in|(?:go |come )?closer|(?:go )?down(?:wards)?|nearer", 0, 0, 0.9),
         (r"zoom out (?:a lot|more|fully)", 0, 0, -2.0), (r"zoom out|(?:go |move )?(?:back|away|higher|farther|further)", 0, 0, -0.9),
         (r"(?:go |move |turn )?(?:to the )?(?:left|west)", 0.4, 0, 0), (r"(?:go |move |turn )?(?:to the )?(?:right|east)", -0.4, 0, 0),
         (r"(?:go |move )?(?:up|north)", 0, 0.4, 0), (r"(?:go |move )?south", 0, -0.4, 0)]


def move(text: str) -> tuple[float, float, float] | None:
    t = " ".join(re.sub(r"[?!.,]", " ", text).split())
    t = re.sub(r"\b(?:a (?:little|bit)|bit|little|the globe|globe|the map|map|please|more)\b(?=.)|\b(?:please|a bit|a little)$", " ", t, flags=re.I) if not re.search(r"zoom (?:in|out) more", t, re.I) else t
    t = " ".join(t.split())
    return next(((x, y, z) for rx, x, y, z in MOVES if re.fullmatch(rx, t, re.I)), None)


class Globe:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.proc: subprocess.Popen | None = None
        self.app_port = 0
        self.last: dict = {}
        self.open_ = False
        self._lock = threading.Lock()

    def place(self) -> dict:
        try:
            d = json.loads(LINK.read_text(encoding="utf-8-sig"))
            if (Path(d["dir"]) / "node_modules" / "vite" / "bin" / "vite.js").is_file() and Path(d["node"]).is_file():
                return d
        except Exception:
            pass
        return {}

    @property
    def installed(self) -> bool:
        return bool(self.place())

    @staticmethod
    def _bridge(gev: Path) -> None:
        """Keep the small hand-control script inside the globe up to date. jarvis-head.js is the name the page asks for."""
        src = next((p for p in (BUNDLE_DIR / "globe" / "jarvis-hand.js", ROOT / "globe" / "jarvis-hand.js") if p.is_file()), None)
        dst = gev / "dist" / "jarvis-head.js"
        try:
            if src is not None and (not dst.is_file() or dst.read_bytes() != src.read_bytes()):
                dst.write_bytes(src.read_bytes())
        except OSError as exc:
            flog(f"GLOBE hand script not updated: {exc}")

    def _up(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/?embed=1", timeout=1.5) as r:
                return r.status == 200
        except Exception:
            return False

    def start(self, wait: float = 40.0) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None and self._up():
                return
            d = self.place()
            if not d:
                raise LookupError("God's Eye is not set up yet. Run SETUP_GODS_EYE once, from the Jarvis folder.")
            self._bridge(Path(d["dir"]))
            env = {**os.environ, "GEV_EMBED_FRAME_ANCESTORS": f"http://127.0.0.1:{self.app_port}", "BROWSER": "none"}
            for k in list(env):  # Jarvis's own keys are none of its business
                if k.endswith(("_API_KEY", "_TOKEN")):
                    env.pop(k)
            log = open(LOGS_DIR / "globe.log", "w", encoding="utf-8")
            self.proc = subprocess.Popen([d["node"], str(Path(d["dir"]) / "node_modules" / "vite" / "bin" / "vite.js"), "preview", "--host", "127.0.0.1",
                                          "--port", str(PORT), "--strictPort"], cwd=d["dir"], env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
            end = time.monotonic() + wait
            while time.monotonic() < end:
                if self.proc.poll() is not None:
                    raise LookupError("God's Eye could not start. The reason is in the log folder, file globe.log.")
                if self._up():
                    flog("GLOBE started")
                    return
                time.sleep(0.4)
            raise LookupError("God's Eye took too long to start.")

    def show(self, text: str = "", pilot: dict | None = None) -> str:
        from . import skills

        if not self.installed:
            raise LookupError("God's Eye is not set up yet. Run SETUP_GODS_EYE once, from the Jarvis folder.")
        what, place = parse(text)
        v, say = view(what, place)
        self.start()
        self.last, self.open_ = v, True
        skills.GLOBE["open"] = True
        self.engine.bus.publish("jarvis.globe", {"open": True, "url": f"http://127.0.0.1:{PORT}/?embed=1", "view": v, "title": say, "pilot": pilot})
        return say

    def pilot(self, text: str) -> str:
        """The view from a real plane: a named flight, or the nearest one over a place."""
        t = re.sub(r"\b(?:flight|plane|aircraft|number|no|the|a|an|any|of|from|cockpit|pilot'?s?(?: eye)?|view|show|me)\b", " ", text, flags=re.I)
        m = re.search(r"\b([a-z]{3}|[a-z]\d|\d[a-z]|[a-z]{2})[\s-]?(\d{1,4}[a-z]?)\b", t, re.I)
        if m:
            code = m.group(1).upper()
            code = {"6E": "IGO", "AI": "AIC", "IX": "AXB", "SG": "SEJ", "QP": "AKJ", "EK": "UAE", "QR": "QTR", "EY": "ETD", "BA": "BAW", "SQ": "SIA", "LH": "DLH"}.get(code, code)
            who = {"id": code + m.group(2).upper()}
            place, say = "", f"Looking for flight {m.group(1).upper()} {m.group(2).upper()}"
        else:
            who, place = {"id": ""}, parse("flights " + t)[1] or parse(t)[1] or "Delhi"
        self.show("flights over " + (place or "Delhi"), who)
        return say if m else f"Finding a plane over {place}"

    def nudge(self, text: str) -> None:
        m = move(text)
        if m is None:
            raise LookupError("Say zoom in, zoom out, left, right, north or south.")
        if not self.open_:
            raise LookupError("The globe is not open.")
        self.engine.bus.publish("jarvis.globemove", {"dx": m[0], "dy": m[1], "zoom": m[2]})

    def close(self) -> None:
        from . import skills

        self.open_ = False
        skills.GLOBE["open"] = False
        self.engine.bus.publish("jarvis.globe", {"open": False})

    def stop(self) -> None:
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            p.terminate()
