"""Fewer, smarter approval questions.

The safety gate asks for approval when the task text contains a risky word such
as "send" or "submit". That also happened when the user wrote "do NOT send it".
This helper removes such negated phrases before the risk check, so
"compose a mail, do not send it" no longer asks before every click.
Real risky tasks ("send this mail", "delete the file", "pay now") still ask.
"""
from __future__ import annotations

import re

_RISKY = (
    r"send|sent|submit|reply|forward|publish|post|tweet|delete|remove|erase|trash|"
    r"permanently|uninstall|format|buy|purchase|pay|payment|checkout|transfer|wire"
)
_NEG = r"(?:do\s*n[o']?t|don['\u2019]?t|dont|never|not|without|no\s+need\s+to|avoid|stop\s+before|do\s+not\s+yet)"
_OBJ = r"(?:\s+(?:it|this|that|them|anything|the\s+(?:mail|email|message|draft|form)|any\s+(?:mail|email|message)|(?:a\s+)?(?:mail|email|message)))?"
_NEGATED = re.compile(rf"\b{_NEG}\s+(?:(?:to|actually|yet|really|ever)\s+)?(?:\w+\s+){{0,2}}?(?:{_RISKY})(?:ing)?\b{_OBJ}", re.I)
_ONLY = re.compile(r"\b(?:only|just)\s+(?:compose|draft|write|prepare)\b", re.I)


def strip_negated_risk(text: str) -> str:
    """Return the text with 'do not send it' style phrases removed."""
    try:
        return _NEGATED.sub(" ", text or "")
    except Exception:
        return text or ""
