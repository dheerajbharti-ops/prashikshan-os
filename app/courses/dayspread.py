"""Syllabus rows on the days of their week: the shared, pure rules (standard library only).

* `lay_week` is the date rule's second half. The course timetable, Capacity and the dashboard
  all use it, so a row's periods sit on the same days everywhere. A row starts on its day (the
  D-th teaching day of its week); periods that do not fit in what is left of that day continue
  in what is left of the following teaching days of the same week (rows on those days keep
  their own day first). Whatever is left after the week's last teaching day stays on that day,
  which then shows as over-full.
* `spread_days` gives a day to rows that have none (a source that lists a week's topics without
  weekdays). It fills each day's periods in turn, in syllabus order. The `spread_topic_days`
  command and the private pack builder both use it, so they agree.

No Django imports: the pack builder imports this file directly.
"""

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
SPREAD_NOTE = "Day spread automatically"


def _closed_in_some_week(weekday, closed_day_rules):
    for rule in closed_day_rules or []:
        if isinstance(rule, dict) and str(rule.get("weekday", "")).lower()[:3] == weekday:
            return True
    return False


def start_day_caps(week_pattern, closed_day_rules=()):
    """Periods of each day a spread may start a row on, in week order (Monday first).

    These are the weekdays with periods in the week pattern that no closed-day rule covers.
    A weekday closed only in some weeks of the month (alternate Saturdays, say) is left
    out: a row given that day would have no day in those weeks. Periods still flow onto it
    (`lay_week`) in the weeks when it is open.
    """
    caps = []
    for name in WEEKDAYS:
        try:
            periods = int((week_pattern or {}).get(name, 0) or 0)
        except (TypeError, ValueError):
            periods = 0
        if periods > 0 and not _closed_in_some_week(name, closed_day_rules):
            caps.append(periods)
    return caps


def _fill(used, caps, start, periods):
    """Lay `periods` from day index `start`, into the room left on each day. Returns
    [(index, periods)]; a row with no periods sits on its start day with 0."""
    parts = {}
    i, left, last = start, max(int(periods or 0), 0), len(caps) - 1
    while left > 0:
        room = caps[i] - used[i]
        if room > 0:
            take = min(room, left)
            parts[i] = parts.get(i, 0) + take
            used[i] += take
            left -= take
        if left > 0:
            if i >= last:  # nothing left in the week: the rest stays on its last day
                parts[i] = parts.get(i, 0) + left
                used[i] += left
                left = 0
            else:
                i += 1
    return sorted(parts.items()) or [(start, 0)]


def lay_week(rows, caps):
    """Where each row's periods go in one week.

    `rows` is [(key, day, periods)] in (day, order) order; `caps` is the periods of each
    teaching day of the week, in date order. Returns {key: [(day_index, periods), ...]}, the
    index counting from 0 into `caps`. A row whose day is past the week's teaching days is left
    out (not placed).

    Two passes, so a row never pushes another off its own day: first every row takes what is
    left of its own day, in order; then each row's remainder continues into what is left of the
    following days, in order. What still does not fit stays on the week's last teaching day.
    """
    used, last = [0] * len(caps), len(caps) - 1
    parts, left = {}, {}
    for key, day, periods in rows:
        if not 1 <= day <= len(caps):
            continue
        i, want = day - 1, max(int(periods or 0), 0)
        take = min(max(caps[i] - used[i], 0), want)
        used[i] += take
        parts[key] = {i: take} if take or not want else {}
        left[key] = (i, want - take)
    for key, (i, rest) in left.items():
        j = i + 1
        while rest > 0 and j <= last:
            take = min(max(caps[j] - used[j], 0), rest)
            if take:
                parts[key][j] = parts[key].get(j, 0) + take
                used[j] += take
                rest -= take
            j += 1
        if rest > 0:
            parts[key][last] = parts[key].get(last, 0) + rest
            used[last] += rest
    return {key: sorted(p.items()) or [(left[key][0], 0)] for key, p in parts.items()}


def spread_days(rows, caps):
    """Days for one week's rows: [day, ...] in the order of `rows`.

    `rows` is [(periods, day or None)] in syllabus order; a row with a day keeps it. A row
    without one starts on the first day, from where the previous row ended, that has periods
    left; a row larger than what is left of a day starts on that day (its periods continue on
    the next days, as `lay_week` lays them). Once every day is full, the rest start on the last
    day. `caps` is `start_day_caps(...)`.
    """
    if not caps:
        return [day or 1 for _, day in rows]
    used, cursor, out = [0] * len(caps), 0, []
    for periods, day in rows:
        if day:
            if day <= len(caps):
                _fill(used, caps, day - 1, periods)
            out.append(day)
            continue
        i = cursor
        while i < len(caps) - 1 and used[i] >= caps[i]:
            i += 1
        cursor = _fill(used, caps, i, periods)[-1][0]
        out.append(i + 1)
    return out


def number_orders(days):
    """The order of each row within its day (1, 2, ...), counted in syllabus order."""
    seen, out = {}, []
    for day in days:
        seen[day] = seen.get(day, 0) + 1
        out.append(seen[day])
    return out
