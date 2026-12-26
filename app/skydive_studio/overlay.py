"""Native, click-through annotation overlay for the whole Windows desktop.

Runs as a small Tk process managed by the engine. It covers the virtual
screen, is transparent except for the marks, never takes focus, never blocks
the mouse or keyboard, and asks Windows to exclude it from screen capture so
the planner cannot see its own drawings.

Wire protocol (stdin, one JSON object per line):
    {"type": "cmd", "cmd": {verb, args, keep?}, "ttl_ms": 8000}
    {"type": "clear"}
    {"type": "ping"}
Coordinates arrive already converted to physical screen pixels.
"""
from __future__ import annotations

import ctypes
try:
    from skydive_studio import winshim as _wshim  # 1.0.47: Mac-safe
except Exception:  # pragma: no cover
    from . import winshim as _wshim  # type: ignore
import json
import queue
import sys
import threading
import tkinter as tk
from tkinter import font as tkfont

MAGIC = "#010203"
COLORS = {
    "red": "#ef4444", "orange": "#fb923c", "yellow": "#facc15", "green": "#22c55e",
    "mint": "#5eead4", "teal": "#14b8a6", "cyan": "#22d3ee", "blue": "#3b82f6",
    "indigo": "#6366f1", "purple": "#a855f7", "pink": "#ec4899", "brown": "#a16207",
    "gray": "#94a3b8", "grey": "#94a3b8", "white": "#f8fafc", "black": "#020617",
}
DEFAULT_COLOR = {
    "box": "#38bdf8", "highlight": "#facc15", "circle": "#fb7185", "ellipse": "#fb7185",
    "line": "#38bdf8", "arrow": "#22d3ee", "stroke": "#38bdf8", "pen": "#f8fafc",
    "marker": "#fde047", "step": "#f97316", "label": "#0ea5e9", "card": "#38bdf8",
    "text": "#f8fafc", "answer": "#38bdf8", "target": "#22d3ee",
}


def _color(value, default):
    if not value:
        return default
    v = str(value).strip()
    return COLORS.get(v.lower(), v if v.startswith("#") else default)


def _clamp(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _markdown_plain(text: str) -> str:
    """Answer cards: readable plain text without markdown punctuation."""
    import re

    out = str(text or "").replace("\\n", "\n")
    out = re.sub(r"^#{1,6}\s*", "", out, flags=re.M)
    out = re.sub(r"\*\*(.+?)\*\*", r"\1", out)
    out = re.sub(r"`([^`]+)`", r"\1", out)
    out = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", out)
    return out


class Caption:
    """1.0.54: what Gemini Live says, in the middle of the screen. It fades in, stays long enough to
    read, then fades away. Clicks go through it, and it is hidden from screen capture."""

    COLORS = {"say": "#f8fafc", "you": "#7dd3fc", "warn": "#fcd34d"}
    ALPHA = 0.92

    def __init__(self, app: "OverlayApp") -> None:
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.title("Jarvis Overlay")
        self.win.overrideredirect(True)
        self.win.configure(bg=MAGIC)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.0)
        try:
            self.win.attributes("-transparentcolor", MAGIC)
        except Exception:
            pass
        self.cv = tk.Canvas(self.win, bg=MAGIC, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        self.font = tkfont.Font(family="Segoe UI", size=17, weight="bold")
        self.alpha, self.goal, self.timer = 0.0, 0.0, None
        self.fading = self.shown = False

    @staticmethod
    def read_ms(text: str) -> int:
        """Time to read the text: 1.8 s, plus a little for each letter, at most 9 s."""
        return min(9000, 1800 + 55 * len(text))

    def show(self, text: str, kind: str = "say", hold_ms: int = 0) -> None:
        text = " ".join(str(text or "").split())
        if not text:
            self.goal = 0.0
            self._fade()
            return
        if len(text) > 260:
            text = "\u2026" + text[-259:]
        u = _wshim.windll.user32
        sw, sh = max(640, u.GetSystemMetrics(0)), max(480, u.GetSystemMetrics(1))
        cv, pad = self.cv, 24
        cv.delete("all")
        t = cv.create_text(0, 0, text=text, font=self.font, fill=self.COLORS.get(kind, self.COLORS["say"]),
                           width=min(900, int(sw * 0.6)), justify="center", anchor="nw")
        x0, y0, x1, y1 = cv.bbox(t)
        w, h, r = x1 - x0 + 2 * pad, y1 - y0 + 2 * (pad - 6), 20
        cv.coords(t, pad, pad - 6)
        pts = [r, 0, w - r, 0, w, 0, w, r, w, h - r, w, h, w - r, h, r, h, 0, h, 0, h - r, 0, r, 0, 0]
        cv.tag_lower(cv.create_polygon(pts, smooth=True, fill="#0b1f33", outline="#22d3ee", width=1))
        self.win.geometry(f"{w + 1}x{h + 1}+{(sw - w) // 2}+{(sh - h) // 2}")
        if not self.shown:
            self.shown = True
            self.win.deiconify()
            self.win.update_idletasks()
            self.app._harden(self.win)
        self.goal = self.ALPHA
        self._fade()
        if self.timer:
            self.win.after_cancel(self.timer)
        self.timer = self.win.after(hold_ms or self.read_ms(text), self._leave)

    def _leave(self) -> None:
        self.timer, self.goal = None, 0.0
        self._fade()

    def _fade(self) -> None:
        if not self.fading:
            self.fading = True
            self._step()

    def _step(self) -> None:
        d = self.goal - self.alpha
        self.alpha = self.goal if abs(d) < 0.08 else self.alpha + (0.16 if d > 0 else -0.06)
        self.win.attributes("-alpha", max(0.0, min(1.0, self.alpha)))
        if self.alpha != self.goal:
            self.win.after(20, self._step)
            return
        self.fading = False
        if self.goal == 0.0 and self.shown:
            self.shown = False
            self.win.withdraw()


class Panel:
    """1.0.55: a separate window on the right for lists and plans (trains, flights, a plan ...)."""

    def __init__(self, app: "OverlayApp") -> None:
        self.app, self.win = app, None

    def _x(self) -> None:
        self.hide()
        print(json.dumps({"type": "panel_closed"}), flush=True)

    def hide(self) -> None:
        if self.win is not None:
            self.win.destroy()
            self.win = None

    def show(self, title: str, columns: list, rows: list, text: str = "") -> None:
        self.hide()
        u = _wshim.windll.user32
        sw, sh = max(640, u.GetSystemMetrics(0)), max(480, u.GetSystemMetrics(1))
        bg, fg, line = "#0b1f33", "#f1f5f9", "#1e3a5f"
        w = self.win = tk.Toplevel(self.app.root)
        w.withdraw()
        w.title("Jarvis Overlay")
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg="#22d3ee")
        box = tk.Frame(w, bg=bg)
        box.pack(fill="both", expand=True, padx=1, pady=1)
        head = tk.Frame(box, bg=bg)
        head.pack(fill="x", padx=14, pady=(10, 6))
        tk.Label(head, text=_clamp(title, 70), bg=bg, fg="#7dd3fc", font=("Segoe UI", 14, "bold"), anchor="w").pack(side="left")
        tk.Button(head, text="\u2715", command=self._x, bg=line, fg=fg, bd=0, padx=9, pady=2, font=("Segoe UI", 11)).pack(side="right")
        wide = int(sw * 0.46)
        if rows or columns:
            grid = tk.Frame(box, bg=bg)
            grid.pack(fill="x", padx=14, pady=(0, 8))
            n = max([len(columns)] + [len(r) for r in rows] + [1])
            wrap = max(70, (wide - 40) // n)
            for c, name in enumerate(columns):
                tk.Label(grid, text=_clamp(name, 40), bg=line, fg=fg, font=("Segoe UI", 11, "bold"), wraplength=wrap, justify="left",
                         anchor="w", padx=7, pady=4).grid(row=0, column=c, sticky="nsew", padx=(0, 1))
            for i, r in enumerate(rows, 1):
                shade = bg if i % 2 else "#102a45"
                for c in range(n):
                    tk.Label(grid, text=_clamp(r[c] if c < len(r) else "", 120), bg=shade, fg=fg, font=("Segoe UI", 11), wraplength=wrap,
                             justify="left", anchor="w", padx=7, pady=4).grid(row=i, column=c, sticky="nsew", padx=(0, 1))
        if text:
            tk.Label(box, text=_markdown_plain(text)[:2500], bg=bg, fg=fg, font=("Segoe UI", 12), wraplength=wide - 40,
                     justify="left", anchor="w").pack(fill="x", padx=14, pady=(0, 12))
        w.update_idletasks()
        ww, hh = min(wide, max(360, w.winfo_reqwidth())), min(int(sh * 0.8), w.winfo_reqheight())
        w.geometry(f"{ww}x{hh}+{sw - ww - 16}+{max(20, (sh - hh) // 2)}")
        w.deiconify()
        w.update_idletasks()
        self.app._harden(w, click_through=False)


class OverlayApp:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()  # stay hidden until click-through and capture-hiding are set
        self.root.title("Jarvis Overlay")
        self.root.overrideredirect(True)
        self.root.configure(bg=MAGIC)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-transparentcolor", MAGIC)
        except Exception:
            pass
        u = _wshim.windll.user32
        vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
        self.vx, self.vy, self.vw, self.vh = vx, vy, max(vw, 640), max(vh, 480)
        self.root.geometry(f"{self.vw}x{self.vh}+{self.vx}+{self.vy}")
        self.canvas = tk.Canvas(self.root, bg=MAGIC, highlightthickness=0, bd=0, width=self.vw, height=self.vh)
        self.canvas.pack(fill="both", expand=True)
        try:
            self.root.update_idletasks()
            self._harden()
            self.root.deiconify()
            self.root.update_idletasks()
            self._harden()
        except Exception:
            try:
                self.root.deiconify()
            except Exception:
                pass
        self.fonts = {
            "label": tkfont.Font(family="Segoe UI", size=10, weight="bold"),
            "body": tkfont.Font(family="Segoe UI", size=11),
            "card": tkfont.Font(family="Segoe UI", size=11),
            "big": tkfont.Font(family="Segoe UI", size=12),
            "badge": tkfont.Font(family="Segoe UI", size=11, weight="bold"),
        }
        self.items: dict[str, list[int]] = {}
        self.timers: dict[str, str] = {}
        self.caption: Caption | None = None
        self.panel = Panel(self)
        self._ac: dict | None = None  # glowing agent cursor state
        self.anonymous: list[int] = []
        self.q: "queue.Queue[dict]" = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()
        self.root.after(20, self._drain)
        self.root.after(900, self._harden)
        self.root.after(300, self._ready)

    def _ready(self) -> None:
        try:
            print(json.dumps({"type": "ready", "width": self.vw, "height": self.vh}), flush=True)
        except Exception:
            pass

    def _harden(self, win=None, click_through: bool = True) -> None:
        """Click-through, no focus, hidden from capture and Alt-Tab."""
        try:
            u = _wshim.windll.user32
            win = win or self.root
            hwnd = u.GetParent(win.winfo_id()) or win.winfo_id()
            GWL_EXSTYLE = -20
            ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_NOACTIVATE = 0x08000000
            WS_EX_TOOLWINDOW = 0x00000080
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED | (WS_EX_TRANSPARENT if click_through else 0) | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
            u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0020 | 0x0040)
            try:
                u.SetWindowDisplayAffinity(hwnd, 0x00000011)  # WDA_EXCLUDEFROMCAPTURE
            except Exception:
                pass
        except Exception:
            pass

    def _reader(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if msg.get("type") == "quit":
                self.q.put(msg)
                break
            self.q.put(msg)

    def _drain(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                if msg.get("type") == "quit":
                    self.root.destroy()
                    return
                if msg.get("type") == "ping":
                    print(json.dumps({"type": "pong"}), flush=True)
                elif msg.get("type") == "clear":
                    self.clear()
                    self._ac_hide()
                elif msg.get("type") == "caption":
                    if self.caption is None:
                        self.caption = Caption(self)
                    self.caption.show(msg.get("text"), str(msg.get("kind") or "say"), int(msg.get("hold_ms") or 0))
                elif msg.get("type") == "panel":
                    if msg.get("hide"):
                        self.panel.hide()
                    else:
                        self.panel.show(str(msg.get("title") or ""), msg.get("columns") or [], msg.get("rows") or [], str(msg.get("text") or ""))
                elif msg.get("type") == "agent_cursor":
                    self._agent_cursor(msg)
                elif msg.get("type") == "cmd":
                    self.draw(msg.get("cmd") or {}, int(msg.get("ttl_ms") or 0))
        except queue.Empty:
            pass
        except Exception as exc:  # keep the overlay alive no matter what
            print(json.dumps({"type": "error", "message": str(exc)[:200]}), flush=True)
        self.root.after(20, self._drain)

    # ------------------------------------------------------- glowing agent cursor
    _GLOW = ("#06202e", "#0a3550", "#0e5278", "#1480a8", "#22b5d8", "#7be9ff")
    _GLOW_TYPE = ("#2a0e3a", "#46186a", "#6b25a0", "#8e3fd0", "#b36cf0", "#e2c4ff")
    _ARROW = tuple((x * 1.8, y * 1.8) for x, y in ((0, 0), (0, 17), (4.5, 13), (8, 21), (11, 19.5), (7.5, 12), (13, 12)))  # 1.0.56: bigger
    _TRAIL_N = 16

    @staticmethod
    def _mix(c1: str, c2: str, t: float) -> str:
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02x%02x%02x" % tuple(max(0, min(255, int(a[i] + (b[i] - a[i]) * t))) for i in range(3))

    def _ac_init(self, x: float, y: float) -> dict:
        import collections
        cv = self.canvas
        st: dict = {
            "x": x, "y": y, "fx": x, "fy": y, "tx": x, "ty": y, "t0": 0.0, "dur": 0.001,
            "trail": collections.deque(maxlen=self._TRAIL_N), "ripple": 0.0, "typing": 0.0,
            "active": 0.0, "running": False, "shown": False,
        }
        st["trail_ids"] = [cv.create_line(x, y, x, y, fill="#0a3550", width=1, capstyle=tk.ROUND, state="hidden") for _ in range(self._TRAIL_N - 1)]
        st["glow_ids"] = [cv.create_oval(x, y, x, y, fill=self._GLOW[i], outline="", state="hidden") for i in range(len(self._GLOW))]
        st["ripple_ids"] = [cv.create_oval(x, y, x, y, outline="#7be9ff", width=2, state="hidden") for _ in range(3)]
        st["arrow_ids"] = [
            cv.create_polygon(*[v for p in self._ARROW for v in p], fill="#f8fafc", outline="#22d3ee", width=2, joinstyle=tk.ROUND, state="hidden"),
        ]
        self._ac = st
        return st

    def _agent_cursor(self, m: dict) -> None:
        import time as _t
        now = _t.time()
        fx = m.get("fx")
        st = self._ac
        if fx == "click":
            if st:
                st["ripple"] = now
                st["active"] = now
                self._ac_start()
            return
        if fx == "type":
            if st is None and m.get("from_x") is not None:  # typing before any click: show it at the mouse
                st = self._ac_init(float(m["from_x"]) - self.vx, float(m["from_y"]) - self.vy)
            if st:
                st["typing"] = now + 3.4
                st["active"] = now
                self._ac_start()
            return
        if m.get("x") is None or m.get("y") is None:
            return
        x, y = float(m["x"]) - self.vx, float(m["y"]) - self.vy
        if st is None:
            fx0 = float(m.get("from_x", m["x"])) - self.vx
            fy0 = float(m.get("from_y", m["y"])) - self.vy
            st = self._ac_init(fx0, fy0)
        st["fx"], st["fy"] = st["x"], st["y"]
        st["tx"], st["ty"] = x, y
        st["t0"] = now
        st["dur"] = max(0.001, float(m.get("dur_ms") or 1) / 1000.0)
        st["active"] = now
        self._ac_start()

    def _ac_start(self) -> None:
        st = self._ac
        if st and not st["running"]:
            st["running"] = True
            self.root.after(16, self._ac_tick)

    def _ac_hide(self) -> None:
        st = self._ac
        if not st:
            return
        st["shown"] = False
        for key in ("trail_ids", "glow_ids", "ripple_ids", "arrow_ids"):
            for i in st[key]:
                self.canvas.itemconfigure(i, state="hidden")
        st["trail"].clear()

    def _ac_tick(self) -> None:
        import math
        import time as _t
        st = self._ac
        if not st:
            return
        try:
            now = _t.time()
            cv = self.canvas
            t = min(1.0, (now - st["t0"]) / st["dur"])
            e = t * t * (3 - 2 * t)  # smooth start and stop
            dx, dy = st["tx"] - st["fx"], st["ty"] - st["fy"]
            dist = math.hypot(dx, dy)
            bend = 0.0  # 1.0.56: straight to the target
            nx, ny = (-dy / dist, dx / dist) if dist > 1 else (0.0, 0.0)
            x = st["fx"] + dx * e + nx * bend
            y = st["fy"] + dy * e + ny * bend
            moving = t < 1.0
            st["x"], st["y"] = (x, y) if moving else (st["tx"], st["ty"])
            x, y = st["x"], st["y"]
            tr = st["trail"]
            if moving or not tr or (tr[-1][0], tr[-1][1]) != (x, y):
                tr.append((x, y))
            if not moving and len(tr) > 1:
                tr.popleft()  # let the trail shrink into the cursor
            typing = now < st["typing"]
            pal = self._GLOW_TYPE if typing else self._GLOW
            pulse = 1.0 + (0.22 if typing else 0.12) * math.sin(now * (16 if typing else 6))
            show = "normal"
            # trail
            pts = list(tr)
            n = len(st["trail_ids"])
            for i, lid in enumerate(st["trail_ids"]):
                k = i - (n - len(pts) + 1) if len(pts) < n + 1 else i
                if 0 <= k < len(pts) - 1:
                    f = (k + 1) / max(1, len(pts) - 1)
                    cv.coords(lid, pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1])
                    cv.itemconfigure(lid, state=show, width=2 + 10 * f, fill=self._mix(pal[1], pal[5], f))
                else:
                    cv.itemconfigure(lid, state="hidden")
            # glow, big to small
            radii = (46, 37, 29, 21, 15, 9)
            for gid, r, col in zip(st["glow_ids"], radii, pal):
                rr = r * pulse
                cv.coords(gid, x - rr, y - rr, x + rr, y + rr)
                cv.itemconfigure(gid, state=show, fill=col)
            # click ripple
            age = now - st["ripple"]
            for k, rid in enumerate(st["ripple_ids"]):
                a = age - k * 0.12
                if 0 <= a < 0.55:
                    f = a / 0.55
                    rr = 8 + 56 * f
                    cv.coords(rid, x - rr, y - rr, x + rr, y + rr)
                    cv.itemconfigure(rid, state=show, outline=self._mix("#7be9ff", "#06202e", f), width=max(1, 4 - 3 * f))
                else:
                    cv.itemconfigure(rid, state="hidden")
            # arrow on top (tip is the exact target)
            pts_a = []
            for px, py in self._ARROW:
                pts_a += [x + px, y + py]
            aid = st["arrow_ids"][0]
            cv.coords(aid, *pts_a)
            cv.itemconfigure(aid, state=show)
            cv.tag_raise(aid)
            st["shown"] = True
            busy = moving or typing or age < 0.8 or len(tr) > 1
            if busy:
                st["active"] = now
            if busy or now - st["active"] < 8.0:
                self.root.after(16, self._ac_tick)
                return
            self._ac_hide()
            st["running"] = False
        except Exception as exc:  # never let the cursor effect break the overlay
            st["running"] = False
            try:
                print(json.dumps({"type": "error", "message": "agent cursor: " + str(exc)[:160]}), flush=True)
            except Exception:
                pass

    # ----------------------------------------------------------------- drawing
    def clear(self) -> None:
        for ids in list(self.items.values()):
            for i in ids:
                self.canvas.delete(i)
        for i in self.anonymous:
            self.canvas.delete(i)
        self.items.clear()
        self.anonymous.clear()
        for tid in list(self.timers.values()):
            try:
                self.root.after_cancel(tid)
            except Exception:
                pass
        self.timers.clear()

    def _forget(self, ident: str | None, ids: list[int], anonymous: bool) -> None:
        if ident:
            if ident in self.items and self.items[ident] == ids:
                self.items.pop(ident, None)
                tid = self.timers.pop(ident, None)
                if tid:
                    try:
                        self.root.after_cancel(tid)
                    except Exception:
                        pass
        elif anonymous:
            for i in ids:
                if i in self.anonymous:
                    self.anonymous.remove(i)
        for i in ids:
            self.canvas.delete(i)

    def _expire(self, ident: str | None, ids: list[int], anonymous: bool) -> None:
        # Only remove if these exact ids still belong to the drawing.
        if ident and self.items.get(ident) != ids:
            return
        if ident:
            self.items.pop(ident, None)
            self.timers.pop(ident, None)
        elif anonymous:
            for i in ids:
                if i in self.anonymous:
                    self.anonymous.remove(i)
        for i in ids:
            self.canvas.delete(i)

    def _local(self, a: dict) -> dict:
        """Screen (virtual desktop) coordinates -> this window's canvas coordinates."""
        dx, dy, vx, vy = self.vx, self.vy, self.vx, self.vy
        out = dict(a)
        for k in ("x", "y", "x1", "y1", "x2", "y2"):
            if k in out and isinstance(out[k], (int, float)):
                out[k] = out[k] - (dx if k.startswith("x") else dy)
        if "pts" in out:
            out["pts"] = [
                [p[0] - vx, p[1] - vy]
                for p in out["pts"]
                if isinstance(p, (list, tuple)) and len(p) >= 2
            ]
        if "w" in out and isinstance(out["w"], (int, float)) and "x" in out and "h" not in out:
            # nothing to adjust for widths (scale is 1:1 in screen pixels)
            pass
        return out

    def draw(self, cmd: dict, ttl_ms: int = 0) -> None:
        verb = str(cmd.get("verb") or "")
        a = dict(cmd.get("args") or {})
        if verb not in ("clear",):
            a = self._local(a)
        ident = str(a.get("id") or "") or None
        keep = bool(a.get("keep") or cmd.get("keep"))
        if verb == "clear":
            self.clear()
            return
        if ident and ident in self.items:
            self._forget(ident, self.items[ident], False)
        if verb == "erase":
            if ident:
                if ident in self.items:
                    self._forget(ident, self.items[ident], False)
                return
            # Erase by rectangle: drop our anonymous/known items whose first point is inside.
            if all(k in a for k in ("x", "y", "w", "h")):
                x0, y0, x1, y1 = a["x"], a["y"], a["x"] + a["w"], a["y"] + a["h"]
                for key in list(self.items.keys()):
                    ids = self.items[key]
                    if ids:
                        b = self.canvas.bbox(ids[0])
                        if b and x0 <= (b[0] + b[2]) / 2 <= x1 and y0 <= (b[1] + b[3]) / 2 <= y1:
                            self._forget(key, ids, False)
            return

        width = max(1, min(24, int(a.get("width") or 4)))
        c = _color(a.get("color"), DEFAULT_COLOR.get(verb, "#38bdf8"))
        ids: list[int] = []
        cv = self.canvas
        tag = f"id_{ident}" if ident else None
        label = _clamp(a.get("label") or a.get("text") or "", 90)

        def add(item_id: int) -> None:
            ids.append(item_id)
            if tag:
                cv.addtag_withtag(tag, item_id)

        if verb in ("box", "highlight"):
            x, y, w, h = a.get("x", 0), a.get("y", 0), a.get("w", 10), a.get("h", 10)
            if verb == "highlight":
                add(cv.create_rectangle(x, y, x + w, y + h, outline=c, width=max(2, width - 1), fill=c, stipple="gray25"))
            else:
                add(cv.create_rectangle(x + 1, y + 1, x + w - 1, y + h - 1, outline="#04111f", width=width + 4))
                add(cv.create_rectangle(x, y, x + w, y + h, outline=c, width=width))
            if label:
                self._pill(add, x, max(24, y - 14), label, c, "#04111f", self.fonts["label"], tag)
        elif verb == "circle":
            x, y, r = a.get("x", 0), a.get("y", 0), a.get("r", 10)
            add(cv.create_oval(x - r - 1, y - r - 1, x + r + 1, y + r + 1, outline="#04111f", width=width + 4))
            add(cv.create_oval(x - r, y - r, x + r, y + r, outline=c, width=width))
            if label:
                self._pill(add, x - 40, max(24, y - r - 30), label, c, "#04111f", self.fonts["label"], tag)
        elif verb == "ellipse":
            x, y, w, h = a.get("x", 0), a.get("y", 0), a.get("w", 10), a.get("h", 10)
            add(cv.create_oval(x - 1, y - 1, x + w + 1, y + h + 1, outline="#04111f", width=width + 4))
            add(cv.create_oval(x, y, x + w, y + h, outline=c, width=width))
            if label:
                self._pill(add, x, max(24, y - 22), label, c, "#04111f", self.fonts["label"], tag)
        elif verb in ("line", "arrow"):
            x1, y1, x2, y2 = a.get("x1", 0), a.get("y1", 0), a.get("x2", 10), a.get("y2", 10)
            arrow = tk.LAST if verb == "arrow" else tk.NONE
            pts = [x1, y1, x2, y2]
            add(cv.create_line(*pts, fill="#04111f", width=width + 4, arrow=arrow, arrowshape=(15, 18, 7), capstyle=tk.ROUND))
            add(cv.create_line(*pts, fill=c, width=width, arrow=arrow, arrowshape=(13, 16, 6), smooth=(not a.get("straight") and verb == "arrow"), capstyle=tk.ROUND))
            if label:
                mx, my = (x1 + x2) / 2, (y1 + y2) / 2
                self._pill(add, mx - 20, max(24, my - 28), label, c, "#04111f", self.fonts["label"], tag)
        elif verb in ("stroke", "pen", "marker"):
            pts: list[float] = []
            if verb == "stroke":
                for p in a.get("pts") or []:
                    if isinstance(p, (list, tuple)) and len(p) >= 2:
                        pts += [float(p[0]), float(p[1])]
            else:
                x, y = float(a.get("x", 0)), float(a.get("y", 0))
                pts = [x, y]
                for m in a.get("moves") or []:
                    x += float(m[0]); y += float(m[1]); pts += [x, y]
            if len(pts) >= 4:
                w = width if verb != "marker" else max(14, width * 3)
                if verb == "marker":
                    add(cv.create_line(*pts, fill=c, width=w, capstyle=tk.ROUND, joinstyle=tk.ROUND, stipple="gray50"))
                else:
                    add(cv.create_line(*pts, fill="#04111f", width=w + 3, capstyle=tk.ROUND, joinstyle=tk.ROUND, smooth=verb == "stroke"))
                    add(cv.create_line(*pts, fill=c, width=w, capstyle=tk.ROUND, joinstyle=tk.ROUND, smooth=verb == "stroke"))
        elif verb == "step":
            n = int(a.get("n") or 1)
            x, y = a.get("x", 0), a.get("y", 0)
            add(cv.create_oval(x - 18, y - 18, x + 18, y + 18, fill=c, outline="#04111f", width=3))
            add(cv.create_text(x, y + 1, text=str(n), fill="#04111f", font=self.fonts["badge"]))
            if label:
                self._pill(add, x + 24, y, label, "#0b1220", "#f8fafc", self.fonts["label"], tag, outline=c)
        elif verb == "label":
            x, y = a.get("x", 0), a.get("y", 0)
            self._pill(add, x, y, label or "Label", c, "#04111f", self.fonts["label"], tag)
        elif verb == "text":
            x, y = a.get("x", 0), a.get("y", 0)
            t = self.fonts["label"]
            add(cv.create_text(x + 2, y + 2, text=label, fill="#020617", font=t, anchor="nw"))
            add(cv.create_text(x, y, text=label, fill=c, font=t, anchor="nw"))
        elif verb in ("card", "answer"):
            x, y = a.get("x", 0), a.get("y", 0)
            text = label if verb == "card" else _markdown_plain(a.get("text") or a.get("label") or "")
            f = self.fonts["card"] if verb == "card" else self.fonts["big"]
            max_w = 380 if verb == "card" else 520
            wrapped = self._wrap(text, f, max_w)
            lines = wrapped.split("\n")
            tw = max((f.measure(line) for line in lines), default=80)
            lh = f.metrics("linespace") + 3
            pad = 16
            bw, bh = min(max_w + pad * 2, tw + pad * 2), len(lines) * lh + pad * 2 - 3
            bw = max(bw, 120)
            # Keep cards on screen by shifting in from edges.
            x = min(max(12, x), self.vw - bw - 12)
            y = min(max(12, y), self.vh - bh - 12)
            add(cv.create_rectangle(x + 3, y + 5, x + bw + 3, y + bh + 5, fill="#000000", outline="", stipple="gray25"))
            add(cv.create_rectangle(x, y, x + bw, y + bh, fill="#0b1424", outline=c, width=2))
            add(cv.create_rectangle(x, y, x + 5, y + bh, fill=c, outline=""))
            add(cv.create_text(x + pad, y + pad, text=wrapped, fill="#f8fafc", font=f, anchor="nw", width=max_w))
        elif verb == "target":
            x, y = a.get("x", 0), a.get("y", 0)
            add(cv.create_oval(x - 26, y - 26, x + 26, y + 26, outline="#04111f", width=9))
            add(cv.create_oval(x - 26, y - 26, x + 26, y + 26, outline=c, width=5))
            add(cv.create_oval(x - 7, y - 7, x + 7, y + 7, fill=c, outline="#04111f", width=2))
            add(cv.create_line(x - 40, y, x - 16, y, fill=c, width=4))
            add(cv.create_line(x + 40, y, x + 16, y, fill=c, width=4))
            if label:
                self._pill(add, x + 32, y - 18, label, "#0b1424", "#f8fafc", self.fonts["label"], tag, outline=c)

        if not ids:
            return
        if ident:
            self.items[ident] = ids
        else:
            self.anonymous.extend(ids)
        if not keep and ttl_ms > 0:
            if ident:
                self.timers[ident] = self.root.after(ttl_ms, lambda i=ident, d=ids: self._expire(i, d, False))
            else:
                self.root.after(ttl_ms, lambda d=ids: self._expire(None, d, True))

    def _pill(self, add, x, y, text, bg, fg, font, tag, outline=None) -> None:
        cv = self.canvas
        text = _clamp(text, 120)
        tw = font.measure(text)
        h = font.metrics("linespace") + 12
        y = int(y)
        x = max(6, min(int(x), self.vw - tw - 28))
        y = max(6, min(y, self.vh - h - 6))
        add(cv.create_rectangle(x, y, x + tw + 22, y + h, fill=bg, outline=outline or bg, width=2))
        add(cv.create_text(x + 11, y + h // 2, text=text, fill=fg, font=font, anchor="w"))

    @staticmethod
    def _wrap(text: str, font: tkfont.Font, max_w: int) -> str:
        out: list[str] = []
        for raw in str(text).splitlines() or [""]:
            words = raw.split()
            if not words:
                out.append("")
                continue
            line = ""
            for w in words:
                trial = (line + " " + w).strip()
                if font.measure(trial) <= max_w or not line:
                    line = trial
                else:
                    out.append(line)
                    line = w
            if line:
                out.append(line)
        return "\n".join(out[:24])

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    app = OverlayApp()
    app.run()


if __name__ == "__main__":
    main()
