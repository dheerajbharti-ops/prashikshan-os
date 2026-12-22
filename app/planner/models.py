"""Activities with checklists, and tasks with their follow-up records."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import IntegrityError, models, transaction
from django.db.models import F, Q
from django.utils import timezone

from config.base import TimeStamped

USER = settings.AUTH_USER_MODEL


class Category(TimeStamped):
    COLOUR_TOKENS = [(f"cat-{n}", f"Colour {n}") for n in range(1, 10)]

    key = models.SlugField(max_length=40, unique=True)
    label = models.CharField(max_length=80)
    colour_token = models.CharField(max_length=8, choices=COLOUR_TOKENS, default="cat-1")

    class Meta:
        ordering = ["label"]
        verbose_name_plural = "categories"

    def __str__(self):
        return self.label


class Phase(TimeStamped):
    key = models.SlugField(max_length=40, unique=True)
    label = models.CharField(max_length=80)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "label"]

    def __str__(self):
        return self.label


class ChecklistTemplate(TimeStamped):
    name = models.CharField(max_length=120, unique=True)
    category = models.ForeignKey(
        Category, null=True, blank=True, on_delete=models.SET_NULL, related_name="checklist_templates"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ChecklistTemplateItem(TimeStamped):
    template = models.ForeignKey(ChecklistTemplate, on_delete=models.CASCADE, related_name="items")
    phase = models.ForeignKey(Phase, on_delete=models.PROTECT, related_name="+")
    text = models.CharField(max_length=255)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["phase__order", "order", "id"]

    def __str__(self):
        return self.text


class Activity(TimeStamped):
    title = models.CharField(max_length=200)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="activities")
    start_date = models.DateField(db_index=True)
    end_date = models.DateField()
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    venue = models.CharField(max_length=120, blank=True)
    resource_person = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    owner = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="activities")
    batch = models.ForeignKey(
        "capacity.Batch", null=True, blank=True, on_delete=models.SET_NULL, related_name="activities"
    )
    # Optional effort, in hours, for the load of its owner; spread over the working days from start to end.
    planned_hours = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True,
                                        validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["start_date", "start_time", "title"]
        verbose_name_plural = "activities"
        constraints = [
            models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="activity_end_not_before_start"),
        ]

    def __str__(self):
        return self.title

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "The end date cannot be before the start date."})
        if self.start_time and self.end_time and self.start_date == self.end_date and self.end_time <= self.start_time:
            raise ValidationError({"end_time": "The end time must be after the start time."})


class ChecklistItem(TimeStamped):
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="checklist_items")
    phase = models.ForeignKey(Phase, on_delete=models.PROTECT, related_name="+")
    text = models.CharField(max_length=255)
    done = models.BooleanField(default=False)
    assignee = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="checklist_items")
    due = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["phase__order", "id"]

    def __str__(self):
        return self.text


class Project(TimeStamped):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ON_HOLD = "on_hold", "On hold"
        DONE = "done", "Done"

    name = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="projects")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["department", "name"], name="project_unique_name_per_department")]

    def __str__(self):
        return self.name


class Tag(TimeStamped):
    name = models.CharField(max_length=40, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.name = " ".join((self.name or "").lower().split())
        super().save(*args, **kwargs)


class Task(TimeStamped):
    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Status(models.TextChoices):
        ASSIGNED = "assigned", "Assigned"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        IN_PROGRESS = "in_progress", "In progress"
        ON_HOLD = "on_hold", "On hold"
        PENDING_APPROVAL = "pending_approval", "Pending approval"
        COMPLETED = "completed", "Completed"
        CLOSED = "closed", "Closed"

    # The only allowed moves. Anything else is rejected by move_to().
    MOVES = {
        "assigned": ["acknowledged"],
        "acknowledged": ["in_progress"],
        "in_progress": ["pending_approval", "on_hold"],
        "on_hold": ["in_progress"],
        "pending_approval": ["completed"],
        "completed": ["closed"],
        "closed": [],
    }
    FINISHED = ("completed", "closed")

    code = models.CharField(max_length=16, unique=True, editable=False)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    activity = models.ForeignKey(Activity, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks")
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks")
    department = models.ForeignKey("org.Department", on_delete=models.PROTECT, related_name="tasks")
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    status = models.CharField(max_length=18, choices=Status.choices, default=Status.ASSIGNED, db_index=True)
    start_date = models.DateField(default=timezone.localdate)
    target_date = models.DateField()
    originator = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="tasks_originated")
    assignee = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="tasks_assigned")
    progress = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    tags = models.ManyToManyField(Tag, blank=True, related_name="tasks")
    # Optional effort, in hours, for the load of its assignee (less its subtasks' own hours); spread over the working days from start to target date.
    planned_hours = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True,
                                        validators=[MinValueValidator(0)])
    # The day it was completed; it stops adding to the assignee's load after that day.
    finished_on = models.DateField(null=True, blank=True)
    # A capability development item (course, certification, self-study): its hours count under
    # preparation, and once done a supervisor may mark its target domain as qualified.
    development = models.BooleanField(default=False)
    target_domain = models.ForeignKey("courses.Domain", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="development_tasks")

    class Meta:
        ordering = ["target_date", "code"]
        indexes = [models.Index(fields=["assignee", "status"]), models.Index(fields=["target_date"])]
        constraints = [models.CheckConstraint(condition=Q(progress__lte=100), name="task_progress_0_to_100")]

    def __str__(self):
        return f"{self.code} {self.title}"

    # --- code: "<DEPT>-<NNN>", numbered per department, never reused or changed ---
    def _next_code(self):
        prefix = f"{self.department.code}-"
        codes = Task.objects.filter(code__startswith=prefix).values_list("code", flat=True)
        numbers = [int(c[len(prefix):]) for c in codes if c[len(prefix):].isdigit()]
        return f"{prefix}{max(numbers, default=0) + 1:03d}"

    def save(self, *args, **kwargs):
        if self.code:
            return super().save(*args, **kwargs)
        for attempt in range(5):  # two people creating at once: take the next number
            self.code = self._next_code()
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                self.code = ""
                if attempt == 4:
                    raise

    # --- state machine ---
    def can_move_to(self, status):
        return status in self.MOVES.get(self.status, [])

    @property
    def next_statuses(self):
        return list(self.MOVES.get(self.status, []))

    def move_to(self, status, save=True):
        """Change status if the move is allowed; otherwise raise ValidationError."""
        if status not in self.Status.values:
            raise ValidationError(f"“{status}” is not a task status.")
        if not self.can_move_to(status):
            current, wanted = self.get_status_display(), self.Status(status).label
            raise ValidationError(f"A task that is “{current}” cannot move to “{wanted}”.")
        self.status = status
        if status in self.FINISHED:
            self.progress = 100
            self.finished_on = self.finished_on or timezone.localdate()
        if save:
            self.save(update_fields=["status", "progress", "finished_on", "updated_at"])
        return self

    # --- derived ---
    @property
    def is_finished(self):
        return self.status in self.FINISHED

    @property
    def is_overdue(self):
        return not self.is_finished and self.target_date < timezone.localdate()

    @property
    def last_update(self):
        """Newest TaskUpdate, or None."""
        return self.updates.order_by("-created_at", "-id").first()


class Subtask(TimeStamped):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DONE = "done", "Done"

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="subtasks")
    title = models.CharField(max_length=200)
    assignee = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="subtasks")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    target_date = models.DateField(null=True, blank=True)
    # Optional effort, in hours, for the load of its assignee; spread over the working days from the task's start to this target date.
    planned_hours = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True,
                                        validators=[MinValueValidator(0)])
    finished_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["target_date", "id"]

    def __str__(self):
        return self.title


class Milestone(TimeStamped):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="milestones")
    title = models.CharField(max_length=200)
    due_date = models.DateField()
    done = models.BooleanField(default=False)

    class Meta:
        ordering = ["due_date", "id"]

    def __str__(self):
        return self.title


class TaskUpdate(TimeStamped):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="updates")
    author = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="task_updates")
    text = models.TextField()
    issues = models.TextField(blank=True)
    next_action = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["task", "created_at"])]

    def __str__(self):
        return f"{self.task.code}: {self.text[:60]}"


class TransferRequest(TimeStamped):
    class Kind(models.TextChoices):
        TEMPORARY = "temporary", "Temporary"
        PERMANENT = "permanent", "Permanent"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        REVERTED = "reverted", "Reverted"

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="transfers")
    from_user = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="transfers_out")
    to_user = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="transfers_in")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.TEMPORARY)
    reason = models.CharField(max_length=255, blank=True)
    revert_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="transfers_decided")

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(condition=~Q(from_user=F("to_user")), name="transfer_to_someone_else"),
        ]

    def __str__(self):
        return f"{self.task.code}: {self.from_user} → {self.to_user} ({self.get_status_display()})"


class StaleAlert(TimeStamped):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="stale_alerts")
    raised_at = models.DateTimeField(default=timezone.now)
    escalated_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="stale_resolved")

    class Meta:
        ordering = ["-raised_at", "-id"]
        constraints = [
            # At most one open alert per task keeps the daily job idempotent.
            models.UniqueConstraint(
                fields=["task"], condition=Q(resolved_at__isnull=True), name="one_open_stale_alert_per_task"
            ),
        ]

    def __str__(self):
        return f"Stale: {self.task.code}"

    @property
    def is_open(self):
        return self.resolved_at is None
