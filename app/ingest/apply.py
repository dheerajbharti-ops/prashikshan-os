"""Appliers: turn parsed rows into records, matched on each kind's natural key.

    outcome = run_import("roster", rows, actor, commit=False)   # preview: nothing is kept
    outcome = run_import("roster", rows, actor, commit=True)    # apply

Each row comes back as new / changed / unchanged / error with plain-language details.
Rules: never delete anything; empty optional cells never clear saved values; teaching
assignments are never touched.
"""
import datetime
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q

from accounts.audit import audit
from accounts.models import Tier
from capacity.models import Assignment, Batch, Enrollment, InstructorProfile
from courses.models import CatalogueGroup, CatalogueTopic, Course, CourseVersion, Domain, TopicRow, Week
from org.models import Department, LeaveEntry
from org.terms import term, term_form
from planner.models import Activity, Category

User = get_user_model()


class RowProblem(Exception):
    def __init__(self, column, found, expected):
        super().__init__(expected)
        self.column, self.found, self.expected = column, found, expected


class _Rollback(Exception):
    pass


def _show(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, datetime.time):
        return value.strftime("%H:%M")
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return ", ".join(_show(v) for v in value) or "—"
    if isinstance(value, User):
        return value.username
    if isinstance(value, CourseVersion):
        return str(value)
    if isinstance(value, Domain):
        return value.code
    if isinstance(value, Department):
        return value.code
    return str(value)


def _date(value):
    return datetime.date.fromisoformat(value) if value else None


def _time(value):
    return datetime.time.fromisoformat(value) if value else None


def _same(a, b):
    if hasattr(a, "pk") and hasattr(b, "pk"):
        return a.pk == b.pk
    return a == b


class Upsert:
    """Create or update one record and remember what changed."""

    def __init__(self, labels):
        self.labels = labels
        self.changes = []
        self.created = False
        self.detail = ""  # one line for the preview, for example how a new person signs in
        self.action = ""  # topic_links only: link, change, clear, same or blank

    def apply(self, obj, desired, keep_blank=True):
        """Set fields on obj. With keep_blank, None/"" in `desired` leaves the saved value alone."""
        dirty = False
        for name, new in desired.items():
            if self.created:
                setattr(obj, name, new)
                dirty = True
                continue
            if keep_blank and (new is None or new == ""):
                continue
            old = getattr(obj, name)
            if not _same(old, new):
                if not self.created:
                    self.changes.append({"field": self.labels.get(name, name), "old": _show(old), "new": _show(new)})
                setattr(obj, name, new)
                dirty = True
        return dirty

    def note(self, field, old, new):
        self.changes.append({"field": field, "old": _show(old), "new": _show(new)})


class Context:
    def __init__(self, actor):
        self.actor = actor
        self.notes = []  # things worth telling the user once, for example "adds course X"

    def tell(self, text):
        if text not in self.notes:
            self.notes.append(text)


def _user(username, column, ctx, required=True):
    if not username:
        return None
    user = User.objects.filter(username__iexact=username).first()
    if user is None and required:
        raise RowProblem(column, username, "the user name of someone already in the system (import the roster first)")
    return user


def default_sign_in():
    """How a person made by an import signs in when the file does not say: through the
    directory when directory sign-on is on, otherwise with a password kept here."""
    from directory.service import sign_on_offered

    return "directory" if sign_on_offered() else "local"


def _new_account(username, display_name, tier, ctx, sign_in=None, supervisor=False, coordinator=False):
    """A person created by an import. `sign_in` is "local" or "directory" (default: see
    default_sign_in). No usable password is stored here: a local person gets a temporary one on a
    first sign-in slip that a Super Admin makes after applying. Audited one by one."""
    if sign_in is None:
        sign_in = "directory" if settings.FEATURES.get("sso") else "local"
    source = User.Source.SSO if sign_in == "directory" else User.Source.LOCAL
    user = User(username=username, display_name=display_name, tier=tier, source=source,
                is_supervisor=supervisor, is_coordinator=coordinator)
    user.set_unusable_password()
    user.save()
    if source == User.Source.LOCAL:
        # Nobody can sign in with this account yet: say so, once, with the way forward.
        ctx.tell("New people who sign in with a local account get no password yet, so they cannot sign in until you give "
                 "them one. After applying, select Make first sign-in slips: each person gets a slip with a temporary password.")
    audit(ctx.actor, "user.create", user, after={"tier": tier, "source": source},
          summary=f"Created by an import: {username}"[:255])
    return user


# --------------------------------------------------------------------------- kinds


def _roster(v, ctx):
    labels = {"display_name": "Name", "title": "Title", "department": term("department"),
              "max_periods_per_week": "Most periods a week", "prep_pct": "Preparation %",
              "admin_periods_per_week": "Admin periods a week", "dev_periods_per_week": "Development periods a week"}
    dept = None
    if v["department"]:
        dept = Department.objects.filter(code__iexact=v["department"]).first()
        if dept is None:
            known = ", ".join(Department.objects.values_list("code", flat=True)) or "none yet"
            raise RowProblem("department", v["department"], f"{term_form('department', 'a')} code that exists (known: {known})")
    domains = []
    for code in v["qualified_domains"]:
        d = Domain.objects.filter(code__iexact=code).first()
        if d is None:
            raise RowProblem("qualified_domains", code, "domain codes that exist in Courses, separated by ;")
        domains.append(d)
    up = Upsert(labels)
    user = User.objects.filter(username__iexact=v["username"]).first()
    wanted = v.get("sign_in") or ""
    if wanted == "directory" and not settings.FEATURES.get("sso"):
        raise RowProblem("sign_in", "directory", "local: this edition has no directory sign-on")
    if user is None:
        way = wanted or default_sign_in()
        user = _new_account(v["username"], v["display_name"], Tier.INSTRUCTOR, ctx, sign_in=way,
                            supervisor=v.get("supervisor") is True, coordinator=v.get("coordinator") is True)
        up.created = True
        up.detail = ("Signs in with their organisation account (no password)" if way == "directory"
                     else "Signs in with a local account (temporary password on a slip)")
        flags = [term(f"flag.{f}") for f in ("supervisor", "coordinator") if getattr(user, f"is_{f}")]
        if flags:
            up.detail += ". " + " + ".join(flags)
        if way == "directory":
            ctx.tell("People who sign in with their organisation account get their access from their directory groups "
                     "each time they sign in; the role set here is where they start.")
    elif user.tier == Tier.STUDENT:
        raise RowProblem("username", v["username"], f"{term_form('tier.instructor', 'a')}; this user name belongs to {term_form('tier.student', 'a')}")
    else:
        if wanted and (wanted == "directory") != (user.source == User.Source.SSO):
            ctx.tell("The sign_in column only applies to new people: people already in the system keep how they sign in.")
        if user.source == User.Source.LOCAL:  # a directory person's access comes from their groups
            for flag in ("supervisor", "coordinator"):
                if v.get(flag) in (True, False):
                    labels[f"is_{flag}"] = term(f"flag.{flag}")
    desired = {"display_name": v["display_name"], "title": v["title"], "department": dept}
    if not up.created and user.source == User.Source.LOCAL:
        desired.update({f"is_{f}": v[f] for f in ("supervisor", "coordinator") if v.get(f) in (True, False)})
    if up.apply(user, desired, keep_blank=True):
        user.save()
    profile = InstructorProfile.objects.filter(user=user).first()
    if profile is None:
        profile = InstructorProfile(user=user, max_periods_per_week=v["max_periods_per_week"] or 30,
                                    prep_pct=v["prep_pct"], admin_periods_per_week=v["admin_periods_per_week"],
                                    dev_periods_per_week=v.get("dev_periods_per_week"))
        profile.save()
        if not up.created:
            up.note(f"{term('tier.instructor')} profile", None, "added")
    elif up.apply(profile, {"max_periods_per_week": v["max_periods_per_week"], "prep_pct": v["prep_pct"],
                            "admin_periods_per_week": v["admin_periods_per_week"],
                            "dev_periods_per_week": v.get("dev_periods_per_week")}):
        profile.save()
    if domains:
        old = sorted(profile.qualified_domains.values_list("code", flat=True))
        new = sorted(d.code for d in domains)
        if old != new:
            profile.qualified_domains.set(domains)
            if not up.created:
                up.note("Domains", old, new)
    return user.username, up


def _training_plan(v, ctx):
    labels = {"course_version": "Course", "start_date": "Start", "end_date": "End", "strength": "Strength",
              "senior_instructor": term("senior_instructor"), "assistant_instructor": term("assistant_instructor")}
    course = Course.objects.filter(code__iexact=v["course_code"]).first()
    if course is None:
        raise RowProblem("course_code", v["course_code"], "the code of a course in Courses (import its syllabus first)")
    if v["version"]:
        version = course.versions.filter(label__iexact=v["version"]).first()
        if version is None:
            known = ", ".join(course.versions.values_list("label", flat=True)) or "none"
            raise RowProblem("version", v["version"], f"a version of {course.code} (known: {known})")
    else:
        version = course.current_version
        if version is None:
            raise RowProblem("course_code", v["course_code"], "a course that has a current version")
    people = {}
    for col in ("senior_instructor", "assistant_instructor"):
        person = _user(v[col], col, ctx)
        if person is not None and not person.is_staff_tier:
            raise RowProblem(col, v[col], f"the user name of {term_form('tier.instructor', 'a')}")
        people[col] = person
    up = Upsert(labels)
    batch = Batch.objects.filter(code__iexact=v["batch_code"]).first()
    desired = {"course_version": version, "start_date": _date(v["start_date"]), "end_date": _date(v["end_date"]),
               "strength": v["strength"], **people}
    if batch is None:
        batch = Batch(code=v["batch_code"])
        up.created = True
        desired["strength"] = v["strength"] or 0
    elif batch.course_version_id != version.pk and Assignment.objects.filter(batch=batch).exists():
        raise RowProblem("course_code", v["course_code"],
                         f"the same course and version as before: this {term_form('batch', 'lower')} already has teaching assignments, "
                         "so change its course on its own page instead")
    if up.apply(batch, desired) or up.created:
        batch.save()
    return batch.code, up


def _students(v, ctx):
    batch = Batch.objects.filter(code__iexact=v["batch_code"]).first()
    if batch is None:
        raise RowProblem("batch_code", v["batch_code"], f"the code of {term_form('batch', 'a')} (import the training plan first)")
    user = User.objects.filter(username__iexact=v["username"]).first()
    if user is None:
        user = _new_account(v["username"], v["display_name"], Tier.STUDENT, ctx)
        ctx.tell(f"New {term_form('tier.student', 'lower')} accounts are created for people not yet in the system.")
    elif user.tier and user.tier != Tier.STUDENT:
        raise RowProblem("username", v["username"], f"{term_form('tier.student', 'a')}; this user name belongs to a member of staff")
    elif not user.tier:
        user.tier = Tier.STUDENT
        user.save(update_fields=["tier", "updated_at"])
        audit(ctx.actor, "user.role_change", user, {"tier": ""}, {"tier": Tier.STUDENT},
              summary=f"Given the {term_form('tier.student', 'lower')} role by an import: {user.username}"[:255])
    up = Upsert({"display_name": "Name", "external_id": "Reference", "student": "Account",
                 "lab_username": "Lab user name"})
    enrollment = Enrollment.objects.filter(batch=batch, username__iexact=v["username"]).first()
    if enrollment is None:
        enrollment = Enrollment(batch=batch, username=user.username)
        up.created = True
    old_lab = enrollment.lab_username
    if up.apply(enrollment, {"display_name": v["display_name"] or user.display_name,
                             "external_id": v["external_id"], "student": user,
                             "lab_username": (v.get("lab_username") or "").strip()}) or up.created:
        if enrollment.lab_username and Enrollment.objects.filter(
                batch=batch, lab_username__iexact=enrollment.lab_username).exclude(pk=enrollment.pk).exists():
            raise RowProblem("lab_username", enrollment.lab_username,
                             f"a {term_form('lab', 'lower')} user name no one else in this {term_form('batch', 'lower')} uses")
        if enrollment.lab_username != old_lab:
            enrollment.lab_vault_at = None
        enrollment.save()
    return f"{batch.code} · {user.username}", up


def _leave(v, ctx):
    user = _user(v["username"], "username", ctx)
    up = Upsert({"status": "Status", "notes": "Notes"})
    start, end = _date(v["start_date"]), _date(v["end_date"])
    entry = LeaveEntry.objects.filter(user=user, start=start, end=end).first()
    if entry is None:
        entry = LeaveEntry(user=user, start=start, end=end)
        up.created = True
    if up.apply(entry, {"status": v["status"], "notes": v["notes"]}) or up.created:
        entry.save()
    return f"{user.username} {start:%Y-%m-%d} to {end:%Y-%m-%d}", up


def _domain(code, column):
    if not code:
        return None
    d = Domain.objects.filter(Q(code__iexact=code) | Q(name__iexact=code)).first()
    if d is None:
        known = ", ".join(Domain.objects.filter(parent__isnull=True).values_list("code", flat=True)[:12]) or "none yet"
        raise RowProblem(column, code, f"a domain code that exists (known: {known})")
    return d


def _draft_check(v, ctx):
    """Someone other than a Super Admin imports only into a training-plan draft they may edit."""
    actor = ctx.actor
    if actor is None or actor.is_super_admin:
        return
    from courses.plan_changes import editable_draft

    course = Course.objects.filter(code__iexact=v["course_code"]).first()
    if course is None:
        raise RowProblem("course_code", v["course_code"], "a course that exists (a Super Admin adds new courses)")
    version = course.versions.filter(label__iexact=v["version"]).first()
    if version is None or editable_draft(actor, version) is None:
        raise RowProblem("version", v["version"], "the name of a training-plan draft you may change (start a change "
                                                  "on the batch's page first; the draft's name is shown there)")


def _syllabus(v, ctx):
    _draft_check(v, ctx)
    domain = _domain(v["domain"], "domain")
    sub = _domain(v["sub_domain"], "sub_domain")
    course = Course.objects.filter(code__iexact=v["course_code"]).first()
    if course is None:
        course = Course.objects.create(code=v["course_code"].upper(), title=v["course_title"] or v["course_code"].upper())
        ctx.tell(f"Adds the new course {course.code}.")
    version = course.versions.filter(label__iexact=v["version"]).first()
    if version is None:
        version = CourseVersion.objects.create(course=course, label=v["version"],
                                               is_current=not course.versions.filter(is_current=True).exists())
        ctx.tell(f"Adds version {version.label} of {course.code}.")
    week, _ = Week.objects.get_or_create(version=version, number=v["week"])
    up = Upsert({"domain": "Domain", "sub_domain": "Sub-domain", "topic": "Topic", "detail": "Detail",
                 "t_periods": term("period.t"), "d_periods": term("period.d"), "p_periods": term("period.p"),
                 "e_periods": term("period.e")})
    row = TopicRow.objects.filter(week=week, day=v["day"], order=v["order"]).first()
    if row is None:
        row = TopicRow(week=week, day=v["day"], order=v["order"])
        up.created = True
    desired = {"domain": domain, "topic": v["topic"], "t_periods": v["theory"], "d_periods": v["demonstration"],
               "p_periods": v["practical"], "e_periods": v["evaluation"]}
    if sub is not None:
        desired["sub_domain"] = sub
    if v["detail"]:
        desired["detail"] = v["detail"]
    if up.apply(row, desired) or up.created:
        row.save()
    return f"{course.code} {version.label} · week {v['week']} day {v['day']} #{v['order']}", up


def _activities(v, ctx):
    wanted = v["category"]
    category = Category.objects.filter(Q(key__iexact=wanted) | Q(label__iexact=wanted)).first()
    if category is None:
        known = ", ".join(Category.objects.values_list("label", flat=True)) or "none yet"
        raise RowProblem("category", wanted, f"a category from the Planner (known: {known})")
    if ctx.actor is None:
        raise RowProblem("title", v["title"], "an import made by a signed-in person, who becomes the owner")
    start = _date(v["start_date"])
    up = Upsert({"category": "Category", "end_date": "End", "start_time": "From", "end_time": "To",
                 "venue": "Venue", "resource_person": "Resource person", "notes": "Notes"})
    activity = Activity.objects.filter(title__iexact=v["title"], start_date=start).first()
    if activity is None:
        activity = Activity(title=v["title"], start_date=start, owner=ctx.actor)
        up.created = True
    desired = {"category": category, "end_date": _date(v["end_date"]) or start,
               "start_time": _time(v["start_time"]), "end_time": _time(v["end_time"]),
               "venue": v["venue"], "resource_person": v["resource_person"], "notes": v["notes"]}
    if up.apply(activity, desired) or up.created:
        activity.save()
    return f"{activity.title} · {start:%Y-%m-%d}", up


def _catalogue(v, ctx):
    from django.db.models import Max

    from org.terms import term_form

    instructor = None
    if v["instructor"]:
        instructor = _user(v["instructor"], "instructor", ctx)
        if not instructor.is_instructor:
            raise RowProblem("instructor", v["instructor"], f"the user name of {term_form('tier.instructor', 'a')}")
    group = CatalogueGroup.objects.filter(name__iexact=v["group"]).first()
    if group is None:
        last = CatalogueGroup.objects.aggregate(m=Max("order"))["m"] or 0
        group = CatalogueGroup.objects.create(name=v["group"], order=last + 1)
        ctx.tell(f"Adds the new {term_form('catalogue.group', 'lower')} “{group.name}”.")
    n = v.get("occurrence") or 1
    same = list(group.topics.filter(title__iexact=v["topic"]).order_by("order", "id"))
    up = Upsert({"planned_hours": "Planned hours", "lead_instructor": term("tier.instructor"), "notes": "Notes",
                 "sub_topics": term_form("catalogue.sub_topic", "plural")})
    topic = same[n - 1] if len(same) >= n else None
    if topic is None:
        last = group.topics.aggregate(m=Max("order"))["m"] or 0
        topic = CatalogueTopic(group=group, title=v["topic"], order=last + 1)
        up.created = True
    # Empty cells leave what is saved alone (None and "" are skipped for a topic that exists).
    desired = {"planned_hours": Decimal(v["planned_hours"]) if v["planned_hours"] else None,
               "lead_instructor": instructor, "notes": v["notes"],
               "sub_topics": v["sub_topics"] or ([] if up.created else None)}
    if up.apply(topic, desired) or up.created:
        topic.save()
    return f"{group.name} · {topic.title}" + (f" (the {_nth(n)})" if n > 1 else ""), up


def _topic_links(v, ctx):
    """One row of the mapping sheet: link, change or clear the row's catalogue topic. An empty cell
    leaves the row as it is; "-" removes its link."""
    from courses.catalogue import CLEAR_MARKS, TopicIndex

    if getattr(ctx, "topics", None) is None:
        ctx.topics = TopicIndex()
    index = ctx.topics
    row = TopicRow.objects.select_related("week__version__course").filter(pk=v["row id"]).first()
    if row is None:
        raise RowProblem("row id", v["row id"], "the row id of a course topic, as in the mapping sheet (download a "
                                                "new sheet if the courses were loaded again since)")
    version = row.week.version
    key = f"{version.course.code} {version.label} · week {row.week.number} · {row.topic}"
    up = Upsert({})
    label = "Linked to"
    current = row.catalogue_topic_id
    cell = v["catalogue topic"]
    if not cell:
        up.action = "blank"
        return key, up
    if cell in CLEAR_MARKS:
        if current is None:
            up.action = "same"
        else:
            up.action = "clear"
            up.note(label, index.name(current), None)
            TopicRow.objects.filter(pk=row.pk).update(catalogue_topic=None)
        return key, up
    topic_id, expected = index.find(cell)
    if topic_id is None:
        raise RowProblem("catalogue topic", cell, expected)
    if topic_id == current:
        up.action = "same"
        return key, up
    if current is None:
        up.action, up.created = "link", True
        up.detail = f"{label} “{index.name(topic_id)}”"
    else:
        up.action = "change"
        up.note(label, index.name(current), index.name(topic_id))
    TopicRow.objects.filter(pk=row.pk).update(catalogue_topic_id=topic_id)
    return key, up


def _nth(n):
    return {2: "second", 3: "third", 4: "fourth", 5: "fifth"}.get(n, f"number {n}")


HANDLERS = {
    "roster": _roster,
    "training_plan": _training_plan,
    "students": _students,
    "leave": _leave,
    "syllabus": _syllabus,
    "activities": _activities,
    "catalogue": _catalogue,
    "topic_links": _topic_links,
}

# Kinds applied in full or not at all: one row with a problem stops the whole file.
ALL_OR_NOTHING = ("topic_links",)
LINK_ACTIONS = ("link", "change", "clear", "same", "blank")


def run_import(kind, rows, actor, commit):
    """Process parsed rows. With commit=False everything is rolled back (a preview).

    Returns {"outcomes": [...], "counts": {...}, "notes": [...]}; each outcome is
    {"line", "key", "status", "changes", "errors"}.
    """
    handler = HANDLERS[kind]
    ctx = Context(actor)
    outcomes = []
    refused = False
    try:
        with transaction.atomic():
            for row in rows:
                line, values = row["line"], row["values"]
                try:
                    with transaction.atomic():
                        key, up = handler(values, ctx)
                except RowProblem as p:
                    outcomes.append({"line": line, "key": "", "status": "error", "changes": [],
                                     "errors": [{"line": line, "column": p.column, "found": str(p.found or ""),
                                                 "expected": p.expected}]})
                    continue
                except IntegrityError:
                    outcomes.append({"line": line, "key": "", "status": "error", "changes": [],
                                     "errors": [{"line": line, "column": "", "found": "a clash with a saved record",
                                                 "expected": "a row that does not repeat or contradict another"}]})
                    continue
                status = "new" if up.created else ("changed" if up.changes else "unchanged")
                outcomes.append({"line": line, "key": key, "status": status, "detail": up.detail,
                                 "changes": up.changes if status == "changed" else [], "errors": [],
                                 **({"action": up.action} if up.action else {})})
            refused = commit and kind in ALL_OR_NOTHING and any(o["status"] == "error" for o in outcomes)
            if not commit or refused:
                raise _Rollback
    except _Rollback:
        pass
    counts = {s: sum(1 for o in outcomes if o["status"] == s) for s in ("new", "changed", "unchanged", "error")}
    if kind in ALL_OR_NOTHING:
        counts.update({a: sum(1 for o in outcomes if o.get("action") == a) for a in LINK_ACTIONS})
    out = {"outcomes": outcomes, "counts": counts, "notes": ctx.notes}
    if refused:
        out["refused"] = True  # nothing was saved
    return out
