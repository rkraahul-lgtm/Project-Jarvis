"""Dictation (1.0.55): the user's own words go into the document, word for word. No AI rewrites them."""
from __future__ import annotations

import re

STOP = re.compile(r"[\s,]*\b(?:stop|end|finish|close)\s+(?:the\s+)?dictation\b.*$", re.I | re.S)
UNDO = re.compile(r"^[\s,.]*(?:scratch that|delete that|undo that|remove that)[\s,.!]*$", re.I)
_BREAKS = [(r"new paragraph|next paragraph", "\n\n"), (r"new line|next line", "\n")]
_MARKS = [("full stop", "."), ("comma", ","), ("question mark", "?"), ("exclamation mark", "!"), ("semi ?colon", ";"), ("colon", ":")]
_PAIRS = [("open bracket", "("), ("close bracket", ")"), ("open quotes?|open inverted commas?", "\u201c"), ("close quotes?|close inverted commas?", "\u201d")]


def clean(text: str) -> str:
    """'the petitioner comma new line prays' -> 'the petitioner,\\nprays'"""
    s = " ".join(text.split())
    for words, mark in _MARKS:
        s = re.sub(rf"[\s,.;:?!]*\b(?:{words})\b[\s,.;:?!]*", mark + " ", s, flags=re.I)
    for words, mark in _PAIRS:
        opening = mark in "(\u201c"
        s = re.sub(rf"\s*,?\s*\b(?:{words})\b\s*,?\s*", (" " + mark) if opening else (mark + " "), s, flags=re.I)
    for words, br in _BREAKS:
        s = re.sub(rf"[\s,]*\b(?:{words})\b[\s,.]*", br, s, flags=re.I)
    return re.sub(r"[ \t]+", " ", s).strip(" ")


def join(before: str, text: str) -> str:
    """A space between two pieces, except after a new line or before a mark."""
    if not before or not text or before[-1] in "\n(\u201c" or text[0] in "\n.,;:?!)\u201d":
        return text
    return " " + text
