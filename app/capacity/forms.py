from django import forms

from courses.models import CourseVersion, Domain
from org.models import LeaveEntry
from org.terms import term, term_form

from .models import Batch, Enrollment, InstructorProfile
from config.features import enabled

from .services import NAME_FEATURES, instructors


def clean_lab_address(value):
    """A lab address must be a web address (http or https) with a host; blank stays blank."""
    from urllib.parse import urlsplit

    value = (value or "").strip()
    if not value:
        return ""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise forms.ValidationError("Use a web address that starts with https:// (or http://), without a user name.")
    return value


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class PersonChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.name


class LeaveForm(forms.ModelForm):
    """Own leave for instructors; `person` appears only for coordinators and supervisors."""

    person = PersonChoice(queryset=None, label="Person", required=True, empty_label="Choose a person")
    recommended_cover = PersonChoice(
        queryset=None,
        required=False,
        empty_label="Nobody",
        label="Who should cover your tasks?",
        help_text="Your open tasks are offered to this person while you are away.",
    )

    class Meta:
        model = LeaveEntry
        fields = ["start", "end", "status", "notes", "recommended_cover"]
        labels = {"start": "First day away", "end": "Last day away", "status": "Status"}
        help_texts = {"start": "Pick the day from the calendar, or type it.", "notes": "Optional, for example where you will be."}
        widgets = {"start": DateInput(), "end": DateInput()}

    def __init__(self, *args, actor=None, can_choose_person=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        people = instructors()
        self.fields["recommended_cover"].queryset = people
        if can_choose_person:
            self.fields["person"].queryset = people
            if self.instance.pk:
                self.fields["person"].initial = self.instance.user_id
            elif actor is not None:
                self.fields["person"].initial = actor.pk
            self.order_fields(["person"])
        else:
            del self.fields["person"]
        self.fields["status"].choices = [
            (value, term(f"leave.{value}")) for value, _ in LeaveEntry.Status.choices
        ]

    def get_person(self):
        if "person" in self.fields:
            return self.cleaned_data.get("person")
        return self.instance.user if self.instance.pk else self.actor

    def clean(self):
        data = super().clean()
        start, end = data.get("start"), data.get("end")
        if start and end and end < start:
            self.add_error("end", "The last day cannot be before the first day.")
        who = self.get_person()
        cover = data.get("recommended_cover")
        if who and cover and cover.pk == who.pk:
            self.add_error("recommended_cover", "Choose someone other than the person who is away.")
        if who and start and end:
            clash = LeaveEntry.objects.filter(user=who, start=start, end=end).exclude(pk=self.instance.pk)
            if clash.exists():
                self.add_error("start", "There is already an entry for these exact dates. Edit that one instead.")
        return data

    def save(self, commit=True):
        self.instance.user = self.get_person()
        return super().save(commit)


class ProfileForm(forms.ModelForm):
    qualified_domains = forms.ModelMultipleChoiceField(
        queryset=Domain.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Qualified domains",
        help_text="Rows in these domains count as qualified. Others are cross-domain cover.",
    )

    class Meta:
        model = InstructorProfile
        fields = ["qualified_domains", "max_periods_per_week", "prep_pct", "dev_periods_per_week",
                  "admin_periods_per_week"]
        labels = {
            "max_periods_per_week": "Weekly maximum (periods)",
            "prep_pct": "Preparation %",
            "dev_periods_per_week": "Development periods per week",
            "admin_periods_per_week": "Admin periods per week",
        }

    def __init__(self, *args, site=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["max_periods_per_week"].help_text = "For example 30"
        if site is not None:
            self.fields["prep_pct"].help_text = f"Leave empty to use the site default ({site.default_prep_pct}%)."
            self.fields["admin_periods_per_week"].help_text = (
                f"Leave empty to use the site default ({site.default_admin_periods})."
            )
            self.fields["dev_periods_per_week"].help_text = (
                f"Standing time for courses, certification and self-study. Leave empty to use the site default "
                f"({site.default_dev_periods})."
            )

    def clean_prep_pct(self):
        value = self.cleaned_data.get("prep_pct")
        if value is not None and value > 300:
            self.add_error("prep_pct", "Use a percentage between 0 and 300.")
        return value


class VersionChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.course.code} · {obj.course.title} ({obj.label})"


class BatchForm(forms.ModelForm):
    course_version = VersionChoice(
        queryset=CourseVersion.objects.select_related("course").order_by("course__code", "-is_current", "label"),
        label="Course",
        empty_label="Choose a course",
    )
    senior_instructor = PersonChoice(queryset=None, required=False, empty_label="Not set yet")
    assistant_instructor = PersonChoice(queryset=None, required=False, empty_label="Not set yet")

    class Meta:
        model = Batch
        fields = ["code", "course_version", "start_date", "end_date", "strength", "senior_instructor",
                  "assistant_instructor", "lab_url"]
        labels = {"code": "Code", "start_date": "Start date", "end_date": "End date", "strength": "Expected number"}
        help_texts = {"code": "Short and unique, for example 2026-A", "start_date": "Pick the day from the calendar, or type it."}
        widgets = {"start_date": DateInput(), "end_date": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("senior_instructor", "assistant_instructor"):
            self.fields[name].queryset = instructors()
            self.fields[name].label = term(name)
        lab = term("lab")
        self.fields["lab_url"].label = f"{lab} address"
        self.fields["lab_url"].required = False
        self.fields["lab_url"].help_text = (
            f"Where this {term_form('batch', 'lower')}'s {term_form('tier.student', 'plural_lower')} open the "
            f"{lab.lower()}, for example https://lab.example.org/. Leave empty to use the address in Settings, Links.")

    def clean_code(self):
        return (self.cleaned_data.get("code") or "").strip()

    def clean_lab_url(self):
        return clean_lab_address(self.cleaned_data.get("lab_url"))

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", "The end date cannot be before the start date.")
        lead, assistant = data.get("senior_instructor"), data.get("assistant_instructor")
        if lead and assistant and lead.pk == assistant.pk:
            self.add_error("assistant_instructor", f"Choose someone other than the {term_form('senior_instructor', 'lower')}.")
        return data


class OnboardingNamesForm(forms.ModelForm):
    class Meta:
        model = Batch
        fields = ["external_group", "vault_collection", "chat_channel"]
        labels = {
            "external_group": "Directory group name",
            "vault_collection": "Vault collection name",
            "chat_channel": "Chat channel name",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only the names of systems that are switched on here; the others keep what they hold.
        for name, feature in NAME_FEATURES.items():
            if not enabled(feature):
                del self.fields[name]
        for f in self.fields.values():
            f.required = True


class StudentForm(forms.ModelForm):
    class Meta:
        model = Enrollment
        fields = ["username", "display_name", "external_id", "lab_username"]
        labels = {"username": "Username", "display_name": "Full name", "external_id": "Reference number",
                  "lab_username": "Lab user name"}
        help_texts = {"username": "Their sign-in name, for example first.last",
                      "lab_username": "Optional: their user name in the practice lab (never the password)."}

    def __init__(self, *args, batch=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.batch = batch
        self.fields["lab_username"].label = f"{term('lab')} user name"
        self.fields["lab_username"].help_text = (
            f"Optional: their user name in the {term_form('lab', 'lower')} (never the password).")
        if not enabled("vault"):
            self.fields["lab_username"].help_text = (
                f"Optional: their user name in the {term_form('lab', 'lower')}, shown to them on Home.")

    def clean_lab_username(self):
        return (self.cleaned_data.get("lab_username") or "").strip()

    def clean_username(self):
        name = (self.cleaned_data.get("username") or "").strip()
        if self.batch and Enrollment.objects.filter(batch=self.batch, username__iexact=name).exists():
            raise forms.ValidationError(f"This person is already in the {term_form('batch', 'lower')}.")
        return name
