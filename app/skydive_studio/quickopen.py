"""Quick "open a website / app" commands.

A plain request such as "open Gmail in Chrome" does not need the AI model.
It is faster and much more reliable to open it directly. If the request has
more steps after it ("... then click Compose"), the first step is done here
and the rest goes to the AI as usual.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import sys
import webbrowser
from pathlib import Path

SITES: dict[str, tuple[str, str]] = {
    "gmail": ("Gmail", "https://mail.google.com/"),
    "google mail": ("Gmail", "https://mail.google.com/"),
    "mail": ("Gmail", "https://mail.google.com/"),
    "google": ("Google", "https://www.google.com/"),
    "youtube": ("YouTube", "https://www.youtube.com/"),
    "google drive": ("Google Drive", "https://drive.google.com/"),
    "drive": ("Google Drive", "https://drive.google.com/"),
    "google docs": ("Google Docs", "https://docs.google.com/"),
    "google sheets": ("Google Sheets", "https://sheets.google.com/"),
    "google calendar": ("Google Calendar", "https://calendar.google.com/"),
    "calendar": ("Google Calendar", "https://calendar.google.com/"),
    "google maps": ("Google Maps", "https://maps.google.com/"),
    "maps": ("Google Maps", "https://maps.google.com/"),
    "whatsapp": ("WhatsApp Web", "https://web.whatsapp.com/"),
    "whatsapp web": ("WhatsApp Web", "https://web.whatsapp.com/"),
    "linkedin": ("LinkedIn", "https://www.linkedin.com/"),
    "github": ("GitHub", "https://github.com/"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com/"),
    "claude": ("Claude", "https://claude.ai/"),
    "naukri": ("Naukri", "https://www.naukri.com/"),
    "indeed": ("Indeed", "https://in.indeed.com/"),
    "facebook": ("Facebook", "https://www.facebook.com/"),
    "instagram": ("Instagram", "https://www.instagram.com/"),
    "twitter": ("X", "https://x.com/"),
}

_BROWSERS = {"chrome": "chrome", "google chrome": "chrome", "edge": "edge", "microsoft edge": "edge"}

_LEAD = (
    r"(?:(?:now|ok|okay|so|then|hey|please|kindly|just|like|can you|could you|would you|will you|"
    r"i want you to|i want to|i need you to|i would like you to|i'd like you to|let's|lets|go ahead and|"
    r"i just (?:want|need) you to|i just want to|just want you to|want you to|need you to|do (?:just )?(?:one|this|the following|a) (?:thing|task|work)|one thing|flash\s*dive|flash\s*lights?|flush|flash|go to (?:the )?(?:google )?(?:chrome|edge|browser)(?: browser)?|and)\b[\s,]*)*"
)
_VERB = r"(?:open|launch|start|go to|goto|show|visit)"
_PAT = re.compile(
    r"^\s*" + _LEAD + _VERB + r"\s+(?:up\s+)?(?:my\s+|the\s+|this\s+|that\s+)?(?P<what>[a-z0-9][a-z0-9 .\-]{0,60}?)"
    r"(?:\s+(?:in|on|with|using)\s+(?:my\s+|the\s+|this\s+)?(?P<browser>google chrome|chrome|microsoft edge|edge)(?:\s+browser)?)?(?:\s+(?:in|on)\s+(?:it|there))?"
    r"(?:\s+(?:website|site|page|account|inbox|app))?\s*(?:[.!?]+(?=\s|$)\s*|,\s*|\s+(?:and then|then|and)\s+|$)",
    re.I,
)
_DOMAIN = re.compile(r"^(?:www\.)?[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9][a-z0-9\-]*)+$", re.I)


def plan(text: str) -> dict | None:
    """Return {label,url,browser,rest} when the text starts with an open-site request."""
    t = " ".join((text or "").split())
    m = _PAT.match(t)
    if not m:
        return None
    what = (m.group("what") or "").strip().lower().rstrip(".")
    what = re.sub(r"\s+(?:in|on|with|using)$", "", what).strip()
    browser = _BROWSERS.get((m.group("browser") or "").lower())
    entry = SITES.get(what)
    if entry:
        label, url = entry
    elif _DOMAIN.match(what):
        label, url = what, "https://" + what + "/"
    else:
        return None
    rest = t[m.end():].strip(" ,.;:-")
    rest = re.sub(r"^(?:and\s+then|and|then)\s+", "", rest, flags=re.I).strip()
    return {"label": label, "url": url, "browser": browser, "rest": rest}


# ---------------------------------------------------------------- apps (1.0.33)
# key: (label, kind, target to start, process to close (None = never close), window-title word)
APPS: dict[str, tuple] = {
    "chrome": ("Chrome", "browser", "chrome", "chrome.exe", ""),
    "edge": ("Edge", "browser", "edge", "msedge.exe", ""),
    "browser": ("the browser", "browser", "default", None, ""),
    "notepad": ("Notepad", "app", "notepad.exe", "notepad.exe", "notepad"),
    "calculator": ("Calculator", "app", "calc.exe", "CalculatorApp.exe", "calculator"),
    "paint": ("Paint", "app", "mspaint.exe", "mspaint.exe", "paint"),
    "word": ("Word", "app", "winword.exe", "WINWORD.EXE", "word"),
    "excel": ("Excel", "app", "excel.exe", "EXCEL.EXE", "excel"),
    "powerpoint": ("PowerPoint", "app", "powerpnt.exe", "POWERPNT.EXE", "powerpoint"),
    "explorer": ("File Explorer", "app", "explorer.exe", None, "file explorer"),
    "settings": ("Settings", "app", "ms-settings:", None, "settings"),
    "whatsapp": ("WhatsApp desktop", "app", "whatsapp:", "WhatsApp.exe", "whatsapp"),
    "outlook": ("Outlook", "app", "outlook.exe", "OUTLOOK.EXE", "outlook"),
    "teams": ("Teams", "app", "msteams:", "ms-teams.exe", "teams"),
    "telegram": ("Telegram", "app", "tg:", "Telegram.exe", "telegram"),
    "onenote": ("OneNote", "app", "onenote.exe", "ONENOTE.EXE", "onenote"),
}
_APP_ALIASES = {
    "google chrome": "chrome", "chrome": "chrome", "chrome browser": "chrome", "microsoft edge": "edge", "edge": "edge",
    "edge browser": "edge", "web browser": "browser", "internet browser": "browser", "browser": "browser", "internet": "browser",
    "notepad": "notepad", "note pad": "notepad", "calculator": "calculator", "calc": "calculator",
    "paint": "paint", "ms paint": "paint", "microsoft word": "word", "ms word": "word", "word": "word",
    "microsoft excel": "excel", "ms excel": "excel", "excel": "excel", "microsoft powerpoint": "powerpoint",
    "ms powerpoint": "powerpoint", "powerpoint": "powerpoint", "power point": "powerpoint",
    "file explorer": "explorer", "windows explorer": "explorer", "explorer": "explorer", "files": "explorer",
    "settings": "settings", "windows settings": "settings",
    "whatsapp desktop": "whatsapp", "whatsapp desktop app": "whatsapp", "desktop whatsapp": "whatsapp",
    "outlook": "outlook", "microsoft outlook": "outlook", "ms outlook": "outlook",
    "teams": "teams", "microsoft teams": "teams", "ms teams": "teams",
    "telegram": "telegram", "telegram desktop": "telegram", "onenote": "onenote", "microsoft onenote": "onenote",
}
_AL = "|".join(re.escape(a) for a in sorted(_APP_ALIASES, key=len, reverse=True))
_LEAD2 = _LEAD.replace("go to (?:the )?(?:google )?(?:chrome|edge|browser)(?: browser)?|", "").replace("(?:(?:now|", "(?:(?:you|now|")
_APP_PAT = re.compile(
    r"^\s*" + _LEAD2 + r"(?P<verb>open|launch|start|go to|goto|switch to|bring up|close|exit|quit)\s+(?:up\s+)?(?:my\s+|the\s+|this\s+|that\s+|a\s+|an\s+)?"
    r"(?P<app>" + _AL + r")(?:\s+(?:browser|app|application|window|program))?\s*(?:[.!?]+(?=\s|$)\s*|,\s*|\s+(?:and then|then|and)\s+|$)",
    re.I,
)


# ---- any other installed app, found in the Start Menu (1.0.34) ----
_NO_GO = ("command prompt", "powershell", "terminal", "cmd", "registry", "regedit", "uninstall", "task manager",
          "windows security", "services", "device manager", "computer management", "event viewer", "setup", "installer", "run")
_START_CACHE: dict | None = None


def _start_apps() -> dict:
    global _START_CACHE
    if _START_CACHE is not None:
        return _START_CACHE
    out: dict = {}
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramData", r"C:\ProgramData"), os.environ.get("APPDATA", "")]
        for r in roots:
            base = Path(r) / "Microsoft" / "Windows" / "Start Menu" / "Programs" if r else None
            if not base or not base.is_dir():
                continue
            try:
                for f in base.rglob("*.lnk"):
                    out.setdefault(f.stem.lower(), str(f))
            except Exception:
                pass
    _START_CACHE = out
    return out


def find_start_app(name: str):
    """(display name, path) of an installed app whose Start Menu name matches, or None. Shells and system tools are skipped."""
    q = " ".join((name or "").lower().split())
    if len(q) < 3 or any(re.search(r"\b" + re.escape(b) + r"\b", q) for b in _NO_GO):
        return None
    apps = _start_apps()
    name = q if q in apps else None
    if not name:
        for n in sorted(apps, key=len):
            if n.startswith(q) or (len(q) >= 4 and q in n):
                name = n
                break
    if not name or any(re.search(r"\b" + re.escape(b) + r"\b", name) for b in _NO_GO):
        return None
    return name, apps[name]


def close_by_title(kw: str) -> int:
    """Politely ask every visible window whose title has `kw` to close (like the X button). Returns how many were asked."""
    if sys.platform != "win32" or not kw:
        return 0
    import ctypes
    n = 0
    for hwnd, title in _top_windows():
        if kw.lower() in title.lower() and "flash" not in title.lower():
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            n += 1
    return n


def app_tips(key) -> str:
    base = (" App tips: look at the screen first. Use keyboard shortcuts when you know them (Ctrl+A selects all, Ctrl+B bold, Ctrl+S save);"
            " press Alt to show ribbon key tips. If a shortcut does nothing, use the menu or ribbon with the mouse.")
    tips = {
        "word": " Word: to change the font, select the text (Ctrl+A for all), press Ctrl+Shift+F, type the font name, press Enter. Size: Ctrl+Shift+P, type the number, Enter.",
        "excel": " Excel: select the cells (Ctrl+A for all). Font name: press Alt, then H, F, F, type the name, Enter. Size: Alt, H, F, S.",
        "powerpoint": " PowerPoint: select the text box, then Ctrl+T opens the Font dialog; or press Alt, H, F, F for the font box.",
        "notepad": " Notepad: Ctrl+A selects all. The font setting is in Settings (gear icon, top right) in new Notepad, or Format > Font in the old one. Notepad uses one font for the whole file.",
        "outlook": " Outlook: in a new mail, select the text and use the Font box on the Format Text tab.",
    }
    return base + tips.get(str(key), "")


def plan_app(text: str) -> dict | None:
    """Open or close a normal app or browser directly ("open Notepad", "go to the Chrome browser", "close Excel")."""
    t = " ".join((text or "").split())
    m = _APP_PAT.match(t)
    if not m:
        return _plan_any_app(t)
    key = _APP_ALIASES[m.group("app").lower()]
    label, kind, target, proc, kw = APPS[key]
    verb = "close" if m.group("verb").lower() in ("close", "exit", "quit") else "open"
    rest = t[m.end():].strip(" ,.;:-")
    rest = re.sub(r"^(?:and\s+then|and|then)\s+", "", rest, flags=re.I).strip()
    if verb == "close":
        if not proc:
            return None  # never close the desktop shell, Settings or the default-browser guess
        return {"label": label, "url": "", "browser": None, "rest": rest, "app": key, "verb": "close", "wait": 0.0}
    if kind == "browser":
        site = plan(rest) if rest else None
        if site and not site["browser"] and key in ("chrome", "edge"):
            site["browser"] = key  # "open Chrome and open Gmail in it" -> one step
            return site
        return {"label": label, "url": "", "browser": key if key in ("chrome", "edge") else None, "rest": rest,
                "app": key, "verb": "open", "wait_label": ""}
    return {"label": label, "url": "", "browser": None, "rest": rest, "app": key, "verb": "open", "wait_label": "app:" + key}


_ANY_PAT = re.compile(
    r"^\s*" + _LEAD2 + r"(?P<verb>open|launch|start|close|exit|quit)\s+(?:up\s+)?(?:my\s+|the\s+|this\s+|a\s+|an\s+)?"
    r"(?P<app>[a-z0-9][a-z0-9 .+&\-]{1,40}?)(?:\s+(?:app|application|program|software))?\s*(?:[.!?]+(?=\s|$)\s*|,\s*|\s+(?:and then|then|and)\s+|$)",
    re.I,
)


def _plan_any_app(t: str):
    m = _ANY_PAT.match(t)
    if not m:
        return None
    hit = find_start_app(m.group("app"))
    if not hit:
        return None
    name, path = hit
    verb = "close" if m.group("verb").lower() in ("close", "exit", "quit") else "open"
    key = "start:" + name
    label = name.title()
    kw = name.split()[0] if name.split() else name
    APPS[key] = (label, "app", path, "__title__" if verb == "close" else None, kw)
    rest = t[m.end():].strip(" ,.;:-")
    rest = re.sub(r"^(?:and\s+then|and|then)\s+", "", rest, flags=re.I).strip()
    if verb == "close":
        return {"label": label, "url": "", "browser": None, "rest": rest, "app": key, "verb": "close", "wait": 0.0}
    return {"label": label, "url": "", "browser": None, "rest": rest, "app": key, "verb": "open", "wait_label": "app:" + key}


def execute(qp: dict) -> str:
    """Do the open/close step of a plan. Returns a short word for the log."""
    app = qp.get("app")
    if not app:
        return launch(qp["url"], qp["browser"])
    label, kind, target, proc, kw = APPS[app]
    if sys.platform == "darwin":
        name = _mac_name(app, label)
        if qp.get("verb") == "close":
            r = subprocess.run(["/usr/bin/osascript", "-e", f'tell application "{name}" to quit'], capture_output=True, timeout=12)
            return "closed" if r.returncode == 0 else "not running"
        r = subprocess.run(["/usr/bin/open", "-a", name], capture_output=True, timeout=12)
        return "started" if r.returncode == 0 else "unsupported"
    if sys.platform == "win32" and (qp.get("verb") == "close" or kind != "url"):
        # 1.0.56: one exact window, and an app that is already open is used again.
        from . import doit
        name = kw or label
        try:
            r = doit.close(name, False, False) if qp.get("verb") == "close" else doit.open_app(name)
            return str(r.get("error") or r["done"][0])[:160]
        except Exception as exc:
            if qp.get("verb") == "close":
                return str(exc)[:160]
    if qp.get("verb") == "close":
        if proc == "__title__":
            return "asked %d window(s) to close" % close_by_title(kw)
        if sys.platform != "win32" or not proc:
            return "skipped"
        r = subprocess.run(["taskkill", "/IM", proc], capture_output=True, text=True, timeout=12, creationflags=0x08000000)
        return "closed" if r.returncode == 0 else "not running (%s)" % (r.stdout or r.stderr).strip()[:80]
    if kind == "browser":
        exe = _find_exe(target) if target in ("chrome", "edge") and sys.platform == "win32" else None
        if exe:
            subprocess.Popen([exe], close_fds=True, creationflags=0x00000008 | 0x00000200)
            return target
        webbrowser.open("https://www.google.com/")
        return "default"
    if sys.platform == "win32":
        os.startfile(target)  # noqa: S606 - fixed names from APPS only
        return "started"
    return "unsupported"


def _top_windows():
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    found = []
    cb_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        try:
            if u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
                n = u.GetWindowTextLengthW(hwnd)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(hwnd, buf, n + 1)
                    found.append((hwnd, buf.value or ""))
        except Exception:
            pass
        return True

    u.EnumWindows(cb_type(cb), 0)
    return found


def wait_app(key: str, timeout: float = 10.0) -> bool:
    """Wait until the app window shows, bring it to the front. Never raises."""
    global last_info
    last_info = ""
    try:
        kw = APPS[key][4].lower()
        if sys.platform != "win32" or not kw:
            time.sleep(2.0)
            return False
        t0 = time.time()
        while time.time() - t0 < timeout:
            for hwnd, title in _top_windows():
                if kw in title.lower() and "flash" not in title.lower():
                    _bring_front(hwnd)
                    time.sleep(0.8)
                    last_info = "window seen after %.1fs" % (time.time() - t0)
                    return True
            time.sleep(0.4)
        last_info = "window not seen after %.0fs" % timeout
    except Exception as exc:
        last_info = "error: %s" % exc
    return False


def _find_exe(kind: str) -> str | None:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    if kind == "chrome":
        cands = [Path(pf) / "Google/Chrome/Application/chrome.exe", Path(pf86) / "Google/Chrome/Application/chrome.exe"]
        if local:
            cands.append(Path(local) / "Google/Chrome/Application/chrome.exe")
    else:
        cands = [Path(pf86) / "Microsoft/Edge/Application/msedge.exe", Path(pf) / "Microsoft/Edge/Application/msedge.exe"]
    for c in cands:
        if c.is_file():
            return str(c)
    return None


_MAC_APP = {  # 1.0.47: Windows app -> Mac app with the same job
    "notepad": "TextEdit", "calculator": "Calculator", "chrome": "Google Chrome", "edge": "Microsoft Edge",
    "word": "Microsoft Word", "excel": "Microsoft Excel", "powerpoint": "Microsoft PowerPoint",
    "outlook": "Microsoft Outlook", "explorer": "Finder", "files": "Finder", "settings": "System Settings",
    "paint": "Preview", "whatsapp": "WhatsApp", "teams": "Microsoft Teams", "vscode": "Visual Studio Code",
}


def _mac_name(app: str, label: str) -> str:
    return _MAC_APP.get(str(app).lower(), _MAC_APP.get(str(label).lower(), label))


def launch(url: str, browser: str | None) -> str:
    """Open the URL. Returns the browser actually used ("chrome", "edge" or "default")."""
    if not url.startswith("https://"):
        raise ValueError("only https addresses are opened")
    if sys.platform == "darwin":
        if browser in ("chrome", "edge"):
            r = subprocess.run(["/usr/bin/open", "-a", _MAC_APP[browser], url], capture_output=True, timeout=10)
            if r.returncode == 0:
                return browser
        subprocess.run(["/usr/bin/open", url], timeout=10)
        return "default"
    if browser and sys.platform == "win32":
        exe = _find_exe(browser)
        if exe:
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            subprocess.Popen([exe, url], close_fds=True, creationflags=flags)
            return browser
    webbrowser.open(url)
    return "default"


last_info = ""

_ALIASES = {
    "gmail": ["gmail", "mail.google.com", "inbox"],
    "whatsapp web": ["whatsapp"],
    "google drive": ["drive"],
    "google docs": ["docs"],
    "google sheets": ["sheets"],
    "google calendar": ["calendar"],
    "google maps": ["maps"],
}


def _keywords(label: str) -> list[str]:
    want = (label or "").strip().lower()
    out = [want] if want else []
    out += _ALIASES.get(want, [])
    return out


def _browser_windows():
    """All visible Chrome/Edge top-level windows: list of (hwnd, title)."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    found = []
    cb_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        try:
            if not u.IsWindowVisible(hwnd):  # 1.0.56: windows down in the taskbar count too
                return True
            cls = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(hwnd, cls, 64)
            if cls.value != "Chrome_WidgetWin_1":
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            found.append((hwnd, buf.value or ""))
        except Exception:
            pass
        return True

    u.EnumWindows(cb_type(cb), 0)
    return found


def _bring_front(hwnd) -> None:
    """1.0.56: never makes a maximised window small (the old "restore" did)."""
    try:
        from . import wins
        wins.show(int(hwnd), big=True)
    except Exception:
        pass


def _wait_stable(hwnd, quiet: float = 1.3, limit: float = 9.0, floor: float = 1.0) -> str:
    """Wait until the window stops changing on screen for `quiet` seconds.

    Returns a short note for the log. Falls back to a fixed wait if the screen
    cannot be read.
    """
    t0 = time.time()
    try:
        import ctypes
        from ctypes import wintypes
        import mss
        from PIL import Image
        rect = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        box = {"left": max(0, rect.left), "top": max(0, rect.top),
               "width": max(50, rect.right - rect.left), "height": max(50, rect.bottom - rect.top)}
        prev = None
        calm_since = None
        with mss.mss() as sct:
            while time.time() - t0 < limit:
                shot = sct.grab(box)
                im = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX").convert("L").resize((64, 40))
                cur = list(im.getdata())
                if prev is not None:
                    d = sum(abs(a - b) for a, b in zip(cur, prev)) / len(cur)
                    if d < 1.5:
                        if calm_since is None:
                            calm_since = time.time()
                        if time.time() - calm_since >= quiet and time.time() - t0 >= floor:
                            return "screen calm after %.1fs" % (time.time() - t0)
                    else:
                        calm_since = None
                prev = cur
                time.sleep(0.2)
        return "screen still moving after %.1fs, went on" % (time.time() - t0)
    except Exception as exc:
        rest = max(0.0, 4.0 - (time.time() - t0))
        time.sleep(rest)
        return "stable check failed (%s); fixed wait" % exc


def wait_ready(label: str, timeout: float = 14.0) -> bool:
    """Wait until a browser window shows the opened site (for example "Gmail").

    Looks at every Chrome/Edge window, not only the front one. If the site title
    is not seen after a few seconds but a browser window exists, that window is
    brought to the front and we carry on (no long blind wait). Returns True when
    the site title was seen. Never raises. Details go to `last_info`.
    """
    global last_info
    last_info = ""
    if sys.platform != "win32":
        time.sleep(3.5)
        return False
    try:
        kws = _keywords(label)
        t0 = time.time()
        soft_after = min(6.0, timeout)
        while time.time() - t0 < timeout:
            wins = _browser_windows()
            hit = None
            for hwnd, title in wins:
                tl = title.lower()
                if any(k in tl for k in kws):
                    hit = (hwnd, title)
                    break
            if hit:
                _bring_front(hit[0])
                last_info = "title matched after %.1fs; " % (time.time() - t0)
                last_info += _wait_stable(hit[0])  # early clicks are ignored while the page loads
                return True
            if time.time() - t0 >= soft_after and wins:
                _bring_front(wins[0][0])
                last_info = "no title match; used first browser window after %.1fs (%d windows)" % (time.time() - t0, len(wins))
                last_info += "; " + _wait_stable(wins[0][0])
                return False
            time.sleep(0.4)
        last_info = "timeout, no browser window found"
    except Exception as exc:
        last_info = "error: %s" % exc
    return False
