"""Bridge to `courses.services.timetable(batch)`, which belongs to the courses app.

When that function is missing or returns something we cannot read, the callers hide the
timetable block. Accepted shapes: a list (or {"days": [...]}) of days, each day having a date
and a list of rows ("rows", "items" or "entries"); or a flat list of rows each with a date.
A row needs a topic or title; periods are optional.
"""
import datetime


def _get(obj, *names):
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if not isinstance(obj, dict) and hasattr(obj, name):
            return getattr(obj, name)
    return None


def _as_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _title(row):
    value = _get(row, "topic", "title", "label")
    return str(value) if value else ""


def _periods(row):
    value = _get(row, "periods", "total_periods")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def normalise(data):
    """[{"date": date, "rows": [{"title", "periods"}]}] sorted by date, or None if unreadable."""
    if data is None:
        return None
    if isinstance(data, dict):
        data = _get(data, "days", "items", "rows")
    try:
        items = list(data or [])
    except TypeError:
        return None
    days = {}
    for item in items:
        when = _as_date(_get(item, "date", "day_date", "on"))
        if when is None:
            return None
        nested = _get(item, "entries", "rows", "items")  # entries: rows with the periods of that day
        rows = list(nested) if nested is not None and not isinstance(nested, (str, dict)) else [item]
        bucket = days.setdefault(when, [])
        for row in rows:
            title = _title(row)
            if title:
                bucket.append({"title": title, "periods": _periods(row)})
    out = [{"date": d, "rows": rows} for d, rows in sorted(days.items()) if rows]
    return out


def batch_timetable(batch, start=None, days=14):
    """Upcoming timetable days for a batch (from `start`, for `days` days), or None when unavailable."""
    try:
        from courses.services import timetable
    except Exception:
        return None
    try:
        found = normalise(timetable(batch))
    except Exception:
        return None
    if found is None:
        return None
    if start is not None:
        last = start + datetime.timedelta(days=days - 1)
        found = [d for d in found if start <= d["date"] <= last]
    return found
