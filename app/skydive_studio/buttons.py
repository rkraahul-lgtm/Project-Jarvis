"""What people say -> what the button is really called (1.0.53).

Windows gives the app the real names of the buttons on the screen. These lists only join the user's
words to those names. A pair is used only when that name IS on the screen, so an old or wrong pair
can never cause a click; it just does not match. The app also learns new pairs by itself (see learn()).
"""
from __future__ import annotations

import json
import re
import threading

from .config import DATA_DIR, flog

FILE = DATA_DIR / "live_names.json"

# (what may be said, real names in the order to try)
G = list[tuple[str, str]]

ANY: G = [
    ("settings|options|preferences|gear|setup", "settings|options|preferences|tools and settings"),
    ("menu|three dots|three dot|more|more options|dots|hamburger|hamburger menu|three lines",
     "more options|more|main menu|menu|see more|customize and control google chrome|settings and more"),
    ("search|search box|search bar|find|look for", "search|search box|find|type here to search|tell me what you want to do"),
    ("attach|attachment|attach file|attach a file|paperclip|upload|add file|add a file", "attach files|attach|attach file|add attachment|upload|upload files|add files|browse"),
    ("picture|photo|image|insert picture|add photo|insert image", "insert photo|pictures|picture|insert picture|insert image|image|images|photos and videos"),
    ("emoji|smiley", "insert emoji|emoji|emojis|open emojis panel|emoji panel"),
    ("link|insert link|hyperlink|add link", "insert link|link|links|hyperlink|insert hyperlink"),
    ("sign in|log in|login", "sign in|log in|login"),
    ("sign out|log out|logout", "sign out|log out|logout"),
    ("account|my account|profile|my profile|my photo", "google account|account manager|account|profile|you"),
    ("ok|okay|done", "ok|done|got it|apply"),
    ("cancel|no", "cancel|no|not now"),
    ("next|go ahead|continue", "next|continue|proceed"),
    ("previous|go back|back", "back|previous"),
    ("refresh|reload", "reload|refresh"),
    ("new|create|add|plus|plus sign", "new|create|create new|add|compose"),
    ("save|save it", "save|save changes"),
    ("download|download it", "download|download all attachments|save to device"),
    ("print", "print|print all|print this page"),
    ("share", "share|share this page"),
    ("microphone|mic|voice", "voice search|search by voice|microphone|voice message|dictate"),
    ("camera", "camera"),
    ("notifications|bell|alerts", "notifications|notification center"),
    ("help", "help|support|get help"),
    ("undo", "undo"), ("redo", "redo|repeat"),
    ("bigger|make it bigger|zoom in", "zoom in|increase"), ("smaller|make it smaller|zoom out", "zoom out|decrease"),
]

GMAIL: G = [
    ("compose|new mail|new email|write mail|write a mail|new message button", "compose"),
    ("to|recipient|recipients|to field|to box|send to", "to recipients|to"),
    ("cc|copy to", "add cc recipients|cc recipients|cc"), ("bcc|blind copy", "add bcc recipients|bcc recipients|bcc"),
    ("subject|subject line|title", "subject"),
    ("body|main body|mail body|email body|message body|message|text|mail text|body of the mail|body of the email|message box|message area", "message body"),
    ("send|send mail|send email|send it", "send"),
    ("schedule|schedule send|send later|more send options", "more send options|schedule send"),
    ("maximize|expand|enlarge|full screen|new message|restore|maximize new message|maximize the new message|make it big|open the draft window",
     "maximize|full screen|exit full screen"),
    ("minimize|make it small", "minimize"),
    ("close|close the mail|close draft|save and close|close compose", "save and close"),
    ("discard|discard draft|delete draft|delete mail|delete email|delete this mail|delete the draft|delete message", "discard draft"),
    ("attach|attachment|attach file|attach a file|paperclip|add file", "attach files"),
    ("drive|google drive|attach from drive|insert from drive", "insert files using drive"),
    ("photo|picture|image|insert photo", "insert photo"),
    ("confidential|confidential mode|lock", "toggle confidential mode"),
    ("signature|pen|insert signature", "insert signature"),
    ("formatting|format|formatting options|font options", "formatting options"),
    ("reply", "reply"), ("reply all|reply to all", "reply all"), ("forward", "forward"),
    ("archive", "archive"), ("spam|report spam|junk", "report spam"), ("delete|trash|bin", "delete"),
    ("mark unread|unread|mark as unread", "mark as unread"), ("mark read|mark as read", "mark as read"),
    ("snooze", "snooze"), ("label|labels", "labels"), ("move|move to", "move to"),
    ("inbox", "inbox"), ("sent|sent mail", "sent"), ("drafts|draft folder", "drafts"), ("starred", "starred"),
    ("select all", "select"), ("search|search mail|search box", "search mail|search in mail"),
    ("bold", "bold"), ("italic", "italic"), ("underline", "underline"),
]

BROWSER: G = [
    ("address bar|url bar|website bar|link bar", "address and search bar"),
    ("new tab|plus", "new tab"), ("bookmark|star|save page", "bookmark this tab|edit bookmark for this tab"),
    ("extensions|plugins|puzzle", "extensions"), ("menu|three dots|settings menu|more", "customize and control google chrome|settings and more"),
    ("site info|lock|padlock", "view site information"), ("search tabs|all tabs", "search tabs"),
    ("downloads", "downloads|show downloads"), ("side panel", "side panel"), ("home", "home"),
]

WORD: G = [
    ("line spacing|spacing|paragraph spacing", "line and paragraph spacing"), ("font|font name", "font"), ("font size|size", "font size"),
    ("text color|font color|color", "font color"), ("highlight|highlighter", "text highlight color"),
    ("center|middle|align center", "center"), ("left|align left", "align left"), ("right|align right", "align right"),
    ("justify|align both sides", "justify"), ("bullets|bullet points|dots list", "bullets"), ("numbering|numbers|numbered list", "numbering"),
    ("indent|increase indent", "increase indent"), ("decrease indent|less indent", "decrease indent"),
    ("format painter|copy format|brush", "format painter"), ("clear formatting|remove formatting", "clear all formatting"),
    ("table|insert table", "table"), ("header|insert header", "header"), ("footer|insert footer", "footer"),
    ("page number|page numbers", "page number"), ("margins|margin", "margins"), ("landscape|portrait|orientation", "orientation"),
    ("page size|paper size|a4", "size"), ("columns", "columns"), ("page break|blank page|new page", "page break|blank page"),
    ("comment|new comment|add comment", "new comment"), ("track changes|tracking", "track changes"),
    ("spelling|grammar|spell check|spelling and grammar", "editor|spelling and grammar"), ("word count|count words", "word count"),
    ("footnote", "insert footnote"), ("contents|table of contents|index page", "table of contents"),
    ("replace|find and replace", "replace"), ("file|file menu", "file tab|file"),
]
WORD_TABS = {
    "Insert": "table|header|footer|page number|page break|blank page|pictures|shapes|link|symbol|equation|text box|cover page",
    "Layout": "margins|orientation|size|columns|breaks", "Design": "watermark|page color|page borders",
    "References": "table of contents|insert footnote|insert citation|insert caption",
    "Review": "new comment|track changes|word count|spelling and grammar|editor|accept|reject|translate",
    "View": "read mode|print layout|ruler|gridlines|navigation pane|zoom",
    "Home": "font|font size|bold|bullets|numbering|line and paragraph spacing|format painter|font color|replace",
}
EXCEL: G = [
    ("sum|total|add up|auto sum", "autosum|sum"), ("merge|merge cells|join cells", "merge and center"), ("wrap|wrap text", "wrap text"),
    ("filter|sort|sort and filter", "sort and filter|filter|sort"), ("color rule|conditional formatting", "conditional formatting"),
    ("border|borders", "borders|bottom border"), ("fill color|cell color|background color", "fill color"), ("font color|text color", "font color"),
    ("rupee|currency|money format", "accounting number format"), ("percent|percentage", "percent style"), ("comma", "comma style"),
    ("chart|graph|insert chart", "recommended charts"), ("pivot|pivot table", "pivottable"), ("freeze|freeze panes|freeze top row", "freeze panes"),
    ("formula bar", "formula bar"), ("cell name|name box|go to cell", "name box"), ("insert row|insert column|insert cells", "insert cells|insert"),
    ("remove duplicates|duplicates", "remove duplicates"), ("new sheet|add sheet", "new sheet|add sheet"),
]
EXCEL_TABS = {
    "Insert": "recommended charts|pivottable|table|pictures", "Page Layout": "margins|orientation|size|print area",
    "Formulas": "insert function|name manager", "Data": "remove duplicates|text to columns|data validation|filter|sort",
    "View": "freeze panes|gridlines|zoom", "Home": "merge and center|wrap text|conditional formatting|fill color|sort and filter|autosum",
}
PPT: G = [
    ("new slide|add slide", "new slide"), ("layout|slide layout", "layout"), ("text box|add text", "text box"),
    ("start|start show|slide show|present", "from beginning|start from beginning|slide show"), ("theme|themes|design", "themes|designer"),
    ("transition", "transitions"), ("animation", "animations|add animation"), ("notes", "notes"), ("shape|shapes", "shapes"),
]
PPT_TABS = {"Insert": "text box|shapes|pictures|table|new slide", "Transitions": "fade|morph|push", "Animations": "add animation",
            "Slide Show": "from beginning|from current slide", "Design": "themes|slide size", "Home": "new slide|layout"}
WHATSAPP: G = [
    ("new chat|start chat", "new chat|create new chat"), ("message|message box|type box|type here", "type a message|type to"),
    ("attach|attachment|plus|paperclip", "attach"), ("voice message|record|mic|voice note", "voice message|record voice message"),
    ("call|voice call|audio call|phone", "voice call|audio call|start voice call"), ("video call|video", "video call|start video call"),
    ("search|search chat", "search or start a new chat|search input textbox|search"), ("menu|three dots|more", "menu|more options"),
    ("send|send it", "send"), ("document|file", "document"), ("photos|photo|video file", "photos and videos"), ("status", "status"),
]
EXPLORER: G = [
    ("new folder|make folder", "new folder|new"), ("copy", "copy"), ("paste", "paste"), ("cut", "cut"), ("rename|change name", "rename"),
    ("delete|remove|bin", "delete"), ("sort", "sort"), ("view|change view", "view"), ("search|search box", "search box|search"),
    ("up|one folder up", "up to|up"), ("address bar|path", "address bar"),
]
YOUTUBE: G = [
    ("play|play video", "play"), ("pause|stop video", "pause"), ("full screen|big screen", "full screen"), ("mute|sound off", "mute"), ("unmute|sound on", "unmute"),
    ("captions|subtitles|cc", "subtitles/closed captions|subtitles"), ("like|thumbs up", "like this video"),
    ("dislike|thumbs down", "dislike this video"), ("subscribe", "subscribe"), ("skip ad|skip|skip ads", "skip ad|skip ads|skip"),
    ("settings|quality|speed", "settings"), ("next video", "next"), ("search", "search"),
]
MEET: G = [
    ("mute|mic off|mute me", "turn off microphone|mute"), ("unmute|mic on|unmute me", "turn on microphone|unmute"),
    ("camera off|stop video|video off", "turn off camera|stop video"), ("camera on|start video|video on", "turn on camera|start video"),
    ("share|share screen|present", "present now|share screen|share"), ("leave|end call|hang up", "leave call|leave|end"),
    ("chat|messages", "chat with everyone|chat|show conversation"), ("people|participants", "people|participants"),
    ("raise hand|hand", "raise hand|raise"), ("join|join now", "join now|ask to join|join"), ("record", "record|start recording"),
]
CANVA: G = [
    ("text|add text", "text"), ("elements|shapes|stickers", "elements"), ("upload|uploads|my photo", "uploads|upload files"),
    ("templates|design", "design|templates"), ("download", "download"), ("share", "share"), ("add page|new page", "add page"),
    ("animate|animation", "animate"), ("resize", "resize"), ("position|layers", "position"),
]
VIDEO: G = [
    ("split|cut|cut clip", "split|razor|blade"), ("export|save video|render", "export"), ("import|add video|add media", "import|import media"),
    ("text|title", "text|titles"), ("audio|music|sound", "audio|music"), ("effects", "effects"), ("transitions|transition", "transitions"),
    ("captions|subtitles", "captions|auto captions"), ("filters", "filters"), ("speed", "speed"), ("crop", "crop"),
    ("delete|remove clip", "delete"), ("play|pause", "play|pause"), ("stickers", "stickers"),
]
CHAT_AI: G = [
    ("new chat", "new chat"), ("message|chat box|type box|prompt", "message chatgpt|write your prompt to claude|ask gemini|enter a prompt here|ask anything"),
    ("send|submit", "send prompt|send message|submit"), ("attach|upload|plus", "add photos and files|add files|attach files|open upload file menu"),
    ("copy|copy answer", "copy|copy response"), ("stop", "stop streaming|stop response|stop generating"),
]

# window title -> name, pairs, tabs. The first match is the app; web pages come before the browser.
APPS: list[tuple[str, str, G, dict]] = [
    ("Gmail", r"gmail|mail\.google", GMAIL, {}),
    ("YouTube", r"youtube", YOUTUBE, {}),
    ("WhatsApp", r"whatsapp", WHATSAPP, {}),
    ("Meetings", r"google meet|\bmeet -|zoom|microsoft teams", MEET, {}),
    ("Canva", r"canva", CANVA, {}),
    ("AI chat", r"chatgpt|\bclaude\b|google gemini", CHAT_AI, {}),
    ("Google Docs", r"google docs", WORD, {}),
    ("Google Sheets", r"google sheets", EXCEL, {}),
    ("Video editor", r"capcut|premiere|filmora|clipchamp|davinci|resolve", VIDEO, {}),
    ("Word", r"[-\u2013] word\b|\.docx?\b", WORD, WORD_TABS),
    ("Excel", r"[-\u2013] excel\b|\.xlsx?\b", EXCEL, EXCEL_TABS),
    ("PowerPoint", r"[-\u2013] powerpoint\b|\.pptx?\b", PPT, PPT_TABS),
    ("File Explorer", r"file explorer|this pc", EXPLORER, {}),
    ("Browser", r"google chrome|microsoft.{0,3}edge|firefox|brave", BROWSER, {}),
]

_SPELL = [("maximise", "maximize"), ("minimise", "minimize"), ("customise", "customize"), ("colour", "color"), ("centre", "center"),
          ("favourite", "favorite"), ("organise", "organize"), ("full-screen", "full screen"), ("fullscreen", "full screen"), ("&", "and")]
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_TAIL = re.compile(r"\s+(?:button|icon|option|sign|symbol|window|field|box|tab|menu item)$")


def plain(name: str) -> str:
    """One spelling for all: 'Discard draft (Ctrl-Shift-D)' -> 'discard draft', 'Maximise' -> 'maximize'."""
    s = _INVISIBLE.sub("", str(name or "")).casefold()
    for a, b in _SPELL:
        s = s.replace(a, b)
    s = re.sub(r"\s*\((?:[^()]*)\)\s*$", "", s)
    return " ".join(s.replace("\u2026", " ").replace("...", " ").split()).strip(" .:")


def _said(target: str) -> list[str]:
    s = re.sub(r"^(?:the|a|an|this|that|my|on|click)\s+", "", plain(target))
    out = [s]
    while (t := _TAIL.sub("", out[-1])) != out[-1]:
        out.append(t)
    return out


def app_of(title: str) -> tuple[str, G, dict]:
    for name, pat, pairs, tabs in APPS:
        if re.search(pat, title or "", re.I):
            return name, pairs, tabs
    tail = re.split(r"\s[-\u2013\u2014|]\s", title or "")[-1].strip()[:40]
    return tail or "app", [], {}


_CLICKS = {"AXButton", "AXMenuButton", "AXLink", "AXTab", "AXMenuItem", "AXCheckBox", "AXRadioButton", "AXTextField",
           "AXTextArea", "AXComboBox", "AXCell"}


def _on_screen(name: str, cands: list[dict], low: bool) -> dict | None:
    """The one control with this name. Exact first, then a name that starts with it ('To' / 'To recipients')."""
    named = [(plain(c.get("title") or c.get("label") or c.get("placeholder") or ""), c) for c in cands if c.get("role") in _CLICKS]
    for hits in ([c for n, c in named if n == name], [c for n, c in named if n.startswith(name + " ") and len(n) < len(name) + 40]):
        spots = {(c["x"] + c["w"] // 2, c["y"] + c["h"] // 2) for c in hits}
        if len(spots) == 1:
            return hits[0]
        if spots:
            return max(hits, key=lambda c: c["y"]) if low else None
    return None


def match(target: str, cands: list[dict], title: str) -> dict | None:
    """The control the user means, by its real name on this screen, or None."""
    app, pairs, _tabs = app_of(title)
    words = _said(target)
    known = _load().get(app, {})
    for w in words:
        real = known.get(w, {}).get("real")
        if real and known[w].get("n", 0) >= 2:
            c = _on_screen(real, cands, False)
            if c is not None:
                return c
    groups = [pairs, BROWSER if app in ("Gmail", "YouTube", "Canva", "AI chat", "Google Docs", "Google Sheets") else [], ANY]
    for group in groups:
        for w in words:
            for said, real in group:
                if w in said.split("|"):
                    for name in real.split("|"):
                        # Gmail's mail window lies in front, at the bottom; Chrome's own buttons are at the top.
                        c = _on_screen(name, cands, app == "Gmail" and name in ("maximize", "minimize", "full screen"))
                        if c is not None:
                            return c
    return _on_screen(words[0], cands, False) if len(words[0]) > 3 else None


def tab_hint(target: str, title: str) -> str:
    """Office: the button is on another ribbon tab."""
    _app, pairs, tabs = app_of(title)
    words = set(_said(target))
    for said, real in pairs:
        if words & set(said.split("|")):
            words |= set(real.split("|"))
    for tab, names in tabs.items():
        if words & set(names.split("|")):
            return f'It is on the {tab} tab: click @"{tab}" first, then click it.'
    return ""


# ------------------------------------------------------------------ learning
_lock = threading.Lock()
_mem: dict | None = None
_NEVER = re.compile(r"send|delete|discard|remove|pay|buy|order|submit|confirm|close|restore|minimize|maximize|block|report|sign|log ?out|[@\d]", re.I)


def _load() -> dict:
    global _mem
    if _mem is None:
        try:
            data = json.loads(FILE.read_text(encoding="utf-8"))
            _mem = data if isinstance(data, dict) else {}
        except Exception:
            _mem = {}
    return _mem


def learn(said: str, control: dict, title: str) -> bool:
    """The user's word failed, then this control worked for the same request. Used after it happened twice.
    Only short button names are kept, on this computer; nothing that sends, deletes, pays or closes."""
    real = plain(control.get("title") or "")
    word = _said(said)[-1]
    if (control.get("role") not in ("AXButton", "AXMenuButton", "AXTab", "AXMenuItem") or not 2 < len(real) <= 40
            or not 2 < len(word) <= 40 or word == real or _NEVER.search(real) or _NEVER.search(word)):
        return False
    app = app_of(title)[0]
    with _lock:
        book = _load().setdefault(app, {})
        old = book.get(word)
        if old and old.get("real") == real:
            old["n"] = int(old.get("n", 0)) + 1
        else:
            book[word] = {"real": real, "n": 1}
        while len(book) > 200:
            book.pop(next(iter(book)))
        try:
            tmp = FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(_mem, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(FILE)
        except Exception as exc:
            flog(f"LIVE names not saved: {type(exc).__name__}")
    flog(f"LIVE learned {app}: {word!r} -> {real!r} ({book[word]['n']}x)")
    return True
