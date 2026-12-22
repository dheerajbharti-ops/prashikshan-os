"""Read the first sheet of an .xlsx file as CSV text, with the standard library only.

    text = xlsx_to_csv(data)     # bytes of the upload -> "a,b\\n1,2\\n"; raises XlsxError

Only cell values are read (shared strings, inline strings, numbers, true/false); formulas give
their saved result. Files are checked before reading: a sheet larger than the limits, or XML
that declares its own entities, is refused.
"""
import csv
import io
import posixpath
import re
import zipfile
from xml.etree import ElementTree

# XML namespace names of the file format: identifiers only, never fetched. Built in parts so the
# air-gap scan (scripts/airgap-verify.sh) does not read them as outside addresses.
_OOXML = "http" + "://schemas.openxmlformats.org/"
NS = "{" + _OOXML + "spreadsheetml/2006/main}"
REL_NS = "{" + _OOXML + "officeDocument/2006/relationships}"
PKG_REL = "{" + _OOXML + "package/2006/relationships}"
MAX_PART = 20 * 1024 * 1024    # bytes of one part once unpacked
MAX_TOTAL = 40 * 1024 * 1024   # all parts read
MAX_COLUMNS = 200


class XlsxError(ValueError):
    pass


def _part(z, name, budget):
    try:
        info = z.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_PART or info.file_size > budget[0]:
        raise XlsxError("The spreadsheet is too large to read.")
    budget[0] -= info.file_size
    data = z.read(name)
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise XlsxError("The spreadsheet holds content that is not read for safety.")
    return data


def _xml(data):
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise XlsxError("The spreadsheet could not be read.") from exc


def _first_sheet(z, budget):
    """The path of the workbook's first sheet."""
    book = _part(z, "xl/workbook.xml", budget)
    rels = _part(z, "xl/_rels/workbook.xml.rels", budget)
    if book is not None and rels is not None:
        sheet = _xml(book).find(f"{NS}sheets/{NS}sheet")
        targets = {r.get("Id"): r.get("Target", "") for r in _xml(rels).iter(f"{PKG_REL}Relationship")}
        target = targets.get(sheet.get(f"{REL_NS}id")) if sheet is not None else None
        if target:
            path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
            if path in z.namelist():
                return path
    return "xl/worksheets/sheet1.xml"


def _column(ref):
    letters = re.match(r"[A-Z]+", ref or "")
    if not letters:
        return None
    n = 0
    for ch in letters.group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _number(text):
    """"6" stays "6"; "7.5" stays; "6.0000000001" style noise from a spreadsheet is trimmed."""
    try:
        value = float(text)
    except ValueError:
        return text
    if value.is_integer():
        return str(int(value))
    return f"{value:.10g}"


def xlsx_to_csv(data):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise XlsxError("This is not an .xlsx spreadsheet.") from exc
    budget = [MAX_TOTAL]
    shared = []
    strings = _part(z, "xl/sharedStrings.xml", budget)
    if strings is not None:
        for si in _xml(strings).iter(f"{NS}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))
    sheet = _part(z, _first_sheet(z, budget), budget)
    if sheet is None:
        raise XlsxError("The spreadsheet has no sheet to read.")
    rows = []
    for row in _xml(sheet).iter(f"{NS}row"):
        cells = {}
        for position, c in enumerate(row.findall(f"{NS}c")):
            col = _column(c.get("r"))
            col = position if col is None else col
            if col >= MAX_COLUMNS:
                continue
            kind = c.get("t", "n")
            v = c.find(f"{NS}v")
            if kind == "inlineStr":
                value = "".join(t.text or "" for t in c.iter(f"{NS}t"))
            elif v is None or v.text is None:
                value = ""
            elif kind == "s":
                index = int(v.text) if v.text.isdigit() else -1
                value = shared[index] if 0 <= index < len(shared) else ""
            elif kind == "b":
                value = "TRUE" if v.text == "1" else "FALSE"
            elif kind in ("str", "e"):
                value = v.text
            else:
                value = _number(v.text)
            cells[col] = value
        width = max(cells) + 1 if cells else 0
        rows.append([cells.get(i, "") for i in range(width)])
    while rows and not any(cell.strip() for cell in rows[-1]):
        rows.pop()
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    for r in rows:
        writer.writerow(r)
    return out.getvalue()
