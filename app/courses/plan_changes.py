"""Changes to a batch's training plan, through three gates.

    lead instructor drafts and submits  ->  course lead recommends (or returns with a comment)
    ->  a supervisor who approves training plans approves (or returns with a comment)
    draft -> pending_recommendation -> pending_approval -> approved     (returned: back to the drafter)

The draft is a copy of the version the batch uses (`CourseVersion.is_draft`), edited with the
course pages while it is a draft or returned. On approval it becomes the course's current version
and the batch moves to it: its teaching assignments follow each topic by week, day and place.
The old version stays (history). A supervisor or a Super Admin may force any step with a reason
(`override`), but only once it was submitted and waits (for a recommendation or an approval).
Every step is audited and notified, and waits on the approver's Home.

Who may do what (all checked here; the views only call these):
    can_start(user, batch)      can_edit(user, change)      can_submit(user, change)
    can_recommend(user, change) can_approve(user, change)   can_override(user, change)
"""
from django.db import transaction
from django.utils import timezone

from accounts.audit import audit, snapshot
from accounts.models import Tier, User
from accounts.notify import notify
from accounts.permissions import is_course_lead, is_lead_instructor
from org.terms import term, term_form

from .models import CourseVersion, PlanChange, TopicRow, Week

S = PlanChange.Status


class GateError(Exception):
    """A step that is not allowed now; the message is plain words for the person."""


# --- who ----------------------------------------------------------------------------------------


def can_start(user, batch):
    if batch.status == "closed" or not user.is_authenticated:
        return False
    # Only the lead instructor or a course lead starts one (as the refusal in `start` says); the
    # Super Admin edits versions directly and may force a submitted change, but does not draft one.
    return is_lead_instructor(user, batch) or is_course_lead(user, batch)


def can_edit(user, change):
    """Edit the draft's weeks and topics: while it is a draft or returned, its lead instructor,
    its course leads, whoever started it, and a Super Admin."""
    if not change.editable or not user.is_authenticated:
        return False
    batch = change.batch
    return (user.is_super_admin or is_lead_instructor(user, batch) or is_course_lead(user, batch)
            or (change.created_by_id == user.pk and user.is_instructor and user.is_active))


def can_submit(user, change):
    return change.editable and (user.is_super_admin or is_lead_instructor(user, change.batch)
                                or (change.created_by_id == user.pk and can_edit(user, change)))


def can_recommend(user, change):
    """Recommend or return at the course lead's step."""
    return change.status == S.PENDING_RECOMMENDATION and is_course_lead(user, change.batch)


def can_approve(user, change):
    """Approve or return at the approver's step."""
    return change.status == S.PENDING_APPROVAL and user.can_approve_plans


WAITING = (S.PENDING_RECOMMENDATION, S.PENDING_APPROVAL)


def may_force(user):
    """Supervisors and Super Admins may force a stuck step (with a reason)."""
    return user.is_authenticated and user.is_active and (
        user.is_super_admin or (user.is_instructor and user.is_supervisor))


def can_override(user, change):
    """Force the change through, with a reason: only once it is submitted and waiting for a
    recommendation or an approval (not a draft, a returned change or a closed one)."""
    return change.status in WAITING and may_force(user)


def can_discard(user, change):
    return change.editable and (user.is_super_admin or can_submit(user, change))


def editable_draft(user, version):
    """The PlanChange whose draft is `version`, when `user` may edit it now; else None."""
    try:
        change = PlanChange.objects.select_related("batch").get(version=version) if version.is_draft else None
    except PlanChange.DoesNotExist:
        change = None
    return change if change is not None and can_edit(user, change) else None


def approvers():
    """Supervisors who approve training plans (any supervisor while nobody is marked)."""
    found = User.objects.filter(is_active=True, tier=Tier.INSTRUCTOR, is_supervisor=True)
    marked = found.filter(approves_plans=True)
    return list(marked if marked.exists() else found)


def override_watchers():
    """Who hears of any gate forced through (owner decision, applied to plan changes and to
    go-live alike): the plan approvers (every supervisor while none is marked) and the Super
    Admins. Callers add the people of the batch, drop duplicates and the one who forced it."""
    admins = User.objects.filter(is_active=True, tier=Tier.SUPER_ADMIN)
    found, seen = [], set()
    for person in approvers() + list(admins):
        if person.pk not in seen:
            seen.add(person.pk)
            found.append(person)
    return found


def add_people(people, more):
    """`people` followed by those of `more` not already in it (by pk)."""
    ids = {p.pk for p in people}
    out = list(people)
    for p in more:
        if p.pk not in ids:
            ids.add(p.pk)
            out.append(p)
    return out


# --- steps --------------------------------------------------------------------------------------


def _step(change, user, step, comment=""):
    change.history = list(change.history or []) + [{
        "at": timezone.now().isoformat(timespec="seconds"), "who": user.name, "step": step, "comment": comment}]


def _people(change):
    """Lead instructor, course leads and the batch's teaching staff (for news of a decision)."""
    from capacity.leads import staff_ids

    batch = change.batch
    ids = staff_ids(batch) | set(batch.course_leads.values_list("user_id", flat=True))
    if change.created_by_id:
        ids.add(change.created_by_id)
    return list(User.objects.filter(pk__in=ids, is_active=True))


def _course_leads(change):
    return [c.user for c in change.batch.course_leads.select_related("user") if c.user.is_active]


def _tell(people, actor, text, change):
    people = [p for p in people if p.pk != getattr(actor, "pk", None)]
    if people:
        notify(people, "plan_change", text[:255], f"/batches/{change.batch.code}/#plan-changes")


def _root(version):
    """The version a chain of approved changes started from: a draft made by a change carries
    the name of the version it was copied from, so a second change starts from the first one's
    base again and the name does not grow ("Revised-DEMO-01-1-DEMO-01-1")."""
    seen = set()
    while version.pk not in seen:
        seen.add(version.pk)
        change = PlanChange.objects.filter(version=version).select_related("base_version").first()
        if change is None or change.base_version is None:
            break
        version = change.base_version
    return version


def _label(base, batch):
    """"<first version>-<batch>-<n>", n the next free number for this course."""
    stem = f"{_root(base).label}-{batch.code}"[:34]
    taken = set(CourseVersion.objects.filter(course=base.course).values_list("label", flat=True))
    n = 1
    while f"{stem}-{n}" in taken:
        n += 1
    return f"{stem}-{n}"


def copy_weeks(source, target):
    """Copy the weeks and topics of `source` into `target`, as a new baseline (every row "same").
    Rows marked "removed" in `source` are not taught there (capacity leaves them out), so they are
    not copied: copied as "same" they came back to life, unassigned, as critical problems."""
    for week in source.weeks.order_by("number"):
        new_week = Week.objects.create(version=target, number=week.number, title=week.title)
        for row in week.rows.exclude(change_status=TopicRow.Change.REMOVED):
            items = list(row.framework_items.all())
            row.pk = None
            row.id = None
            row._state.adding = True
            row.week = new_week
            row.change_status = TopicRow.Change.SAME
            row.save()
            row.framework_items.set(items)


@transaction.atomic
def start(batch, user, title, request=None):
    if not can_start(user, batch):
        raise GateError(f"Only the {term_form('senior_instructor', 'lower')} or {term_form('course_lead', 'a')} of "
                        f"{batch.code} starts a change to its training plan.")
    if batch.plan_changes.exclude(status=S.APPROVED).exists():
        raise GateError(f"{batch.code} already has a change in progress: finish or discard it first.")
    base = batch.course_version
    draft = CourseVersion.objects.create(course=base.course, label=_label(base, batch), is_draft=True)
    copy_weeks(base, draft)
    change = PlanChange(batch=batch, base_version=base, version=draft, created_by=user,
                        title=(title or f"Change to {batch.code}'s training plan").strip()[:200])
    _step(change, user, "started")
    change.save()
    audit(user, "plan_change.create", change, None, snapshot(change, ["status", "title"]), request,
          summary=f"{batch.code}: training-plan change started ({draft.label})")
    return change


def _move(change, user, status, step, comment, request, action):
    before = snapshot(change, ["status", "comment"])
    change.status = status
    if comment or step in ("returned", "overridden"):
        change.comment = comment
    _step(change, user, step, comment)
    change.save()
    audit(user, action, change, before, snapshot(change, ["status", "comment"]), request,
          summary=(f"{change.batch.code}: training-plan change {step}" + (f": {comment}" if comment else ""))[:255])


def submit(change, user, request=None):
    if not can_submit(user, change):
        raise GateError(f"Only the {term_form('senior_instructor', 'lower')} submits this change.")
    _move(change, user, S.PENDING_RECOMMENDATION, "submitted", "", request, "plan_change.submit")
    leads = _course_leads(change)
    if leads:
        _tell(leads, user, f"{change.batch.code}: a training-plan change waits for your recommendation.", change)
    else:
        _tell(approvers(), user, f"{change.batch.code}: a training-plan change waits, and the "
                                 f"{term_form('batch', 'lower')} has no {term_form('course_lead', 'lower')} to recommend it.",
              change)


def recommend(change, user, request=None):
    if not can_recommend(user, change):
        raise GateError(f"Only {term_form('course_lead', 'a')} of {change.batch.code} recommends it, while it waits "
                        "for a recommendation.")
    _move(change, user, S.PENDING_APPROVAL, "recommended", "", request, "plan_change.recommend")
    _tell(approvers(), user, f"{change.batch.code}: a training-plan change waits for your approval.", change)
    _tell(_people(change), user, f"{change.batch.code}: the training-plan change was recommended.", change)


def send_back(change, user, comment, request=None):
    comment = (comment or "").strip()[:1000]
    if not comment:
        raise GateError("Write what should change: the comment goes back with it.")
    if not (can_recommend(user, change) or can_approve(user, change)):
        raise GateError("You cannot return this change at its present step.")
    _move(change, user, S.RETURNED, "returned", comment, request, "plan_change.return")
    _tell(_people(change), user, f"{change.batch.code}: the training-plan change was returned: {comment}", change)


@transaction.atomic
def approve(change, user, request=None, reason="", force=False):
    """Approve (the approver's step) or, with `force` (or a `reason`), force it through while it
    waits for a recommendation or an approval. A plain approval is only ever the approver's."""
    reason = (reason or "").strip()[:1000]
    force = force or bool(reason)
    forced = not can_approve(user, change)
    if forced and not force:
        raise GateError(f"Only {term_form('flag.plan_approver', 'a')} approves it, once "
                        f"{term_form('course_lead', 'a')} has recommended it.")
    if forced:
        if not may_force(user):
            raise GateError(f"Only {term_form('flag.supervisor', 'a')} can do this.")
        if change.status not in WAITING:
            raise GateError("Only a change that was submitted and waits for a recommendation or an approval "
                            "can be forced through.")
        if not reason:
            raise GateError("Forcing a step needs a reason: it is recorded and sent to the people concerned.")
    moved, dropped = put_in_use(change)
    _move(change, user, S.APPROVED, "overridden" if forced else "approved", reason, request,
          "plan_change.override" if forced else "plan_change.approve")
    text = (f"{change.batch.code}: the training-plan change was approved"
            + (f" by {user.name} (override): {reason}" if forced else "") + ".")
    people = _people(change)
    if forced:
        # Owner decision (B10 fixes): a change forced through also goes to the plan
        # approvers, whose step it skipped, and to the Super Admins; whoever forced it is not
        # told about their own action (_tell).
        people = add_people(people, override_watchers())
    _tell(people, user, text, change)
    return moved, dropped


def put_in_use(change):
    """The draft becomes the course's current version and the batch uses it; each teaching
    assignment follows its topic (same week, day and place). Assignments on rows that are not
    taught ("removed", which capacity leaves out and the draft does not copy) are dropped.
    Returns (moved, dropped)."""
    from capacity.models import Assignment

    draft, batch = change.version, change.batch
    draft.is_draft = False
    draft.save(update_fields=["is_draft", "updated_at"])
    draft.make_current()
    rows = {(r.week.number, r.day, r.order): r for r in TopicRow.objects.filter(week__version=draft)
            .exclude(change_status=TopicRow.Change.REMOVED).select_related("week")}
    moved = dropped = 0
    for a in Assignment.objects.filter(batch=batch).select_related("topic_row__week").order_by("pk"):
        old = a.topic_row
        new = rows.get((old.week.number, old.day, old.order))
        if old.change_status == TopicRow.Change.REMOVED or new is None:
            a.delete()
            dropped += 1
        else:
            a.topic_row = new
            a.save(update_fields=["topic_row", "updated_at"])
            moved += 1
    batch.course_version = draft
    batch.save(update_fields=["course_version", "updated_at"])
    return moved, dropped


@transaction.atomic
def discard(change, user, request=None):
    if not can_discard(user, change):
        raise GateError("Only whoever drafts it can discard it, while it is a draft or returned.")
    audit(user, "plan_change.discard", change, snapshot(change, ["status", "title"]), None, request,
          summary=f"{change.batch.code}: training-plan change discarded")
    version = change.version
    change.delete()
    version.delete()


def waiting_for(user):
    """Changes waiting for this person: [(change, "recommend" | "approve")]."""
    found = []
    for change in PlanChange.objects.filter(status__in=[S.PENDING_RECOMMENDATION, S.PENDING_APPROVAL]) \
            .select_related("batch"):
        if can_recommend(user, change):
            found.append((change, "recommend"))
        elif can_approve(user, change):
            found.append((change, "approve"))
    return found
