"""Forms for the admin console. Every message says what is wrong and what to write instead."""
import re

from django import forms
from django.core.files.base import ContentFile

from accounts.models import GroupMapping, Tier, User
from config.features import shown
from org.models import WEEKDAYS, Department, Holiday, SiteSettings
from org.terms import DEFAULT_TERMS, PLURAL_KEYS, PLURAL_SUFFIX, named_with_article, pluralise, resolve_terms, term, term_form

from .logo import check_logo

DAY_NAMES = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday",
             "sat": "Saturday", "sun": "Sunday"}
DATE = forms.DateInput(attrs={"type": "date"})


class BrandingForm(forms.ModelForm):
    logo_file = forms.FileField(
        label="Logo", required=False, help_text="A PNG or SVG file, up to 512 KB. Leave empty to keep the current one.",
        widget=forms.FileInput(attrs={"accept": ".png,.svg"}),
    )
    remove_logo = forms.BooleanField(label="Go back to the built-in logo", required=False)

    class Meta:
        model = SiteSettings
        fields = ["product_name", "short_name", "tagline", "theme"]
        labels = {"product_name": "Name", "short_name": "Short name", "tagline": "Tagline", "theme": "Look"}
        help_texts = {
            "product_name": "What this system is called, shown large on the sign-in page.",
            "short_name": "Shown beside the logo: one short word people will recognise",
            "tagline": "One short line under the name on the sign-in page.",
        }

    def clean_logo_file(self):
        upload = self.cleaned_data.get("logo_file")
        if not upload:
            return None
        return check_logo(upload)

    def save(self, commit=True):
        site = super().save(commit=False)
        checked = self.cleaned_data.get("logo_file")
        if checked:
            name, data = checked
            site.logo.save(name, ContentFile(data), save=False)
        elif self.cleaned_data.get("remove_logo"):
            site.logo = ""
        if commit:
            site.save()
        return site


TIME_ZONE_HELP = "Every time on screen is shown in this zone. For example Europe/London"


def time_zone_choices(site):
    """The server's own zone first (the default), then every zone name this server knows."""
    from django.conf import settings as django_settings

    from org.timezones import zone_names

    names = zone_names()
    if site.time_zone and site.time_zone not in names:
        names.append(site.time_zone)
    return [("", f"The server's zone ({django_settings.TIME_ZONE})")] + [(n, n.replace("_", " ")) for n in names]


class SetupNameForm(BrandingForm):
    """First setup step: the name and logo, and the time zone every time is shown in."""
    time_zone = forms.ChoiceField(label="Time zone", required=False, help_text=TIME_ZONE_HELP)
    org_name = forms.CharField(
        label="Organisation name", required=False, max_length=120,
        help_text="Shown on the sign-in page and at the top of every screen. "
                  "For example Riverside Public School")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["time_zone"].choices = time_zone_choices(self.instance)
        self.fields["time_zone"].initial = self.instance.time_zone
        self.fields["org_name"].initial = self.instance.org_name

    def save(self, commit=True):
        site = super().save(commit=False)
        site.time_zone = self.cleaned_data.get("time_zone") or ""
        if "org_name" in self.data:
            site.org_name = (self.cleaned_data.get("org_name") or "").strip()
        if commit:
            site.save()
        return site


class TerminologyForm(forms.Form):
    """One optional label per terminology key. Empty means "use the default". Terms that
    screens use in the plural also take an optional plural ("Heads of Training")."""

    def __init__(self, *args, site, **kwargs):
        super().__init__(*args, **kwargs)
        current = site.terminology if isinstance(site.terminology, dict) else {}
        self.rows = []
        for key, default in DEFAULT_TERMS.items():
            name = "t_" + key.replace(".", "__")
            self.fields[name] = forms.CharField(
                label=f"Your label for {default}", required=False, max_length=60, initial=current.get(key, ""),
                widget=forms.TextInput(attrs={"placeholder": default}),
            )
            row = {"key": key, "default": default, "field": self[name], "plural": None}
            if key in PLURAL_KEYS:
                plural_name = "p_" + key.replace(".", "__")
                self.fields[plural_name] = forms.CharField(
                    label=f"More than one {default}", required=False, max_length=60,
                    initial=current.get(key + PLURAL_SUFFIX, ""),
                    widget=forms.TextInput(attrs={"placeholder": pluralise(current.get(key) or default)}),
                )
                row["plural"] = self[plural_name]
            self.rows.append(row)

    def overrides(self):
        found = {}
        for key in DEFAULT_TERMS:
            value = (self.cleaned_data.get("t_" + key.replace(".", "__")) or "").strip()
            if value:
                found[key] = value
            plural = (self.cleaned_data.get("p_" + key.replace(".", "__")) or "").strip()
            if plural and key in PLURAL_KEYS:
                found[key + PLURAL_SUFFIX] = plural
        return found


def parse_closed_rules(text):
    """"sat: 1, 3" per line → [{"weekday": "sat", "weeks": [1, 3]}]. "sun" alone means every week."""
    rules = []
    for number, line in enumerate((text or "").splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        # The first word must be a weekday, short or in full; everything after it must be weeks
        # of the month. "sat: 1, 3" and "Saturday 1st and 3rd" both work; anything that cannot
        # be read is refused, never dropped or guessed.
        words = [w for w in re.split(r"[\s,:;&]+", line.lower()) if w]
        day = next((d for d in WEEKDAYS if words[0] in (d, DAY_NAMES[d].lower(), DAY_NAMES[d].lower() + "s")), None)
        if day is None:
            raise forms.ValidationError(
                f"Line {number}: “{line}” should start with a weekday, for example sat: 1, 3")
        found = []
        for part in words[1:]:
            if part in ("and", "every", "week", "weeks", "of", "the", "month"):
                continue
            match = re.fullmatch(r"(\d)(st|nd|rd|th)?", part)
            if not match or not 1 <= int(match.group(1)) <= 5:
                raise forms.ValidationError(
                    f"Line {number}: “{part}” should be a week of the month from 1 to 5, for example sat: 1, 3")
            found.append(int(match.group(1)))
        rules.append({"weekday": day, "weeks": sorted(set(found))})
    return rules


def format_closed_rules(rules):
    lines = []
    for rule in rules or []:
        weeks = ", ".join(str(w) for w in rule.get("weeks") or [])
        lines.append(f"{rule.get('weekday', '')}: {weeks}" if weeks else str(rule.get("weekday", "")))
    return "\n".join(lines)


class CalendarForm(forms.Form):
    period_minutes = forms.IntegerField(label="Length of one period, in minutes", min_value=5, max_value=240,
                                        help_text="For example 40")
    time_zone = forms.ChoiceField(
        label="Time zone", required=False,
        help_text=TIME_ZONE_HELP,
    )
    closed_day_rules = forms.CharField(
        label="Weekdays closed in some weeks of the month", required=False, widget=forms.Textarea(attrs={"rows": 3}),
        help_text="One rule per line. For example sat: 1, 3 closes the first and third Saturday of each month; sun alone closes every Sunday. Add single days off (festivals, exam breaks) as holidays below.",
    )

    def __init__(self, *args, site, **kwargs):
        super().__init__(*args, **kwargs)
        pattern = site.week_pattern if isinstance(site.week_pattern, dict) else {}
        self.fields["period_minutes"].initial = site.period_minutes
        self.fields["time_zone"].choices = time_zone_choices(site)
        self.fields["time_zone"].initial = site.time_zone
        self.fields["closed_day_rules"].initial = format_closed_rules(site.closed_day_rules)
        self.day_fields = []
        for day in WEEKDAYS:
            self.fields[day] = forms.IntegerField(label=DAY_NAMES[day], min_value=0, max_value=24,
                                                  initial=pattern.get(day, 0))
            self.day_fields.append(self[day])

    def clean_closed_day_rules(self):
        return parse_closed_rules(self.cleaned_data.get("closed_day_rules"))

    def values(self):
        return {
            "period_minutes": self.cleaned_data["period_minutes"],
            "time_zone": self.cleaned_data.get("time_zone") or "",
            "week_pattern": {day: self.cleaned_data[day] for day in WEEKDAYS},
            "closed_day_rules": self.cleaned_data["closed_day_rules"],
        }


class HolidayForm(forms.ModelForm):
    class Meta:
        model = Holiday
        fields = ["date", "name"]
        widgets = {"date": DATE}
        labels = {"date": "Date", "name": "Name of the holiday"}
        help_texts = {"name": "For example Founders' Day"}
        error_messages = {"date": {"unique": "There is already a holiday on that date."}}


class ThresholdsForm(forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = ["overload_amber_pct", "overload_red_pct", "stale_days", "stale_escalate_hours",
                  "default_prep_pct", "default_dev_periods", "default_admin_periods"]
        labels = {
            "overload_amber_pct": "Load is High above this % of capacity",
            "overload_red_pct": "Load is Over above this % of capacity",
            "stale_days": "A task is stale after this many days without an update",
            "stale_escalate_hours": "A stale task is escalated after this many hours",
            "default_prep_pct": "Preparation time, as % of teaching periods",
            "default_admin_periods": "Admin periods per person each week",
            "default_dev_periods": "Development periods per person each week",
        }
        help_texts = {"overload_amber_pct": "For example 85", "overload_red_pct": "For example 100",
                      "stale_days": "For example 7", "stale_escalate_hours": "For example 48",
                      "default_prep_pct": "For example 25", "default_admin_periods": "For example 4",
                      "default_dev_periods": "For example 2. Courses, certification and self-study; counted with "
                                             "preparation in each person's load."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Added later than the others: a form sent without it keeps the saved value.
        self.fields["default_dev_periods"].required = False

    def clean_default_dev_periods(self):
        value = self.cleaned_data.get("default_dev_periods")
        return self.instance.default_dev_periods if value is None else value

    def clean(self):
        data = super().clean()
        amber, red = data.get("overload_amber_pct"), data.get("overload_red_pct")
        if amber is not None and red is not None and amber >= red:
            self.add_error("overload_amber_pct", "The High level must be lower than the Over level.")
        if data.get("stale_days") == 0:
            self.add_error("stale_days", "Use at least 1 day.")
        return data


# (key, label, hint, feature): a link is offered only where its feature is switched on.
ALL_LINK_FIELDS = [
    ("vault_url", "Password vault address", "Opens from the launch button Password vault.", "vault"),
    ("chat_url", "Chat address", "Opens from the launch button Chat.", "chat"),
    ("lab_url", "{term:lab} link", "Opens from the launch button {term:lab}.", ""),
    ("sso_account_url", "Sign-in service address", "Where people manage their sign-in account. Used by the health check.",
     "sso"),
]


def link_fields():
    return [(key, resolve_terms(label), resolve_terms(hint)) for key, label, hint, feature in ALL_LINK_FIELDS
            if shown(feature)]


# One example per link, each for its own system (reserved example names: nothing to look up).
LINK_EXAMPLES = {
    "vault_url": "https://vault.training.example",
    "chat_url": "https://chat.training.example",
    "lab_url": "https://lab.training.example",
    "sso_account_url": "https://sso.training.example/account",
}


class LinksForm(forms.Form):
    student_portal_enabled = forms.BooleanField(
        label="", required=False)

    def __init__(self, *args, site, **kwargs):
        super().__init__(*args, **kwargs)
        links = site.links if isinstance(site.links, dict) else {}
        self.saved = dict(links)
        self.link_fields = link_fields()
        from config.links import default_links

        defaults = default_links()
        for key, label, hint in self.link_fields:
            # A system the installer set up has its own address: blank means that one.
            more = (f"Leave blank to use the installer's address, {defaults[key]}" if key in defaults
                    else f"For example {LINK_EXAMPLES[key]}")
            self.fields[key] = forms.CharField(
                label=label, required=False, max_length=300, initial=links.get(key, ""),
                help_text=f"{hint} {more}",
            )
        self.order_fields([k for k, _, _ in self.link_fields] + ["student_portal_enabled"])
        self.fields["student_portal_enabled"].initial = site.student_portal_enabled
        self.fields["student_portal_enabled"].label = (
            f"{term_form('tier.student', 'plural')} can sign in and see their launch page and timetable")

    def clean(self):
        data = super().clean()
        for key, _, _ in self.link_fields:
            value = (data.get(key) or "").strip()
            if value and not re.match(r"^(https?://[^\s/]+|/)[^\s]*$", value):
                self.add_error(key, "Write a full address starting with https:// (or / for a page on this server).")
            data[key] = value
        return data

    def links(self):
        """The links to save. An address for a feature that is switched off here is not on the
        form and is kept as it was."""
        offered = {key for key, _, _ in self.link_fields}
        found = {key: value for key, value in self.saved.items() if key not in offered and value}
        found.update({key: self.cleaned_data[key] for key in offered if self.cleaned_data.get(key)})
        return found


def role_choices():
    """The three roles in the site's own words."""
    return [(value, term(f"tier.{value}")) for value, _ in Tier.choices]


class _RoleFields(forms.ModelForm):
    def _site_words(self):
        """Role names and flags as the site calls them (set at form start, not at import)."""
        # A role's name is shown as the organisation wrote it, capitals included.
        supervisor = named_with_article(term("flag.supervisor"))
        coordinator = named_with_article(term("flag.coordinator"))
        if "is_supervisor" in self.fields:
            self.fields["is_supervisor"].label = f"Also {supervisor}"
        if "is_coordinator" in self.fields:
            self.fields["is_coordinator"].label = f"Also {coordinator}"
            self.fields["is_coordinator"].help_text = (
                f"{term('flag.supervisor')} and {term_form('flag.coordinator', 'lower')} apply to "
                f"{term_form('tier.instructor', 'plural_lower')} only.")
        if "department" in self.fields:
            self.fields["department"].label = term("department")

    def clean(self):
        data = super().clean()
        if "tier" in self.fields and data.get("tier") != Tier.INSTRUCTOR:
            data["is_supervisor"] = data["is_coordinator"] = False
        if data.get("is_supervisor") and not (self.instance.pk and self.instance.is_supervisor):
            from django.conf import settings

            taken = User.objects.filter(is_active=True, tier=Tier.INSTRUCTOR, is_supervisor=True)
            if self.instance.pk:
                taken = taken.exclude(pk=self.instance.pk)
            if taken.count() >= settings.SUPERVISOR_LIMIT:
                self.add_error("is_supervisor", f"There are already {settings.SUPERVISOR_LIMIT} "
                                                f"{term_form('flag.supervisor', 'plural_lower')}, the most this "
                                                "server allows.")
        return data


class UserCreateForm(_RoleFields):
    class Meta:
        model = User
        fields = ["username", "display_name", "tier", "is_supervisor", "is_coordinator"]
        labels = {"username": "User name", "display_name": "Full name", "tier": "Role",
                  "is_supervisor": "Also a Supervisor", "is_coordinator": "Also a Coordinator"}
        help_texts = {"username": "What they type to sign in, for example first.last",
                      "display_name": "As it should appear on screen and on their sign-in slip.",
                      "is_supervisor": "", "is_coordinator": "Supervisor and coordinator apply to instructors only."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tier"].required = True
        self.fields["tier"].choices = [("", "Choose a role")] + role_choices()
        self._site_words()

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("Someone already has this user name. Choose another.")
        return username


class UserEditForm(_RoleFields):
    class Meta:
        model = User
        fields = ["display_name", "title", "department", "tier", "is_supervisor", "is_coordinator", "is_active"]
        labels = {"display_name": "Full name", "title": "Job title", "department": "Department", "tier": "Role",
                  "is_supervisor": "Also a Supervisor", "is_coordinator": "Also a Coordinator",
                  "is_active": "Can sign in"}
        help_texts = {"is_coordinator": "Supervisor and coordinator apply to instructors only.",
                      "is_active": "Untick to deactivate this person. Their records are kept."}

    def __init__(self, *args, acting_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.acting_user = acting_user
        self.fields["department"].queryset = Department.objects.all()
        self.fields["department"].empty_label = "None"
        self.from_directory = self.instance.source == User.Source.SSO
        if self.from_directory:
            # The directory decides the role at every sign-in, so changing it here would not last.
            for name in ("tier", "is_supervisor", "is_coordinator"):
                del self.fields[name]
        else:
            self.fields["tier"].required = True
            self.fields["tier"].choices = role_choices()
        self._site_words()

    def clean(self):
        data = super().clean()
        user = self.instance
        was_admin = User.objects.filter(pk=user.pk, tier=Tier.SUPER_ADMIN, is_active=True).exists()
        stays_admin = data.get("tier", user.tier) == Tier.SUPER_ADMIN and data.get("is_active")
        if was_admin and not stays_admin:
            if self.acting_user is not None and self.acting_user.pk == user.pk:
                raise forms.ValidationError(f"You cannot remove your own {term('tier.super_admin')} access. "
                                            f"Ask another {term('tier.super_admin')}.")
            others = User.objects.filter(tier=Tier.SUPER_ADMIN, is_active=True).exclude(pk=user.pk)
            if not others.exists():
                raise forms.ValidationError(f"This is the only {term('tier.super_admin')}. Make someone else "
                                            f"{term_form('tier.super_admin', 'a')} first.")
        return data


class GroupMappingForm(_RoleFields):
    class Meta:
        model = GroupMapping
        fields = ["external_group", "tier", "is_supervisor", "is_coordinator"]
        labels = {"external_group": "Directory group name", "tier": "Role",
                  "is_supervisor": "Also a Supervisor", "is_coordinator": "Also a Coordinator"}
        help_texts = {"external_group": "Exactly as the directory names it, for example trn-instructors",
                      "is_coordinator": "Supervisor and coordinator apply to instructors only."}
        error_messages = {"external_group": {"unique": "This group is already mapped. Remove it first to change it."}}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tier"].choices = [("", "Choose a role")] + role_choices()
        self._site_words()

    def clean_external_group(self):
        name = self.cleaned_data["external_group"].strip().lstrip("/")
        if GroupMapping.objects.filter(external_group__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This group is already mapped. Remove it first to change it.")
        return name


class GroupTestForm(forms.Form):
    groups = forms.CharField(
        label="Groups this person is in", max_length=1000,
        help_text="Separate with commas, for example trn-instructors, trn-supervisors",
    )

    def names(self):
        return [g.strip() for g in re.split(r"[,\n;]+", self.cleaned_data["groups"]) if g.strip()]


class RestoreForm(forms.Form):
    confirm = forms.CharField(label="Type RESTORE to confirm", max_length=20,
                              widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}))

    def clean_confirm(self):
        from .backup import CONFIRM_WORD

        if self.cleaned_data["confirm"].strip() != CONFIRM_WORD:
            raise forms.ValidationError("Type the word RESTORE in capital letters to confirm.")
        return CONFIRM_WORD
