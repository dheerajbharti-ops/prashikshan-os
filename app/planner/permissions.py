"""Object-level checks for the planner and tasks. Views call these and raise PermissionDenied.

Built on the shared checks in `accounts.permissions`; a Super Admin passes every check.
"""
from accounts.permissions import can_edit_activity, can_edit_task, can_view_task  # noqa: F401


def can_view_planner(user):
    return user.is_authenticated and user.is_staff_tier


def can_tick_checklist_item(user, item):
    """Whoever may edit the activity, plus the person the item is assigned to."""
    return can_edit_activity(user, item.activity) or (user.is_staff_tier and item.assignee_id == user.pk)


def can_assign_to_others(user):
    """Supervisors give tasks to anyone; other instructors raise tasks for themselves."""
    return user.can_supervise


def can_set_planned_hours(user):
    """Planned hours (and a subtask's person) are set by whoever allots work: supervisors and
    coordinators. They also see each person's load beside the person picker."""
    return user.is_authenticated and (user.can_supervise or user.can_coordinate)


def can_mark_qualified(user, task):
    """One click after a development item is done: its target domain becomes one of the
    assignee's qualified domains. Supervisors (and Super Admin) only."""
    return (user.is_authenticated and user.can_supervise and task.development and task.is_finished
            and task.target_domain_id is not None)


def can_manage_task(user, task):
    """Change the task's details, delete it, approve its completion: originator or supervisor."""
    return user.is_staff_tier and (user.can_supervise or task.originator_id == user.pk)


# Who may make each move. The assignee drives the work; the originator signs it off.
_ASSIGNEE_MOVES = {"acknowledged", "in_progress", "on_hold", "pending_approval"}
_ORIGINATOR_MOVES = {"completed", "closed"}


def can_move_task(user, task, status):
    if not task.can_move_to(status) or not user.is_staff_tier:
        return False
    if user.can_supervise:
        return True
    if task.development and status == "completed" and task.originator_id == task.assignee_id:
        return False  # an instructor's own development item is approved by a supervisor
    if status in _ASSIGNEE_MOVES:
        return task.assignee_id == user.pk
    if status in _ORIGINATOR_MOVES:
        return task.originator_id == user.pk
    return False


def allowed_moves(user, task):
    return [s for s in task.next_statuses if can_move_task(user, task, s)]


def can_post_update(user, task):
    return can_edit_task(user, task)


def can_decide_transfer(user, transfer):
    """The task's originator decides, unless they are the one handing over; supervisors always can."""
    if not user.is_staff_tier or transfer.status != "pending":
        return False
    if user.can_supervise:
        return True
    return transfer.task.originator_id == user.pk and transfer.from_user_id != user.pk


def can_reassign_stale(user):
    return user.can_coordinate or user.can_supervise


def can_edit_project(user):
    return user.can_supervise
