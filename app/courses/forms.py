from django import forms

from org.terms import form_of

from .models import CatalogueGroup, CatalogueTopic, Course, CourseVersion, Domain, EndGoal, TopicRow, Week


class CourseForm(forms.ModelForm):
    end_goals = forms.CharField(
        label="End goals", required=False, widget=forms.Textarea(attrs={"rows": 4}),
        help_text="One per line: what a person can do by the end of the course.",
    )

    class Meta:
        model = Course
        fields = ["code", "title", "subtitle", "track"]
        labels = {"code": "Course code", "title": "Course name", "subtitle": "One-line description",
                  "track": "Track"}
        help_texts = {"code": "Short and without spaces, for example C101", "track": "The group of courses this one belongs to. Optional."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["end_goals"].initial = "\n".join(g.text for g in self.instance.end_goals.all())

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        if " " in code:
            raise forms.ValidationError("Use a code without spaces, for example C101.")
        return code

    def save_goals(self):
        """Keep the listed goals in order. Goals no longer listed are removed from the course page."""
        lines = [ln.strip()[:255] for ln in self.cleaned_data.get("end_goals", "").splitlines() if ln.strip()]
        course = self.instance
        existing = {g.text: g for g in course.end_goals.all()}
        for n, text in enumerate(lines, start=1):
            goal = existing.pop(text, None) or EndGoal(course=course, text=text)
            goal.order = n
            goal.save()
        for goal in existing.values():
            goal.delete()


class VersionForm(forms.Form):
    label = forms.CharField(label="Version name", max_length=40, help_text="For example 2027")
    copy_from = forms.ModelChoiceField(
        label="Start from", queryset=CourseVersion.objects.none(), required=False, empty_label="An empty plan",
        help_text="Copy the weeks and topics of an existing version, then change what is new.",
    )
    make_current = forms.BooleanField(label="Make this the current version", required=False)

    def __init__(self, *args, course, **kwargs):
        self.course = course
        super().__init__(*args, **kwargs)
        self.fields["copy_from"].queryset = course.versions.all()
        self.fields["copy_from"].initial = course.current_version

    def clean_label(self):
        label = self.cleaned_data["label"].strip()
        if self.course.versions.filter(label__iexact=label).exists():
            raise forms.ValidationError("This course already has a version with that name.")
        return label


class WeekForm(forms.ModelForm):
    class Meta:
        model = Week
        fields = ["number", "title"]
        labels = {"number": "Week number", "title": "What the week is about"}
        help_texts = {"title": "A short name for what this week covers"}

    def __init__(self, *args, version, **kwargs):
        self.version = version
        super().__init__(*args, **kwargs)

    def clean_number(self):
        number = self.cleaned_data["number"]
        if number < 1:
            raise forms.ValidationError("Use 1 or more.")
        clash = Week.objects.filter(version=self.version, number=number).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError(f"Week {number} already exists in this version.")
        return number


class TopicRowForm(forms.ModelForm):
    class Meta:
        model = TopicRow
        fields = ["day", "order", "topic", "detail", "domain", "sub_domain", "t_periods", "d_periods", "p_periods",
                  "e_periods", "certifications", "job_roles", "catalogue_topic"]
        labels = {"day": "Day", "order": "Place in the day", "topic": "Topic", "detail": "What is covered",
                  "domain": "Domain", "sub_domain": "Sub-domain", "certifications": "Certifications",
                  "job_roles": "Job roles"}
        help_texts = {"day": "1 to 7, the day of the course week", "order": "1 for the first topic of the day",
                      "certifications": "Only if this topic leads to one", "job_roles": "Only if relevant"}
        widgets = {"detail": forms.Textarea(attrs={"rows": 2}), "certifications": forms.TextInput(),
                   "job_roles": forms.TextInput()}

    def __init__(self, *args, week, terms, **kwargs):
        self.week = week
        super().__init__(*args, **kwargs)
        for key, name in zip("tdpe", ("t_periods", "d_periods", "p_periods", "e_periods")):
            self.fields[name].label = f"{terms.get('period.' + key)} periods"
        self.fields["domain"].queryset = Domain.objects.filter(parent__isnull=True)
        self.fields["sub_domain"].queryset = Domain.objects.filter(parent__isnull=False)
        topic = self.fields["catalogue_topic"]
        topic.queryset = CatalogueTopic.objects.select_related("group")
        topic.label_from_instance = lambda t: f"{t.group.name} · {t.title}"
        topic.label = f"In the {form_of(terms, 'catalogue', 'lower')}"
        topic.help_text = "The catalogue topic this row teaches. Optional."
        topic.empty_label = "Not linked"

    def clean_day(self):
        day = self.cleaned_data["day"]
        if not 1 <= day <= 7:
            raise forms.ValidationError("Use a day from 1 to 7.")
        return day

    def clean(self):
        data = super().clean()
        day, order = data.get("day"), data.get("order")
        if day and order:
            clash = TopicRow.objects.filter(week=self.week, day=day, order=order).exclude(pk=self.instance.pk)
            if clash.exists():
                self.add_error("order", f"Day {day} already has a topic in place {order}. Choose another place.")
        return data



def _instructors():
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(tier="instructor", is_active=True).order_by("display_name", "username")


class CatalogueGroupForm(forms.ModelForm):
    class Meta:
        model = CatalogueGroup
        fields = ["name", "order"]
        labels = {"name": "Name", "order": "Place in the list"}
        help_texts = {"order": "1 for the first group"}

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if CatalogueGroup.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("There is already a group with this name.")
        return name


class TopicPlanForm(forms.ModelForm):
    """The two things a lead of a batch that teaches the topic may change."""

    class Meta:
        model = CatalogueTopic
        fields = ["planned_hours", "lead_instructor"]
        labels = {"planned_hours": "Planned hours"}
        help_texts = {"planned_hours": "Hours meant for this topic across the training. Empty means not planned yet."}

    def __init__(self, *args, terms, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["lead_instructor"]
        field.queryset = _instructors()
        field.label = form_of(terms, "tier.instructor")
        field.help_text = "Who leads the teaching of this topic. Optional."
        field.empty_label = "Nobody named"

    def clean_planned_hours(self):
        value = self.cleaned_data.get("planned_hours")
        if value is not None and value < 0:
            raise forms.ValidationError("Use 0 or more.")
        return value


class CatalogueTopicForm(TopicPlanForm):
    sub_topics_text = forms.CharField(
        label="Sub-topics", required=False, widget=forms.Textarea(attrs={"rows": 6}),
        help_text="One per line, in the order they are taught.",
    )

    class Meta(TopicPlanForm.Meta):
        fields = ["group", "title", "order", "planned_hours", "lead_instructor", "notes"]
        labels = {"title": "Topic", "order": "Place in the group", "planned_hours": "Planned hours", "notes": "Notes"}
        help_texts = {**TopicPlanForm.Meta.help_texts, "order": "1 for the first topic of the group"}
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, terms, **kwargs):
        super().__init__(*args, terms=terms, **kwargs)
        self.fields["group"].label = form_of(terms, "catalogue.group")
        self.fields["group"].empty_label = None
        self.fields["sub_topics_text"].label = form_of(terms, "catalogue.sub_topic", "plural")
        self.fields["order"].required = False
        if self.instance.pk:
            self.fields["sub_topics_text"].initial = "\n".join(self.instance.sub_topics or [])
        # the field order on the page
        self.order_fields(["group", "title", "order", "sub_topics_text", "planned_hours", "lead_instructor", "notes"])

    def clean_title(self):
        return " ".join(self.cleaned_data["title"].split())

    def clean_order(self):
        value = self.cleaned_data.get("order")
        return value if value is not None else (self.instance.order or 0)

    def save(self, commit=True):
        from .catalogue import split_sub_topics

        self.instance.sub_topics = split_sub_topics(self.cleaned_data.get("sub_topics_text", "").splitlines())
        return super().save(commit)
