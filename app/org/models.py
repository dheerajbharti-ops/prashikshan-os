"""Site-wide settings and the organisation's basic reference data."""
from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q

from config.base import TimeStamped

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def default_week_pattern():
    """Teaching periods available on each weekday."""
    return {"mon": 8, "tue": 8, "wed": 8, "thu": 8, "fri": 8, "sat": 4, "sun": 0}


class SiteSettings(TimeStamped):
    """Singleton (always pk=1). Read with `SiteSettings.get()`."""

    class Theme(models.TextChoices):
        AURORA = "aurora", "Aurora"
        LEDGER = "ledger", "Ledger"
        SLATE = "slate", "Slate"

    product_name = models.CharField(max_length=80, default="Prashikshan OS")
    short_name = models.CharField(max_length=30, default="Prashikshan")
    tagline = models.CharField(max_length=120, default="Lesson plans, timetables and teacher workload in one place", blank=True)
    logo = models.FileField(upload_to="brand/", blank=True)
    theme = models.CharField(max_length=10, choices=Theme.choices, default=Theme.AURORA)
    # {"task.target_date": "Due date", ...}: overrides for org/terms.py defaults.
    terminology = models.JSONField(default=dict, blank=True)
    # A zone name such as "Europe/London". Empty means the server's TIME_ZONE (UTC by default).
    # Times are stored in UTC and shown in this zone (org/timezones.py).
    time_zone = models.CharField(max_length=64, blank=True, default="")
    period_minutes = models.PositiveSmallIntegerField(default=40)
    # {"mon": 8, ..., "sun": 0}: periods per weekday.
    week_pattern = models.JSONField(default=default_week_pattern)
    # [{"weekday": "sat", "weeks": [1, 3]}]: weekday closed on those weeks of the month
    # (an empty or missing "weeks" list means every week).
    closed_day_rules = models.JSONField(default=list, blank=True)
    overload_amber_pct = models.PositiveSmallIntegerField(default=85)
    overload_red_pct = models.PositiveSmallIntegerField(default=100)
    stale_days = models.PositiveSmallIntegerField(default=7)
    stale_escalate_hours = models.PositiveSmallIntegerField(default=48)
    default_prep_pct = models.PositiveSmallIntegerField(default=25)
    default_admin_periods = models.PositiveSmallIntegerField(default=4)
    # Standing allowance for capability development (courses, certification, self-study), part
    # of the preparation block of real load.
    default_dev_periods = models.PositiveSmallIntegerField(default=2)
    # Keys: vault_url, chat_url, lab_url, sso_account_url.
    links = models.JSONField(default=dict, blank=True)
    student_portal_enabled = models.BooleanField(default=True)
    setup_done = models.BooleanField(default=False)

    # Identity: the organisation that runs this installation. Every line is optional; an empty
    # one is simply left out wherever it would show.
    org_name = models.CharField(max_length=120, blank=True, default="")
    org_short_name = models.CharField(max_length=40, blank=True, default="")
    org_unit = models.CharField(max_length=120, blank=True, default="")
    org_logo = models.FileField(upload_to="brand/", blank=True)
    org_logo_dark = models.FileField(upload_to="brand/", blank=True)

    # Appearance (org/appearance.py). Applied through class names and the generated
    # stylesheet at /appearance.css, never through inline styles.
    class Mode(models.TextChoices):
        AUTO = "auto", "Match each device"
        LIGHT = "light", "Light"
        DARK = "dark", "Dark"

    class Density(models.TextChoices):
        COMFORTABLE = "comfortable", "Comfortable"
        COMPACT = "compact", "Compact"

    # "" = the theme's own accent; a key from org.colour.ACCENTS; or "custom".
    accent = models.CharField(max_length=16, blank=True, default="")
    accent_custom = models.CharField(max_length=7, blank=True, default="")
    accent_custom_dark = models.CharField(max_length=7, blank=True, default="")
    default_mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.AUTO)
    density = models.CharField(max_length=12, choices=Density.choices, default=Density.COMFORTABLE)
    landing_scene = models.BooleanField(default=True)
    landing_headline = models.CharField(max_length=80, blank=True, default="")
    landing_subline = models.CharField(max_length=160, blank=True, default="")
    # {"student": ["courses.student_week"], ...}: Home sections a tier does not see.
    home_hidden = models.JSONField(default=dict, blank=True)
    # {"student": ["courses"], ...}: rail items a tier does not see (visibility only).
    nav_hidden = models.JSONField(default=dict, blank=True)
    # ["home", "tasks", ...]: rail order; items not listed keep their own place after these.
    nav_order = models.JSONField(default=list, blank=True)

    class Meta:
        verbose_name_plural = "site settings"

    def __str__(self):
        return self.product_name

    def save(self, *args, **kwargs):
        self.pk = 1
        if self._state.adding:  # a second instance overwrites the one row instead of adding another
            created = type(self).objects.filter(pk=1).values_list("created_at", flat=True).first()
            if created:
                self.created_at, self._state.adding = created, False
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Site settings cannot be deleted.")

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def logo_url(self):
        """Uploaded logo address, or "" to use the built-in one."""
        return f"/media/{self.logo.name}" if self.logo else ""

    @property
    def org_logo_url(self):
        return f"/media/{self.org_logo.name}" if self.org_logo else ""

    @property
    def org_logo_dark_url(self):
        return f"/media/{self.org_logo_dark.name}" if self.org_logo_dark else ""

    @property
    def org_label(self):
        """The organisation's short name where room is tight, else its name; "" when unset."""
        return (self.org_short_name or self.org_name or "").strip()

    @property
    def tab_suffix(self):
        """End of every browser tab title: "<short name> · <organisation>", leaving out what is empty."""
        return " · ".join(part for part in ((self.short_name or "").strip(), self.org_label) if part)

    @property
    def headline(self):
        return (self.landing_headline or "").strip() or self.product_name

    @property
    def subline(self):
        return (self.landing_subline or "").strip() or (self.tagline or "").strip()

    @property
    def appearance_version(self):
        """Changes whenever the generated stylesheet would; part of its address so caches renew."""
        from .appearance import stylesheet_version

        return stylesheet_version(self)


class Department(TimeStamped):
    code = models.CharField(
        max_length=8,
        unique=True,
        validators=[RegexValidator(r"^[A-Z0-9]{2,8}$", "Use 2 to 8 capital letters or digits, for example OPS.")],
    )
    name = models.CharField(max_length=120)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} · {self.name}"

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        super().save(*args, **kwargs)


class Venue(TimeStamped):
    name = models.CharField(max_length=120, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Holiday(TimeStamped):
    date = models.DateField(unique=True)
    name = models.CharField(max_length=120)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.date:%Y-%m-%d} {self.name}"


class LeaveEntry(TimeStamped):
    class Status(models.TextChoices):
        LEAVE = "leave", "On leave"
        DUTY_AWAY = "duty_away", "Away on other work"
        COURSE_AWAY = "course_away", "On training"
        LAB_DUTY = "lab_duty", "Lab supervision"
        AVAILABLE = "available", "Available"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="leave_entries")
    start = models.DateField()
    end = models.DateField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.LEAVE)
    notes = models.CharField(max_length=255, blank=True)
    recommended_cover = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="cover_requests"
    )

    class Meta:
        ordering = ["start", "user_id"]
        indexes = [models.Index(fields=["user", "start", "end"])]
        constraints = [
            models.CheckConstraint(condition=Q(end__gte=F("start")), name="leave_end_not_before_start"),
            models.UniqueConstraint(fields=["user", "start", "end"], name="leave_unique_user_dates"),
        ]

    def __str__(self):
        return f"{self.user} {self.get_status_display()} {self.start:%Y-%m-%d} to {self.end:%Y-%m-%d}"

    @property
    def status_label(self):
        """The status in the site's own words (terminology keys leave.*)."""
        from .terms import term

        return term(f"leave.{self.status}")

    @property
    def is_away(self):
        return self.status != self.Status.AVAILABLE
