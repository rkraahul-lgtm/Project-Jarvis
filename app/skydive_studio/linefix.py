"""1.0.46: repair small mistakes in the AI's command lines before they are refused.

Idea from Opensky and iCode Dive (they ask the AI for a fixed form, so a line can
never be half written). Here the AI still writes command lines, so we repair the
two mistakes seen in the logs instead of throwing the line away:

* a say / answer / type line whose closing quote is missing
  (log 21 Dec 14:17: 'say "I couldn\\'t confirm ... Please' was refused)
* "click #57 left" - a numbered control written with click; it becomes "press #57"
"""
from __future__ import annotations

import re

_installed = False


def repair(line: str) -> str | None:
    """A repaired copy of a refused line, or None when there is nothing to fix."""
    s = (line or "").rstrip()
    m = re.match(r"^(\s*(?:[-*>]+\s*)?)(say|answer|type|ask)\s*:?\s*([\"'])(.*)$", s, re.I)
    if m:
        body = m.group(4).rstrip("\\").rstrip()
        q = m.group(3)
        if body.endswith(q):
            return None
        body = body.replace("\\'", "'").replace('\\"', '"')
        body = body.replace(q, "'" if q == '"' else '"')
        return f'{m.group(1)}{m.group(2)} {q}{body}{q}'
    m = re.match(r"^(\s*)(?:click|double|tap)\s+#(\d+)\b.*$", s, re.I)
    if m:
        return f"{m.group(1)}press #{m.group(2)}"
    return None


def install() -> None:
    """Wrap openskydive.commands.parse_line once. LineParser looks the function
    up at call time, so every line the AI writes passes through here."""
    global _installed
    if _installed:
        return
    from openskydive import commands as C

    original = C.parse_line

    def parse_line(line, *args, **kwargs):
        p = original(line, *args, **kwargs)
        if isinstance(p, C.Rejected):
            fixed = repair(line)
            if fixed and fixed != line:
                q = original(fixed, *args, **kwargs)
                if isinstance(q, C.Command):
                    try:
                        from .config import flog
                        flog(f"LINEFIX {line[:80]!r} -> {fixed[:80]!r}")
                    except Exception:
                        pass
                    return q
        return p

    parse_line.__wrapped__ = original  # type: ignore[attr-defined]
    C.parse_line = parse_line
    _installed = True
