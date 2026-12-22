"""Courses, their weekly syllabus rows, reference frameworks and the learning pathway."""
from django.conf import settings
from django.db import models
from django.db.models import F, Q

from config.base import TimeStamped


class Framework(TimeStamped):
    key = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=160)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class FrameworkItem(TimeStamped):
    framework = models.ForeignKey(Framework, on_delete=models.CASCADE, related_name="items")
    code = models.CharField(max_length=40)
    title = models.CharField(max_length=255)

    class Meta:
        ordering = ["framework", "code"]
        constraints = [models.UniqueConstraint(fields=["framework", "code"], name="framework_item_unique_code")]

    def __str__(self):
        return f"{self.code} {self.title}"


class Domain(TimeStamped):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} · {self.name}"


class Course(TimeStamped):
    code = models.CharField(max_length=20, unique=True)
    title = models.CharField(max_length=200)
    subtitle = models.CharField(max_length=255, blank=True)
    track = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} · {self.title}"

    @property
    def current_version(self):
        return self.versions.filter(is_current=True).first()


class CourseVersion(TimeStamped):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="versions")
    label = models.CharField(max_length=40)
    is_current = models.BooleanField(default=False)
    # A draft is the working copy of a training-plan change (PlanChange) that is not approved yet:
    # it is never current and no batch uses it until the change is approved.
    is_draft = models.BooleanField(default=False)

    class Meta:
        ordering = ["course", "-is_current", "label"]
        constraints = [
            models.UniqueConstraint(fields=["course", "label"], name="course_version_unique_label"),
            models.UniqueConstraint(
                fields=["course"], condition=Q(is_current=True), name="one_current_version_per_course"
            ),
        ]

    def __str__(self):
        return f"{self.course.code} {self.label}"

    def make_current(self):
        """Mark this version current and the course's other versions not current."""
        CourseVersion.objects.filter(course=self.course, is_current=True).exclude(pk=self.pk).update(is_current=False)
        self.is_current = True
        self.save(update_fields=["is_current", "updated_at"])


class Week(TimeStamped):
    version = models.ForeignKey(CourseVersion, on_delete=models.CASCADE, related_name="weeks")
    number = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["version", "number"]
        constraints = [models.UniqueConstraint(fields=["version", "number"], name="week_unique_number_per_version")]

    def __str__(self):
        return f"{self.version} week {self.number}"


class CatalogueGroup(TimeStamped):
    """A subject group of the topic catalogue (renamable term "catalogue.group")."""

    name = models.CharField(max_length=200, unique=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class CatalogueTopic(TimeStamped):
    """One topic of the topic catalogue: what is taught across courses, independent of any course.

    `planned_hours` is the organisation's own figure (editable). `reference` and `reference_hours`
    record an outside study guide the topic was matched to: shown beside the plan, never imposed.
    `sub_topics` is a plain ordered list of strings. A title may repeat within a group (each is
    its own topic); `key` stays fixed once given, so packs and course rows can refer to a topic."""

    group = models.ForeignKey(CatalogueGroup, on_delete=models.CASCADE, related_name="topics")
    key = models.SlugField(max_length=80, unique=True)
    title = models.CharField(max_length=255)
    order = models.PositiveSmallIntegerField(default=0)
    planned_hours = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True)
    lead_instructor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="catalogue_topics"
    )
    notes = models.TextField(blank=True)
    sub_topics = models.JSONField(default=list, blank=True)
    reference = models.CharField(max_length=255, blank=True)
    reference_hours = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True)

    class Meta:
        ordering = ["group__order", "group__name", "order", "id"]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = unique_topic_key(self.title, exclude=self.pk)
        super().save(*args, **kwargs)


def unique_topic_key(title, exclude=None):
    """A short fixed name for a catalogue topic: the title in slug form, numbered when taken."""
    from django.utils.text import slugify

    base = (slugify(title)[:72].strip("-") or "topic")
    taken = set(CatalogueTopic.objects.filter(key__startswith=base).exclude(pk=exclude).values_list("key", flat=True))
    key, n = base, 1
    while key in taken:
        n += 1
        key = f"{base}-{n}"
    return key


class TopicRow(TimeStamped):
    class Change(models.TextChoices):
        SAME = "same", "Same"
        CHANGED = "changed", "Changed"
        ADDED = "added", "Added"
        REMOVED = "removed", "Removed"

    week = models.ForeignKey(Week, on_delete=models.CASCADE, related_name="rows")
    day = models.PositiveSmallIntegerField(help_text="Day of the week, 1 to 7.")
    order = models.PositiveSmallIntegerField(default=1)
    domain = models.ForeignKey(Domain, on_delete=models.PROTECT, related_name="topic_rows")
    sub_domain = models.ForeignKey(
        Domain, null=True, blank=True, on_delete=models.SET_NULL, related_name="sub_topic_rows"
    )
    topic = models.CharField(max_length=255)
    detail = models.TextField(blank=True)
    t_periods = models.PositiveSmallIntegerField(default=0)
    d_periods = models.PositiveSmallIntegerField(default=0)
    p_periods = models.PositiveSmallIntegerField(default=0)
    e_periods = models.PositiveSmallIntegerField(default=0)
    change_status = models.CharField(max_length=8, choices=Change.choices, default=Change.SAME)
    certifications = models.TextField(blank=True)
    job_roles = models.TextField(blank=True)
    framework_items = models.ManyToManyField(FrameworkItem, blank=True, related_name="topic_rows")
    # The catalogue topic this row teaches (optional).
    catalogue_topic = models.ForeignKey(
        CatalogueTopic, null=True, blank=True, on_delete=models.SET_NULL, related_name="rows"
    )

    class Meta:
        ordering = ["week", "day", "order"]
        constraints = [
            models.UniqueConstraint(fields=["week", "day", "order"], name="topic_row_unique_slot"),
            models.CheckConstraint(condition=Q(day__gte=1, day__lte=7), name="topic_row_day_1_to_7"),
        ]

    def __str__(self):
        return self.topic

    @property
    def total_periods(self):
        return self.t_periods + self.d_periods + self.p_periods + self.e_periods


class EndGoal(TimeStamped):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="end_goals")
    text = models.CharField(max_length=255)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["course", "order", "id"]

    def __str__(self):
        return self.text


class PathwayNode(TimeStamped):
    class Kind(models.TextChoices):
        SPINE = "spine", "Core step"
        GATE = "gate", "Gate"
        BRANCH = "branch", "Branch"
        CAPSULE = "capsule", "Short module"

    key = models.SlugField(max_length=40, unique=True)
    title = models.CharField(max_length=160)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.SPINE)
    order = models.PositiveSmallIntegerField(default=0)
    course = models.ForeignKey(Course, null=True, blank=True, on_delete=models.SET_NULL, related_name="pathway_nodes")

    class Meta:
        ordering = ["order", "key"]

    def __str__(self):
        return self.title


class PathwayLink(TimeStamped):
    source = models.ForeignKey(PathwayNode, on_delete=models.CASCADE, related_name="links_out")
    target = models.ForeignKey(PathwayNode, on_delete=models.CASCADE, related_name="links_in")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source", "target"], name="pathway_link_unique"),
            models.CheckConstraint(condition=~Q(source=F("target")), name="pathway_link_not_to_itself"),
        ]

    def __str__(self):
        return f"{self.source.key} → {self.target.key}"


class PlanChange(TimeStamped):
    """A change to the training plan (weekly plan, days and topics) of one batch.

    The batch's lead instructor drafts it on a copy of the version the batch uses and submits it;
    a course lead of the batch recommends it (or returns it with a comment); a supervisor approves
    it (or returns it with a comment). On approval the copy becomes the course's current version
    and the batch moves to it; the old version is kept. A supervisor or a Super Admin may force any
    step with a reason. Every step is notified and audited; `history` keeps the steps in order."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PENDING_RECOMMENDATION = "pending_recommendation", "Waiting for recommendation"
        PENDING_APPROVAL = "pending_approval", "Waiting for approval"
        APPROVED = "approved", "Approved"
        RETURNED = "returned", "Returned"

    batch = models.ForeignKey("capacity.Batch", on_delete=models.CASCADE, related_name="plan_changes")
    base_version = models.ForeignKey(CourseVersion, on_delete=models.PROTECT, related_name="+")
    version = models.OneToOneField(CourseVersion, on_delete=models.PROTECT, related_name="plan_change")
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    # The last comment that came with a return or an override, shown on the batch's page.
    comment = models.TextField(blank=True)
    # [{"at", "who", "step", "comment"}], oldest first.
    history = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.batch.code}: {self.title}"

    @property
    def editable(self):
        return self.status in (self.Status.DRAFT, self.Status.RETURNED)

    @property
    def open(self):
        return self.status != self.Status.APPROVED
