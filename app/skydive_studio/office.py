"""Office control (1.0.55): blocked apps, limits, a readable record, cost, and saved tasks.

Everything stays on this computer. The PIN stops staff from changing these settings inside the app;
it is not protection against someone who can edit files on the computer.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import secrets
import threading
import time
from typing import Any

from .config import DATA_DIR, flog

FILE = DATA_DIR / "office.json"
USAGE = DATA_DIR / "office_usage.json"
TASKS = DATA_DIR / "saved_tasks.json"
RECORDS = DATA_DIR / "records"
DEFAULTS: dict[str, Any] = {"blocked": [], "never_send": False, "never_delete": False, "daily_minutes": 0, "daily_usd": 0.0,
                            "idle_minutes": 5, "record": True, "pin": ""}
_lock = threading.RLock()
_cache: dict | None = None
_wrong = [0, 0.0]  # wrong PINs, wait until


class OfficeError(RuntimeError):
    pass


def _read(path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def load() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            _cache = {**DEFAULTS, **{k: v for k, v in _read(FILE).items() if k in DEFAULTS}}
        return _cache


def public() -> dict:
    d = {k: v for k, v in load().items() if k != "pin"}
    return {**d, "locked": bool(load()["pin"]), "today": today(), "tasks": tasks()}


# ------------------------------------------------------------------ settings and PIN
def _hash(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def _check_pin(pin: str) -> None:
    saved = load()["pin"]
    if not saved:
        return
    if time.time() < _wrong[1]:
        raise OfficeError("Too many wrong PINs. Wait one minute.")
    salt, _, want = saved.partition(":")
    if not secrets.compare_digest(_hash(str(pin or ""), salt), want):
        _wrong[0] += 1
        if _wrong[0] >= 5:
            _wrong[:] = [0, time.time() + 60]
        raise OfficeError("The office PIN is not correct.")
    _wrong[:] = [0, 0.0]


def save(patch: dict, pin: str = "") -> dict:
    with _lock:
        _check_pin(pin)
        d = dict(load())
        if "blocked" in patch:
            words = patch["blocked"] if isinstance(patch["blocked"], list) else re.split(r"[,\n]", str(patch["blocked"]))
            d["blocked"] = sorted({" ".join(str(w).casefold().split())[:60] for w in words if len(str(w).strip()) >= 3})[:100]
        for k in ("never_send", "never_delete", "record"):
            if k in patch:
                d[k] = bool(patch[k])
        for k, top in (("daily_minutes", 1440), ("idle_minutes", 120), ("daily_usd", 1000)):
            if k in patch:
                try:
                    v = min(float(top), max(0.0, float(patch[k] or 0)))
                except (TypeError, ValueError):
                    raise OfficeError("Limits must be numbers.") from None
                d[k] = v if k == "daily_usd" else int(v)
        new = patch.get("new_pin")
        if new is not None:
            new = str(new).strip()
            if new and not re.fullmatch(r"\d{4,12}", new):
                raise OfficeError("The PIN must be 4 to 12 digits.")
            salt = secrets.token_hex(16)
            d["pin"] = f"{salt}:{_hash(new, salt)}" if new else ""
        global _cache
        _write(FILE, d)
        _cache = d
        record("settings", "Office settings changed", "ok")
        return public()


def blocked(*texts: str) -> str:
    """The blocked word found in an app name, window title or address ('' = allowed)."""
    words = load()["blocked"]
    if not words:
        return ""
    hay = " ".join(str(t or "") for t in texts).casefold()
    return next((w for w in words if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", hay)), "")


# ------------------------------------------------------------------ record (opens in Excel)
def record(kind: str, what: str, result: str = "") -> None:
    if not load()["record"]:
        return
    row = [time.strftime("%H:%M:%S"), kind, what[:300], result[:200]]
    # A cell that starts with = + - @ would run as a formula in Excel.
    row = [("'" + c) if c[:1] in "=+-@\t" else c for c in (" ".join(str(c).split()) for c in row)]
    try:
        with _lock:
            RECORDS.mkdir(parents=True, exist_ok=True)
            path = RECORDS / (time.strftime("%Y-%m-%d") + ".csv")
            new = not path.exists()
            with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["Time", "Type", "What", "Result"])
                w.writerow(row)
    except Exception as exc:
        flog(f"RECORD failed: {type(exc).__name__}")


def hide_typed(line: str) -> str:
    """The record says that something was typed, not what."""
    return re.sub(r'\b(type(?: #\d+)?) "(.*?)"(?=\s*(?:\(|$))', lambda m: f"{m.group(1)} ({len(m.group(2))} letters)", line, flags=re.S)


def open_records() -> None:
    RECORDS.mkdir(parents=True, exist_ok=True)
    os.startfile(str(RECORDS))  # type: ignore[attr-defined]


# ------------------------------------------------------------------ time and cost
def today() -> dict:
    d = _read(USAGE).get(time.strftime("%Y-%m-%d"), {})
    return {"minutes": round(float(d.get("seconds", 0)) / 60, 1), "usd": round(float(d.get("usd", 0)), 4)}


def add_usage(seconds: float, usd: float) -> None:
    with _lock:
        all_ = _read(USAGE)
        d = all_.setdefault(time.strftime("%Y-%m-%d"), {"seconds": 0, "usd": 0})
        d["seconds"] = float(d.get("seconds", 0)) + max(0.0, seconds)
        d["usd"] = float(d.get("usd", 0)) + max(0.0, usd)
        for k in sorted(all_)[:-60]:
            all_.pop(k)
        _write(USAGE, all_)


def limit_reached() -> str:
    s, t = load(), today()
    if s["daily_minutes"] and t["minutes"] >= s["daily_minutes"]:
        return f"Today's limit of {s['daily_minutes']} minutes is reached."
    if s["daily_usd"] and t["usd"] >= s["daily_usd"]:
        return f"Today's cost limit of ${s['daily_usd']:g} is reached."
    return ""


# ------------------------------------------------------------------ saved tasks
def _key(name: str) -> str:
    return re.sub(r"^(?:the|my)\s+", "", " ".join(re.sub(r"[^\w\s]", " ", str(name)).casefold().split()))[:60]


def tasks() -> dict[str, str]:
    return {k: v for k, v in _read(TASKS).items() if isinstance(v, str)}


def save_task(name: str, steps: str) -> str:
    from .providers import looks_like_secret

    key, steps = _key(name), str(steps or "").strip()[:3000]
    if not key or len(steps) < 5:
        raise OfficeError("A saved task needs a name and its steps.")
    if looks_like_secret(steps) or re.search(r"\b(password|passcode|otp|cvv|pin)\b\s*(?:is|:|=)", steps, re.I):
        raise OfficeError("Passwords, OTPs and card details are never saved.")
    with _lock:
        t = tasks()
        if key not in t and len(t) >= 100:
            raise OfficeError("There are already 100 saved tasks.")
        t[key] = steps
        _write(TASKS, t)
    return key


def find_task(name: str) -> tuple[str, str]:
    t, key = tasks(), _key(name)
    if key in t:
        return key, t[key]
    near = [k for k in t if key and (key in k or k in key)]
    if len(near) == 1:
        return near[0], t[near[0]]
    raise OfficeError(f"No saved task with that name. Saved: {', '.join(t) or 'none'}.")


def delete_task(name: str) -> None:
    with _lock:
        t = tasks()
        t.pop(_key(name), None)
        _write(TASKS, t)
