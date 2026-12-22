"""Capacity rules: calendar budget, teaching load and the five assignment checks.

Two layers:
  * Pure functions over plain data (dates, dicts, the small dataclasses below). No ORM, no
    request. These hold every rule and are tested directly.
  * `gather(...)` reads the database once and builds that plain data, so views and home
    sections call `gather()` and then the pure functions.

Rules:
  - A syllabus row is placed by the course timetable's rule (`place_row`, the one date rule
    shared with `courses.services.timetable_for`): week N of a batch is the seven days from
    start + 7 x (N - 1); its row for day D goes on the D-th teaching day of that window
    (holidays, closed days and weekdays without periods are skipped). A row with no teaching
    day left in its window stays on the window's D-th day and is marked not placed.
  - A row's periods fill what is left of its day; the rest continue on the following teaching
    days of the same window (`courses.dayspread.lay_week`, also the timetable's rule), so a
    49-period row on an 8-period day shows 8 that day and the rest on the next days.
  - Periods count in the calendar week (Monday) of the day they fall on.
  - Contact periods per instructor per calendar week = T+D+P+E of the rows they are main for.
  - Real load = contact + contact x prep % + development (a standing allowance plus development
    items) + admin periods + assigned duties. Capacity = max periods per week. Development
    items and assigned duties are the planned hours of tasks, subtasks and activities,
    spread evenly over the working days from start to target (or end) date by the same
    teaching-day test as classes, and turned into periods with the period length.
  - Checks: (1) unassigned topic, red; (2) no standby, or standby = main, amber;
    (3) overload above the amber / red thresholds across overlapping batches;
    (4) main away in that week, amber "use standby"; main and standby both away (or no
    standby), red; (5) instructor not qualified in the row's domain, amber, allowed.
"""
import datetime
from collections import defaultdict
from dataclasses import dataclass, field

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

RED, AMBER = "red", "amber"
LEVEL_ORDER = {RED: 0, AMBER: 1}

OK, HIGH, OVER = "ok", "high", "over"
LOAD_WORDS = {OK: "OK", HIGH: "High", OVER: "Over"}
LOAD_CLASS = {OK: "is-ok", HIGH: "is-warn", OVER: "is-danger"}


# --- Calendar ----------------------------------------------------------------------------


def week_start(day):
    """Monday of the calendar week that holds `day`."""
    return day - datetime.timedelta(days=day.weekday())


def week_window(batch_start, week_number):
    """The seven dates of syllabus week `week_number` (1-based): from start + 7 x (N - 1)."""
    first = batch_start + datetime.timedelta(weeks=max(week_number, 1) - 1)
    return [first + datetime.timedelta(days=i) for i in range(7)]


def place_row(batch_start, week_number, day, is_open=None):
    """(date, placed) of a syllabus row: the `day`-th teaching day of its week's window.

    `is_open(date)` says whether a date has teaching (None: every day does). This is the course
    timetable's rule; Capacity and the dashboard use it too, so a class has one date everywhere.
    When the window has fewer teaching days than `day`, the row is not placed: its date is the
    window's `day`-th date and `placed` is False (a holiday or closed day, shown as such).
    """
    window = week_window(batch_start, week_number)
    day = min(max(day, 1), 7)
    open_days = [d for d in window if is_open is None or is_open(d)]
    if day <= len(open_days):
        return open_days[day - 1], True
    return window[day - 1], False


def row_date(batch_start, week_number, day, is_open=None):
    """Calendar date of a syllabus row (see `place_row`)."""
    return place_row(batch_start, week_number, day, is_open)[0]


def row_week(batch_start, week_number, day=1, is_open=None):
    """Monday of the calendar week that holds the row's date."""
    return week_start(row_date(batch_start, week_number, day, is_open))


def nth_weekday_of_month(day):
    """1 for the first Monday (or Tuesday, ...) of its month, 2 for the second, and so on."""
    return (day.day - 1) // 7 + 1


def is_closed_by_rule(day, closed_day_rules):
    """True when a closed-day rule covers `day`.

    A rule is {"weekday": "sat", "weeks": [1, 3]}: that weekday is closed in those weeks of
    the month (the 1st and 3rd Saturday). An empty or missing "weeks" closes every week.
    """
    name = WEEKDAYS[day.weekday()]
    for rule in closed_day_rules or []:
        if not isinstance(rule, dict) or str(rule.get("weekday", "")).lower()[:3] != name:
            continue
        weeks = rule.get("weeks") or []
        if not weeks or nth_weekday_of_month(day) in {int(w) for w in weeks}:
            return True
    return False


def day_budget(day, week_pattern, closed_day_rules=(), holidays=()):
    """Teaching periods available on one date (0 on a holiday or closed day)."""
    if day in holidays or is_closed_by_rule(day, closed_day_rules):
        return 0
    try:
        return max(int((week_pattern or {}).get(WEEKDAYS[day.weekday()], 0) or 0), 0)
    except (TypeError, ValueError):
        return 0


def week_budget(monday, week_pattern, closed_day_rules=(), holidays=()):
    """Teaching periods available in the calendar week starting `monday`."""
    holidays = set(holidays)
    return sum(
        day_budget(monday + datetime.timedelta(days=i), week_pattern, closed_day_rules, holidays) for i in range(7)
    )


def weeks_between(start, end):
    """Mondays of every calendar week that touches [start, end]."""
    monday, last = week_start(start), week_start(end)
    found = []
    while monday <= last:
        found.append(monday)
        monday += datetime.timedelta(weeks=1)
    return found


# --- Plain data --------------------------------------------------------------------------


@dataclass(frozen=True)
class Slot:
    """One syllabus row of one batch, placed on the calendar, with its assignment."""

    batch_id: int
    batch_code: str
    row_id: int
    topic: str
    domain_id: int
    week: datetime.date  # Monday
    date: datetime.date
    periods: int
    main_id: int = None
    standby_id: int = None
    domain_parent_id: int = None
    sub_domain_id: int = None
    assignment_id: int = None
    placed: bool = True  # False: no teaching day left in its week (holiday or closed day)
    shares: tuple = ()  # ((date, periods), ...): the days its periods fall on; () means all on `date`

    @property
    def day_shares(self):
        return self.shares or ((self.date, self.periods),)

    def periods_on(self, day):
        """Periods of this row on one date (0 when none fall there)."""
        return sum(p for d, p in self.day_shares if d == day)

    def periods_in_week(self, monday):
        """Periods of this row in the calendar week starting `monday`."""
        return sum(p for d, p in self.day_shares if week_start(d) == monday)

    @property
    def weeks(self):
        """Mondays of the calendar weeks this row's periods fall in."""
        return {week_start(d) for d, _ in self.day_shares}

    @property
    def domain_ids(self):
        return {d for d in (self.domain_id, self.domain_parent_id, self.sub_domain_id) if d}


@dataclass
class Profile:
    """What the load rules need to know about one instructor."""

    user_id: int
    name: str = ""
    max_periods: int = 30
    prep_pct: int = 25
    admin_periods: int = 4
    qualified: set = field(default_factory=set)
    dev_periods: int = 0  # standing development allowance per week


@dataclass(frozen=True)
class Absence:
    user_id: int
    start: datetime.date
    end: datetime.date
    status: str = "leave"
    label: str = ""


@dataclass
class Issue:
    level: str  # red / amber
    kind: str  # unassigned / no_standby / same_standby / overload / away / both_away / cross_domain
    message: str
    batch_code: str = ""
    row_id: int = None
    user_id: int = None
    week: datetime.date = None
    action: str = ""  # short button label

    @property
    def is_red(self):
        return self.level == RED

    @property
    def pill_class(self):
        return "is-danger" if self.level == RED else "is-warn"

    @property
    def short(self):
        return SHORT_WORDS.get(self.kind, "")

    @property
    def level_word(self):
        return "Critical" if self.level == RED else "Check"


SHORT_WORDS = {
    "unassigned": "Nobody assigned",
    "no_standby": "No standby",
    "same_standby": "Standby same as main",
    "away": "Main away: use standby",
    "both_away": "Main and standby away",
    "cross_domain": "Cross-domain cover",
    "overload": "Over capacity",
}


# --- Load ----------------------------------------------------------------------------------


def contact_by_week(slots):
    """{(user_id, monday): contact periods} from the rows each instructor is main for."""
    totals = defaultdict(int)
    for slot in slots:
        if slot.main_id:
            for day, periods in slot.day_shares:
                totals[(slot.main_id, week_start(day))] += periods
    return dict(totals)


def contact_by_day(slots):
    """{(user_id, date): contact periods}: the same rule as `contact_by_week`, per day."""
    totals = defaultdict(int)
    for slot in slots:
        if slot.main_id:
            for day, periods in slot.day_shares:
                totals[(slot.main_id, day)] += periods
    return dict(totals)


def real_load(contact, prep_pct, admin_periods, duties=0, development=0):
    """Contact + preparation + development + admin + assigned duties (periods), one decimal."""
    return round(contact + contact * (prep_pct or 0) / 100 + (development or 0) + (admin_periods or 0)
                 + (duties or 0), 1)


def load_pct(load, capacity):
    if not capacity:
        return 0 if not load else 999
    return round(load * 100 / capacity)


def load_level(load, capacity, amber_pct, red_pct):
    """OK / HIGH / OVER for a real load against capacity."""
    pct = load_pct(load, capacity)
    if pct > red_pct:
        return OVER
    if pct > amber_pct:
        return HIGH
    return OK


@dataclass
class WeekLoad:
    user_id: int
    week: datetime.date
    contact: int
    prep: float
    admin: int
    load: float
    capacity: int
    pct: int
    level: str
    duties: float = 0  # assigned duties, in periods
    development: float = 0  # development allowance plus development items, in periods

    @property
    def prep_dev(self):
        """The "Preparation and development" block."""
        return round(self.prep + self.development, 1)

    @property
    def word(self):
        return LOAD_WORDS[self.level]

    @property
    def css(self):
        return LOAD_CLASS[self.level]

    @property
    def bar_pct(self):
        return min(self.pct, 100)


def week_load(profile, week, contact, amber_pct, red_pct, duties=0, dev_items=0):
    duties = round(duties or 0, 1)
    development = round((profile.dev_periods or 0) + (dev_items or 0), 1)
    total = real_load(contact, profile.prep_pct, profile.admin_periods, duties, development)
    pct = load_pct(total, profile.max_periods)
    return WeekLoad(
        user_id=profile.user_id,
        week=week,
        contact=contact,
        prep=round(contact * (profile.prep_pct or 0) / 100, 1),
        admin=profile.admin_periods or 0,
        load=total,
        capacity=profile.max_periods,
        pct=pct,
        level=load_level(total, profile.max_periods, amber_pct, red_pct),
        duties=duties,
        development=development,
    )


def loads_for_week(profiles, slots, week, amber_pct, red_pct, duties=None, development=None):
    """{user_id: WeekLoad} for every profile in one calendar week. `duties` and `development`
    are {(user_id, monday): periods} from `duty_periods(..., by="week")`."""
    contact = contact_by_week(slots)
    duties, development = duties or {}, development or {}
    return {
        uid: week_load(p, week, contact.get((uid, week), 0), amber_pct, red_pct, duties.get((uid, week), 0),
                       development.get((uid, week), 0))
        for uid, p in profiles.items()
    }


# --- Assigned duties ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Duty:
    """A task, subtask or activity that takes some of one person's week."""

    user_id: int
    kind: str  # task / subtask / activity
    label: str
    start: datetime.date
    end: datetime.date
    hours: float = None  # None: no planned hours given (counted, adds nothing)
    finished_on: datetime.date = None  # stops counting after this day
    development: bool = False  # a capability development item: counts under preparation
    domain_id: int = None  # the domain it develops towards, if any

    def is_open_on(self, first, last):
        """Planned for some day of [first, last] and not finished before it."""
        if self.finished_on and self.finished_on < first:
            return False
        return overlaps(self.start, self.end, first, last)


def hours_to_periods(hours, period_minutes):
    return hours * 60 / period_minutes if period_minutes else 0


def spread_duty(duty, is_open):
    """{date: hours}: the planned hours shared evenly over the working days from start to end.
    With no working day in that span, everything goes on the end date. Days after the
    completion date drop out (what was spread before it stays)."""
    if not duty.hours:
        return {}
    end = max(duty.end, duty.start)
    days, day = [], duty.start
    while day <= end:
        if is_open(day):
            days.append(day)
        day += datetime.timedelta(days=1)
    days = days or [end]
    each = float(duty.hours) / len(days)
    return {d: each for d in days if not (duty.finished_on and d > duty.finished_on)}


def duty_periods(duties, is_open, period_minutes, by="week", development=False):
    """{(user_id, monday or date): periods} of assigned duties (or, with `development`, of
    development items), one decimal."""
    totals = defaultdict(float)
    for duty in duties:
        if duty.development != development:
            continue
        for day, hours in spread_duty(duty, is_open).items():
            key = week_start(day) if by == "week" else day
            totals[(duty.user_id, key)] += hours_to_periods(hours, period_minutes)
    return {k: round(v, 1) for k, v in totals.items()}


DUTY_WORDS = {"task": ("task", "tasks"), "subtask": ("subtask", "subtasks"), "activity": ("activity", "activities")}


def without_hours(duties, user_id, first, last):
    """"2 open tasks and 1 activity without planned hours" for one person and span, or ""."""
    counts = defaultdict(int)
    for d in duties:
        if d.user_id == user_id and d.hours is None and d.is_open_on(first, last):
            counts[d.kind] += 1
    parts = [f"{counts[k]} {DUTY_WORDS[k][0 if counts[k] == 1 else 1]}" for k in DUTY_WORDS if counts[k]]
    if not parts:
        return ""
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"{text} without planned hours"


# --- Availability ----------------------------------------------------------------------------


def overlaps(start, end, other_start, other_end):
    return start <= other_end and other_start <= end


def absences_in_week(absences, user_id, monday):
    """Away entries for one user that touch the calendar week starting `monday` (any overlap)."""
    sunday = monday + datetime.timedelta(days=6)
    return [a for a in absences if a.user_id == user_id and overlaps(a.start, a.end, monday, sunday)]


def is_away(absences, user_id, monday):
    return bool(user_id) and bool(absences_in_week(absences, user_id, monday))


# --- Checks --------------------------------------------------------------------------------


def _name(profiles, uid):
    p = profiles.get(uid)
    return (p.name if p and p.name else "Someone") if uid else "nobody"


def check_slots(slots, profiles, absences):
    """Checks 1, 2, 4 and 5 for each row. Returns a list of Issues (unsorted)."""
    issues = []
    for s in slots:
        where = f"{s.batch_code}, week of {s.week:%d %b}: {s.topic}"
        if not s.main_id:
            issues.append(Issue(RED, "unassigned", f"No main {{term:tier.instructor:lower}} for {where}", s.batch_code, s.row_id,
                                week=s.week, action="Assign"))
        if s.main_id and s.standby_id and s.main_id == s.standby_id:
            issues.append(Issue(AMBER, "same_standby", f"Standby is the same person as main for {where}",
                                s.batch_code, s.row_id, s.main_id, s.week, "Choose standby"))
        elif s.main_id and not s.standby_id:
            issues.append(Issue(AMBER, "no_standby", f"No standby {{term:tier.instructor:lower}} for {where}", s.batch_code, s.row_id,
                                s.main_id, s.week, "Choose standby"))
        if s.main_id and is_away(absences, s.main_id, s.week):
            standby_free = s.standby_id and s.standby_id != s.main_id and not is_away(absences, s.standby_id, s.week)
            if standby_free:
                issues.append(Issue(AMBER, "away", f"{_name(profiles, s.main_id)} is away; use the standby, "
                                    f"{_name(profiles, s.standby_id)}, for {where}", s.batch_code, s.row_id,
                                    s.main_id, s.week, "Review"))
            else:
                issues.append(Issue(RED, "both_away", f"Main and standby are both away (or there is no standby) "
                                    f"for {where}", s.batch_code, s.row_id, s.main_id, s.week, "Reassign"))
        for uid, role in ((s.main_id, "main"), (s.standby_id, "standby")):
            if not uid or (role == "standby" and uid == s.main_id):
                continue
            prof = profiles.get(uid)
            if prof is not None and not (prof.qualified & s.domain_ids):
                issues.append(Issue(AMBER, "cross_domain", f"{_name(profiles, uid)} ({role}) is covering outside "
                                    f"their domains for {where}", s.batch_code, s.row_id, uid, s.week, "Review"))
    return issues


def check_overload(slots, profiles, amber_pct, red_pct, duties=None, development=None):
    """Check 3: every instructor-week with teaching, assigned duties or development items whose
    real load is above the thresholds. `duties`, `development`: {(user_id, monday): periods}."""
    issues = []
    contact, duties, development = contact_by_week(slots), duties or {}, development or {}
    weeks = set(contact) | {k for k, v in duties.items() if v} | {k for k, v in development.items() if v}
    for uid, week in sorted(weeks, key=lambda k: (k[1], k[0])):
        prof = profiles.get(uid) or Profile(uid)
        wl = week_load(prof, week, contact.get((uid, week), 0), amber_pct, red_pct, duties.get((uid, week), 0),
                       development.get((uid, week), 0))
        if wl.level == OK:
            continue
        level = RED if wl.level == OVER else AMBER
        issues.append(Issue(level, "overload", f"{_name(profiles, uid)} is at {wl.pct}% of capacity in the week "
                            f"of {week:%d %b} ({wl.load:g} of {wl.capacity} periods)", user_id=uid, week=week,
                            action="See load"))
    return issues


def run_checks(slots, profiles, absences, amber_pct, red_pct, duties=None, development=None):
    """All five checks, worst first (red before amber, then earliest week)."""
    issues = check_slots(slots, profiles, absences) + check_overload(slots, profiles, amber_pct, red_pct, duties,
                                                                     development)
    far = datetime.date.max
    issues.sort(key=lambda i: (LEVEL_ORDER[i.level], i.week or far, i.batch_code, i.kind))
    return issues


def issues_for_batch(issues, slots, batch_code):
    """The issues that belong on one batch's pages: the checks on its own rows, and every
    overload this batch adds teaching to (an overload is about a person and a week, so it
    carries no batch code of its own). The batch page, the assignments page and the go-live
    warning all count through this one function, so their numbers agree with Capacity."""
    teaching = {(s.main_id, s.week) for s in slots if s.batch_code == batch_code and s.main_id}
    return [i for i in issues
            if i.batch_code == batch_code or (i.kind == "overload" and (i.user_id, i.week) in teaching)]


def count_levels(issues):
    return {RED: sum(1 for i in issues if i.level == RED), AMBER: sum(1 for i in issues if i.level == AMBER)}


def validate_pair(main_id, standby_id):
    """Plain-words error for an assignment pair, or "" when it is fine."""
    if main_id and standby_id and main_id == standby_id:
        return "The standby must be a different person from the main."
    return ""


# --- Coverage ------------------------------------------------------------------------------


def coverage(slots, domain_of):
    """Periods per top-level domain and per sub-domain.

    `domain_of` maps a slot to (top_domain_id, sub_id or None). Returns
    {top_id: {"periods": n, "subs": {sub_id: n}}}.
    """
    out = {}
    for s in slots:
        top, sub = domain_of(s)
        entry = out.setdefault(top, {"periods": 0, "subs": defaultdict(int)})
        entry["periods"] += s.periods
        if sub:
            entry["subs"][sub] += s.periods
    return out


def periods_to_hours(periods, period_minutes):
    return round(periods * (period_minutes or 0) / 60, 1)


# --- Batch lifecycle -------------------------------------------------------------------------

MOVES = {
    ("draft", "pending_approval"): "submit",
    ("pending_approval", "live"): "approve",
    ("pending_approval", "draft"): "return",
    ("live", "closed"): "close",
}

MOVE_LABELS = {
    "submit": "Send for approval",
    "approve": "Approve and go live",
    "return": "Send back to draft",
    "close": "Close {term:batch:lower}",
}


def allowed_moves(status):
    """[(target_status, move_key)] allowed from `status`."""
    return [(to, key) for (frm, to), key in MOVES.items() if frm == status]


def can_move(status, target):
    return (status, target) in MOVES


# --- Onboarding names and exports --------------------------------------------------------------


def slug_code(code):
    keep = "".join(ch if ch.isalnum() else "-" for ch in (code or "").strip().lower())
    while "--" in keep:
        keep = keep.replace("--", "-")
    return keep.strip("-")


def default_names(code, word="Batch"):
    """Default external group, vault collection and chat channel names for a batch code.
    `word` is the site's own word for a batch, used in the one name people read."""
    slug = slug_code(code)
    return {
        "external_group": f"batch-{slug}",
        "vault_collection": f"{word} {(code or '').strip()}",
        "chat_channel": f"batch-{slug}",
    }


def safe_cell(value):
    """Spreadsheet-safe text: a leading = + - @ (or tab/CR) cannot start a formula."""
    text = "" if value is None else str(value)
    if text and text[0] in "=+-@\t\r":
        return "'" + text
    return text


EXPORTS = {
    "directory": ("group", "Directory group list"),
    "vault": ("collection", "Vault collection sheet"),
    "chat": ("channel", "Chat channel list"),
}
# The feature each onboarding list belongs to, and the batch field that names its target.
EXPORT_FEATURES = {"directory": "sso", "vault": "vault", "chat": "chat"}
NAME_FEATURES = {"external_group": "sso", "vault_collection": "vault", "chat_channel": "chat"}


def export_rows(kind, names, members):
    """Header plus rows for one onboarding download.

    `names` has external_group / vault_collection / chat_channel; `members` is a list of
    dicts with username, display_name, external_id. Members who have left are not passed in.
    """
    target = {"directory": names["external_group"], "vault": names["vault_collection"],
              "chat": names["chat_channel"]}[kind]
    header = [EXPORTS[kind][0], "username", "display_name"] + (["external_id"] if kind == "vault" else [])
    rows = [header]
    for m in members:
        row = [target, m.get("username", ""), m.get("display_name", "")]
        if kind == "vault":
            row.append(m.get("external_id", ""))
        rows.append([safe_cell(c) for c in row])
    return rows


# --- Database gathering (thin; everything above is pure) -----------------------------------------


DEFAULT_MAX_PERIODS = 30


def profile_for(user, site, profile=None):
    """Plain Profile for a user; site defaults when they have no instructor profile yet."""
    if profile is None:
        return Profile(user.pk, user.name, DEFAULT_MAX_PERIODS, site.default_prep_pct,
                       site.default_admin_periods, set(), site.default_dev_periods)
    return Profile(
        user.pk,
        user.name,
        profile.max_periods_per_week,
        profile.effective_prep_pct(site),
        profile.effective_admin_periods(site),
        {d.pk for d in profile.qualified_domains.all()},
        profile.effective_dev_periods(site),
    )


def instructors():
    from accounts.models import User

    return User.objects.filter(is_active=True, tier="instructor").order_by("display_name", "username")


def gather_profiles(site, users=None):
    from .models import InstructorProfile

    users = list(users if users is not None else instructors())
    found = {
        p.user_id: p
        for p in InstructorProfile.objects.filter(user__in=users).prefetch_related("qualified_domains")
    }
    return {u.pk: profile_for(u, site, found.get(u.pk)) for u in users}


def active_batches():
    from .models import Batch

    return Batch.objects.exclude(status=Batch.Status.CLOSED).select_related("course_version__course")


def teaching_day_test(site, first, last):
    """`is_open(date)` for `place_row`: a date has teaching when it has periods in the week
    pattern, no closed-day rule covers it and it is not a holiday; the same test as the course
    timetable's `day_status` (a test keeps the two in step). Holidays are read once."""
    budget = teaching_day_budget(site, first, last)
    return lambda day: budget(day) > 0


def teaching_day_budget(site, first, last):
    """`budget(date)`: teaching periods of a date (0 when it has no teaching), by the same rule
    as `teaching_day_test`. Holidays are read once."""
    holidays = holidays_between(first, last)
    return lambda day: day_budget(day, site.week_pattern, site.closed_day_rules, holidays)


def gather_slots(batches, site=None):
    """Slots for every (non-removed) syllabus row of the given batches, each on its date by the
    course timetable's rule (`place_row`), its periods laid on that day and the following
    teaching days of its week (`lay_week`), as the timetable lays them."""
    from courses.dayspread import lay_week
    from courses.models import TopicRow
    from org.models import SiteSettings

    from .models import Assignment

    batches = list(batches)
    if not batches:
        return []
    site = site or SiteSettings.get()
    by_version = defaultdict(list)
    for b in batches:
        by_version[b.course_version_id].append(b)
    rows = (
        TopicRow.objects.filter(week__version_id__in=by_version.keys())
        .exclude(change_status="removed")
        .select_related("week", "domain")
    )
    assigned = {
        (a.batch_id, a.topic_row_id): a for a in Assignment.objects.filter(batch__in=batches)
    }
    rows = sorted(rows, key=lambda r: (r.week.version_id, r.week.number, r.day, r.order, r.pk))
    last_week = max((r.week.number for r in rows), default=1)
    budget = teaching_day_budget(site, min(b.start_date for b in batches),
                                 max(b.start_date for b in batches) + datetime.timedelta(weeks=max(last_week, 1)))
    by_week = defaultdict(list)
    for r in rows:
        by_week[(r.week.version_id, r.week.number)].append(r)
    slots = []
    for (version_id, number), week_rows in by_week.items():
        for b in by_version[version_id]:
            # The teaching days of this batch's week window and their periods, then the rows on them.
            open_days = [(d, budget(d)) for d in week_window(b.start_date, number)]
            open_days = [(d, p) for d, p in open_days if p > 0]
            laid = lay_week([(r.pk, r.day, r.total_periods) for r in week_rows], [p for _, p in open_days])
            for r in week_rows:
                a = assigned.get((b.pk, r.pk))
                if r.pk in laid:
                    shares = tuple((open_days[i][0], p) for i, p in laid[r.pk])
                    date, placed = shares[0][0], True
                else:
                    date, placed = place_row(b.start_date, number, r.day, {d for d, _ in open_days}.__contains__)
                    shares = ((date, r.total_periods),)
                slots.append(Slot(
                    batch_id=b.pk, batch_code=b.code, row_id=r.pk, topic=r.topic, domain_id=r.domain_id,
                    week=week_start(date), date=date, placed=placed,
                    periods=r.total_periods, main_id=a.main_instructor_id if a else None,
                    standby_id=a.standby_instructor_id if a else None, domain_parent_id=r.domain.parent_id,
                    sub_domain_id=r.sub_domain_id, assignment_id=a.pk if a else None, shares=shares,
                ))
    slots.sort(key=lambda s: (s.date, s.batch_code, s.row_id))
    return slots


def gather_absences(start=None, end=None):
    from org.models import LeaveEntry
    from org.terms import all_terms

    terms = all_terms()
    qs = LeaveEntry.objects.exclude(status=LeaveEntry.Status.AVAILABLE)
    if start:
        qs = qs.filter(end__gte=start)
    if end:
        qs = qs.filter(start__lte=end)
    return [
        Absence(e.user_id, e.start, e.end, e.status, terms.get(f"leave.{e.status}", e.get_status_display()))
        for e in qs
    ]


def holidays_between(start, end):
    from org.models import Holiday

    return set(Holiday.objects.filter(date__gte=start, date__lte=end).values_list("date", flat=True))


def site_week_budget(site, monday):
    return week_budget(monday, site.week_pattern, site.closed_day_rules,
                       holidays_between(monday, monday + datetime.timedelta(days=6)))


def gather_duties():
    """Duty for every task, subtask and activity that has a person: three queries.

    A task's own hours are what is left after its subtasks' hours (never below 0), so hours
    given to a subtask count once, for the subtask's assignee. A subtask runs from its task's
    start to its own target date (or the task's). A finished task or subtask without a
    recorded completion date stops at the day it was last changed."""
    from planner.models import Activity, Subtask, Task

    def done_on(row, finished):
        if not finished:
            return None
        return row["finished_on"] or row["updated_at"].date()

    tasks, subs, acts = Task.objects.all(), Subtask.objects.all(), Activity.objects.all()
    carved = defaultdict(float)
    sub_rows = list(subs.values("task_id", "title", "assignee_id", "status", "target_date", "planned_hours",
                                "finished_on", "updated_at", "task__assignee_id", "task__start_date",
                                "task__target_date", "task__planned_hours", "task__status", "task__finished_on",
                                "task__updated_at", "task__development"))
    duties = []
    for r in sub_rows:
        if r["planned_hours"] is None:
            if r["task__planned_hours"] is not None:
                continue  # part of its task's hours, which count for the task's assignee
        else:
            carved[r["task_id"]] += float(r["planned_hours"])
        own = done_on(r, r["status"] == "done")
        parent = done_on({"finished_on": r["task__finished_on"], "updated_at": r["task__updated_at"]},
                         r["task__status"] in ("completed", "closed"))
        finished = min(d for d in (own, parent) if d) if (own or parent) else None
        duties.append(Duty(r["assignee_id"] or r["task__assignee_id"], "subtask", r["title"], r["task__start_date"],
                           r["target_date"] or r["task__target_date"],
                           float(r["planned_hours"]) if r["planned_hours"] is not None else None, finished,
                           r["task__development"]))
    for r in tasks.values("id", "title", "assignee_id", "start_date", "target_date", "planned_hours", "status",
                          "finished_on", "updated_at", "development", "target_domain_id"):
        hours = r["planned_hours"]
        if hours is not None:
            hours = max(float(hours) - carved.get(r["id"], 0), 0)
        duties.append(Duty(r["assignee_id"], "task", r["title"], r["start_date"], r["target_date"], hours,
                           done_on(r, r["status"] in ("completed", "closed")), r["development"],
                           r["target_domain_id"]))
    for r in acts.values("owner_id", "title", "start_date", "end_date", "planned_hours"):
        duties.append(Duty(r["owner_id"], "activity", r["title"], r["start_date"], r["end_date"],
                           float(r["planned_hours"]) if r["planned_hours"] is not None else None))
    return [d for d in duties if d.user_id]


def duty_periods_for(site, duties, by="week", development=False):
    """`duty_periods` with the site's teaching-day test and period length (one holiday query)."""
    duties = [d for d in duties if d.hours and d.development == development]
    if not duties:
        return {}
    first = min(d.start for d in duties)
    last = max(max(d.end, d.start) for d in duties)
    return duty_periods(duties, teaching_day_test(site, first, last), site.period_minutes, by, development)


class Snapshot:
    """Everything the capacity screens need, read once."""

    def __init__(self, site, batches=None):
        self.site = site
        self.batches = list(batches if batches is not None else active_batches())
        self.profiles = gather_profiles(site)
        self.slots = gather_slots(self.batches, site)
        self.absences = gather_absences()
        self.duties = gather_duties()
        self.duty_weeks = duty_periods_for(site, self.duties)
        self.dev_weeks = duty_periods_for(site, self.duties, development=True)
        self.amber, self.red = site.overload_amber_pct, site.overload_red_pct

    def issues(self):
        if not hasattr(self, "_issues"):
            from org.terms import all_terms, resolve_terms

            # The pure checks write {term:...} for words an organisation may rename.
            terms = all_terms()
            self._issues = run_checks(self.slots, self.profiles, self.absences, self.amber, self.red,
                                      self.duty_weeks, self.dev_weeks)
            for issue in self._issues:
                issue.message = resolve_terms(issue.message, terms=terms)
        return self._issues

    def batch_issues(self, batch):
        return issues_for_batch(self.issues(), self.slots, batch.code)

    def loads(self, week):
        return loads_for_week(self.profiles, self.slots, week, self.amber, self.red, self.duty_weeks, self.dev_weeks)

    def week_load(self, profile, week):
        """One person's load in one week (teaching from these slots, plus assigned duties)."""
        contact = sum(s.periods_in_week(week) for s in self.slots if s.main_id == profile.user_id)
        key = (profile.user_id, week)
        return week_load(profile, week, contact, self.amber, self.red, self.duty_weeks.get(key, 0),
                         self.dev_weeks.get(key, 0))
