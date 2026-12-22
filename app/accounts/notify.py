"""Notifications helper.

    from accounts.notify import notify
    notify(user, "task.assigned", "You have a new task: Prepare lab", link=task_url)
"""
from django.utils import timezone

from .models import Notification, User


def notify(users, kind, text, link=""):
    """Create one notification per user. `users` is a User or any iterable of users."""
    if isinstance(users, User):
        users = [users]
    rows = [Notification(user=u, kind=kind, text=text[:255], link=link[:255]) for u in set(users)]
    return Notification.objects.bulk_create(rows)


def unread_count(user):
    return Notification.objects.filter(user=user, read_at__isnull=True).count()


def mark_all_read(user):
    return Notification.objects.filter(user=user, read_at__isnull=True).update(read_at=timezone.now())


def supervisors():
    return User.objects.filter(is_active=True, tier="instructor", is_supervisor=True)


def coordinators():
    return User.objects.filter(is_active=True, tier="instructor", is_coordinator=True)
