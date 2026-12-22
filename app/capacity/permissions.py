"""Object and area checks for capacity and batches. A Super Admin passes all of them
through `can_supervise` / `can_coordinate`. Views enforce these; templates only hide buttons."""
from accounts.permissions import can_view_batch, is_course_lead, is_lead_instructor  # noqa: F401  (re-exported)


def sees_everyone(user):
    """Supervisors, coordinators and Super Admin see every instructor's load and leave."""
    return user.can_supervise or user.can_coordinate


def can_edit_assignments(user, batch=None):
    """Who gives a batch's topics to instructors: supervisors for every batch; the batch's course
    leads and its lead instructor for that batch (day-to-day teaching, audited)."""
    if user.can_supervise:
        return True
    return batch is not None and (is_course_lead(user, batch) or is_lead_instructor(user, batch))


def can_edit_profiles(user):
    return user.can_supervise


def can_manage_leave_for(user, person):
    """Instructors record their own leave; coordinators and supervisors anyone's."""
    if not user.is_staff_tier:
        return False
    return sees_everyone(user) or person.pk == user.pk


def can_create_batch(user):
    return user.can_supervise


def can_edit_batch(user, batch):
    return user.can_supervise


def can_move_batch(user, batch, move):
    """Go-live gate: the lead instructor (or a course lead) sends the draft for approval; a course
    lead of the batch approves it or returns it with a comment. Supervisors and Super Admins may
    return it, close a live batch, and force the approval as an override (with a reason, see
    `move_is_override`)."""
    if move == "submit":
        return user.can_supervise or is_lead_instructor(user, batch) or is_course_lead(user, batch)
    if move in ("approve", "return"):
        return user.can_supervise or is_course_lead(user, batch)
    return user.can_supervise


def move_is_override(user, batch, move):
    """Approving a go-live without being a course lead of the batch is an override: it needs a
    reason, and the lead instructor, course leads and the batch's instructors are told."""
    return move == "approve" and not is_course_lead(user, batch)


def can_manage_students(user, batch):
    """Onboarding and the batch's people: coordinators, supervisors and Admins everywhere; the
    batch's course leads for that batch."""
    return user.can_supervise or user.can_coordinate or is_course_lead(user, batch)


def can_manage_lab(user, batch):
    """Lab entries (lab address, user names, sign-ins into the vault): whoever manages the batch's
    people, and its lead instructor."""
    return can_manage_students(user, batch) or is_lead_instructor(user, batch)


def can_name_course_leads(user, batch=None):
    """Supervisors (and Super Admins) nominate and remove course leads of any batch."""
    return user.is_authenticated and user.can_supervise


def can_see_onboarding(user, batch):
    return user.is_staff_tier and can_view_batch(user, batch)
