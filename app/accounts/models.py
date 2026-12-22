"""People, roles, the audit trail and notifications."""
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone

from config.base import TimeStamped


class Tier(models.TextChoices):
    STUDENT = "student", "Student"
    INSTRUCTOR = "instructor", "Instructor"
    SUPER_ADMIN = "super_admin", "Super Admin"


TIER_ORDER = {"": 0, Tier.STUDENT: 1, Tier.INSTRUCTOR: 2, Tier.SUPER_ADMIN: 3}


class User(AbstractUser, TimeStamped):
    class Source(models.TextChoices):
        LOCAL = "local", "Local"
        SSO = "sso", "Single sign-on"

    display_name = models.CharField(max_length=150, blank=True)
    # Blank tier means "signed in but no role yet": the user only sees the no-access page.
    tier = models.CharField(max_length=16, choices=Tier.choices, blank=True, db_index=True)
    is_supervisor = models.BooleanField(default=False)
    is_coordinator = models.BooleanField(default=False)
    # A supervisor nominated by a Super Admin (Admin -> Supervisors) rather than by a directory
    # group: the directory re-check keeps the flag while this is set. Cleared on removal.
    supervisor_nominated_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                                related_name="+")
    supervisor_nominated_at = models.DateTimeField(null=True, blank=True)
    # Supervisors who approve training-plan changes. When no supervisor is ticked, any supervisor
    # may approve; ticking some restricts it to them (Admin -> Supervisors).
    approves_plans = models.BooleanField(default=False)
    staff_id = models.CharField(max_length=40, blank=True)
    title = models.CharField(max_length=80, blank=True)
    department = models.ForeignKey(
        "org.Department", null=True, blank=True, on_delete=models.SET_NULL, related_name="users"
    )
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.LOCAL)
    must_change_password = models.BooleanField(default=False)
    failed_logins = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    walkthrough_ack = models.BooleanField(default=False)
    walkthrough_seen = models.JSONField(default=dict, blank=True)
    # Display preferences (My account). Empty means "as the site is set".
    pref_mode = models.CharField(max_length=8, blank=True, default="")        # auto / light / dark
    pref_density = models.CharField(max_length=12, blank=True, default="")    # comfortable / compact
    start_page = models.CharField(max_length=32, blank=True, default="")      # a rail item's key

    class Meta:
        ordering = ["display_name", "username"]

    def __str__(self):
        return self.name

    @property
    def name(self):
        return self.display_name or self.get_full_name() or self.username

    # Role helpers. A Super Admin passes every role test.
    @property
    def is_student(self):
        return self.tier == Tier.STUDENT

    @property
    def is_instructor(self):
        return self.tier == Tier.INSTRUCTOR

    @property
    def is_super_admin(self):
        return self.tier == Tier.SUPER_ADMIN

    @property
    def is_staff_tier(self):
        """Instructor or Super Admin: anyone who works in the operational screens."""
        return self.tier in (Tier.INSTRUCTOR, Tier.SUPER_ADMIN)

    @property
    def can_supervise(self):
        return self.is_super_admin or (self.is_instructor and self.is_supervisor)

    @property
    def can_coordinate(self):
        return self.is_super_admin or (self.is_instructor and self.is_coordinator)

    @property
    def is_nominated_supervisor(self):
        return self.is_instructor and self.is_supervisor and self.supervisor_nominated_at is not None

    @property
    def can_approve_plans(self):
        """Approve training-plan changes: a supervisor who is ticked "approves training plans"
        (any supervisor while nobody is ticked). A Super Admin approves only when ticked too;
        otherwise they may only force a waiting change through with a reason (an override)."""
        if self.is_super_admin:
            return bool(self.approves_plans and self.is_active)
        if not (self.is_instructor and self.is_supervisor and self.is_active):
            return False
        if self.approves_plans:
            return True
        return not User.objects.filter(is_active=True, tier=Tier.INSTRUCTOR, is_supervisor=True,
                                       approves_plans=True).exists()

    @property
    def audiences(self):
        """Help and walkthrough audiences for this user: tier plus flags."""
        found = [self.tier] if self.tier else []
        if self.is_instructor and self.is_supervisor:
            found.append("supervisor")
        if self.is_instructor and self.is_coordinator:
            found.append("coordinator")
        return found

    @property
    def is_locked(self):
        return bool(self.locked_until and self.locked_until > timezone.now())


class GroupMapping(TimeStamped):
    """Maps a directory group (from the sign-on `groups` claim) to a tier and flags."""

    external_group = models.CharField(max_length=200, unique=True)
    tier = models.CharField(max_length=16, choices=Tier.choices)
    is_supervisor = models.BooleanField(default=False)
    is_coordinator = models.BooleanField(default=False)

    class Meta:
        ordering = ["external_group"]

    def __str__(self):
        return f"{self.external_group} → {self.get_tier_display()}"


class AppendOnlyError(Exception):
    """Raised when code tries to change or remove an audit row."""


class AuditQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("Audit events cannot be changed.")

    def delete(self):
        raise AppendOnlyError("Audit events cannot be deleted.")

    def bulk_update(self, *args, **kwargs):
        raise AppendOnlyError("Audit events cannot be changed.")


class AuditEvent(models.Model):
    """Append-only record of who did what. Write through `accounts.audit.audit()`."""

    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="audit_events")
    action = models.CharField(max_length=64, db_index=True)
    entity_type = models.CharField(max_length=80, blank=True)
    entity_id = models.CharField(max_length=64, blank=True)
    summary = models.CharField(max_length=255, blank=True)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = AuditQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["entity_type", "entity_id"])]

    def __str__(self):
        return f"{self.action} {self.entity_type} {self.entity_id}".strip()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("Audit events cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("Audit events cannot be deleted.")


class Notification(TimeStamped):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=40)
    text = models.CharField(max_length=255)
    link = models.CharField(max_length=255, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "read_at"])]

    def __str__(self):
        return self.text


class PasswordRequest(TimeStamped):
    """Someone who forgot their password asked an administrator for a new one.
    Holds no password and no secret: only who asked and what became of it."""

    class Status(models.TextChoices):
        OPEN = "open", "Waiting"
        DONE = "done", "New password issued"
        DISMISSED = "dismissed", "Dismissed"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="password_requests")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    handled_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["user"], condition=models.Q(status="open"),
                                    name="one_open_password_request_per_user"),
        ]

    def __str__(self):
        return f"{self.user.username}: {self.get_status_display()}"

    @classmethod
    def waiting(cls):
        return cls.objects.filter(status=cls.Status.OPEN, user__is_active=True).select_related("user")

    @classmethod
    def close_for(cls, user, actor=None, status=None):
        """Close this person's open request (a new password was issued, or it was dismissed)."""
        return cls.objects.filter(user=user, status=cls.Status.OPEN).update(
            status=status or cls.Status.DONE, handled_by=actor, handled_at=timezone.now(), updated_at=timezone.now())
