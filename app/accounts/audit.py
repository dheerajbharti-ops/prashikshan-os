"""The one way to write to the audit trail.

    from accounts.audit import audit, snapshot
    before = snapshot(activity)
    ...save...
    audit(request.user, "activity.update", activity, before, snapshot(activity), request)
"""
import datetime
import decimal

from django.db import models

from .models import AuditEvent


def _plain(value):
    """Make a value safe to store as JSON."""
    if isinstance(value, models.Model):
        return str(value.pk)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


SECRET_FIELDS = {"password"}


def snapshot(obj, fields=None):
    """A JSON-safe dict of a model instance's own column values (never passwords)."""
    names = fields or [f.attname for f in obj._meta.concrete_fields]
    return {n: _plain(getattr(obj, n)) for n in names if n not in SECRET_FIELDS}


def client_ip(request):
    if request is None:
        return None
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR")
    return ip or None


def audit(actor, action, obj=None, before=None, after=None, request=None, summary=""):
    """Record one event. `actor` may be None (system job or failed sign-in)."""
    if actor is not None and not getattr(actor, "pk", None):
        actor = None  # anonymous user
    return AuditEvent.objects.create(
        actor=actor,
        action=action,
        entity_type=obj._meta.label_lower if obj is not None else "",
        entity_id=str(obj.pk) if obj is not None and obj.pk is not None else "",
        summary=(summary or (str(obj) if obj is not None else ""))[:255],
        before=_plain(before) if before is not None else None,
        after=_plain(after) if after is not None else None,
        ip=client_ip(request),
    )
