"""1.0.46: everyday commands that run at once, with no AI (idea from Opensky's
local commands: "scroll down" there takes about a quarter second).

Only a short command said on its own is handled here ("scroll down",
"new tab", "undo", "ulta karo" is not guessed). Anything longer goes to the AI
as before. Keys go to the window in front, the one you are working in.
"""
from __future__ import annotations

import re
import time

# phrase pattern -> (keys, what to say)
_CMDS: list[tuple[str, list[str], str]] = [
    (r"scroll (?:down|neeche|niche)|page down|neeche (?:karo|jao)", ["pagedown"], "Scrolled down."),
    (r"scroll (?:up|upar|oopar)|page up|upar (?:karo|jao)", ["pageup"], "Scrolled up."),
    (r"(?:go to |scroll to )?(?:the )?(?:top|start) of (?:the )?page|go to (?:the )?top", ["ctrl", "home"], "At the top."),
    (r"(?:go to |scroll to )?(?:the )?(?:bottom|end) of (?:the )?page|go to (?:the )?bottom", ["ctrl", "end"], "At the bottom."),
    (r"(?:open (?:a )?)?new tab", ["ctrl", "t"], "New tab."),
    (r"close (?:this |the )?tab", ["ctrl", "w"], "Tab closed."),
    (r"next tab", ["ctrl", "tab"], "Next tab."),
    (r"previous tab|last tab", ["ctrl", "shift", "tab"], "Previous tab."),
    (r"go back|back", ["alt", "left"], "Went back."),
    (r"go forward|forward", ["alt", "right"], "Went forward."),
    (r"refresh|reload(?: (?:the )?page)?", ["f5"], "Refreshed."),
    (r"undo(?: (?:that|it))?", ["ctrl", "z"], "Undone."),
    (r"redo(?: (?:that|it))?", ["ctrl", "y"], "Redone."),
    (r"select all(?: (?:the )?text)?", ["ctrl", "a"], "Selected all."),
    (r"copy(?: (?:that|it|this))?", ["ctrl", "c"], "Copied."),
    (r"paste(?: (?:it|here|that))?", ["ctrl", "v"], "Pasted."),
    (r"save(?: (?:it|this|the file))?", ["ctrl", "s"], "Saved."),
    (r"zoom in", ["ctrl", "plus"], "Zoomed in."),
    (r"zoom out", ["ctrl", "minus"], "Zoomed out."),
    (r"maximi[sz]e(?: (?:the |this )?window)?", ["win", "up"], "Maximised."),
    (r"minimi[sz]e(?: (?:the |this )?window)?", ["win", "down"], "Minimised."),
    (r"press enter|hit enter", ["enter"], "Pressed Enter."),
    (r"new line|next line", ["enter"], "New line."),
    (r"press escape|escape", ["escape"], "Pressed Escape."),
    (r"press tab", ["tab"], "Pressed Tab."),
]
_FILL = r"(?:please|now|again|just|ok|okay|and|the page|for me|ji|karo)"
_VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "enter": 0x0D, "escape": 0x1B, "tab": 0x09,
    "pagedown": 0x22, "pageup": 0x21, "home": 0x24, "end": 0x23, "left": 0x25, "up": 0x26,
    "right": 0x27, "down": 0x28, "f5": 0x74, "plus": 0xBB, "minus": 0xBD,
}


def plan(text: str) -> dict | None:
    """{'keys': [...], 'say': '...'} when the whole sentence is one local command."""
    t = re.sub(r"[^\w\s']", " ", (text or "").lower())
    t = " ".join(t.split())
    t = re.sub(rf"^(?:{_FILL}\s+)+|(?:\s+{_FILL})+$", "", t).strip()
    if not t or len(t.split()) > 6:
        return None
    for pat, keys, say in _CMDS:
        if re.fullmatch(pat, t):
            return {"keys": keys, "say": say, "label": t}
    return None


_MAC_KEYCODE = {"pagedown": 121, "pageup": 116, "home": 115, "end": 119, "left": 123, "right": 124,
                "down": 125, "up": 126, "enter": 36, "escape": 53, "tab": 48, "f5": 96}
_MAC_SPECIAL = {  # Windows shortcut -> Mac shortcut
    ("ctrl", "home"): ("command", "up"), ("ctrl", "end"): ("command", "down"),
    ("alt", "left"): ("command", "["), ("alt", "right"): ("command", "]"),
    ("f5",): ("command", "r"), ("ctrl", "y"): ("command", "shift", "z"),
    ("win", "up"): None, ("win", "down"): ("command", "m"),
    ("ctrl", "plus"): ("command", "="), ("ctrl", "minus"): ("command", "-"),
    ("ctrl", "tab"): ("control", "tab"), ("ctrl", "shift", "tab"): ("control", "shift", "tab"),
}


def _execute_mac(keys: list[str]) -> None:
    """1.0.47 Mac: send the same shortcut through System Events (Ctrl becomes Command)."""
    import subprocess
    combo = _MAC_SPECIAL.get(tuple(keys), tuple("command" if k == "ctrl" else ("option" if k == "alt" else k) for k in keys))
    if combo is None:
        raise RuntimeError("not available on a Mac")
    mods = [m for m in combo if m in ("command", "shift", "option", "control")]
    key = [k for k in combo if k not in mods][-1]
    using = (" using {" + ", ".join(f"{m} down" for m in mods) + "}") if mods else ""
    if key in _MAC_KEYCODE:
        act = f"key code {_MAC_KEYCODE[key]}{using}"
    else:
        act = f'keystroke "{key}"{using}'
    subprocess.run(["/usr/bin/osascript", "-e", f'tell application "System Events" to {act}'], timeout=5, check=True)


def execute(keys: list[str]) -> None:
    """Press the keys together (in order), then let them go (in reverse)."""
    import sys
    if sys.platform == "darwin":
        return _execute_mac(keys)
    import ctypes

    user32 = ctypes.windll.user32
    codes = [_VK[k] if k in _VK else ord(k.upper()) for k in keys]
    ext = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x5B}  # need the "extended key" flag
    for c in codes:
        user32.keybd_event(c, 0, 1 if c in ext else 0, 0)
        time.sleep(0.01)
    for c in reversed(codes):
        user32.keybd_event(c, 0, (1 if c in ext else 0) | 2, 0)  # 2 = key up
        time.sleep(0.01)
