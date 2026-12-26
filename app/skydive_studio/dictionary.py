"""My words: fixes for what the speech model writes, and a list the user can teach (1.0.31).

Two lists are used on every sentence the app hears:
  * the user's own list (data/dictionary.json), which the user can change at any time, and
  * a built-in list of common Hindi spellings of English words (Gmail, Chrome, subject ...).
Hindi spelled-out email letters ("आर के आर ... एट द रेट जीमेल डॉट कॉम") are also turned into letters.
Nothing here uses the network. Everything is plain text replacement.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque

_LOCK = threading.Lock()
_RECENT: deque[str] = deque(maxlen=12)
_CACHE: dict = {"mtime": None, "entries": []}

_B = r"(?<![\w\u0900-\u097F])"  # word start (works for Hindi letters too)
_E = r"(?![\w\u0900-\u097F])"   # word end

# Common Hindi-letter spellings of English words (heard -> write). Longest phrases are tried first.
BUILTIN: list[tuple[str, str]] = [
    ("टेस्ट मेल", "test mail"), ("तेस्ट मेल", "test mail"), ("टेस्ट ईमेल", "test email"),
    ("जीमेल", "Gmail"), ("जी मेल", "Gmail"), ("ईमेल", "email"), ("इमेल", "email"),
    ("क्रोम ब्राउज़र", "Chrome browser"), ("क्रोम ब्राउजर", "Chrome browser"), ("क्रोम ब्रुवजर", "Chrome browser"), ("क्रोम ब्रौजर", "Chrome browser"),
    ("गूगल क्रोम", "Google Chrome"), ("क्रोम", "Chrome"), ("गूगल", "Google"),
    ("ब्राउज़र", "browser"), ("ब्राउजर", "browser"), ("ब्रौजर", "browser"), ("ब्रुवजर", "browser"), ("ब्रॉउज़र", "browser"),
    ("एज ब्राउज़र", "Edge browser"), ("माइक्रोसॉफ्ट एज", "Microsoft Edge"),
    ("सब्जेक्ट", "subject"), ("सबजेक्ट", "subject"), ("सबज्यक्त", "subject"), ("सब्जैक्ट", "subject"),
    ("कंपोज़", "Compose"), ("कंपोज", "Compose"), ("कम्पोज़", "Compose"), ("कम्पोज", "Compose"),
    ("सेंड", "Send"), ("ड्राफ्ट", "draft"), ("इनबॉक्स", "Inbox"),
    ("आउटलुक", "Outlook"), ("वर्ड", "Word"), ("एक्सेल", "Excel"), ("नोटपैड", "Notepad"),
    ("यूट्यूब", "YouTube"), ("यूटयूब", "YouTube"), ("व्हाट्सएप", "WhatsApp"), ("व्हाट्सऐप", "WhatsApp"), ("वॉट्सऐप", "WhatsApp"),
    ("फेसबुक", "Facebook"), ("लिंक्डइन", "LinkedIn"), ("टाइप", "type"),
]
# Hindi words said while spelling an email address.
_EMAIL_PHRASES: list[tuple[str, str]] = [
    ("एट द रेट ऑफ", " at the rate "), ("एट द रेट", " at the rate "), ("एट दी रेट", " at the rate "), ("ऐट द रेट", " at the rate "),
    ("एट ऑफ", " at the rate "), ("डॉट कॉम", " dot com "), ("डॉट कोम", " dot com "), ("डॉट कम", " dot com "),
    ("डॉट इन", " dot in "), ("डॉट नेट", " dot net "), ("डॉट ओआरजी", " dot org "),
]
_LETTERS = {
    "आर": "r", "के": "k", "एच": "h", "यू": "u", "एल": "l", "ए": "a", "जी": "g", "एम": "m", "डी": "d", "सी": "c",
    "बी": "b", "एस": "s", "टी": "t", "पी": "p", "एन": "n", "ओ": "o", "आई": "i", "वाई": "y", "एक्स": "x",
    "जे": "j", "क्यू": "q", "ई": "e", "एफ": "f", "वी": "v", "जेड": "z", "डब्ल्यू": "w", "डबल्यू": "w",
}
_LET_ALT = "|".join(sorted(_LETTERS, key=len, reverse=True))
_SEP = r"[\s,.\-]+"
_RUN_RE = re.compile(
    rf"{_B}((?:{_LET_ALT}|[A-Za-z])(?:{_SEP}(?:{_LET_ALT}|[A-Za-z])){{2,}})[\s,.\-]*(?=at the rate)", re.I)


def _path():
    from .config import DATA_DIR
    return DATA_DIR / "dictionary.json"


def _norm(s: str) -> str:
    return " ".join(str(s or "").casefold().strip(" .,!?;:\"'").split())


def load_user() -> list[dict]:
    p = _path()
    try:
        mt = p.stat().st_mtime
    except Exception:
        return []
    with _LOCK:
        if _CACHE["mtime"] == mt:
            return list(_CACHE["entries"])
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        ents = [e for e in data.get("entries", []) if isinstance(e, dict) and e.get("heard") and "say" in e]
    except Exception:
        ents = []
    with _LOCK:
        _CACHE["mtime"], _CACHE["entries"] = mt, ents
    return list(ents)


def _save(entries: list[dict]) -> None:
    p = _path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"entries": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    with _LOCK:
        _CACHE["mtime"] = None


def learn(heard: str, say: str) -> dict:
    """Add or change one word. Returns the saved entry."""
    h, s = _norm(heard), str(say or "").strip()
    if not h or not s:
        raise ValueError("Both parts are needed: what is heard and what to write.")
    if len(h) > 80 or len(s) > 200:
        raise ValueError("That is too long.")
    ents = [e for e in load_user() if _norm(e["heard"]) != h]
    ent = {"heard": h, "say": s, "added": time.strftime("%Y-%m-%d")}
    ents.append(ent)
    _save(ents)
    return ent


def forget(heard: str) -> bool:
    h = _norm(heard)
    ents = load_user()
    keep = [e for e in ents if _norm(e["heard"]) != h]
    if len(keep) == len(ents):
        return False
    _save(keep)
    return True


def note_heard(text: str) -> None:
    t = (text or "").strip()
    if t:
        _RECENT.appendleft(t)


def snapshot() -> dict:
    return {"user": load_user(), "builtin": [{"heard": a, "say": b} for a, b in BUILTIN], "recent": list(_RECENT)}


def _sub(text: str, heard: str, say: str) -> str:
    pat = re.compile(_B + r"\s+".join(re.escape(w) for w in heard.split()) + _E, re.I)
    return pat.sub(lambda m: say, text)


def _hindi_email(text: str) -> str:
    if "रेट" not in text and "at the rate" not in text.lower():
        return text
    for a, b in _EMAIL_PHRASES:
        text = text.replace(a, b)
    def run(m):
        out = []
        for tok in re.split(_SEP, m.group(1).strip()):
            tok = tok.strip()
            if not tok:
                continue
            out.append(_LETTERS.get(tok, tok.lower()) if tok not in _LETTERS else _LETTERS[tok])
        return " ".join(out) + " "
    text = _RUN_RE.sub(run, text)
    text = re.sub(r"जीमेल|जी मेल", "gmail", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def apply(text: str) -> str:
    """Fix one heard sentence: Hindi email words, the user's list, then the built-in list."""
    if not text:
        return text
    out = _hindi_email(text)
    pairs = [(_norm(e["heard"]), str(e["say"])) for e in load_user()]
    pairs += [(_norm(a), b) for a, b in BUILTIN]
    for heard, say in sorted(pairs, key=lambda p: -len(p[0])):
        if heard and heard in out.casefold():
            out = _sub(out, heard, say)
    return out


# ---- teaching by voice: "remember jemail means Gmail" / "forget jemail"
_TEACH = re.compile(r"^\s*(?:please\s+)?(?:remember|learn|note)(?:\s+that)?[\s,:]+(.+?)\s+(?:means|mean|is|as|equals?)\s+(.+?)[\s.!?]*$", re.I | re.S)
_TEACH_HI = re.compile(r"^\s*(?:याद रखो|याद रखिए|सीखो|सीखिए)[\s,:]+(.+?)\s+(?:का मतलब|मतलब|यानी|को)\s+(.+?)[\s.!?।]*$", re.S)
_FORGET = re.compile(r"^\s*(?:please\s+)?forget(?:\s+the\s+word)?[\s,:]+(.+?)[\s.!?]*$", re.I | re.S)
_FORGET_HI = re.compile(r"^\s*(?:भूल जाओ|भूल जाइए)[\s,:]+(.+?)[\s.!?।]*$", re.S)


def teach_command(text: str):
    """If the sentence teaches or removes a word, do it. Returns a short message to say, or None."""
    t = (text or "").strip()
    if not t:
        return None
    m = _TEACH.match(t) or _TEACH_HI.match(t)
    if m:
        heard, say = m.group(1).strip(" \"'"), m.group(2).strip(" \"'")
        try:
            ent = learn(heard, say)
        except ValueError as exc:
            return str(exc)
        return f"Okay. When I hear {ent['heard']}, I will write {ent['say']}."
    m = _FORGET.match(t) or _FORGET_HI.match(t)
    if m:
        w = m.group(1).strip(" \"'")
        return f"Okay, I forgot {w}." if forget(w) else f"I did not have {w} in my list."
    return None
