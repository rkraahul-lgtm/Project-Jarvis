"""Jarvis 1.0.44 action policy.

Three answers: "allow" (do it), "confirm" (show one card: Approve / Deny, also
by voice), "deny" (never). 1.0.43 used "deny" for almost everything, so the AI
retried the same blocked step again and again and the task got stuck (log
21 Dec 14:17). 1.0.44 asks with a card instead of blocking, and allows normal
work (typing what you said, Enter in a search box, OK / Continue buttons).

1.0.45: No card for typing. No card when you said the action yourself
("send it", "delete this"). Cards appear only for: payments, and Send /
Delete / Submit that you did NOT ask for. Say "approve" (or yes / haan / ok) to approve a card.
"""
from __future__ import annotations

import re

_SEND = re.compile(r"\b(send|sending|post|publish|tweet)\b", re.I)
_DELETE = re.compile(r"\b(delete|erase|discard|trash|remove|uninstall|wipe|don'?t save|clear (?:all|history|data)|"
                     r"empty (?:trash|bin|recycle bin)|reset (?:all|everything|settings|this pc)|format (?:disk|drive))\b", re.I)
_PAY = re.compile(r"\b(pay|payment|purchase|buy|buy now|checkout|check out|place order|place your order|order now|"
                  r"subscribe|donate|transfer|withdraw|book now|reserve)\b", re.I)
_SUBMIT = re.compile(r"\b(submit|confirm)\b", re.I)
_SAID_SEND = re.compile(r"\b(send|bhej|bhejo)\b|भेज", re.I)
_SAID_DELETE = re.compile(r"\b(delete|remove|erase|discard|trash|hata|hatao|mita|mitao)\b|हटा|मिटा", re.I)
_SAID_SUBMIT = re.compile(r"\b(submit|confirm|approve)\b", re.I)
_NEGATED_SEND = re.compile(r"\b(?:don't|dont|do not|never|not|no|mat)\b.{0,30}\bsend\b", re.I)
# The user asked the AI to write the words itself.
_COMPOSE = re.compile(
    r"\b(write|draft|compose|reply|answer|summari[sz]e|translate|rewrite|fill|likh|likho)\b|लिख", re.I)
# Chat apps where a plain Enter sends the message.
_CHAT_APP = re.compile(r"\b(whatsapp|telegram|teams|slack|chat|message|messenger|signal|discord|sms)\b", re.I)

_SPOKEN = [
    (r"\s*\b(?:at the rate(?: of)?|at sign|at)\b\s*", "@"),
    (r"\s*\b(?:dot|full stop|point)\b\s*", "."),
    (r"\s*\b(?:underscore)\b\s*", "_"),
    (r"\s*\b(?:dash|hyphen)\b\s*", "-"),
]
_NUMBERS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
            "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def _norm(text: str) -> str:
    """Lower case, letters and digits only."""
    return re.sub(r"[^0-9a-z\u0900-\u097f]+", "", (text or "").lower())


def _spoken_forms(text: str) -> list[str]:
    """The request as said, plus a version with spoken symbols turned into
    real ones ("name at example dot com" -> "name@example.com")."""
    t = (text or "").lower()
    s = t
    for pat, rep in _SPOKEN:
        s = re.sub(pat, rep, s, flags=re.I)
    s = re.sub(r"\b(double|triple)\s+([a-z0-9])\b",
               lambda m: m.group(2) * (2 if m.group(1) == "double" else 3), s)
    s = re.sub(r"\b(" + "|".join(_NUMBERS) + r")\b", lambda m: _NUMBERS[m.group(1)], s)
    return [t, s]


def exact_text_allowed(proposed: str, utterances: tuple[str, ...]) -> bool:
    """True when the proposed text is made of the words the user said.
    Capital letters, spaces and punctuation are ignored; spoken emails
    ("at", "dot") count."""
    p = _norm(proposed)
    if not p:
        return False
    has_sym = bool(set(proposed or "") & set("@._-"))
    for text in utterances:
        for form in _spoken_forms(text):
            if p in _norm(form):
                if not has_sym or "@" not in proposed or "@" in form:
                    return True
            if has_sym:
                pk = re.sub(r"[^0-9a-z@._\-]+", "", proposed.lower())
                fk = re.sub(r"[^0-9a-z@._\-]+", "", form)
                if pk and pk in fk:
                    return True
    return False


_SITE = re.compile(r"^(?:https?://)?(?:www\.)?([a-z0-9-]+)\.[a-z]{2,}(?:\.[a-z]{2,})?(?:/\S*)?$", re.I)


def text_decision(proposed: str, request: str) -> tuple[str, str]:
    # 1.0.45: typing never needs a card. Log 21 Dec 14:57-15:00: cards came
    # for "you" -> "I" and for retyping text already in the document. Typing
    # cannot send anything by itself; Send / Delete / payments keep their checks.
    return "allow", ""
    if exact_text_allowed(proposed, (request,)):  # noqa: kept for reference
        return "allow", ""
    m = _SITE.match((proposed or "").strip())
    if m and _norm(m.group(1)) and _norm(m.group(1)) in _norm(request):
        return "allow", ""  # "open Gmail" -> gmail.com
    if _COMPOSE.search(request or ""):
        return "allow", ""
    shown = (proposed or "").replace("\n", " / ")[:120]
    return "confirm", f'You did not say these words. Type "{shown}"?'


_EVERY_VERBS = {"click", "double", "el_press", "type", "el_type", "press", "drag", "hold", "scroll", "el_focus"}


def action_decision(verb: str, args: dict, target: str, request: str, every_step: bool = False) -> tuple[str, str]:
    """Return allow, confirm, or deny for one AI action.
    every_step: the "Confirm every action" setting (1.0.46, idea from Opensky's
    "ask less / approve every step" choice)."""
    request = request or ""
    if every_step and verb in _EVERY_VERBS:
        if verb in ("click", "double", "el_press") and _NEGATED_SEND.search(request) and _SEND.search(target or ""):
            return "deny", "You said not to send."
        return "confirm", "You asked to approve every step (Settings)."
    if verb in ("type", "el_type"):
        return text_decision(str(args.get("text") or ""), request)
    if verb == "press":
        keys = {str(k).lower() for k in args.get("keys", [])}
        ctrl = bool(keys & {"control", "ctrl", "cmd"})
        if keys & {"return", "enter"}:
            if ctrl:  # Ctrl+Enter sends mail in Gmail and Outlook
                return ("allow", "") if _SAID_SEND.search(request) else ("confirm", "Send (Ctrl+Enter)")
            if _CHAT_APP.search(request) and not _SAID_SEND.search(request):
                return "confirm", "Enter may send this message"
            return "allow", ""
        if "forwarddelete" in keys and "shift" in keys:
            return ("allow", "") if _SAID_DELETE.search(request) else ("confirm", "Delete permanently (Shift+Delete)")
        if keys >= {"alt", "f4"}:
            return "confirm", "Close the window (Alt+F4)"
        return "allow", ""
    if verb not in ("click", "double", "el_press"):
        return "allow", ""
    t = target or ""
    if _SEND.search(t):
        if _NEGATED_SEND.search(request):
            return "deny", "You said not to send."
        if _SAID_SEND.search(request):
            return "allow", ""  # 1.0.44: you said "send" -> it sends, no card
        return "confirm", "Send? (you did not say send)"
    if _DELETE.search(t):
        if _SAID_DELETE.search(request):
            return "allow", ""  # you said "delete" -> it deletes, no card
        return "confirm", "Delete? (you did not say delete)"
    if _PAY.search(t):
        return "confirm", "Payment"  # money: always one card (say "approve")
    if _SUBMIT.search(t):
        if _SAID_SUBMIT.search(request):
            return "allow", ""
        return "confirm", "Submit"
    return "allow", ""
