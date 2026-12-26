"""Word, Excel and PowerPoint by their own commands (1.0.56), not by clicking on the ribbon.

Every function reads the result back and says plainly what changed. An OfficeAppError is a sentence
the user can understand.
"""
from __future__ import annotations

import re
import sys
from typing import Any

PROG = {"word": "Word.Application", "excel": "Excel.Application", "powerpoint": "PowerPoint.Application"}
EXE = {"winword.exe": "word", "excel.exe": "excel", "powerpnt.exe": "powerpoint"}
_last_sheet: dict[str, Any] = {}  # what the cells held before our last change, for undo


class OfficeAppError(RuntimeError):
    pass


class Busy(OfficeAppError):
    """Excel is in the middle of typing in a cell, or a box is open."""


def _get(kind: str):
    import win32com.client  # type: ignore

    try:
        return win32com.client.GetActiveObject(PROG[kind])
    except Exception as exc:
        raise OfficeAppError(f"{kind.title()} is not open, or it did not answer") from exc


def call(kind: str, fn, *args, **kw):
    """Run fn(app, ...) in this thread with COM ready. Turns COM errors into plain words."""
    if sys.platform != "win32":
        raise OfficeAppError("Microsoft Office control works on Windows only")
    import pythoncom  # type: ignore

    pythoncom.CoInitialize()
    try:
        return fn(_get(kind), *args, **kw)
    except OfficeAppError:
        raise
    except Exception as exc:
        # While a cell is being typed in, Excel answers every question with "no such name" (log 23 Dec 14:44:52).
        if isinstance(exc, AttributeError):
            raise Busy(f"{kind.title()} is busy (a cell is being typed in, or a box is open)") from exc
        code = getattr(exc, "hresult", None) or (exc.args[0] if exc.args and isinstance(exc.args[0], int) else None)
        if code in (-2147418111, -2146777998, -2147417846):  # call rejected / Excel is in edit mode / busy
            raise Busy(f"{kind.title()} is busy (a cell is being typed in, or a box is open)") from exc
        info = getattr(exc, "excepinfo", None)
        why = (info[2] if info and len(info) > 2 and info[2] else str(exc)) or type(exc).__name__
        raise OfficeAppError(f"{kind.title()} said: {str(why)[:160]}") from exc
    # 1.0.58: COM is not closed here. An error can still hold an Excel object, and freeing it after the close breaks memory.


# ---------------------------------------------------------------- fonts
def _font_name(app, want: str) -> str:
    want = " ".join(want.split())
    names = [str(n) for n in app.FontNames] if hasattr(app, "FontNames") else []
    if not names:
        return want
    plain = lambda s: re.sub(r"[^a-z0-9]", "", s.casefold())
    for n in names:
        if plain(n) == plain(want):
            return n
    near = [n for n in names if plain(want) and plain(n).startswith(plain(want))]
    if near:
        return min(near, key=len)
    raise OfficeAppError(f"The font {want!r} is not on this computer")


def word_font(app, name: str = "", size: float = 0, **marks) -> str:
    """The selected text, or the whole document when nothing is selected."""
    sel = app.Selection
    some = int(sel.End) > int(sel.Start)
    rng = sel.Range if some else app.ActiveDocument.Content
    if name:
        name = _font_name(app, name)
        rng.Font.Name = name
        for attr in ("NameAscii", "NameOther", "NameBi", "NameFarEast"):
            try:
                setattr(rng.Font, attr, name)
            except Exception:
                pass
    if size:
        rng.Font.Size = float(size)
    for k, on in marks.items():
        setattr(rng.Font, {"bold": "Bold", "italic": "Italic"}[k], bool(on))
    if name and str(rng.Font.Name) != name:
        raise OfficeAppError(f"Word did not take the font. It shows {rng.Font.Name or 'mixed fonts'}")
    if size and abs(float(rng.Font.Size) - float(size)) > 0.1:
        raise OfficeAppError("Word did not take the size")
    return f"{'the selected text' if some else 'the whole document'} is now {name or rng.Font.Name}, size {rng.Font.Size:g}"


def excel_font(app, name: str = "", size: float = 0) -> str:
    rng = app.Selection
    if name:
        rng.Font.Name = name
    if size:
        rng.Font.Size = float(size)
    if name and str(rng.Font.Name) != name:
        raise OfficeAppError("Excel did not take the font")
    return f"cells {rng.Address.replace('$', '')} are now {rng.Font.Name}"


# ---------------------------------------------------------------- Word: lines and closing
def _plain(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(s or "").casefold()).split())


def word_delete_line(app, words: str) -> str:
    """Delete the ONE paragraph that holds these words."""
    want = _plain(words)
    if len(want) < 2:
        raise OfficeAppError("Say some words of the line")
    doc = app.ActiveDocument
    hits = [p for p in doc.Paragraphs if want in _plain(p.Range.Text)]
    if not hits:
        raise OfficeAppError(f"No line with {words!r} was found")
    if len(hits) > 1:
        raise OfficeAppError(f"{len(hits)} lines have {words!r}. Ask the user which one")
    text = str(hits[0].Range.Text).strip()
    n = doc.Paragraphs.Count
    hits[0].Range.Delete()
    if doc.Paragraphs.Count >= n and any(want in _plain(p.Range.Text) for p in doc.Paragraphs):
        raise OfficeAppError("The line is still there")
    return f"deleted this line only: {text[:80]!r}"


def close_unsaved(app, kind: str, hwnd: int) -> str:
    """Close exactly the file shown in this window, without saving."""
    if kind == "powerpoint":
        for i in range(1, int(app.Windows.Count) + 1):
            w = app.Windows(i)
            if int(w.HWND) == int(hwnd):
                pres = w.Presentation
                name = str(pres.Name)
                pres.Saved = True
                pres.Close()
                return name
        raise OfficeAppError("That file was not found")
    for i in range(1, int(app.Windows.Count) + 1):
        w = app.Windows(i)
        if int(w.Hwnd) == int(hwnd):
            if kind == "word":
                doc = w.Document
                name = str(doc.Name)
                doc.Close(0)  # wdDoNotSaveChanges
            else:
                book = w.Parent
                name = str(book.Name)
                book.Close(False)
            return name
    raise OfficeAppError("That file was not found")


def new_file(app, kind: str) -> int:
    """A new blank file. Returns its window number."""
    app.Visible = True
    if kind == "word":
        doc = app.Documents.Add()
        return int(doc.Windows(1).Hwnd)
    if kind == "excel":
        book = app.Workbooks.Add()
        return int(book.Windows(1).Hwnd)
    pres = app.Presentations.Add()
    pres.Slides.Add(1, 1)  # title slide
    return int(pres.Windows(1).HWND)


def count_files(app, kind: str) -> int:
    return int({"word": lambda: app.Documents.Count, "excel": lambda: app.Workbooks.Count, "powerpoint": lambda: app.Presentations.Count}[kind]())


# ---------------------------------------------------------------- Excel: reading
ERRORS = {
    "#NAME?": "a function name or a text without quotes is spelled wrong", "#REF!": "it points to a cell that does not exist",
    "#DIV/0!": "it divides by zero or by an empty cell", "#VALUE!": "a text stands where a number is needed",
    "#N/A": "the value that is looked for was not found", "#NUM!": "a number is not possible here",
    "#NULL!": "two ranges do not meet", "#SPILL!": "the cells below or beside are not empty", "#CALC!": "the result is empty or not possible",
}
_REF = re.compile(r"^\$?[A-Za-z]{1,3}\$?\d{1,7}(?::\$?[A-Za-z]{1,3}\$?\d{1,7})?$")
# Never from a voice command: these can reach the internet or start programs.
_UNSAFE = re.compile(r"\b(?:WEBSERVICE|CALL|REGISTER(?:\.ID)?|EXEC|RTD|DDE)\s*\(|\|\s*'", re.I)


def _rows(v) -> list[list]:
    if not isinstance(v, tuple):
        return [[v]]
    return [list(r) if isinstance(r, tuple) else [r] for r in v]


def _addr(rng) -> str:
    return str(rng.Address).replace("$", "")


def _part(ws, row: int, col: int, rows: int, cols: int):
    """A block of cells by its address. (Offset and Resize give wrong cells when called from Python.)"""
    a = f"{_col(col)}{row}"
    return ws.Range(a if rows * cols == 1 else f"{a}:{_col(col + cols - 1)}{row + rows - 1}")


def read_sheet(app, max_rows: int = 40, max_cols: int = 14) -> str:
    """The filled part of the sheet with its cell names, so that formulas point to the right cells."""
    ws = app.ActiveSheet
    used = ws.UsedRange
    nr, nc = int(used.Rows.Count), int(used.Columns.Count)
    r0, c0 = int(used.Row), int(used.Column)
    part = _part(ws, r0, c0, min(nr, max_rows), min(nc, max_cols))
    out = [f"File {app.ActiveWorkbook.Name}, sheet {ws.Name}, filled part {_addr(used)}, cursor at {_addr(app.ActiveCell)}, selected {_addr(app.Selection)}"]
    forms = _rows(part.Formula)
    vals = _rows(part.Value)
    for i, row in enumerate(vals):
        cells = []
        for j, v in enumerate(row):
            if v is None or v == "":
                continue
            f = str(forms[i][j] or "")
            cells.append(f"{_col(c0 + j)}{r0 + i}={_show(v)}" + (f" [{f}]" if f.startswith("=") else ""))
        if cells:
            out.append(" | ".join(cells))
    if nr > max_rows or nc > max_cols:
        out.append(f"(only the first {min(nr, max_rows)} rows and {min(nc, max_cols)} columns are shown)")
    return "\n".join(out)


def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _show(v) -> str:
    if isinstance(v, float) and v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return str(v)[:60]


# ---------------------------------------------------------------- Excel: writing
def _remember(rng, *more) -> None:
    _last_sheet.clear()
    ws = rng.Worksheet
    _last_sheet.update(book=str(ws.Parent.Name), sheet=str(ws.Name), at=_addr(rng), was=rng.Formula, more=[(_addr(r), r.Formula) for r in more])


def undo(app) -> str:
    """Take back our last change. Excel's own undo does not know changes made by a program."""
    if not _last_sheet:
        raise OfficeAppError("There is no change of mine to take back")
    d = dict(_last_sheet)
    ws = app.Workbooks(d["book"]).Worksheets(d["sheet"])
    ws.Range(d["at"]).Formula = d["was"]
    for at, was in d.get("more") or ():
        ws.Range(at).Formula = was
    _last_sheet.clear()
    return f"took back the last change in {d['at']}"


def forget() -> None:
    _last_sheet.clear()


def can_undo() -> bool:
    return bool(_last_sheet)


def formula(app, at: str, text: str, overwrite: bool = False) -> str:
    """Write a formula, read the answer. at: 'C2', 'C2:C20' (it adapts to each row) or '' for the cell in use."""
    text = text.strip()
    if not text.startswith("="):
        text = "=" + text
    if _UNSAFE.search(text):
        raise OfficeAppError("I do not use formulas that can reach the internet or start programs")
    if len(text) > 8000 or text.count("(") != text.count(")"):
        raise OfficeAppError("The brackets of the formula do not match")
    at = at.replace("$", "").upper().strip()
    if at and not _REF.match(at):
        raise OfficeAppError(f"{at!r} is not a cell")
    rng = app.ActiveSheet.Range(at) if at else app.ActiveCell
    old = [f"{_show(v)}" for row in _rows(rng.Value) for v in row if v not in (None, "")]
    if old and not overwrite:
        raise OfficeAppError(f"{_addr(rng)} is not empty (it holds {', '.join(old[:3])}). Use an empty cell, or ask the user before writing over it")
    _remember(rng)
    try:
        try:
            rng.Formula2 = text
        except Exception:
            rng.Formula = text  # Excel older than 2021 has no Formula2
    except Exception as exc:
        forget()
        raise OfficeAppError("Excel does not accept this formula. Check the function name, commas and brackets") from exc
    first = rng.Cells(1, 1)
    bad = []
    for i in range(1, min(int(rng.Cells.Count), 200) + 1):
        c = rng.Cells(i)
        t = str(c.Text)
        if t in ERRORS:
            bad.append((_addr(c), t))
    if bad:
        a, t = bad[0]
        raise OfficeAppError(f"The formula is in the sheet, but {a} shows {t}: {ERRORS[t]}." + (f" {len(bad)} cells have an error." if len(bad) > 1 else "") + " Correct it (overwrite), or tell the user")
    shown = str(first.Text)
    if shown.startswith("##"):
        rng.EntireColumn.AutoFit()
        shown = str(first.Text)
    return f"{_addr(rng)} has {str(first.Formula)[:200]} and shows {shown}" + (f" in the first of {int(rng.Cells.Count)} cells" if int(rng.Cells.Count) > 1 else "")


# ---------------------------------------------------------------- 1.0.58: single cells
def where(app) -> str:
    """Where the cursor is and what is there, so that nobody has to guess."""
    c = app.ActiveCell
    v = c.Value
    f = str(c.Formula or "")
    return f"cursor at {_addr(c)}, " + ("which is empty" if v in (None, "") else f"which holds {_show(v)}" + (f" [{f[:80]}]" if f.startswith("=") else ""))


def _cells(app, at: str):
    at = (at or "").replace("$", "").upper().strip()
    if at and not _REF.match(at):
        raise OfficeAppError(f"{at!r} is not a cell")
    return app.ActiveSheet.Range(at) if at else app.ActiveCell


def _full(rng) -> list[str]:
    return [_show(v) for row in _rows(rng.Value) for v in row if v not in (None, "")]


def put(app, text: str, at: str = "", overwrite: bool = False) -> str:
    """Write one value in one cell and read it back."""
    if text.lstrip().startswith(("=", "@")) or _UNSAFE.search(text):
        raise OfficeAppError('Use the command  formula "B2" =...  for a formula')
    rng = _cells(app, at)
    if int(rng.Cells.Count) != 1:
        raise OfficeAppError("Give one cell")
    old = _full(rng)
    if old and not overwrite and old[0] != text:
        raise OfficeAppError(f"{_addr(rng)} already holds {old[0]}. Ask the user before writing over it (then add the word overwrite)")
    _remember(rng)
    rng.Value = text
    got = rng.Value
    if got in (None, ""):
        raise OfficeAppError(f"{_addr(rng)} is still empty")
    return f"{_addr(rng)} holds {_show(got)}"


def move(app, src: str, dst: str, copy: bool = False, overwrite: bool = False) -> str:
    """Move or copy cells, without the clipboard."""
    a = _cells(app, src)
    if not _full(a):
        raise OfficeAppError(f"{_addr(a)} is empty, so there is nothing to {'copy' if copy else 'move'}")
    d = _cells(app, dst.split(":")[0])
    b = _part(app.ActiveSheet, int(d.Row), int(d.Column), int(a.Rows.Count), int(a.Columns.Count))
    if _addr(a) == _addr(b):
        return f"{_addr(b)} already holds it"
    same = set(re.findall(r"[A-Z]+\d+", _addr(a))) & set(re.findall(r"[A-Z]+\d+", _addr(b)))
    if int(a.Cells.Count) > 1 and same:
        raise OfficeAppError("The two places lie over each other. Choose another place")
    old = _full(b)
    if old and not overwrite:
        raise OfficeAppError(f"{_addr(b)} already holds {', '.join(old[:3])}. Ask the user before writing over it (then add the word overwrite)")
    _remember(b, a)
    b.Formula = a.Formula
    if not copy:
        a.Formula = ""
    return f"{_addr(b)} now holds {', '.join(_full(b)[:3])}" + ("" if copy else f"; {_addr(a)} is empty")


def clear(app, at: str = "") -> str:
    rng = _cells(app, at)
    if int(rng.Cells.Count) > 2000:
        raise OfficeAppError("That is too many cells. Ask the user which part")
    old = _full(rng)
    if not old:
        return f"{_addr(rng)} is already empty"
    _remember(rng)
    rng.Formula = ""
    return f"cleared {_addr(rng)} (it held {', '.join(old[:3])})"


def table(app, max_rows: int = 3000, max_cols: int = 40) -> list[list[str]]:
    """All rows of the open sheet, for the ready office jobs."""
    ws = app.ActiveSheet
    u = ws.UsedRange
    nr, nc = int(u.Rows.Count), int(u.Columns.Count)
    if nr > max_rows or nc > max_cols:
        raise OfficeAppError(f"The sheet is too big for this job (limit {max_rows} rows, {max_cols} columns)")
    out = []
    for r in _rows(_part(ws, int(u.Row), int(u.Column), nr, nc).Value):
        out.append(["" if v is None else str(int(v)) if isinstance(v, float) and v == int(v) and abs(v) < 1e15 else v.strftime("%d %b %Y %H:%M").replace(" 00:00", "") if hasattr(v, "strftime") else str(v) for v in r])
    while out and not any(out[0]):
        out.pop(0)
    while len(out) > 2 and sum(1 for x in out[0] if x) < 2 <= sum(1 for x in out[1] if x):
        out.pop(0)  # a title line above the table
    return out


def word_change(app, old: str, new: str) -> str:
    """Change or delete some words in the open Word file. Word itself can undo it."""
    doc = app.ActiveDocument
    text = str(doc.Content.Text)
    hits = list(re.finditer(rf"(?<!\w){re.escape(old)}(?!\w)", text, re.I)) or list(re.finditer(re.escape(old), text, re.I))
    exact = [h for h in hits if h.group() == old]
    if len(exact) == 1:
        hits = exact
    if not hits:
        raise OfficeAppError(f"The words {old!r} are not in this file")
    if len(hits) > 1:
        raise OfficeAppError(f"{old!r} is there {len(hits)} times. Ask which one, and give more of the sentence")
    a, z = hits[0].span()
    rng = doc.Range(a, z)
    if str(rng.Text).casefold() != old.casefold():  # tables and fields can shift the places
        raise OfficeAppError('I could not mark these words safely. Use delete line "..."')
    rng.Text = new
    return f"changed {old!r} to {new!r}" if new else f"deleted {old!r}"


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def sort(app, order: str = "smallest", by: str = "") -> str:
    """Sort the table around the cursor by one column. Whole rows move together."""
    down = bool(re.search(r"larg|big|high|desc|down|z|new|latest", order, re.I)) and not re.search(r"smallest first|a to z|asc$", order, re.I)
    sel, cell = app.Selection, app.ActiveCell
    if hasattr(sel, "Areas") and int(sel.Areas.Count) > 1:
        raise OfficeAppError("Several separate parts are selected. Ask the user to choose one")
    ws = app.ActiveSheet
    region = cell.CurrentRegion
    if int(region.Cells.Count) == 1:
        used = app.ActiveSheet.UsedRange
        whole = used.Cells(1, 1).CurrentRegion
        if cell.Value not in (None, "") or _addr(whole) != _addr(used) or int(used.Cells.Count) == 1:
            raise OfficeAppError("I am not sure which table to sort. Ask the user to click in it")
        region = whole
    # A selection of some rows inside the table sorts only these rows, but always with all their columns.
    top, rows = int(region.Row), int(region.Rows.Count)
    if int(sel.Rows.Count) > 1 and int(sel.Row) >= top and int(sel.Row) + int(sel.Rows.Count) <= top + rows:
        first = int(sel.Row) - top
        body = _part(ws, int(sel.Row), int(region.Column), int(sel.Rows.Count), int(region.Columns.Count))
    else:
        first, body = 0, region
    if body.MergeCells is not False:
        raise OfficeAppError("The table has merged cells, so it cannot be sorted safely")
    vals = _rows(body.Value)
    ncol = len(vals[0])
    head = first == 0 and len(vals) > 1 and all(isinstance(v, str) or v is None for v in vals[0]) and any(
        _is_num(r[c]) for r in vals[1:] for c in range(ncol))
    if first == 0 and not head and len(vals) > 1 and by:
        head = any(_plain(v) == _plain(by) for v in vals[0])
    if by:
        if not re.fullmatch(r"[A-Za-z]{1,2}", by.strip()):
            names = [_plain(v) for v in _rows(region.Value)[0]]
            hit = [i for i, n in enumerate(names) if n and (n == _plain(by) or _plain(by) in n)]
            if len(hit) != 1:
                raise OfficeAppError(f"No single column is named {by!r}. The columns are: {', '.join(n for n in names if n)}")
            col = hit[0] + 1
        else:
            col = int(app.ActiveSheet.Range(by.strip() + "1").Column) - int(region.Column) + 1
    else:
        col = int(cell.Column) - int(region.Column) + 1
    if not 1 <= col <= ncol:
        raise OfficeAppError("That column is outside the table")
    data = _part(ws, int(body.Row) + 1, int(body.Column), len(vals) - 1, ncol) if head else body
    if any(str(f).startswith("=") for r in _rows(data.Formula) for f in r):
        # Sorting moves formulas. Relative ones to other rows would give new answers: say so.
        note = " Some cells hold formulas, so check their results."
    else:
        note = ""
    _remember(data)
    k = data.Columns(col)
    data.Sort(Key1=k, Order1=2 if down else 1, Header=2, MatchCase=False, Orientation=1)
    now = [r[0] for r in _rows(data.Columns(col).Value)]
    nums = [v for v in now if _is_num(v)]
    if nums != sorted(nums, reverse=down):
        raise OfficeAppError("The numbers are still not in order")
    texts = sum(1 for v in now if isinstance(v, str) and re.fullmatch(r"\s*-?[\d,]+(?:\.\d+)?\s*", v))
    if texts:
        note += f" {texts} numbers are stored as text, so they are sorted apart."
    return f"sorted {_addr(data)} by column {_col(int(region.Column) + col - 1)}, {'largest' if down else 'smallest'} first, whole rows together. Now: {', '.join(_show(v) for v in now[:8] if v is not None)}.{note}"


# ---------------------------------------------------------------- the open file as a PDF
def to_pdf(app, kind: str, path: str) -> str:
    if kind == "word":
        app.ActiveDocument.ExportAsFixedFormat(path, 17)
        return str(app.ActiveDocument.Name)
    if kind == "excel":
        app.ActiveSheet.ExportAsFixedFormat(0, path)
        return str(app.ActiveWorkbook.Name)
    app.ActivePresentation.SaveCopyAs(path, 32)
    return str(app.ActivePresentation.Name)
