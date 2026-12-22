"""Walkthrough tours: steps are data (`WalkthroughStep`), turned here into what the tour
engine in ui.js needs: [{"target", "title", "body", "url", "free"}].

A step is shown only when the control it points at is on the page. A step whose control is
known here to be absent (a launch button with no address saved) is left out before the tour
starts; the engine checks every other step against the real page and leaves out the ones
whose control is missing, so the count ("Step 1 of 2") is always of steps that can be shown.
The only steps shown without a spotlight are the ones that say so: `free` is true for a step
whose target is written as "none" (it is about the page as a whole), and for a step moved to
a list page for want of an example, whose words then say where the control will be.

A step names a page by its URL name. Pages that need a record (one activity, one task)
are opened on a real example the user can see. When there is none yet, the step is shown
on the list page that leads there, pointing at the first record in that list (or at nothing,
with the card in the middle, when the list is empty) and saying in its own words where the
control will be. A step never spotlights a control that has nothing to do with it.
"""
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from config.features import shown
from org.terms import all_terms, resolve_terms, term, term_form

from .models import WalkthroughStep

FLOW = "basics"
AUDIENCE_TERMS = {
    "student": "tier.student", "instructor": "tier.instructor", "super_admin": "tier.super_admin",
    "supervisor": "flag.supervisor", "coordinator": "flag.coordinator",
}
ALL_AUDIENCES = ["super_admin", "instructor", "supervisor", "coordinator", "student"]
NO_TARGET = "none"  # a step's `target` when it points at nothing on purpose


def audience_label(audience):
    return term(AUDIENCE_TERMS.get(audience, audience))


def audience_plural(audience):
    return term_form(AUDIENCE_TERMS.get(audience, audience), "plural")


def visible_audiences(user):
    """Whose help this user may read: their own tier and flags; a Super Admin reads all."""
    if not user.is_authenticated or not user.tier:
        return []
    return list(ALL_AUDIENCES) if user.is_super_admin else list(user.audiences)


# --- example records for pages that need one --------------------------------


def _activity(user):
    from planner.models import Activity

    today = timezone.localdate()
    # The step points at an item that can be ticked: only on an activity this person may edit.
    mine = Activity.objects.filter(checklist_items__isnull=False)
    if not (user.can_supervise or user.can_coordinate or user.is_super_admin):
        mine = mine.filter(owner=user)
    found = (mine.filter(end_date__gte=today).order_by("start_date").first()
             or mine.order_by("-start_date").first())
    return reverse("planner:activity", args=[found.pk]) if found else None


def _task(user):
    from planner.services import OPEN_TASK, visible_tasks

    found = (user.tasks_assigned.filter(OPEN_TASK).order_by("target_date").first()
             or visible_tasks(user).filter(OPEN_TASK).order_by("target_date").first())
    return reverse("tasks:detail", args=[found.code]) if found else None


def _matrix(user):
    from capacity.services import active_batches

    # The assignments page lists only topics that need attention until "Show detail" is on, so the
    # step's Main list is there only on a batch with such a topic: prefer one (else the first).
    batches = list(active_batches().order_by("start_date"))
    found = batches[0] if batches else None
    try:
        from capacity.services import Snapshot
        from org.models import SiteSettings

        flagged = {i.batch_code for i in Snapshot(SiteSettings.get(), batches=batches).issues() if i.row_id}
        found = next((b for b in batches if b.code in flagged), found)
    except Exception:  # an example is a nicety: never break a page for it
        pass
    return reverse("capacity:matrix", args=[found.code]) if found else None


def _batch(user):
    from capacity.models import Batch

    # The step points at the approve button, which only a batch waiting for approval has.
    found = Batch.objects.filter(status="pending_approval").order_by("start_date").first()
    return reverse("batches:detail", args=[found.code]) if found else None


def _course(user):
    from courses.models import Course

    # The step points at the two switches; "Show changes" needs a course with two versions or more.
    found = None
    for course in Course.objects.filter(versions__isnull=False).distinct().order_by("code"):
        found = found or course
        if course.versions.count() > 1:
            found = course
            break
    return reverse("courses:detail", args=[found.code]) if found else None


def _onboarding(user):
    from capacity.services import active_batches

    found = active_batches().order_by("start_date").first()
    return reverse("batches:onboarding", args=[found.code]) if found else None


# url name → (finder, list page to use when there is no example, what to point at there,
# what to say there). The words are used only when the step's own control is on a page that
# cannot be opened yet; "" keeps the step's own words.
EXAMPLES = {
    "planner:activity": (_activity, "planner:index", "activity-first",
                         "None of your activities has a checklist yet: when one does, open it from this list and "
                         "select Tick beside an item when it is done."),
    "tasks:detail": (_task, "tasks:index", "task-first",
                     "You have no open task yet: when you do, open it from this list, write a line under "
                     "Post an update and select Post update."),
    "capacity:matrix": (_matrix, "capacity:assignments", "nav-capacity", ""),
    "batches:detail": (_batch, "batches:index", "batch-list", ""),
    "batches:onboarding": (_onboarding, "batches:index", "batch-list", ""),
    "courses:detail": (_course, "courses:index", "course-first",
                       "There is no course with a plan yet: when there is, open it from this list and use "
                       "Show changes and Show mapping at the top of its syllabus."),
}


def step_place(user, url_name, target):
    """(url, target, words) for one step. Empty url means "stay on the current page";
    words are "" unless the step is shown on a list page for want of an example."""
    if not url_name:
        return "", target, ""
    words = ""
    if url_name in EXAMPLES:
        finder, fallback, fallback_target, fallback_words = EXAMPLES[url_name]
        try:
            url = finder(user)
        except Exception:  # an example is a nicety: never break a page for it
            url = None
        if url:
            return url, target, ""
        url_name, target, words = fallback, fallback_target, fallback_words
    try:
        return reverse(url_name), target, words
    except NoReverseMatch:
        return "", target, words


def absent_targets(user=None):
    """Controls that are certainly not on any page right now: the launch buttons that have no
    address saved (or whose feature is off), and all of them for a student with no live batch.
    A step pointing at one is left out of the tour."""
    from capacity.lab import DIRECTORY_ONLY, directory_student, live_enrollment, student_labs
    from config.views import LAUNCH, launch_items
    from org.models import SiteSettings

    present = {item["tour"] for item in launch_items(SiteSettings.get())}
    if user is not None and getattr(user, "is_student", False):
        if live_enrollment(user) is None:
            present = set()
        else:  # the lab button is there when one of the student's live batches has a lab address
            present = (present - {"student-lab"}) | ({"student-lab"} if student_labs(user) else set())
        if present and not directory_student(user):  # the vault and chat buttons are for directory students only
            present -= {tour for key, _l, tour, _n, _f in LAUNCH if key in DIRECTORY_ONLY}
    return {tour for _key, _label, tour, _note, _feature in LAUNCH} - present


def tour_steps(user, audience, flow=FLOW):
    steps, terms = [], all_terms()  # step text is data: {term:batch} becomes the site's word here
    absent = absent_targets(user)
    for step in WalkthroughStep.objects.filter(audience=audience, flow=flow).order_by("order"):
        if not shown(step.feature):  # a step about a feature that is switched off here is skipped
            continue
        if step.target in absent:  # its control is not there to point at
            continue
        url, target, words = step_place(user, step.url_name, step.target)
        free = target == NO_TARGET or bool(words)
        steps.append({"target": "" if target == NO_TARGET else target, "title": resolve_terms(step.title, terms=terms),
                      "body": resolve_terms(words or step.body, terms=terms), "url": url, "free": free})
    return steps


def _audiences_with_steps(audiences):
    rows = WalkthroughStep.objects.filter(audience__in=audiences, flow=FLOW).values_list("audience", "feature")
    return {audience for audience, tag in rows if shown(tag)}


def tours_for(user, audiences=None):
    """[{"audience", "label", "steps"}] for every audience that has steps."""
    found = []
    for audience in (audiences if audiences is not None else visible_audiences(user)):
        steps = tour_steps(user, audience)
        if steps:
            found.append({"audience": audience, "label": audience_label(audience), "steps": steps,
                          "script_id": f"tour-steps-{audience}"})
    return found


def offer_for(user):
    """The tour to offer at sign-in, or None. Offered until `walkthrough_ack` is set;
    a person with several roles is offered the next one they have not finished."""
    if not user.is_authenticated or not user.tier or user.walkthrough_ack:
        return None
    seen = user.walkthrough_seen if isinstance(user.walkthrough_seen, dict) else {}
    own = list(user.audiences)
    have = _audiences_with_steps(own)
    own = [a for a in own if a in have]
    if not own:
        return None
    audience = next((a for a in own if a not in seen), own[0])
    return {"audience": audience, "label": audience_label(audience), "steps": tour_steps(user, audience)}


def acknowledge(user, flow="", everything=False):
    """Record that a tour was understood. Returns True when the offer will not show again."""
    seen = dict(user.walkthrough_seen) if isinstance(user.walkthrough_seen, dict) else {}
    if flow in user.audiences:
        seen[flow] = timezone.now().isoformat(timespec="seconds")
    have = _audiences_with_steps(user.audiences)
    done = everything or all(a in seen for a in have)
    user.walkthrough_seen = seen
    user.walkthrough_ack = bool(user.walkthrough_ack or done)
    user.save(update_fields=["walkthrough_seen", "walkthrough_ack"])
    return user.walkthrough_ack
