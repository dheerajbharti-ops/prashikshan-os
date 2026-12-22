"""Who may do what. One decorator/mixin set for views, plus `can_*` checks per object.

Views:      @tier_required("instructor")   @supervisor_required   @coordinator_required
            @super_admin_required          (class-based: the matching *Mixin)
Objects:    if not can_edit_activity(request.user, activity): raise PermissionDenied

A Super Admin passes every check. A signed-out user is sent to sign-in; a signed-in
user without the role gets the 403 page.
"""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied


class RoleRequired(PermissionDenied):
    """Refused for want of a role. `needs` names the roles that may open the screen
    ("super_admin", "supervisor", "coordinator", "instructor", "student"), so the
    "not allowed" page can say which one, in the site's own words."""

    def __init__(self, *needs):
        super().__init__("")
        self.needs = tuple(needs)


def _guard(test, *needs):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not test(request.user):
                raise RoleRequired(*needs)
            return view(request, *args, **kwargs)

        # Read by `org.roles.zone_of`: the shell marks the screen's zone from it.
        # A narrower mark already on the view (`screen_for`) is kept.
        wrapped.needs_role = getattr(view, "needs_role", None) or tuple(needs)
        return wrapped

    return decorator


def screen_for(*needs):
    """Mark a view whose own checks keep it for these roles, without changing who gets in:
    the shell shows the zone, and a refusal raised inside says which role is needed.
    Put it nearest the function:

        @staff_only
        @screen_for("supervisor", "coordinator")
        def stale(request): ...
    """

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            try:
                return view(request, *args, **kwargs)
            except RoleRequired:
                raise
            except PermissionDenied as refused:
                raise RoleRequired(*needs) from refused

        wrapped.needs_role = tuple(needs)
        return wrapped

    return decorator


def has_tier(user, *tiers):
    return user.is_authenticated and (user.is_super_admin or user.tier in tiers)


def tier_required(*tiers):
    """Allow the named tiers (and always Super Admin)."""
    return _guard(lambda u: has_tier(u, *tiers), *tiers)


supervisor_required = _guard(lambda u: u.can_supervise, "supervisor")
coordinator_required = _guard(lambda u: u.can_coordinate, "coordinator")
super_admin_required = _guard(lambda u: u.is_super_admin, "super_admin")


class _GuardMixin:
    needs = ()

    def allowed(self, user):
        raise NotImplementedError

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.allowed(request.user):
            raise RoleRequired(*(self.needs or getattr(self, "tiers", ())))
        return super().dispatch(request, *args, **kwargs)


class TierRequiredMixin(_GuardMixin):
    tiers = ()

    def allowed(self, user):
        return has_tier(user, *self.tiers)


class SupervisorRequiredMixin(_GuardMixin):
    needs = ("supervisor",)

    def allowed(self, user):
        return user.can_supervise


class CoordinatorRequiredMixin(_GuardMixin):
    needs = ("coordinator",)

    def allowed(self, user):
        return user.can_coordinate


class SuperAdminRequiredMixin(_GuardMixin):
    needs = ("super_admin",)

    def allowed(self, user):
        return user.is_super_admin


# --- Object-level checks (one per model that needs one) ----------------------
# Each app adds its own `can_*` functions here, next to these.


def can_edit_activity(user, activity):
    """Instructors edit their own activities; supervisors and coordinators edit all."""
    if not user.is_staff_tier:
        return False
    return user.can_supervise or user.can_coordinate or activity.owner_id == user.pk


def can_view_task(user, task):
    """Own and assigned tasks; supervisors and coordinators see all."""
    if not user.is_staff_tier:
        return False
    return user.can_supervise or user.can_coordinate or user.pk in (task.originator_id, task.assignee_id)


def can_edit_task(user, task):
    if not user.is_staff_tier:
        return False
    return user.can_supervise or user.pk in (task.originator_id, task.assignee_id)


def is_course_lead(user, batch):
    """A course lead of this batch (nominated by a Super Admin or an Admin)."""
    if not getattr(user, "is_authenticated", False) or not user.is_instructor or not user.is_active:
        return False
    return batch.course_leads.filter(user=user).exists()


def is_lead_instructor(user, batch):
    """The batch's lead instructor (its `senior_instructor`)."""
    return bool(getattr(user, "is_authenticated", False) and user.is_instructor and user.is_active
                and batch.senior_instructor_id == user.pk)


def can_view_batch(user, batch):
    """Staff with a site-wide role see all; instructors see batches they lead, assist or are course
    lead of; students their own."""
    if user.can_supervise or user.can_coordinate:
        return True
    if user.is_instructor:
        return user.pk in (batch.senior_instructor_id, batch.assistant_instructor_id) or is_course_lead(user, batch)
    if user.is_student:
        return batch.enrollments.filter(student=user).exclude(status="left").exists()
    return False


def can_view_audit(user):
    return user.can_supervise
