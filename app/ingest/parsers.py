"""Pure parsers: text in, rows and plain-language problems out. No database access.

    result = parse_roster(text)
    result.rows    -> [{"line": 2, "values": {...}}, ...]   rows that passed every check
    result.errors  -> [{"line": 3, "column": "start_date", "found": "31/31/2026",
                        "expected": "a date like 2026-03-16 ..."}]

Accepted input: CSV with a header row, separated by commas, tabs or semicolons (the default
in many regional spreadsheet set-ups), with or without a byte-order mark. Header names ignore
case, spaces, dashes and underscores. A heading that is not recognised is never dropped
silently: it is listed in `result.unknown` with the closest expected name, and the person
must tick "ignore these columns" before the import can be applied. A row whose first cell
starts with the example mark (`EXAMPLE_MARK`, as in the templates' own example row) is left
out and counted in `result.example_rows`; no row is ever left out for what its values are.
The syllabus parser also reads a Markdown pipe table.
Line numbers are spreadsheet row numbers: the header is row 1.
"""
import csv
import datetime
import difflib
import io
import re
from dataclasses import asdict, dataclass, field

from .kinds import KINDS


@dataclass
class ParseResult:
    rows: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    columns: list = field(default_factory=list)  # header names as found in the file
    raw: dict = field(default_factory=dict)  # "line" -> {column: cell} for every data row
    # Headings in the file that match no column: [{"heading": "max_period_per_week",
    # "suggestion": "max_periods_per_week" or "", "repeats": "" or the column it repeats}]
    unknown: list = field(default_factory=list)
    example_rows: list = field(default_factory=list)  # row numbers left out because they carry the example mark

    @property
    def ok(self):
        return not self.errors

    def as_dict(self):
        return asdict(self)


# The templates' example row starts with this in its first cell. Only a row marked like this
# is left out: a real row is never dropped because its values look like the example.
EXAMPLE_MARK = "# example:"


def is_example_row(cells):
    first = next((c for c in cells if (c or "").strip()), "")
    return " ".join(first.split()).lower().startswith(EXAMPLE_MARK)


def problem(line, column, found, expected):
    return {"line": line, "column": column, "found": "" if found is None else str(found)[:200], "expected": expected}


# --------------------------------------------------------------------------- reading


def _clean_text(text):
    if isinstance(text, bytes):
        text = decode_bytes(text)
    return (text or "").lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")


def decode_bytes(data):
    """Bytes from an upload to text. UTF-8 (with or without BOM), else Windows-1252."""
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def norm_header(name):
    return re.sub(r"[\s_\-\.]+", "", (name or "").strip().strip('"').lower())


_MD_SEPARATOR = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _looks_markdown(text):
    first = next((ln.strip() for ln in text.split("\n") if ln.strip()), "")
    return first.startswith("|")


def _read_markdown(text):
    records = []
    for ln in text.split("\n"):
        s = ln.strip()
        if not s.startswith("|"):
            continue
        if _MD_SEPARATOR.match(s):
            continue
        s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        records.append([c.strip() for c in s.split("|")])
    return records


def _read_delimited(text):
    first = next((ln for ln in text.split("\n") if ln.strip()), "")
    # The header row decides: whichever of tab, comma and semicolon it uses most.
    delimiter = max(("\t", ",", ";"), key=lambda d: (first.count(d), d == ","))
    return [list(r) for r in csv.reader(io.StringIO(text), delimiter=delimiter)]


def closest_column(name, spec, taken=()):
    """The expected column whose name (or other accepted name) is nearest to `name`, or ""."""
    names = {}
    for col in spec.columns:
        if col.name in taken:
            continue
        for known in (col.name, *col.aliases):
            names[norm_header(known)] = col.name
    hit = difflib.get_close_matches(norm_header(name), list(names), n=1, cutoff=0.72)
    return names[hit[0]] if hit else ""


def read_table(text, kind, allow_markdown=False, info=None):
    """Split text into (header, records, errors). Records are (line, {column: cell}).
    `info`, when given, is filled with "unknown" (unrecognised headings) and "example_rows"."""
    info = {} if info is None else info
    info.setdefault("unknown", [])
    info.setdefault("example_rows", [])
    text = _clean_text(text)
    if not text.strip():
        return [], [], [problem(1, "", "an empty file", "a header row and at least one row of data")]
    if allow_markdown and _looks_markdown(text):
        records = _read_markdown(text)
    else:
        records = _read_delimited(text)
    # Skip blank lines before the header, keeping spreadsheet numbering.
    start = 0
    while start < len(records) and not any(c.strip() for c in records[start]):
        start += 1
    header = [c.strip() for c in records[start]]
    spec = KINDS[kind]
    lookup = {}
    for col in spec.columns:
        for name in (col.name, *col.aliases):
            lookup.setdefault(norm_header(name), col.name)
    positions = {}
    strangers = []
    for index, name in enumerate(header):
        if not name:
            continue  # an empty heading (often a stray column at the right edge) holds nothing to import
        key = lookup.get(norm_header(name))
        if key and key not in positions:
            positions[key] = index
        elif key:
            info["unknown"].append({"heading": name, "suggestion": "", "repeats": key})
        else:
            strangers.append(name)
    for name in strangers:
        info["unknown"].append({"heading": name, "suggestion": closest_column(name, spec, taken=positions),
                                "repeats": ""})
    errors = []
    for col in spec.columns:
        if col.required and col.name not in positions:
            near = next((u["heading"] for u in info["unknown"] if u["suggestion"] == col.name), "")
            found = (f"no column headed “{col.name}” (the file has “{near}”, which looks like a misspelling of it)"
                     if near else f"no column headed “{col.name}”")
            errors.append(problem(start + 1, col.name, found,
                                  f"a column headed “{col.name}” in the first row; this column is required"))
    if errors:
        return header, [], errors
    out = []
    for offset, cells in enumerate(records[start + 1:], start=start + 2):
        if not any((c or "").strip() for c in cells):
            continue
        if is_example_row(cells):
            info["example_rows"].append(offset)  # the template's marked example row, left in
            continue
        row = {}
        for name, index in positions.items():
            row[name] = (cells[index] if index < len(cells) else "").strip()
        out.append((offset, row))
    if not out:
        errors.append(problem(start + 2, "", "no rows under the header (the row marked “# example:” does not count)"
                              if info["example_rows"] else "no rows under the header", "at least one row of data"))
    return header, out, errors


# --------------------------------------------------------------------------- values

DATE_HELP = "a date like 2026-03-16 (15-03-2026 and 15/03/2026 also work)"
TIME_HELP = "a time like 09:30 (24-hour clock)"
USERNAME_RE = re.compile(r"^[\w.@+\-]{1,150}$")


def parse_date(value):
    """Return a date or None. Accepts YYYY-MM-DD, DD-MM-YYYY and DD/MM/YYYY."""
    value = (value or "").strip()
    for pattern in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    return None


def parse_time(value):
    value = (value or "").strip().replace(".", ":")
    if re.fullmatch(r"\d{3,4}", value):
        value = value[:-2] + ":" + value[-2:]
    for pattern in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.datetime.strptime(value, pattern).time()
        except ValueError:
            continue
    return None


class _Row:
    """Collects values and problems for one record."""

    def __init__(self, line, cells):
        self.line, self.cells, self.values, self.errors = line, cells, {}, []

    def bad(self, column, expected, found=None):
        self.errors.append(problem(self.line, column, self.cells.get(column, "") if found is None else found, expected))

    def text(self, column, required=False, max_len=255):
        value = " ".join(self.cells.get(column, "").split())
        if required and not value:
            self.bad(column, "a value (this column cannot be empty)", found="nothing")
        elif len(value) > max_len:
            self.bad(column, f"at most {max_len} characters", found=f"{len(value)} characters")
        self.values[column] = value
        return value

    def code(self, column, required=False, max_len=30):
        value = self.text(column, required, max_len)
        if value and " " in value:
            self.bad(column, "a code without spaces, for example C101")
        return value

    def username(self, column, required=False):
        value = self.cells.get(column, "").strip()
        if required and not value:
            self.bad(column, "a user name (this column cannot be empty)", found="nothing")
        elif value and not USERNAME_RE.match(value):
            self.bad(column, "a user name made of letters, digits and . @ + - _ only, with no spaces")
        self.values[column] = value
        return value

    def date(self, column, required=False):
        raw = self.cells.get(column, "").strip()
        if not raw:
            if required:
                self.bad(column, DATE_HELP, found="nothing")
            self.values[column] = ""
            return None
        value = parse_date(raw)
        if value is None:
            self.bad(column, DATE_HELP)
        self.values[column] = value.isoformat() if value else ""
        return value

    def time(self, column):
        raw = self.cells.get(column, "").strip()
        if not raw:
            self.values[column] = ""
            return None
        value = parse_time(raw)
        if value is None:
            self.bad(column, TIME_HELP)
        self.values[column] = value.strftime("%H:%M") if value else ""
        return value

    def number(self, column, required=False, low=0, high=999, default=None):
        raw = self.cells.get(column, "").strip()
        if not raw:
            if required:
                self.bad(column, f"a whole number from {low} to {high}", found="nothing")
            self.values[column] = default
            return default
        try:
            value = int(float(raw)) if re.fullmatch(r"-?\d+(\.0+)?", raw) else None
        except ValueError:
            value = None
        if value is None or not low <= value <= high:
            self.bad(column, f"a whole number from {low} to {high}")
            value = None
        self.values[column] = value
        return value

    def yes_no(self, column):
        """True / False, or "" when the cell is empty (nothing said)."""
        raw = " ".join(self.cells.get(column, "").lower().split())
        if not raw:
            self.values[column] = ""
        elif raw in ("yes", "y", "true", "1"):
            self.values[column] = True
        elif raw in ("no", "n", "false", "0"):
            self.values[column] = False
        else:
            self.bad(column, "yes or no")
            self.values[column] = ""
        return self.values[column]

    def one_of(self, column, words):
        """The cell lower-cased, which must be one of `words` (or empty)."""
        raw = " ".join(self.cells.get(column, "").lower().split())
        if raw and raw not in words:
            self.bad(column, " or ".join(words))
            raw = ""
        self.values[column] = raw
        return raw

    def items(self, column):
        raw = self.cells.get(column, "")
        value = [p.strip() for p in re.split(r"[;,]", raw) if p.strip()]
        self.values[column] = value
        return value

    def result(self):
        return {"line": self.line, "values": self.values}


def _parse(kind, text, row_fn, allow_markdown=False, after=None):
    info = {}
    header, records, errors = read_table(text, kind, allow_markdown, info)
    result = ParseResult(columns=header, errors=list(errors), unknown=info["unknown"],
                         example_rows=info["example_rows"])
    for line, cells in records:
        result.raw[str(line)] = cells
        row = _Row(line, cells)
        row_fn(row)
        if row.errors:
            result.errors.extend(row.errors)
        else:
            result.rows.append(row.result())
    if after:
        after(result)
    return result


def _dates_in_order(row, start_col, end_col):
    start, end = row.values.get(start_col), row.values.get(end_col)
    if start and end and end < start:
        row.bad(end_col, f"a date on or after the start date ({start})")


# --------------------------------------------------------------------------- kinds


def parse_training_plan(text):
    def row_fn(r):
        r.code("batch_code", required=True)
        r.code("course_code", required=True, max_len=20)
        r.date("start_date", required=True)
        r.date("end_date", required=True)
        _dates_in_order(r, "start_date", "end_date")
        r.number("strength", low=0, high=999)
        r.username("senior_instructor")
        r.username("assistant_instructor")
        r.text("version", max_len=40)
        lead, assistant = r.values["senior_instructor"], r.values["assistant_instructor"]
        if lead and assistant and lead.lower() == assistant.lower():
            r.bad("assistant_instructor", "a different person from the one in senior_instructor")

    return _parse("training_plan", text, row_fn)


def parse_roster(text):
    def row_fn(r):
        r.username("username", required=True)
        r.text("display_name", required=True, max_len=150)
        r.text("title", max_len=80)
        dept = r.code("department", max_len=8)
        r.values["department"] = dept.upper()
        r.yes_no("supervisor")
        r.yes_no("coordinator")
        r.one_of("sign_in", ("local", "directory"))
        r.values["qualified_domains"] = [d.upper() for d in r.items("qualified_domains")]
        r.number("max_periods_per_week", low=0, high=80)
        r.number("prep_pct", low=0, high=200)
        r.number("admin_periods_per_week", low=0, high=80)
        r.number("dev_periods_per_week", low=0, high=80)

    return _parse("roster", text, row_fn)


LEAVE_WORDS = {
    "leave": "leave", "on leave": "leave", "away": "leave",
    "duty_away": "duty_away", "duty away": "duty_away", "on duty elsewhere": "duty_away", "duty": "duty_away",
    "away on other work": "duty_away", "other work": "duty_away",
    "course_away": "course_away", "course away": "course_away", "on a course": "course_away", "course": "course_away",
    "on training": "course_away", "training": "course_away",
    "lab_duty": "lab_duty", "lab duty": "lab_duty", "lab": "lab_duty", "lab supervision": "lab_duty",
    "available": "available", "free": "available",
}


# Words a person would use first; the short codes still work.
# The {term:...} placeholders are filled with the site's own words where the message is shown.
LEAVE_HELP = ("one of these: {term:leave.leave}, {term:leave.duty_away}, {term:leave.course_away}, "
              "{term:leave.lab_duty}, {term:leave.available} "
              "(the short codes leave, duty_away, course_away, lab_duty and available also work)")


def parse_leave(text, leave_words=None):
    """`leave_words` adds the site's own labels: {"training away": "course_away"}."""
    words = {**LEAVE_WORDS, **{" ".join(str(k).lower().split()): v for k, v in (leave_words or {}).items()}}

    def row_fn(r):
        r.username("username", required=True)
        r.date("start_date", required=True)
        r.date("end_date", required=True)
        _dates_in_order(r, "start_date", "end_date")
        raw = " ".join(r.cells.get("status", "").lower().split())
        status = words.get(raw) if raw else "leave"
        if status is None:
            r.bad("status", LEAVE_HELP)
        r.values["status"] = status or ""
        r.text("notes", max_len=255)

    return _parse("leave", text, row_fn)


def parse_syllabus(text):
    def row_fn(r):
        r.code("course_code", required=True, max_len=20)
        r.text("version", required=True, max_len=40)
        r.number("week", required=True, low=1, high=60)
        r.number("day", required=True, low=1, high=7)
        r.values["domain"] = r.code("domain", required=True, max_len=20).upper()
        r.values["sub_domain"] = r.code("sub_domain", max_len=20).upper()
        r.text("topic", required=True, max_len=255)
        for col in ("theory", "demonstration", "practical", "evaluation"):
            r.number(col, low=0, high=99, default=0)
        r.number("order", low=1, high=99)
        r.text("detail", max_len=2000)
        r.text("course_title", max_len=200)

    def after(result):
        # Rows without an order take the next place in their day, in file order.
        used = {}
        for row in result.rows:
            v = row["values"]
            slot = (v["course_code"].upper(), v["version"], v["week"], v["day"])
            taken = used.setdefault(slot, set())
            if v.get("order") is None:
                n = 1
                while n in taken:
                    n += 1
                v["order"] = n
            elif v["order"] in taken:
                result.errors.append(problem(row["line"], "order", v["order"],
                                             "a place in the day not used by an earlier row"))
                row["dup"] = True
            taken.add(v["order"])
        result.rows = [r for r in result.rows if not r.pop("dup", False)]
        result.errors.sort(key=lambda e: e["line"])

    return _parse("syllabus", text, row_fn, allow_markdown=True, after=after)


def parse_students(text):
    def row_fn(r):
        r.code("batch_code", required=True)
        r.username("username", required=True)
        r.text("display_name", max_len=150)
        r.text("external_id", max_len=80)
        if r.cells.get("lab_username"):  # optional; absent from the values when blank
            r.text("lab_username", max_len=150)

    return _parse("students", text, row_fn)


def parse_activities(text):
    def row_fn(r):
        r.text("title", required=True, max_len=200)
        r.text("category", required=True, max_len=80)
        start = r.date("start_date", required=True)
        end = r.date("end_date")
        if start and not end and not r.cells.get("end_date", "").strip():
            r.values["end_date"] = start.isoformat()
        _dates_in_order(r, "start_date", "end_date")
        t1, t2 = r.time("start_time"), r.time("end_time")
        if t1 and t2 and r.values["start_date"] == r.values["end_date"] and t2 <= t1:
            r.bad("end_time", "a time after the start time")
        r.text("venue", max_len=120)
        r.text("resource_person", max_len=120)
        r.text("notes", max_len=2000)

    return _parse("activities", text, row_fn)


HOURS_RE = re.compile(r"^\d{1,4}([.,]\d)?0*$")


def parse_catalogue(text):
    seen = {}

    def row_fn(r):
        group = r.text("group", required=True, max_len=200)
        topic = r.text("topic", required=True, max_len=255)
        # A topic written twice in one group is two topics: number each repeat in file order
        # (rows with problems count too, so the numbers do not shift when one is fixed).
        key = (group.lower(), topic.lower())
        seen[key] = seen.get(key, 0) + 1
        r.values["occurrence"] = seen[key]
        subs = [" ".join(p.split()) for p in re.split(r"[;\n]", r.cells.get("sub_topics", "")) if p.strip()]
        long = [p for p in subs if len(p) > 255]
        if long:
            r.bad("sub_topics", "each one at most 255 characters", found=f"{len(long[0])} characters")
        r.values["sub_topics"] = subs
        raw = r.cells.get("planned_hours", "").strip()
        if raw and not HOURS_RE.match(raw):
            r.bad("planned_hours", "a number of hours, for example 6 or 7.5")
            raw = ""
        r.values["planned_hours"] = raw.replace(",", ".")
        r.username("instructor")
        r.text("notes", max_len=2000)

    return _parse("catalogue", text, row_fn)


def parse_topic_links(text):
    """The mapping sheet: "row id" and "catalogue topic" are read; the other columns are for reading.
    Names are checked against the catalogue when the rows are applied."""
    seen = {}

    def row_fn(r):
        raw = r.cells.get("row id", "").strip()
        if not raw:
            r.bad("row id", "the row id from the mapping sheet (this column cannot be empty)", found="nothing")
            row_id = None
        elif re.fullmatch(r"\d{1,12}(\.0+)?", raw) and int(float(raw)) > 0:
            row_id = int(float(raw))
        else:
            r.bad("row id", "the row id from the mapping sheet, a whole number")
            row_id = None
        if row_id is not None and row_id in seen:
            r.bad("row id", f"a row id that no earlier row of the sheet has (row {seen[row_id]} has it too)")
        elif row_id is not None:
            seen[row_id] = r.line
        r.values["row id"] = row_id
        cell = " ".join(r.cells.get("catalogue topic", "").split())
        # The sheet writes a cell that starts with = + - @ with a leading ' so it is never a formula.
        if len(cell) > 1 and cell[0] == "'" and cell[1] in "=+-@":
            cell = cell[1:]
        if len(cell) > 600:
            r.bad("catalogue topic", "at most 600 characters", found=f"{len(cell)} characters")
        r.values["catalogue topic"] = cell

    return _parse("topic_links", text, row_fn)


PARSERS = {
    "training_plan": parse_training_plan,
    "roster": parse_roster,
    "leave": parse_leave,
    "syllabus": parse_syllabus,
    "students": parse_students,
    "activities": parse_activities,
    "catalogue": parse_catalogue,
    "topic_links": parse_topic_links,
}


def parse(kind, text, leave_words=None):
    if kind == "leave":
        return parse_leave(text, leave_words)
    return PARSERS[kind](text)
