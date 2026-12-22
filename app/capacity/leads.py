"""Course leads of a batch: who may be named, who is proposed, naming and removing.

    candidates(batch)          -> instructors who may be named course lead of this batch
    proposed(batch)            -> the instructor who made the batch, when not named yet (or None)
    name_lead(batch, person, actor, request)   /   remove_lead(lead, actor, request)

A supervisor (or a Super Admin) names them (`can_name_course_leads`). The batch's lead instructor is
its `senior_instructor`, set on the batch's form. Vault and chat rights follow at the next sync
(capacity.integrations.sync); removing a course lead takes those rights away there.
"""

from accounts.audit import audit
from accounts.models import AuditEvent, Tier, User
from accounts.notify import notify
from org.terms import term, term_form

from .models import CourseLead


def _instructors():
    return User.objects.filter(tier=Tier.INSTRUCTOR, is_active=True)


def creator(batch):
    """The person who made the batch (its first "made" entry in the audit trail), or None."""
    event = (AuditEvent.objects.filter(entity_type="capacity.batch", entity_id=str(batch.pk), action="batch.create")
             .select_related("actor").order_by("created_at", "id").first())
    return event.actor if event is not None else None


def staff_ids(batch):
    """The batch's own staff: its lead and assistant instructors and everyone teaching in it."""
    ids = {batch.senior_instructor_id, batch.assistant_instructor_id}
    for main, standby in batch.assignments.values_list("main_instructor_id", "standby_instructor_id"):
        ids.update((main, standby))
    ids.discard(None)
    return ids


def candidates(batch):
    """Instructors who may be named (any active instructor not already named): the batch's own
    staff and its maker first, then everyone else."""
    taken = set(batch.course_leads.values_list("user_id", flat=True))
    made_by = creator(batch)
    near = staff_ids(batch) | ({made_by.pk} if made_by is not None else set())
    found = list(_instructors().exclude(pk__in=taken).order_by("display_name", "username"))
    return sorted(found, key=lambda p: p.pk not in near)


def proposed(batch):
    """The instructor who made the batch, proposed by default until named (or None)."""
    made_by = creator(batch)
    if made_by is None or not made_by.is_instructor or not made_by.is_active:
        return None
    if batch.course_leads.filter(user=made_by).exists():
        return None
    return made_by


def name_lead(batch, person, actor, request=None):
    """Name `person` course lead of `batch`. Returns the CourseLead (existing one if already named)."""
    lead, made = CourseLead.objects.get_or_create(batch=batch, user=person, defaults={"nominated_by": actor})
    if made:
        made_by = creator(batch)
        was_proposed = bool(made_by and made_by.pk == person.pk)
        audit(actor, "batch.course_lead_add", lead, None,
              {"batch": batch.code, "person": person.username, "named_by": getattr(actor, "username", ""),
               "proposed": was_proposed},
              request, summary=f"{batch.code}: {person.name} named {term_form('course_lead', 'lower')}"
                               + (f" (proposed: made this {term_form('batch', 'lower')})" if was_proposed else ""))
        notify(person, "course_lead", f"You are now {term_form('course_lead', 'lower')} of {batch.code}.",
               f"/batches/{batch.code}/")
    return lead


def remove_lead(lead, actor, request=None):
    batch, person = lead.batch, lead.user
    audit(actor, "batch.course_lead_remove", lead,
          {"batch": batch.code, "person": person.username, "named_by": getattr(lead.nominated_by, "username", "")},
          None, request, summary=f"{batch.code}: {person.name} no longer {term_form('course_lead', 'lower')}")
    lead.delete()
    notify(person, "course_lead", f"You are no longer {term_form('course_lead', 'lower')} of {batch.code}.",
           f"/batches/{batch.code}/")
