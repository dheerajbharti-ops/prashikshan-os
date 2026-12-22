"""Instructor capacity, batches, teaching assignments and enrolment."""
from django.conf import settings
from django.db import models
from django.db.models import F, Q

from config.base import TimeStamped

USER = settings.AUTH_USER_MODEL


class InstructorProfile(TimeStamped):
    user = models.OneToOneField(USER, on_delete=models.CASCADE, related_name="instructor_profile")
    qualified_domains = models.ManyToManyField("courses.Domain", blank=True, related_name="qualified_instructors")
    max_periods_per_week = models.PositiveSmallIntegerField(default=30)
    # Empty means "use the site default" (SiteSettings.default_prep_pct / default_admin_periods).
    prep_pct = models.PositiveSmallIntegerField(null=True, blank=True)
    admin_periods_per_week = models.PositiveSmallIntegerField(null=True, blank=True)
    dev_periods_per_week = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["user"]

    def __str__(self):
        return str(self.user)

    def effective_prep_pct(self, site):
        return site.default_prep_pct if self.prep_pct is None else self.prep_pct

    def effective_admin_periods(self, site):
        return site.default_admin_periods if self.admin_periods_per_week is None else self.admin_periods_per_week

    def effective_dev_periods(self, site):
        return site.default_dev_periods if self.dev_periods_per_week is None else self.dev_periods_per_week


class Batch(TimeStamped):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PENDING_APPROVAL = "pending_approval", "Pending approval"
        LIVE = "live", "Live"
        CLOSED = "closed", "Closed"

    code = models.CharField(max_length=30, unique=True)
    course_version = models.ForeignKey("courses.CourseVersion", on_delete=models.PROTECT, related_name="batches")
    start_date = models.DateField()
    end_date = models.DateField()
    strength = models.PositiveSmallIntegerField(default=0)
    senior_instructor = models.ForeignKey(
        USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="batches_led"
    )
    assistant_instructor = models.ForeignKey(
        USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="batches_assisted"
    )
    status = models.CharField(max_length=18, choices=Status.choices, default=Status.DRAFT, db_index=True)
    external_group = models.CharField(max_length=200, blank=True)
    vault_collection = models.CharField(max_length=200, blank=True)
    chat_channel = models.CharField(max_length=200, blank=True)
    # Where this batch's students open the practice lab; blank means the address in Settings, Links.
    lab_url = models.URLField(max_length=300, blank=True)
    # The comment that came with the last return (or the reason for an override) of a go-live.
    status_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-start_date", "code"]
        verbose_name_plural = "batches"
        constraints = [
            models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="batch_end_not_before_start"),
        ]

    def __str__(self):
        return self.code


class CourseLead(TimeStamped):
    """A course lead (renamable term "course_lead") of one batch, nominated by a
    supervisor. Accountable for that batch: its onboarding, lab entries, timetable and
    training plan, vault collection (can manage) and chat channel (channel admin). The batch's
    lead instructor is its `senior_instructor`. Removing the row takes the rights away; vault and
    chat follow at the next sync."""

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="course_leads")
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="course_leads")
    nominated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["batch", "created_at"]
        constraints = [models.UniqueConstraint(fields=["batch", "user"], name="course_lead_unique_per_batch")]

    def __str__(self):
        return f"{self.batch.code}: {self.user}"


class Assignment(TimeStamped):
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="assignments")
    topic_row = models.ForeignKey("courses.TopicRow", on_delete=models.CASCADE, related_name="assignments")
    main_instructor = models.ForeignKey(
        USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="assignments_main"
    )
    standby_instructor = models.ForeignKey(
        USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="assignments_standby"
    )

    class Meta:
        ordering = ["batch", "topic_row"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "topic_row"], name="assignment_unique_per_batch_row"),
            models.CheckConstraint(
                condition=Q(main_instructor__isnull=True)
                | Q(standby_instructor__isnull=True)
                | ~Q(main_instructor=F("standby_instructor")),
                name="assignment_standby_differs_from_main",
            ),
        ]

    def __str__(self):
        return f"{self.batch.code}: {self.topic_row}"


class Enrollment(TimeStamped):
    class Status(models.TextChoices):
        INVITED = "invited", "Invited"
        ACTIVE = "active", "Active"
        LEFT = "left", "Left"

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="enrollments")
    student = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="enrollments")
    username = models.CharField(max_length=150)
    display_name = models.CharField(max_length=150, blank=True)
    external_id = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.INVITED)
    # The student's own user name in the practice lab (never a password: those live in the vault only).
    lab_username = models.CharField(max_length=150, blank=True)
    # When the app last put this student's lab sign-in into the vault collection (full edition).
    lab_vault_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["batch", "display_name", "username"]
        constraints = [models.UniqueConstraint(fields=["batch", "username"], name="enrollment_unique_per_batch")]

    def __str__(self):
        return f"{self.display_name or self.username} ({self.batch.code})"


class ServiceSync(TimeStamped):
    """What the app last did for one batch in chat or the password vault (full edition):
    the channel or collection it looks after, the people it put there and those still pending.
    Written by capacity.integrations.sync; shown on the batch's Onboarding page."""

    class System(models.TextChoices):
        CHAT = "chat", "Chat"
        VAULT = "vault", "Password vault"

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="service_syncs")
    system = models.CharField(max_length=8, choices=System.choices)
    ran_at = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(default=False)
    # The channel or collection id in the other system.
    target_id = models.CharField(max_length=64, blank=True)
    # Who the app put there (chat: user names; vault: membership ids), so that it removes only those.
    managed = models.JSONField(default=list, blank=True)
    # [{"username", "name", "reason"}] for the people who could not be added yet.
    pending = models.JSONField(default=list, blank=True)
    message = models.CharField(max_length=255, blank=True)
    # Chat: user names the app made channel administrators (course leads, the lead instructor),
    # so that it takes that back from them, and only from them, when they stop being one.
    admins = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["batch", "system"]
        constraints = [models.UniqueConstraint(fields=["batch", "system"], name="service_sync_unique_per_batch")]

    def __str__(self):
        return f"{self.batch.code}: {self.system}"


class QualificationChange(TimeStamped):
    """One dated change to an instructor's qualified domains, so a year can be read back: what
    they were qualified in at its start and what they gained or lost in it. Written whenever
    `InstructorProfile.qualified_domains` changes (a signal in `capacity.signals`, whichever
    screen or import made it); "baseline" rows record the state when this history began."""

    class Kind(models.TextChoices):
        BASELINE = "baseline", "Qualified when the history began"
        GAINED = "gained", "Gained"
        REMOVED = "removed", "Removed"

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="qualification_changes")
    domain = models.ForeignKey("courses.Domain", on_delete=models.CASCADE, related_name="qualification_changes")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    on = models.DateField(db_index=True)
    # The development item that led to it, when one did, and who marked it.
    task = models.ForeignKey("planner.Task", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["on", "id"]
        indexes = [models.Index(fields=["user", "on"])]

    def __str__(self):
        return f"{self.user} {self.kind} {self.domain} {self.on:%Y-%m-%d}"
