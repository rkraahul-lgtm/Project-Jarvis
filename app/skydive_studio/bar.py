"""The small Jarvis ball: always on top, at the bottom right, while the big console is out of the way.

Drag it to move it, double-click it to open the console."""
from __future__ import annotations

try:
    from skydive_studio import winshim as _wshim  # 1.0.47: Mac-safe
except Exception:  # pragma: no cover
    from . import winshim as _wshim  # type: ignore
import argparse
import json
import queue
import sys
import threading
import time
import urllib.error
import urllib.request

import tkinter as tk
from tkinter import font as tkfont

from .config import APP_ICON_ICO, LOGS_DIR, DATA_DIR, flog

BG = "#020a12"
BG2 = "#0f1a2e"
BG3 = "#16233c"
FG = "#e6edf7"
MUTED = "#8aa0bd"
CYAN = "#3fd2ff"
GREEN = "#22c55e"
RED = "#ef4444"
AMBER = "#ffb84d"
VIOLET = "#a78bfa"



class Bar:
    def __init__(self, base_url: str) -> None:
        self.base = base_url.rstrip("/")
        self.root = tk.Tk()
        self.root.withdraw()  # shown only after it is hidden from screen capture
        self.root.title("Jarvis Command Bar")
        try:
            if APP_ICON_ICO.is_file():
                self.root.iconbitmap(default=str(APP_ICON_ICO))
        except Exception:
            pass
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", 0.97)
        except Exception:
            pass
        self.root.configure(bg=CYAN)
        self.w, self.h = 366, 104
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        wx0, wy0, wx1, wy1 = self._work_area(sw, sh)
        self.x = max(wx0 + 10, wx1 - self.w - 16)
        self.y = max(wy0 + 10, wy1 - self.h - 12)  # 1.0.39: bottom centre, just above the taskbar
        self.root.geometry(f"{self.w}x{self.h}+{self.x}+{self.y}")

        self.f_title = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        self.f_text = tkfont.Font(family="Segoe UI", size=10)
        self.f_small = tkfont.Font(family="Segoe UI", size=8)
        self.f_btn = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        self.f_entry = tkfont.Font(family="Segoe UI", size=11)

        self.state: dict = {}
        self.busy = False
        self.mode = "drive"
        self.pending_confirm: dict | None = None
        self.ptt_active = False
        self.continuous = False
        self._last_status_key = ""
        self._poll_q: "queue.Queue[dict]" = queue.Queue()

        self._build()
        self._start_poll()
        self.root.after(120, self._drain)
        self._last_other = 0
        self.root.after(300, self._track_foreground)

    @staticmethod
    def _work_area(sw: int, sh: int) -> tuple[int, int, int, int]:
        """The screen area not covered by the taskbar (falls back to the whole screen)."""
        try:
            import ctypes
            from ctypes import wintypes

            r = wintypes.RECT()
            if _wshim.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
                if r.right > r.left and r.bottom > r.top:
                    return int(r.left), int(r.top), int(r.right), int(r.bottom)
        except Exception:
            pass
        return 0, 0, int(sw), int(sh - 48)

    # ------------------------------------------------------------- UI build
    def _build(self) -> None:
        outer = self.outer = tk.Frame(self.root, bg=BG)
        outer.pack(fill="both", expand=True, padx=1, pady=1)
        self.ball = tk.Canvas(outer, width=92, height=92, bg=BG, highlightthickness=0, cursor="hand2")
        self.ball.pack(side="left", padx=(6, 2), pady=4)
        self.ball.bind("<Button-1>", self._drag_start)
        self.ball.bind("<B1-Motion>", self._drag_move)
        self.ball.bind("<Double-Button-1>", lambda e: self._post("/api/show", {}))
        self._rings = [self.ball.create_arc(r, r, 92 - r, 92 - r, start=st + k * step, extent=ex, style="arc", outline=c, width=w)
                       for r, w, c, step, ex, n, st in ((5, 2, CYAN, 90, 62, 4, 0), (13, 5, "#1c86aa", 120, 88, 3, 20), (21, 2, AMBER, 60, 34, 6, 0)) for k in range(n)]
        self._core = self.ball.create_oval(32, 32, 60, 60, fill=CYAN, outline="")
        self._a = 0.0
        side = tk.Frame(outer, bg=BG)
        side.pack(side="left", fill="both", expand=True, padx=(4, 10), pady=7)
        self.status_lbl = tk.Label(side, text="Ready", bg=BG, fg=FG, font=self.f_title, anchor="w")
        self.status_lbl.pack(fill="x")
        self.hint = tk.Label(side, text="", bg=BG, fg=MUTED, font=self.f_text, anchor="nw", justify="left", wraplength=236, height=2)
        self.hint.pack(fill="x")
        row = tk.Frame(side, bg=BG)
        row.pack(fill="x", side="bottom")
        self.mic_btn = self._button(row, "Listen", BG3, FG, lambda: self._post("/api/jarvis/listen", {"on": not self.listening}), padx=9)
        self.mic_btn.pack(side="left")
        self.stop_btn = self._button(row, "Stop", "#3b1620", "#fca5a5", lambda: self._post("/api/stop", {"reason": "Stop button"}), padx=9)
        self.stop_btn.pack(side="left", padx=5)
        self._button(row, "Open", BG3, FG, lambda: self._post("/api/show", {}), padx=9).pack(side="left")
        self.confirm_frame = tk.Frame(self.root, bg="#2a1f08", highlightthickness=1, highlightbackground=AMBER)
        self.confirm_lbl = tk.Label(self.confirm_frame, text="", bg="#2a1f08", fg="#fde68a", font=self.f_text, anchor="w", justify="left", wraplength=330)
        self.confirm_lbl.pack(fill="x", padx=8, pady=(6, 2))
        self._button(self.confirm_frame, "No", "#3b1620", "#fecaca", lambda: self._decide(False), padx=16).pack(side="right", padx=8, pady=6)
        self._button(self.confirm_frame, "Approve", GREEN, "#04170b", lambda: self._decide(True), padx=16).pack(side="right", pady=6)
        self.listening, self.front, self.level, self.talking = False, False, 0.0, False
        self._shown = True
        self.root.after(60, self._spin)

    def _spin(self) -> None:
        """Turn the rings; the core grows with the voice."""
        fast = 5.0 if self.busy else 2.6 if self.listening else 0.8
        self._a += fast
        k = 0
        for n, step, st, way in ((4, 90, 0, 1), (3, 120, 20, -1.4), (6, 60, 0, 2)):
            for i in range(n):
                self.ball.itemconfigure(self._rings[k], start=(st + i * step + self._a * way) % 360)
                k += 1
        import math

        r = 13 + (7 * self.level if self.talking else 1.5 * math.sin(self._a / 9))
        self.ball.coords(self._core, 46 - r, 46 - r, 46 + r, 46 + r)
        self.root.after(45 if self._shown else 400, self._spin)

    def _button(self, parent, text, bg, fg, cmd, padx=10):
        b = tk.Label(parent, text=text, bg=bg, fg=fg, font=self.f_btn, padx=padx, pady=3, cursor="hand2")
        b.bind("<Button-1>", lambda e: (cmd(), self._give_focus_back()))
        return b

    # ------------------------------------------------------------ window drag
    def _drag_start(self, e) -> None:
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag_move(self, e) -> None:
        self.x = e.x_root - self._dx
        self.y = e.y_root - self._dy
        self.root.geometry(f"{self.w}x{self.h}+{self.x}+{self.y}")

    # --------------------------------------------------------------- network
    def _get_state(self) -> None:
        try:
            req = urllib.request.Request(self.base + "/api/state", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=2.5) as r:
                data = json.loads(r.read().decode("utf-8"))
            req = urllib.request.Request(self.base + "/api/jarvis/status", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=2.5) as r:
                data["jarvis"] = json.loads(r.read().decode("utf-8"))
            self._poll_q.put(data)
        except Exception:
            self._poll_q.put({"offline": True})

    def _start_poll(self) -> None:
        def loop() -> None:
            while True:
                self._get_state()
                time.sleep(0.45)

        threading.Thread(target=loop, daemon=True).start()

    def _post(self, path: str, payload: dict, on_done=None) -> None:
        def work() -> None:
            try:
                body = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    self.base + path, data=body, method="POST",
                    headers={"Content-Type": "application/json", "X-Skydive": "1"},
                )
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                try:
                    data = json.loads(exc.read().decode("utf-8"))
                except Exception:
                    data = {"ok": False, "error": f"HTTP {exc.code}"}
            except Exception as exc:
                data = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
            if on_done:
                self.root.after(0, lambda d=data: on_done(d))
            self._get_state()

        threading.Thread(target=work, daemon=True).start()

    def _decide(self, approve: bool) -> None:
        pend = self.pending_confirm
        if not pend:
            return
        self._post(f"/api/confirm/{pend.get('id')}", {"approve": approve})
        self._give_focus_back()

    # ---- 1.0.40: after you press a button here, the keyboard goes back to the app Jarvis works in,
    # so its typing never lands in this bar.
    def _own_hwnds(self) -> set:
        try:
            import ctypes
            wid = self.root.winfo_id()
            return {int(wid), int(_wshim.windll.user32.GetParent(wid) or 0), int(_wshim.windll.user32.GetAncestor(wid, 2) or 0)}
        except Exception:
            return set()

    def _track_foreground(self) -> None:
        try:
            import ctypes
            fg = int(_wshim.windll.user32.GetForegroundWindow() or 0)
            if fg and fg not in self._own_hwnds():
                self._last_other = fg
        except Exception:
            pass
        self.root.after(250, self._track_foreground)

    def _give_focus_back(self) -> None:
        hwnd = getattr(self, "_last_other", 0)
        if not hwnd:
            return
        try:
            import ctypes
            _wshim.windll.user32.SetForegroundWindow(int(hwnd))
            flog("BAR gave keyboard back to the working app")
        except Exception:
            pass

    def _quit(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------ rendering
    def _drain(self) -> None:
        try:
            while True:
                self._apply(self._poll_q.get_nowait())
        except queue.Empty:
            pass
        self.root.after(110, self._drain)

    def _place(self, tall: bool) -> None:
        h = self.h + (78 if tall else 0)
        self.root.geometry(f"{self.w}x{h}+{self.x}+{self.y - (h - self.h)}")

    def _apply(self, data: dict) -> None:
        if data.get("offline"):
            self._gone = getattr(self, "_gone", 0) + 1
            self.status_lbl.configure(text="Jarvis is not running")
            if self._gone > 20:
                self._quit()
            return
        self._gone = 0
        eng, voice, j = data.get("engine") or {}, data.get("voice") or {}, data.get("jarvis") or {}
        self.busy = bool(eng.get("busy")) or str(eng.get("live_label") or "").startswith("Working")
        self.listening, self.talking, self.level = bool(j.get("listening")), bool(j.get("talking")), float(j.get("level") or 0)
        pend = eng.get("pending_confirm")
        self.pending_confirm = pend if isinstance(pend, dict) else None
        # The big console is in front: the ball is not needed.
        want = not j.get("front")
        if want != self._shown:
            self._shown = want
            (self.root.deiconify if want else self.root.withdraw)()
            if want:
                self.root.attributes("-topmost", True)
                self._hide_from_capture()
        if self.pending_confirm:
            self.confirm_lbl.configure(text="Shall I?  " + str(pend.get("description") or pend.get("raw") or "this step")[:110])
            if not self.confirm_frame.winfo_ismapped():
                self._place(True)
                self.confirm_frame.pack(fill="x", side="top", before=self.outer)
        elif self.confirm_frame.winfo_ismapped():
            self.confirm_frame.pack_forget()
            self._place(False)
        live = str(eng.get("live_label") or "")
        phase = str(eng.get("phase") or "")
        state = ("Waiting for your yes" if self.pending_confirm else live if live else {"thinking": "Thinking\u2026", "acting": "Working\u2026", "starting": "Working\u2026", "stopping": "Stopping\u2026"}.get(phase, "Working\u2026") if self.busy
                 else "Speaking" if self.talking else {"hearing": "Listening", "listening": "Listening", "transcribing": "Understanding\u2026"}.get(str(voice.get("listener") or ""), "Ready"))
        core = AMBER if self.pending_confirm else "#e9fbff" if self.talking else GREEN if self.listening else CYAN
        self.status_lbl.configure(text=state[:34])
        self.ball.itemconfigure(self._core, fill=core)
        self.mic_btn.configure(text="Rest" if self.listening else "Listen", bg="#14532d" if self.listening else BG3)
        self.hint.configure(text=str(eng.get("detail_line") or "")[:88])

    def _hide_from_capture(self) -> None:
        """Ask Windows to leave this bar out of screen capture (so the AI never sees it)."""
        try:
            # Test switch: if the file data\\debug_capture.flag exists, the bar stays visible
            # in screenshots so a tester can see it. Normal users never have this file.
            if (DATA_DIR / "debug_capture.flag").exists():
                flog("BAR capture-hide skipped (debug_capture.flag present)")
                return
            import ctypes
            u = _wshim.windll.user32
            self.root.update_idletasks()
            ids = {self.root.winfo_id(), u.GetParent(self.root.winfo_id())}
            done = []
            for hwnd in ids:
                if hwnd:
                    ok = u.SetWindowDisplayAffinity(hwnd, 0x00000011)  # WDA_EXCLUDEFROMCAPTURE
                    done.append((int(hwnd), int(ok)))
            flog(f"BAR capture-hide result={done}")
        except Exception as exc:
            flog(f"BAR capture-hide error {exc!r}")

    def run(self) -> None:
        try:
            self.root.update_idletasks()
            self._hide_from_capture()
            self.root.deiconify()
            self._shown = True
            self.root.after(400, self._hide_from_capture)
            self.root.after(2500, self._hide_from_capture)
        except Exception:
            pass
        self.root.mainloop()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:47800")
    args = ap.parse_args(argv)
    try:
        Bar(args.url).run()
    except Exception as exc:
        try:
            (LOGS_DIR / "bar-errors.log").open("a", encoding="utf-8").write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}\n")
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
