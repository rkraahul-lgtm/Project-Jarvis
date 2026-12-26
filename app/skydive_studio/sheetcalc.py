"""Excel files made by the app (1.0.58). The formulas are written here, worked out here once, and only then saved.

So a wrong formula, a balance that does not match or a division by zero is found before the user sees the file.
Excel works everything out again when it opens the file.
"""
from __future__ import annotations

import math
import re
from pathlib import Path


class SheetError(RuntimeError):
    pass


class NotKnown(SheetError):
    """A function that this small calculator does not know. Excel still knows it."""


class CellError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def col_name(n: int) -> str:  # 0 -> A
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def spot(a1: str) -> tuple[int, int]:  # "B5" -> (4, 1)
    m = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})", a1)
    if not m:
        raise SheetError(f"{a1!r} is not a cell")
    c = 0
    for ch in m[1].upper():
        c = c * 26 + ord(ch) - 64
    return int(m[2]) - 1, c - 1


_TOK = re.compile(r"""\s*(?:
    (?P<str>"(?:[^"]|"")*")
  | (?P<ref>(?:(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_]*)!)?\$?[A-Za-z]{1,3}\$?\d{1,7}(?::\$?[A-Za-z]{1,3}\$?\d{1,7})?(?![A-Za-z0-9_(]))
  | (?P<num>\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
  | (?P<op><>|<=|>=|[-+*/^&=<>(),%])
)""", re.X)


def _tokens(s: str) -> list[tuple[str, str]]:
    out, i, s = [], 0, s.strip()
    while i < len(s):
        m = _TOK.match(s, i)
        if not m or m.end() == i:
            raise NotKnown(f"I cannot check this part of the formula: {s[i:i + 20]!r}")
        out.append((m.lastgroup, m.group(m.lastgroup)))
        i = m.end()
    return out


class _Range(list):
    """Rows of values."""

    def flat(self):
        return [v for r in self for v in r]


def _num(v) -> float:
    if isinstance(v, _Range):
        f = v.flat()
        if len(f) != 1:
            raise CellError("#VALUE!")
        v = f[0]
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v))
    except ValueError:
        raise CellError("#VALUE!") from None


def _nums(args) -> list[float]:
    out = []
    for a in args:
        if isinstance(a, _Range):
            for v in a.flat():
                if isinstance(v, CellError):
                    raise v
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out.append(v)
        else:
            out.append(_num(a))
    return out


def _wants(cond):
    """The test of SUMIF / COUNTIF."""
    m = re.match(r"^(<>|<=|>=|=|<|>)(.*)$", str(cond)) if isinstance(cond, str) else None
    op, want = (m[1], m[2]) if m else ("=", cond)
    try:
        want = float(want)
    except (TypeError, ValueError):
        want = str(want or "").casefold()

    def ok(v) -> bool:
        if isinstance(want, float):
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                return op == "<>"
            x = v
        else:
            x = str("" if v is None else v).casefold()
        return {"=": x == want, "<>": x != want, "<": x < want, ">": x > want, "<=": x <= want, ">=": x >= want}[op]
    return ok


def _round(x: float, n: float, how: str) -> float:
    f = 10 ** int(n)
    y = abs(x) * f
    r = {"n": math.floor(y + 0.5 + 1e-9), "u": math.ceil(y - 1e-9), "d": math.floor(y + 1e-9)}[how]
    return math.copysign(r / f, x) if r else 0.0


def _ifs(rng, conds) -> list[bool]:
    keep = [True] * len(rng)
    for r, c in zip(conds[::2], conds[1::2]):
        t = _wants(c)
        keep = [k and t(v) for k, v in zip(keep, r.flat())]
    return keep


def _call(name: str, a: list):
    if name == "SUM":
        return sum(_nums(a))
    if name in ("MIN", "MAX"):
        n = _nums(a)
        return (min if name == "MIN" else max)(n) if n else 0
    if name == "AVERAGE":
        n = _nums(a)
        if not n:
            raise CellError("#DIV/0!")
        return sum(n) / len(n)
    if name == "COUNT":
        return len(_nums(a))
    if name == "COUNTA":
        return sum(1 for x in a for v in (x.flat() if isinstance(x, _Range) else [x]) if v not in (None, ""))
    if name == "ABS":
        return abs(_num(a[0]))
    if name == "INT":
        return math.floor(_num(a[0]) + 1e-9)
    if name in ("ROUND", "ROUNDUP", "ROUNDDOWN"):
        return _round(_num(a[0]), _num(a[1]) if len(a) > 1 else 0, {"ROUND": "n", "ROUNDUP": "u", "ROUNDDOWN": "d"}[name])
    if name == "SQRT":
        x = _num(a[0])
        if x < 0:
            raise CellError("#NUM!")
        return math.sqrt(x)
    if name == "ISNUMBER":
        v = a[0].flat()[0] if isinstance(a[0], _Range) else a[0]
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if name == "AND":
        return all(bool(_num(x)) for x in a)
    if name == "OR":
        return any(bool(_num(x)) for x in a)
    if name == "NOT":
        return not _num(a[0])
    if name == "COUNTIF":
        t = _wants(a[1])
        return sum(1 for v in a[0].flat() if t(v))
    if name == "SUMIF":
        t, src = _wants(a[1]), (a[2] if len(a) > 2 else a[0]).flat()
        return sum(_num(s) for v, s in zip(a[0].flat(), src) if t(v) and isinstance(s, (int, float)))
    if name == "COUNTIFS":
        return sum(_ifs(a[0].flat(), a))
    if name == "SUMIFS":
        src = a[0].flat()
        return sum(_num(s) for s, k in zip(src, _ifs(src, a[1:])) if k and isinstance(s, (int, float)))
    if name == "SUMPRODUCT":
        cols, total = [x.flat() for x in a], 0.0
        for row in zip(*cols):
            p = 1.0
            for v in row:
                p *= v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
            total += p
        return total
    if name == "RANK":
        x, n = _num(a[0]), _nums([a[1]])
        up = len(a) > 2 and _num(a[2])
        return 1 + sum(1 for v in n if (v < x if up else v > x))
    if name == "NPV":
        r = _num(a[0])
        return sum(v / (1 + r) ** (i + 1) for i, v in enumerate(_nums(a[1:])))
    if name == "PMT":
        r, n, pv = (_num(x) for x in a[:3])
        return -pv / n if r == 0 else -pv * r / (1 - (1 + r) ** -n)
    raise NotKnown(f"I cannot check the function {name}")


class Book:
    """Sheets with values and formulas. put() cells, calc() them all, save() the file."""

    def __init__(self) -> None:
        self.sheets: dict[str, dict] = {}
        self._val: dict = {}
        self._busy: set = set()

    def sheet(self, name: str, widths=()) -> str:
        name = " ".join(re.sub(r"[\[\]:*?/\\'!]", " ", name).split())[:31] or "Sheet"
        base, n = name, 2
        while name.casefold() in (k.casefold() for k in self.sheets):
            name, n = f"{base[:27]} {n}", n + 1
        self.sheets[name] = {"cells": {}, "widths": list(widths), "freeze": None}
        return name

    def put(self, sheet: str, at, value, style: str = "text") -> None:
        self.sheets[sheet]["cells"][spot(at) if isinstance(at, str) else at] = (value, style)

    def row(self, sheet: str, r: int, values, style="text", c: int = 0) -> None:  # r: 1 = first row
        for i, v in enumerate(values):
            if v is not None:
                self.put(sheet, (r - 1, c + i), v, style[i] if isinstance(style, (list, tuple)) else style)

    # -- working out
    def value(self, sheet: str, at):
        key = (sheet, spot(at) if isinstance(at, str) else at)
        if key in self._val:
            v = self._val[key]
            if isinstance(v, (CellError, NotKnown)):
                raise v
            return v
        raw = self.sheets[sheet]["cells"].get(key[1], (None, ""))[0]
        if not (isinstance(raw, str) and raw.startswith("=")):
            self._val[key] = raw
            return raw
        if key in self._busy:
            raise SheetError(f"The formula in {sheet} {col_name(key[1][1])}{key[1][0] + 1} points to itself")
        self._busy.add(key)
        try:
            v = _Eval(self, sheet, _tokens(raw[1:])).run()
            if isinstance(v, _Range):
                f = v.flat()
                if len(f) != 1:
                    raise NotKnown("This formula gives many cells")
                v = f[0]
            v = 0 if v is None else v
        except (CellError, NotKnown) as exc:
            self._val[key] = exc
            raise
        except ZeroDivisionError:
            self._val[key] = e = CellError("#DIV/0!")
            raise e from None
        except OverflowError:
            self._val[key] = e = CellError("#NUM!")
            raise e from None
        except RecursionError:
            raise SheetError("The formulas are too long to check") from None
        finally:
            self._busy.discard(key)
        self._val[key] = v
        return v

    def calc(self) -> dict:
        """Work out every formula. {'errors': [(place, code)], 'unchecked': n, 'formulas': n}"""
        self._val.clear()
        errors, unchecked, n = [], 0, 0
        for s, d in self.sheets.items():
            for at, (raw, _st) in d["cells"].items():
                if isinstance(raw, str) and raw.startswith("="):
                    n += 1
                    try:
                        self.value(s, at)
                    except CellError as exc:
                        errors.append((f"{s} {col_name(at[1])}{at[0] + 1}", exc.code))
                    except NotKnown:
                        unchecked += 1
        return {"errors": errors, "unchecked": unchecked, "formulas": n}

    def save(self, path: Path) -> None:
        import xlsxwriter

        info = self.calc()
        if info["errors"]:
            place, code = info["errors"][0]
            raise SheetError(f"A formula is wrong: {place} shows {code}. The file was not made.")
        wb = xlsxwriter.Workbook(str(path), {"strings_to_formulas": False, "strings_to_urls": False, "strings_to_numbers": False})
        f = {k: wb.add_format({"font_name": "Times New Roman", "font_size": 11, "valign": "top", **v}) for k, v in STYLES.items()}
        for name, d in self.sheets.items():
            ws = wb.add_worksheet(name)
            for i, w in enumerate(d["widths"]):
                ws.set_column(i, i, w)
            for (r, c), (v, st) in d["cells"].items():
                fmt = f.get(st, f["text"])
                if isinstance(v, str) and v.startswith("="):
                    got = self._val.get((name, (r, c)))
                    ws.write_formula(r, c, v, fmt, 0 if isinstance(got, Exception) or got is None else got)
                elif isinstance(v, bool):
                    ws.write_boolean(r, c, v, fmt)
                elif isinstance(v, (int, float)):
                    ws.write_number(r, c, v, fmt)
                elif v is not None:
                    ws.write_string(r, c, str(v)[:32000], fmt)
            if d["freeze"]:
                ws.freeze_panes(*d["freeze"])
            if sum(d["widths"]) > 105:
                ws.set_landscape()
                ws.fit_to_pages(1, 0)
            else:
                ws.fit_to_pages(1, 1 if len(d["cells"]) < 400 else 0)
        wb.close()


_MONEY = "#,##0.00;[Red]-#,##0.00;0.00"
_WHOLE = "#,##0;[Red]-#,##0;0"
STYLES = {
    "text": {"text_wrap": True}, "title": {"bold": True, "font_size": 14}, "bold": {"bold": True, "text_wrap": True},
    "head": {"bold": True, "bg_color": "#1F3864", "font_color": "#FFFFFF", "text_wrap": True, "border": 1},
    "part": {"bold": True, "bg_color": "#D9E2F3"},
    "num": {"num_format": "#,##0.##"}, "money": {"num_format": _WHOLE}, "money2": {"num_format": _MONEY},
    "total": {"num_format": _WHOLE, "bold": True, "top": 1}, "total2": {"num_format": _MONEY, "bold": True, "top": 1},
    "pct": {"num_format": "0.0%"}, "pctb": {"num_format": "0.0%", "bold": True},
    "in": {"num_format": "#,##0.##", "font_color": "#0000FF", "bg_color": "#FFF8DC"},
    "inpct": {"num_format": "0.0#%", "font_color": "#0000FF", "bg_color": "#FFF8DC"},
    "note": {"italic": True, "font_color": "#7F7F7F", "text_wrap": True},
    "good": {"bold": True, "font_color": "#00702E"}, "bad": {"bold": True, "font_color": "#C00000", "text_wrap": True},
}


class _Eval:
    def __init__(self, book: Book, sheet: str, toks) -> None:
        self.b, self.s, self.t, self.i = book, sheet, toks, 0

    def run(self):
        node = self.cmp()
        if self.i != len(self.t):
            raise NotKnown("I cannot check this formula")
        return self.ev(node)

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else ("end", "")

    def take(self, *ops):
        k, v = self.peek()
        if k == "op" and v in ops:
            self.i += 1
            return v
        return None

    def _left(self, below, *ops):
        n = below()
        while True:
            op = self.take(*ops)
            if not op:
                return n
            n = (op, n, below())

    def cmp(self):
        return self._left(self.cat, "=", "<>", "<=", ">=", "<", ">")

    def cat(self):
        return self._left(self.add, "&")

    def add(self):
        return self._left(self.mul, "+", "-")

    def mul(self):
        return self._left(self.pow, "*", "/")

    def pow(self):
        return self._left(self.unary, "^")

    def unary(self):
        if self.take("-"):
            return ("neg", self.unary())
        if self.take("+"):
            return self.unary()
        n = self.atom()
        while self.take("%"):
            n = ("/", n, ("v", 100))
        return n

    def atom(self):
        k, v = self.peek()
        self.i += 1
        if k == "num":
            return ("v", float(v) if "." in v or "e" in v.lower() else int(v))
        if k == "str":
            return ("v", v[1:-1].replace('""', '"'))
        if k == "ref":
            return ("ref", v)
        if k == "name":
            u = v.upper()
            if u in ("TRUE", "FALSE") and self.peek() != ("op", "("):
                return ("v", u == "TRUE")
            if not self.take("("):
                raise NotKnown(f"I do not know the name {v}")
            args = []
            if not self.take(")"):
                while True:
                    args.append(self.cmp())
                    if self.take(")"):
                        break
                    if not self.take(","):
                        raise NotKnown("I cannot check this formula")
            return ("fn", u, args)
        if (k, v) == ("op", "("):
            n = self.cmp()
            if not self.take(")"):
                raise NotKnown("The brackets do not match")
            return n
        raise NotKnown("I cannot check this formula")

    def ev(self, n):
        k = n[0]
        if k == "v":
            return n[1]
        if k == "neg":
            return -_num(self.ev(n[1]))
        if k == "ref":
            sh, _, a = n[1].rpartition("!")
            sh = sh.strip("'").replace("''", "'") or self.s
            sh = next((x for x in self.b.sheets if x.casefold() == sh.casefold()), None)
            if sh is None:
                raise CellError("#REF!")
            if ":" not in a:
                return self.b.value(sh, a)
            (r1, c1), (r2, c2) = (spot(x) for x in a.split(":"))
            r1, r2, c1, c2 = min(r1, r2), max(r1, r2), min(c1, c2), max(c1, c2)
            if (r2 - r1 + 1) * (c2 - c1 + 1) > 60000:
                raise NotKnown("The range is too big to check")
            return _Range([self.b.value(sh, (r, c)) for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1))
        if k == "fn":
            name, args = n[1], n[2]
            if name == "IF":
                if _num(self.ev(args[0])):
                    return self.ev(args[1])
                return self.ev(args[2]) if len(args) > 2 else False
            if name == "IFERROR":
                try:
                    return self.ev(args[0])
                except (CellError, ZeroDivisionError):
                    return self.ev(args[1])
            try:
                return _call(name, [self.ev(a) for a in args])
            except (IndexError, AttributeError):
                raise CellError("#VALUE!") from None
        a, b = self.ev(n[1]), self.ev(n[2])
        a, b = (x.flat()[0] if isinstance(x, _Range) and len(x.flat()) == 1 else x for x in (a, b))
        if k == "&":
            return "".join("" if x is None else str(int(x)) if isinstance(x, float) and x == int(x) else str(x) for x in (a, b))
        if k in ("=", "<>", "<", ">", "<=", ">="):
            if isinstance(a, str) or isinstance(b, str):
                if type(a) is not type(b) and a is not None and b is not None:
                    return k == "<>"
                a, b = str(a or "").casefold(), str(b or "").casefold()
            else:
                a, b = _num(a), _num(b)
            return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[k]
        a, b = _num(a), _num(b)
        if k == "+":
            return a + b
        if k == "-":
            return a - b
        if k == "*":
            return a * b
        if k == "/":
            return a / b
        r = a ** b
        if isinstance(r, complex):
            raise CellError("#NUM!")
        return r
