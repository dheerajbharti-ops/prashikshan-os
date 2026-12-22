from django.conf import settings
from django.db import models

from config.base import TimeStamped


class BackupRecord(TimeStamped):
    class Kind(models.TextChoices):
        MANUAL = "manual", "Manual"
        SCHEDULED = "scheduled", "Scheduled"
        PRE_RESTORE = "pre_restore", "Before restore"

    path = models.CharField(max_length=500)
    size = models.BigIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="backups"
    )
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.MANUAL)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} backup {self.path}"
