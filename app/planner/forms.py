from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from org.models import Department
from org.terms import term, term_form

from .models import Activity, ChecklistItem, ChecklistTemplate, Milestone, Phase, Project, Subtask, Tag, Task
from .services import staff_users

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
TIME = forms.TimeInput(attrs={"type": "time"}, format="%H:%M")


class UserChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.name


class ActivityForm(forms.ModelForm):
    template = forms.ModelChoiceField(
        queryset=ChecklistTemplate.objects.all(), required=False, label="Start from a checklist template",
        empty_label="No checklist for now",
        help_text="Copies a ready list of things to do before, during and after. You can change it later.",
    )
    confirm_clash = forms.BooleanField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Activity
        fields = ["title", "category", "start_date", "end_date", "start_time", "end_time", "venue", "resource_person", "batch",
                  "planned_hours", "notes"]
        widgets = {"start_date": DATE, "end_date": DATE, "start_time": TIME, "end_time": TIME,
                   "notes": forms.Textarea(attrs={"rows": 3})}
        labels = {"resource_person": "Resource person", "start_time": "Start time", "end_time": "End time",
                  "planned_hours": "Planned hours"}
        help_texts = {
            "planned_hours": "The owner's working hours this takes in all; they count in the owner's load, "
                             "shared over the working days from start to end.",
            "title": "A short name people will recognise",
            "end_date": "Same as the start date for a one-day activity.",
            "start_time": "Leave the times empty for an all-day activity.",
            "venue": "Where it takes place",
            "resource_person": "The name of the speaker or lead",
        }

    def __init__(self, *args, creating=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["end_date"].required = False
        self.fields["category"].empty_label = "Choose a category"
        from capacity.models import Batch

        # Optional link to one run of a course, so the batch page can show what is coming up.
        batch = self.fields["batch"]
        batch.required = False
        batch.label = term("batch")
        batch.empty_label = f"No {term_form('batch', 'lower')}"
        batch.help_text = f"Optional. Link a course activity to its {term_form('batch', 'lower')} so it shows on that page."
        batch.queryset = Batch.objects.exclude(status=Batch.Status.CLOSED) | Batch.objects.filter(
            pk=getattr(self.instance, "batch_id", None)
        )
        if not creating or not ChecklistTemplate.objects.exists():
            del self.fields["template"]

    def clean(self):
        data = super().clean()
        if data.get("start_date") and not data.get("end_date"):
            data["end_date"] = data["start_date"]
            self.instance.end_date = data["end_date"]
        if data.get("end_time") and not data.get("start_time"):
            self.add_error("start_time", "Give a start time too, or leave both times empty.")
        return data


class ChecklistItemForm(forms.ModelForm):
    assignee = UserChoice(queryset=staff_users(), required=False, empty_label="Nobody yet")

    class Meta:
        model = ChecklistItem
        fields = ["phase", "text", "assignee", "due"]
        widgets = {"due": DATE}
        labels = {"text": "What needs doing", "due": "Due date"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = staff_users()
        self.fields["phase"].empty_label = None


class ChecklistAddForm(forms.ModelForm):
    class Meta:
        model = ChecklistItem
        fields = ["phase", "text"]
        labels = {"text": "New item"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phase"].empty_label = None
        self.fields["text"].widget.attrs["placeholder"] = "For example: Book the hall"


class TemplateApplyForm(forms.Form):
    template = forms.ModelChoiceField(queryset=ChecklistTemplate.objects.all(), label="Checklist template", empty_label=None)
    reset = forms.BooleanField(required=False, widget=forms.HiddenInput)


def parse_tags(text):
    names = []
    for raw in (text or "").replace(";", ",").split(","):
        name = " ".join(raw.lower().split())[:40]
        if name and name not in names:
            names.append(name)
    return names


class TaskForm(forms.ModelForm):
    assignee = UserChoice(queryset=staff_users(), empty_label="Choose a person")  # narrowed in __init__
    tag_text = forms.CharField(
        required=False, label="Tags", help_text="Short words to find it by later. Separate with commas.",
    )

    class Meta:
        model = Task
        fields = ["title", "description", "department", "assignee", "development", "target_domain", "target_date",
                  "planned_hours", "priority", "activity", "project"]
        widgets = {"target_date": DATE, "description": forms.Textarea(attrs={"rows": 4})}
        labels = {"planned_hours": "Planned hours", "development": "Capability development",
                  "target_domain": "Domain it develops towards"}
        help_texts = {"title": "What needs doing, in a few words",
                      "development": "A course, certification or self-study. Its hours count with preparation, and "
                                     "once it is done the domain below can be marked as qualified.",
                      "target_domain": "For a development item: the domain the person is working towards."}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        from .permissions import can_assign_to_others, can_set_planned_hours

        self.user = user
        self.fields["target_date"].label = term("task.target_date")
        self.fields["department"].label = term("department")
        self.fields["department"].empty_label = "Choose one"
        self.fields["department"].queryset = Department.objects.all()
        self.fields["description"].required = True
        self.fields["activity"].empty_label = "None"
        self.fields["project"].empty_label = "None"
        self.fields["project"].queryset = Project.objects.exclude(status=Project.Status.DONE) | Project.objects.filter(
            pk=getattr(self.instance, "project_id", None)
        )
        # Tasks are given to instructors. Whoever holds the task now stays in the list, whatever their role.
        self.fields["assignee"].queryset = staff_users().filter(
            Q(tier="instructor") | Q(pk=getattr(self.instance, "assignee_id", None)))
        if user is not None and not can_assign_to_others(user):
            # Instructors raise tasks for themselves; supervisors assign.
            del self.fields["assignee"]
        self.fields["target_domain"].required = False
        self.fields["target_domain"].empty_label = "None"
        self.can_allot = user is None or can_set_planned_hours(user)
        target = term_form("task.target_date", "lower")
        self.fields["planned_hours"].help_text = (
            "Working hours this takes in all; they count in the assignee's load, shared over the working days "
            f"to the {target}. Hours given to its subtasks are taken out of this.")
        if not self.can_allot:
            # Planned hours are set by whoever allots the work: supervisors and coordinators. An
            # instructor gives them only for their own development item (its completion is then
            # approved by a supervisor).
            self.fields["planned_hours"].help_text = ("Only for a development item: the hours it takes you in all, "
                                                      f"shared over the working days to the {target}.")
        if self.instance.pk:
            self.fields["tag_text"].initial = ", ".join(t.name for t in self.instance.tags.all())
        elif user is not None and user.department_id:
            self.fields["department"].initial = user.department_id

    def clean(self):
        data = super().clean()
        if not data.get("development"):
            data["target_domain"] = None
            if not self.can_allot and "planned_hours" in data:
                data["planned_hours"] = self.instance.planned_hours if self.instance.pk else None
        return data

    def save(self, commit=True):
        task = super().save(commit=commit)
        if commit:
            self.save_tags(task)
        return task

    def save_tags(self, task):
        tags = [Tag.objects.get_or_create(name=name)[0] for name in parse_tags(self.cleaned_data.get("tag_text"))]
        task.tags.set(tags)


class TaskUpdateForm(forms.Form):
    text = forms.CharField(label="What was done", widget=forms.Textarea(attrs={"rows": 3}))
    issues = forms.CharField(label="Issues", required=False, widget=forms.Textarea(attrs={"rows": 2}),
                             help_text="Anything blocking you. Leave empty if none.")
    next_action = forms.CharField(label="Next action", required=False, widget=forms.TextInput(),
                                  help_text="One line on what is to be done and by when")


class SubtaskForm(forms.ModelForm):
    assignee = UserChoice(queryset=staff_users(), required=False, empty_label="The task's assignee")

    class Meta:
        model = Subtask
        fields = ["title", "target_date", "assignee", "planned_hours"]
        widgets = {"target_date": DATE}
        labels = {"title": "New subtask", "planned_hours": "Planned hours", "assignee": "Who does it"}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        from .permissions import can_set_planned_hours

        self.fields["target_date"].label = term("task.target_date")
        self.fields["assignee"].queryset = staff_users().filter(tier="instructor")
        if user is None or not can_set_planned_hours(user):
            # Whoever allots the work (supervisor or coordinator) picks the person and the hours.
            del self.fields["assignee"]
            del self.fields["planned_hours"]


class MilestoneForm(forms.ModelForm):
    class Meta:
        model = Milestone
        fields = ["title", "due_date"]
        widgets = {"due_date": DATE}
        labels = {"title": "New milestone", "due_date": "Due date"}


class ReassignForm(forms.Form):
    to_user = UserChoice(queryset=staff_users(), label="Give it to", empty_label="Choose a person")

    def __init__(self, *args, task=None, **kwargs):
        super().__init__(*args, **kwargs)
        # People who do the work: the Super Admin account looks after the system and is not offered.
        qs = staff_users().filter(tier="instructor")
        if task is not None:
            qs = qs.exclude(pk=task.assignee_id)
        self.fields["to_user"].queryset = qs


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["name", "description", "department", "status"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["department"].label = term("department")
        self.fields["department"].empty_label = "Choose one"

    def clean(self):
        data = super().clean()
        name, dept = data.get("name"), data.get("department")
        if name and dept:
            clash = Project.objects.filter(department=dept, name__iexact=name).exclude(pk=self.instance.pk)
            if clash.exists():
                raise ValidationError({"name": f"A project with this name already exists in that {term_form('department', 'lower')}."})
        return data
