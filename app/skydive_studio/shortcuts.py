"""Shortcut keys the AI may use, so one key does the work of several clicks (1.0.50).

Default Windows keys only. A user or an app version can change them, so the AI is told to
look at the screen after an unusual one. Keys that send, pay or delete for good are left out.
"""
from __future__ import annotations

import re

# app: (window-title / request pattern, {what it does: keys})
APPS: dict[str, tuple[str, dict[str, str]]] = {
    "Browser (Chrome, Edge)": (r"chrome|\bedge\b|browser|firefox|brave", {
        "address bar": "ctrl+l", "new tab": "ctrl+t", "close tab": "ctrl+w", "reopen closed tab": "ctrl+shift+t",
        "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab", "tab 1 to 8": "ctrl+1", "last tab": "ctrl+9",
        "back": "alt+left", "forward": "alt+right", "reload": "ctrl+r", "find on page": "ctrl+f",
        "history": "ctrl+h", "downloads": "ctrl+j", "bookmark": "ctrl+d", "zoom in": "ctrl+=", "zoom out": "ctrl+-",
        "normal zoom": "ctrl+0", "full screen": "f11", "new window": "ctrl+n"}),
    "Gmail": (r"gmail|mail\.google", {
        "next field (To, Subject, body)": "tab", "previous field": "shift+tab", "add Cc": "ctrl+shift+c",
        "add Bcc": "ctrl+shift+b", "insert link": "ctrl+k", "numbered list": "ctrl+shift+7",
        "bullet list": "ctrl+shift+8", "close and keep the draft": "escape"}),
    "Outlook": (r"outlook", {
        "new mail": "ctrl+n", "reply": "ctrl+r", "reply all": "ctrl+shift+r", "forward": "ctrl+f",
        "mail view": "ctrl+1", "calendar view": "ctrl+2", "search": "ctrl+e", "next field": "tab"}),
    "Word": (r"\bword\b|\.docx?\b", {
        "bold": "ctrl+b", "italic": "ctrl+i", "underline": "ctrl+u", "align left": "ctrl+l", "centre": "ctrl+e",
        "align right": "ctrl+r", "justify": "ctrl+j", "single line spacing": "ctrl+1", "double line spacing": "ctrl+2",
        "1.5 line spacing": "ctrl+5", "bigger font": "ctrl+shift+.", "smaller font": "ctrl+shift+,",
        "font box": "ctrl+d", "heading 1": "ctrl+alt+1", "heading 2": "ctrl+alt+2", "normal style": "ctrl+shift+n",
        "bullet list": "ctrl+shift+l", "page break": "ctrl+enter", "replace": "ctrl+h", "go to page": "ctrl+g",
        "insert link": "ctrl+k", "footnote": "ctrl+alt+f", "spelling check": "f7", "change case": "shift+f3",
        "track changes": "ctrl+shift+e", "comment": "ctrl+alt+m", "start of document": "ctrl+home",
        "end of document": "ctrl+end", "save as": "f12"}),
    "Excel": (r"\bexcel\b|\.xlsx?\b|\.csv\b", {
        "edit cell": "f2", "auto sum": "alt+=", "today's date": "ctrl+;", "format cells": "ctrl+1",
        "filter on or off": "ctrl+shift+l", "make a table": "ctrl+t", "fill down": "ctrl+d", "fill right": "ctrl+r",
        "select column": "ctrl+space", "select row": "shift+space", "insert row or column": "ctrl+shift+=",
        "first cell": "ctrl+home", "last cell": "ctrl+end", "next sheet": "ctrl+pagedown",
        "previous sheet": "ctrl+pageup", "new sheet": "shift+f11", "currency format": "ctrl+shift+4",
        "percent format": "ctrl+shift+5", "fixed reference $": "f4", "go to cell": "ctrl+g", "chart": "alt+f1"}),
    "PowerPoint": (r"powerpoint|\.pptx?\b", {
        "new slide": "ctrl+m", "duplicate": "ctrl+d", "start show": "f5", "show from this slide": "shift+f5",
        "group": "ctrl+g", "ungroup": "ctrl+shift+g", "bold": "ctrl+b", "bigger font": "ctrl+shift+.",
        "smaller font": "ctrl+shift+,", "end show": "escape"}),
    "Google Docs": (r"google docs", {
        "bold": "ctrl+b", "centre": "ctrl+shift+e", "align left": "ctrl+shift+l", "justify": "ctrl+shift+j",
        "heading 1": "ctrl+alt+1", "heading 2": "ctrl+alt+2", "normal text": "ctrl+alt+0",
        "bullet list": "ctrl+shift+8", "numbered list": "ctrl+shift+7", "comment": "ctrl+alt+m",
        "replace": "ctrl+h", "word count": "ctrl+shift+c", "find a command by name": "alt+/"}),
    "Google Sheets": (r"google sheets", {
        "find a command by name": "alt+/", "fill down": "ctrl+d", "today's date": "ctrl+;", "bold": "ctrl+b",
        "select column": "ctrl+space", "select row": "shift+space", "new sheet": "shift+f11"}),
    "Notepad": (r"notepad", {
        "new": "ctrl+n", "open": "ctrl+o", "save as": "ctrl+shift+s", "replace": "ctrl+h", "date and time": "f5",
        "go to line": "ctrl+g"}),
    "File Explorer": (r"explorer|\bfolder\b|this pc", {
        "new folder": "ctrl+shift+n", "rename": "f2", "address bar": "alt+d", "search": "ctrl+e",
        "folder above": "alt+up", "back": "alt+left", "properties": "alt+enter", "new window": "ctrl+n"}),
    "PDF (Adobe Acrobat)": (r"acrobat|adobe reader|\.pdf\b", {
        "find": "ctrl+f", "go to page": "ctrl+shift+n", "fit page": "ctrl+0", "real size": "ctrl+1",
        "fit width": "ctrl+2", "print": "ctrl+p", "full screen": "ctrl+l"}),
    "WhatsApp": (r"whatsapp", {
        "new chat": "ctrl+n", "search": "ctrl+f", "next chat": "ctrl+tab", "previous chat": "ctrl+shift+tab"}),
    "Teams": (r"\bteams\b", {
        "search": "ctrl+e", "new chat": "ctrl+n", "mute or unmute": "ctrl+shift+m", "camera on or off": "ctrl+shift+o"}),
    "Zoom": (r"\bzoom\b", {
        "mute or unmute": "alt+a", "camera on or off": "alt+v", "chat panel": "alt+h", "people panel": "alt+u",
        "raise hand": "alt+y"}),
    "Telegram": (r"telegram", {"search": "ctrl+f", "next chat": "ctrl+tab"}),
    "YouTube": (r"youtube", {
        "play or pause": "k", "back 10 s": "j", "forward 10 s": "l", "mute": "m", "full screen": "f",
        "captions": "c", "search box": "/", "next video": "shift+n", "faster": "shift+.", "slower": "shift+,"}),
    "VLC": (r"\bvlc\b", {
        "play or pause": "space", "full screen": "f", "open file": "ctrl+o", "mute": "m", "louder": "ctrl+up",
        "quieter": "ctrl+down", "back 10 s": "alt+left", "forward 10 s": "alt+right"}),
    "Spotify": (r"spotify", {
        "play or pause": "space", "next song": "ctrl+right", "previous song": "ctrl+left", "search": "ctrl+k"}),
    "Premiere Pro (video)": (r"premiere", {
        "play or stop": "space", "selection tool": "v", "razor tool": "c", "cut at playhead": "ctrl+k",
        "cut all tracks": "ctrl+shift+k", "ripple delete": "shift+delete", "mark in": "i", "mark out": "o",
        "import": "ctrl+i", "export": "ctrl+m", "default video transition": "ctrl+d", "one frame back": "left",
        "one frame forward": "right", "marker": "m", "zoom in timeline": "=", "zoom out timeline": "-",
        "clip speed": "ctrl+r", "text tool": "ctrl+t", "snap on or off": "s", "play back, stop, forward": "j / k / l"}),
    "DaVinci Resolve (video)": (r"davinci|resolve", {
        "play or stop": "space", "selection tool": "a", "blade tool": "b", "cut at playhead": "ctrl+b",
        "mark in": "i", "mark out": "o", "marker": "m", "import": "ctrl+i", "snap on or off": "n",
        "trim tool": "t", "edit page": "shift+4", "colour page": "shift+6", "deliver page": "shift+8",
        "add transition": "ctrl+t"}),
    "CapCut (video)": (r"capcut", {
        "play or pause": "space", "split at playhead": "ctrl+b", "import": "ctrl+i", "export": "ctrl+e",
        "delete left part": "q", "delete right part": "w", "split all tracks": "ctrl+shift+b", "marker": "m", "fit timeline": "shift+z", "one frame back": "left", "one frame forward": "right"}),
    "Filmora (video)": (r"filmora", {
        "play or pause": "space", "split at playhead": "ctrl+b", "import": "ctrl+i", "export": "ctrl+e"}),
    "Clipchamp (video)": (r"clipchamp", {
        "play or pause": "space", "split at playhead": "s", "zoom in timeline": "ctrl+=", "zoom out timeline": "ctrl+-"}),
    "Photoshop": (r"photoshop", {
        "move tool": "v", "brush": "b", "text": "t", "crop": "c", "eraser": "e", "free transform": "ctrl+t",
        "new layer": "ctrl+shift+n", "copy layer": "ctrl+j", "deselect": "ctrl+d", "invert selection": "ctrl+shift+i",
        "fit on screen": "ctrl+0", "levels": "ctrl+l", "image size": "ctrl+alt+i", "export as": "ctrl+alt+shift+w"}),
    "Illustrator": (r"illustrator", {
        "selection tool": "v", "pen": "p", "text": "t", "group": "ctrl+g", "ungroup": "ctrl+shift+g",
        "fit on screen": "ctrl+0", "bring to front": "ctrl+shift+]"}),
    "Canva": (r"canva", {
        "add text": "t", "add rectangle": "r", "add line": "l", "add circle": "c", "duplicate": "ctrl+d",
        "group": "ctrl+g", "ungroup": "ctrl+shift+g", "quick actions": "/"}),
    "Figma": (r"figma", {
        "frame": "f", "text": "t", "rectangle": "r", "move": "v", "duplicate": "ctrl+d", "group": "ctrl+g",
        "fit all": "shift+1"}),
    "VS Code": (r"visual studio code|vs ?code", {
        "command list": "ctrl+shift+p", "open file by name": "ctrl+p", "search all files": "ctrl+shift+f",
        "comment line": "ctrl+/", "side bar": "ctrl+b", "format file": "shift+alt+f", "go to line": "ctrl+g"}),
    "Notion": (r"\bnotion\b", {"new page": "ctrl+n", "search": "ctrl+p", "commands": "/", "bold": "ctrl+b"}),
    "Audacity": (r"audacity", {"play or stop": "space", "record": "r", "split": "ctrl+i", "export": "ctrl+shift+e"}),
    "OBS": (r"\bobs\b", {}),
}
APPS.pop("OBS")  # OBS has no default keys

ALL_APPS = {
    "copy": "ctrl+c", "cut": "ctrl+x", "paste": "ctrl+v", "paste as plain text": "ctrl+shift+v", "undo": "ctrl+z",
    "redo": "ctrl+y", "select all": "ctrl+a", "save": "ctrl+s", "find": "ctrl+f", "print": "ctrl+p", "open": "ctrl+o",
    "next field": "tab", "previous field": "shift+tab", "start of line": "home", "end of line": "end",
    "one word left": "ctrl+left", "one word right": "ctrl+right", "select to end of line": "shift+end",
    "select to start of line": "shift+home", "delete one word": "ctrl+backspace", "top": "ctrl+home", "bottom": "ctrl+end",
    "close box or menu": "escape", "switch window": "alt+tab",
}


def _line(keys: dict[str, str]) -> str:
    return "; ".join(f"{what} = {k}" for what, k in keys.items())


def for_apps(text: str, limit: int = 3) -> str:
    """Keys for the apps named in a window title or request (normal mode: only what is needed)."""
    hits = [f"{name}: {_line(keys)}" for name, (pat, keys) in APPS.items() if re.search(pat, text or "", re.I)]
    return "Every app: " + _line(ALL_APPS) + ("\n" + "\n".join(hits[:limit]) if hits else "")


def all_text() -> str:
    """The whole list, once, for the Live session."""
    return "Every app: " + _line(ALL_APPS) + "\n" + "\n".join(f"{n}: {_line(k)}" for n, (_p, k) in APPS.items())
