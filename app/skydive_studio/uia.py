"""Windows UI Automation helper for Jarvis (1.0.36).

Reads the names of the controls in the window the user is working in
("To", "Subject", "Send" ...) so the AI can act on a control by its number
(`press #12`, `type #7 "text"`) instead of guessing pixels. It also reads a
field's text back after typing, so the same text is never typed twice.

All COM work runs on ONE worker thread (UI Automation objects must stay on
the thread that made them). Every call is optional: if UI Automation is not
available, Jarvis simply works from the screenshot as before.

Privacy: Jarvis's own windows and windows whose title matches the
sensitive keywords are never read. Password fields never send their value.
"""
from __future__ import annotations

import concurrent.futures as _cf
import ctypes
import itertools
import sys
import threading
import time
from typing import Any, Callable

IS_WIN = sys.platform == "win32"

# UI Automation ids (UIAutomationClient.h)
TREE_DESCENDANTS = 4
P_BOUNDS, P_CTYPE, P_NAME, P_HASFOCUS, P_FOCUSABLE, P_ENABLED = 30001, 30003, 30005, 30008, 30009, 30010
P_AUTOID, P_HELP, P_PASSWORD, P_OFFSCREEN, P_VALUE, P_VALUE_RO = 30011, 30013, 30019, 30022, 30045, 30046
PAT_INVOKE, PAT_VALUE = 10000, 10002

ROLES = {
    50000: "AXButton", 50002: "AXCheckBox", 50003: "AXComboBox", 50004: "AXTextField", 50005: "AXLink",
    50007: "AXCell", 50011: "AXMenuItem", 50013: "AXRadioButton", 50015: "AXSlider", 50019: "AXTab",
    50024: "AXRow", 50029: "AXCell", 50030: "AXTextArea", 50031: "AXMenuButton", 50016: "AXIncrementor",
}
# Order of importance when the list must be cut: fields and buttons first.
_RANK = {"AXTextField": 0, "AXTextArea": 0, "AXComboBox": 1, "AXButton": 1, "AXMenuButton": 1, "AXCheckBox": 2,
         "AXRadioButton": 2, "AXTab": 2, "AXMenuItem": 2, "AXLink": 3, "AXSlider": 3, "AXIncrementor": 3,
         "AXCell": 4, "AXRow": 4}
MAX_SEND = 90          # elements given to the model (keeps the prompt small)
MAX_SEND_LIVE = 290    # Gemini Live looks names up here, so a longer list costs nothing (1.0.52)
live = False           # set by livemode while it is acting
READ_BUDGET_S = 1.6    # give up on a slow window

_pool: _cf.ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()
_auto: Any = None
_mod: Any = None
_init_error: str | None = None
_tables: dict[str, list] = {}   # table id -> element objects (index = n - 1)
_table_order: list[str] = []
_counter = itertools.count(1)
last_info: dict[str, Any] = {}


def _init_thread() -> None:
    global _auto, _mod, _init_error
    try:
        import comtypes  # type: ignore
        import comtypes.client  # type: ignore

        comtypes.CoInitialize()
        _mod = comtypes.client.GetModule("UIAutomationCore.dll")
        _auto = comtypes.client.CreateObject(_mod.CUIAutomation, interface=_mod.IUIAutomation)
    except Exception as exc:  # comtypes missing, or UIA not available
        _auto = None
        _init_error = f"{type(exc).__name__}: {str(exc)[:160]}"


def _executor() -> _cf.ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = _cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia", initializer=_init_thread)
        return _pool


def run(fn: Callable, *args, timeout: float = 3.0):
    """Run fn on the UI Automation thread and wait (bounded) for it."""
    if not IS_WIN:
        return None
    fut = _executor().submit(fn, *args)
    return fut.result(timeout=timeout)


def available() -> bool:
    try:
        return bool(run(lambda: _auto is not None, timeout=8.0))
    except Exception:
        return False


# ------------------------------------------------------------------ reading
def _foreground() -> tuple[int, str]:
    u = ctypes.windll.user32  # type: ignore[attr-defined]
    hwnd = int(u.GetForegroundWindow() or 0)
    n = u.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, n + 1))
    u.GetWindowTextW(hwnd, buf, n + 1)
    return hwnd, buf.value


def _cond():
    a = _auto
    roles = [a.CreatePropertyCondition(P_CTYPE, ct) for ct in ROLES]
    anyrole = roles[0]
    for c in roles[1:]:
        anyrole = a.CreateOrCondition(anyrole, c)
    return a.CreateAndCondition(a.CreatePropertyCondition(P_OFFSCREEN, False), anyrole)


_COND: Any = None
_CACHE: Any = None


def _cache_request():
    cr = _auto.CreateCacheRequest()
    for p in (P_BOUNDS, P_CTYPE, P_NAME, P_HASFOCUS, P_FOCUSABLE, P_ENABLED, P_AUTOID, P_HELP, P_PASSWORD, P_VALUE):
        cr.AddProperty(p)
    return cr


def _txt(v: Any, cap: int = 120) -> str:
    if not isinstance(v, str):
        return ""
    return " ".join(v.split())[:cap]


def _read(frame_seq: int, frame_w: int, frame_h: int, disp: tuple[float, float, float, float],
          skip_title: Callable[[str], bool]) -> dict | None:
    """Build an `ax.elements` payload for the foreground window (worker thread)."""
    global _COND, _CACHE
    if _auto is None:
        return None
    t0 = time.monotonic()
    hwnd, title = _foreground()
    if not hwnd or skip_title(title):
        last_info.update(skipped=title[:60], ms=0)
        return None
    if _COND is None:
        _COND = _cond()
        _CACHE = _cache_request()
    root = _auto.ElementFromHandle(hwnd)
    arr = root.FindAllBuildCache(TREE_DESCENDANTS, _COND, _CACHE)
    dx, dy, dw, dh = disp
    sx, sy = frame_w / max(1.0, dw), frame_h / max(1.0, dh)
    rows: list[tuple[int, int, dict, Any]] = []
    for i in range(arr.Length):
        if time.monotonic() - t0 > READ_BUDGET_S:
            break
        e = arr.GetElement(i)
        try:
            role = ROLES.get(int(e.GetCachedPropertyValue(P_CTYPE)))
            if not role:
                continue
            b = e.GetCachedPropertyValue(P_BOUNDS)
            left, top, w, h = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            if w < 3 or h < 3:
                continue
            name = _txt(e.GetCachedPropertyValue(P_NAME))
            el: dict[str, Any] = {
                "role": role,
                "x": int((left - dx) * sx), "y": int((top - dy) * sy),
                "w": max(1, int(w * sx)), "h": max(1, int(h * sy)),
            }
            if name:
                el["title"] = name
            help_ = _txt(e.GetCachedPropertyValue(P_HELP))
            if help_ and help_ != name:
                el["placeholder"] = help_
            if not name and not help_:
                aid = _txt(e.GetCachedPropertyValue(P_AUTOID), 60)
                if aid:
                    el["id"] = aid
            if role in ("AXTextField", "AXTextArea", "AXComboBox") and not e.GetCachedPropertyValue(P_PASSWORD):
                val = _txt(e.GetCachedPropertyValue(P_VALUE), 200)
                if val:
                    el["value"] = val
            if not e.GetCachedPropertyValue(P_ENABLED):
                el["enabled"] = False
            if not (name or el.get("placeholder") or el.get("id") or el.get("value")) and role not in ("AXTextField", "AXTextArea"):
                continue  # a nameless button or link is no help to the model
            cx, cy = el["x"] + el["w"] // 2, el["y"] + el["h"] // 2
            if not (0 <= cx < frame_w and 0 <= cy < frame_h):
                continue
            rows.append((_RANK.get(role, 5), len(rows), el, e))
        except Exception:
            continue
    # 1.0.52: a mail list has the same button on every line ("Not starred"). Those filled the list and
    # pushed out the compose window's own buttons (log 22 Dec 16:57). Repeats now go last.
    seen: dict[tuple, int] = {}
    ranked = []
    for rank, i, el, e in rows:
        key = (el["role"], el.get("title", ""))
        seen[key] = seen.get(key, 0) + 1
        ranked.append((rank + (10 if key[1] and seen[key] > 3 else 0), i, el, e))
    rows = sorted(ranked, key=lambda r: (r[0], r[1]))
    limit = MAX_SEND_LIVE if live else MAX_SEND
    truncated = len(rows) > limit
    rows = rows[:limit]
    rows.sort(key=lambda r: (r[2]["y"], r[2]["x"]))  # reading order for the model
    tid = f"w{next(_counter)}"
    _tables[tid] = [r[3] for r in rows]
    _table_order.append(tid)
    # 1.0.44: keep more lists. With 4, a list was gone after an approval card
    # (7-12 s), so the approved press failed with 'stale_target' (log 11:16).
    while len(_table_order) > 60:
        _tables.pop(_table_order.pop(0), None)
    elements = []
    for n, r in enumerate(rows, 1):
        d = dict(r[2])
        d["n"] = n
        elements.append(d)
    last_info.update(window=title[:60], count=len(elements), ms=int((time.monotonic() - t0) * 1000))
    return {"table": tid, "frame_seq": int(frame_seq), "frame": [int(frame_w), int(frame_h)],
            "elements": elements, "truncated": truncated}


def read_table(frame_seq: int, frame_w: int, frame_h: int, disp: tuple[float, float, float, float],
               skip_title: Callable[[str], bool]) -> dict | None:
    try:
        return run(_read, frame_seq, frame_w, frame_h, disp, skip_title, timeout=READ_BUDGET_S + 1.5)
    except Exception as exc:
        last_info.update(error=f"{type(exc).__name__}: {str(exc)[:120]}")
        return None


# ------------------------------------------------------------------ acting
def _element(table: str | None, n: int):
    els = _tables.get(str(table or ""))
    if not els or not (1 <= int(n) <= len(els)):
        return None
    return els[int(n) - 1]


def _still_there(table: str | None, n: int, name: str) -> tuple[Any, str]:
    e = _element(table, n)
    if e is None:
        return None, "stale_target: that list is old. Use the newest list."
    try:
        cur = _txt(e.CurrentName)
        if name and cur and cur != name:
            return None, "stale_target: the control changed. Use the newest list."
        if e.CurrentIsOffscreen:
            return None, "stale_target: the control is not on screen any more."
    except Exception:
        return None, "stale_target: the control is gone. Use the newest list."
    return e, ""


def check(table: str | None, n: int, name: str) -> str:
    """'' when element #n of the table is still there, else the reason."""
    try:
        return run(lambda: _still_there(table, n, name)[1], timeout=2.0) or ""
    except Exception as exc:
        return f"stale_target: {type(exc).__name__}"


def focus(table: str | None, n: int, name: str) -> str:
    def _do() -> str:
        e, why = _still_there(table, n, name)
        if e is None:
            return why
        try:
            e.SetFocus()
            return ""
        except Exception as exc:
            return f"focus failed: {type(exc).__name__}"
    try:
        return run(_do, timeout=2.5) or ""
    except Exception as exc:
        return f"focus failed: {type(exc).__name__}"


def invoke(table: str | None, n: int, name: str) -> str:
    def _do() -> str:
        e, why = _still_there(table, n, name)
        if e is None:
            return why
        try:
            p = e.GetCurrentPattern(PAT_INVOKE)
            if not p:
                return "no invoke"
            p.QueryInterface(_mod.IUIAutomationInvokePattern).Invoke()
            return ""
        except Exception as exc:
            return f"invoke failed: {type(exc).__name__}"
    try:
        return run(_do, timeout=2.5) or ""
    except Exception as exc:
        return f"invoke failed: {type(exc).__name__}"


def value_of(table: str | None, n: int) -> str | None:
    """Current text of element #n (None when it cannot be read)."""
    def _do():
        e = _element(table, n)
        if e is None:
            return None
        try:
            if e.CurrentIsPassword:
                return None
            p = e.GetCurrentPattern(PAT_VALUE)
            if p:
                return str(p.QueryInterface(_mod.IUIAutomationValuePattern).CurrentValue or "")
            return str(e.CurrentName or "")
        except Exception:
            return None
    try:
        return run(_do, timeout=2.0)
    except Exception:
        return None


def focused_value() -> str | None:
    """Text of the control that has the keyboard focus (None: unknown)."""
    def _do():
        if _auto is None:
            return None
        try:
            e = _auto.GetFocusedElement()
            if e is None or e.CurrentIsPassword:
                return None
            p = e.GetCurrentPattern(PAT_VALUE)
            if p:
                return str(p.QueryInterface(_mod.IUIAutomationValuePattern).CurrentValue or "")
        except Exception:
            return None
        return None
    try:
        return run(_do, timeout=2.0)
    except Exception:
        return None


PAT_TEXT = 10014


def select_text(old: str) -> int:
    """Mark the first whole word (or words) `old` in the box with the cursor.
    Returns how often it is there; 0: not there; -1: this box cannot do it."""
    def _do():
        if _auto is None:
            return -1
        e = _auto.GetFocusedElement()
        if e is None or e.CurrentIsPassword:
            return -1
        p = e.GetCurrentPattern(PAT_TEXT)
        if not p:
            return -1
        doc = p.QueryInterface(_mod.IUIAutomationTextPattern).DocumentRange
        rest, hits = doc.Clone(), []
        for _ in range(40):
            r = rest.FindText(old, False, True)
            if not r:
                break
            left, right = r.Clone(), r.Clone()
            left.MoveEndpointByUnit(0, 0, -1)  # one letter more on each side
            right.MoveEndpointByUnit(1, 0, 1)
            a, z = str(left.GetText(-1) or ""), str(right.GetText(-1) or "")
            inside = (len(a) > len(old) and a[0].isalnum() and old[0].isalnum()) or (len(z) > len(old) and z[-1].isalnum() and old[-1].isalnum())
            if not inside:
                hits.append(r)
            rest.MoveEndpointByRange(0, r, 1)  # go on after this one
        if not hits:
            return 0
        hits[0].Select()
        return len(hits)
    try:
        return run(_do, timeout=3.0)
    except Exception:
        return -1


def focused_name() -> str | None:
    """Name of the control that has the keyboard focus (None: unknown)."""
    def _do():
        if _auto is None:
            return None
        e = _auto.GetFocusedElement()
        return None if e is None else _txt(e.CurrentName, 80)
    try:
        return run(_do, timeout=1.5)
    except Exception:
        return None


def press_named(names: tuple[str, ...]) -> bool:
    """1.0.56: press the one button with one of these exact names in the front window or its dialog."""
    want = {n.casefold() for n in names}

    def _do() -> bool:
        if _auto is None:
            return False
        hwnd, _title = _foreground()
        arr = _auto.ElementFromHandle(hwnd).FindAll(TREE_DESCENDANTS, _auto.CreatePropertyCondition(P_CTYPE, 50000))
        hits = [e for e in (arr.GetElement(i) for i in range(min(arr.Length, 400)))
                if _txt(e.CurrentName).replace("&", "").casefold() in want and not e.CurrentIsOffscreen]
        if len(hits) != 1:
            return False
        p = hits[0].GetCurrentPattern(PAT_INVOKE)
        if not p:
            return False
        p.QueryInterface(_mod.IUIAutomationInvokePattern).Invoke()
        return True
    try:
        return bool(run(_do, timeout=3.0))
    except Exception:
        return False


# ------------------------------------------------------------------ 1.0.55: page checks and page text
_SECRET_BOX = [
    ("payment", r"\b(?:cvv|cvc|card (?:number|no)|name on card|expiry|valid (?:thru|till)|upi id|vpa)\b"),
    ("otp", r"\b(?:otp|one[- ]time (?:password|code|pin)|verification code|security code)\b"),
    ("captcha", r"captcha|not a robot"),
]


def box_kind(name: str) -> str:
    """'payment', 'otp', 'captcha' or '' from a box's name."""
    import re
    return next((k for k, pat in _SECRET_BOX if re.search(pat, name or "", re.I)), "")


def _check_page() -> set[str]:
    out: set[str] = set()
    if _auto is None:
        return out
    hwnd, _t = _foreground()
    if not hwnd:
        return out
    cond = _auto.CreateAndCondition(
        _auto.CreatePropertyCondition(P_OFFSCREEN, False),
        _auto.CreateOrCondition(_auto.CreatePropertyCondition(P_CTYPE, 50004), _auto.CreatePropertyCondition(P_CTYPE, 50003)))
    cr = _auto.CreateCacheRequest()
    for p in (P_NAME, P_PASSWORD, P_HELP, P_BOUNDS):
        cr.AddProperty(p)
    arr = _auto.ElementFromHandle(hwnd).FindAllBuildCache(TREE_DESCENDANTS, cond, cr)
    for i in range(min(arr.Length, 80)):
        e = arr.GetElement(i)
        b = e.GetCachedPropertyValue(P_BOUNDS)
        if float(b[2]) < 3 or float(b[3]) < 3:
            continue
        kind = box_kind(f"{_txt(e.GetCachedPropertyValue(P_NAME))} {_txt(e.GetCachedPropertyValue(P_HELP))}")
        if kind:
            out.add(kind)
        elif e.GetCachedPropertyValue(P_PASSWORD):
            out.add("password")
    return out


def page_check() -> set[str]:
    """Which private boxes are on the screen now: password, otp, payment, captcha."""
    try:
        return run(_check_page, timeout=2.5) or set()
    except Exception:
        return set()


def focus_is_secret() -> bool:
    """The cursor is in a password, OTP or card box."""
    def _do():
        if _auto is None:
            return False
        e = _auto.GetFocusedElement()
        return bool(e is not None and (e.CurrentIsPassword or box_kind(_txt(e.CurrentName))))
    try:
        return bool(run(_do, timeout=1.5))
    except Exception:
        return False


def _page_text(skip_title: Callable[[str], bool], limit: int) -> str | None:
    if _auto is None:
        return None
    hwnd, title = _foreground()
    if not hwnd or skip_title(title):
        return None
    kinds = [50020, 50005, 50007, 50029, 50034, 50035]  # text, link, list item, data item, header, header item
    cond = _auto.CreatePropertyCondition(P_CTYPE, kinds[0])
    for k in kinds[1:]:
        cond = _auto.CreateOrCondition(cond, _auto.CreatePropertyCondition(P_CTYPE, k))
    cr = _auto.CreateCacheRequest()
    for p in (P_NAME, P_BOUNDS):
        cr.AddProperty(p)
    arr = _auto.ElementFromHandle(hwnd).FindAllBuildCache(TREE_DESCENDANTS, cond, cr)
    t0, lines, row, last, size = time.monotonic(), [], [], None, 0
    for i in range(arr.Length):
        if time.monotonic() - t0 > READ_BUDGET_S or size > limit:
            break
        e = arr.GetElement(i)
        name = _txt(e.GetCachedPropertyValue(P_NAME), 200)
        if not name or (row and row[-1] == name):
            continue
        y = float(e.GetCachedPropertyValue(P_BOUNDS)[1])
        if last is not None and abs(y - last) > 9 and row:
            lines.append(" | ".join(row))
            row = []
        row.append(name)
        last = y
        size += len(name) + 3
    if row:
        lines.append(" | ".join(row))
    return "\n".join(lines)[:limit]


def page_text(skip_title: Callable[[str], bool], limit: int = 12000) -> str | None:
    """The words of the window in front, line by line (never what is typed in boxes)."""
    try:
        return run(_page_text, skip_title, limit, timeout=READ_BUDGET_S + 2.5)
    except Exception:
        return None


def window_id() -> int:
    try:
        return _foreground()[0] if IS_WIN else 0
    except Exception:
        return 0


def init_error() -> str | None:
    return _init_error
