"""One record per import, from preview to apply."""
from django.conf import settings
from django.db import models

from config.base import TimeStamped


class ImportJob(TimeStamped):
    class Kind(models.TextChoices):
        TRAINING_PLAN = "training_plan", "Training plan"
        ROSTER = "roster", "Roster"
        LEAVE = "leave", "Leave"
        SYLLABUS = "syllabus", "Syllabus"
        STUDENTS = "students", "Students"
        ACTIVITIES = "activities", "Activities"
        CATALOGUE = "catalogue", "Topic catalogue"
        TOPIC_LINKS = "topic_links", "Topic catalogue links"
        DATA_PACK = "data_pack", "Data pack"

    class Status(models.TextChoices):
        PREVIEW = "preview", "Preview"
        APPLIED = "applied", "Applied"
        DISCARDED = "discarded", "Discarded"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    filename = models.CharField(max_length=200, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="import_jobs")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PREVIEW)
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} import #{self.pk}"
