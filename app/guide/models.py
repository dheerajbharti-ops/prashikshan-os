"""Help content and walkthrough steps. All of it is data, loaded from a data pack."""
from django.db import models

from config.base import TimeStamped

# Optional tag on stored help: "" always shown; "chat" only where chat is switched on;
# "!sso" only where single sign-on is off (config.features.shown).
FEATURE_HELP = 'Leave empty to show always. "chat", "vault" or "sso" shows it only with that feature; "!sso" only without.'


def feature_field():
    return models.CharField(max_length=12, blank=True, default="", help_text=FEATURE_HELP)


class Audience(models.TextChoices):
    """A tier or a flag: who a piece of help is written for."""

    STUDENT = "student", "Student"
    INSTRUCTOR = "instructor", "Instructor"
    SUPER_ADMIN = "super_admin", "Super Admin"
    SUPERVISOR = "supervisor", "Supervisor"
    COORDINATOR = "coordinator", "Coordinator"


class HelpTopic(TimeStamped):
    audience = models.CharField(max_length=12, choices=Audience.choices)
    slug = models.SlugField(max_length=60)
    title = models.CharField(max_length=160)
    order = models.PositiveSmallIntegerField(default=0)
    blocks = models.JSONField(default=list, blank=True)
    feature = feature_field()

    class Meta:
        ordering = ["audience", "order", "title"]
        constraints = [models.UniqueConstraint(fields=["audience", "slug"], name="help_topic_unique_slug_per_audience")]

    def __str__(self):
        return self.title


class WalkthroughStep(TimeStamped):
    audience = models.CharField(max_length=12, choices=Audience.choices)
    flow = models.SlugField(max_length=40, default="basics")
    order = models.PositiveSmallIntegerField(default=0)
    url_name = models.CharField(max_length=80)
    target = models.CharField(max_length=60, help_text="The data-tour value of the control to spotlight.")
    title = models.CharField(max_length=120)
    body = models.TextField()
    feature = feature_field()

    class Meta:
        ordering = ["audience", "flow", "order"]
        constraints = [
            models.UniqueConstraint(fields=["audience", "flow", "order"], name="walkthrough_step_unique_order"),
        ]

    def __str__(self):
        return f"{self.audience}/{self.flow} {self.order}: {self.title}"


class Faq(TimeStamped):
    audience = models.CharField(max_length=12, choices=Audience.choices)
    question = models.CharField(max_length=255)
    answer = models.TextField()
    order = models.PositiveSmallIntegerField(default=0)
    feature = feature_field()

    class Meta:
        ordering = ["audience", "order", "id"]
        verbose_name = "FAQ"

    def __str__(self):
        return self.question
