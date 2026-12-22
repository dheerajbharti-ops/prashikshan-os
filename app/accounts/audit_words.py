"""Plain words for audit entries.

The audit trail stores short codes ("task.update_posted", "planner.task") because they are
stable and easy to filter in an export. People reading the Audit page see words instead:

    action_words("stale.escalate")   -> "Stale task passed up"
    record_words("planner.task", 3)  -> "Task, record 3"

The codes stay in the stored row and in the CSV export.
"""
from django.apps import apps

from org.terms import term, term_form

# Whole actions that read better as their own phrase.
ACTIONS = {
    "login": "Signed in",
    "logout": "Signed out",
    "login.failed": "Sign-in failed",
    "login.blocked": "Sign-in blocked (too many wrong passwords)",
    "user.role_change": "Role changed",
    "user.password_change": "Password changed",
    "user.password_reset": "Password reset",
    "user.unlock": "Account unlocked",
    "password.request": "New password asked for",
    "password.request_dismiss": "Password request dismissed",
    "password.slips": "First sign-in slips made",
    "settings.update": "Settings changed",
    "user.preferences": "Display preferences changed",
    "setup.step": "Setup step",
    "task.edit": "Task details changed",
    "task.status": "Task moved to a new stage",
    "task.reassign": "Task given to someone else",
    "task.revert": "Task returned after cover ended",
    "task.update_posted": "Task update posted",
    "instructor.qualify": "Domain marked as qualified after development",
    "transfer.raise": "Hand-over asked for",
    "transfer.decide": "Hand-over decided",
    "transfer.revert": "Cover ended",
    "stale.raise": "Task marked stale",
    "stale.escalate": "Stale task passed up",
    "stale.resolve": "Stale task dealt with",
    "checklist.reset": "Checklist started again",
    "course_version.make_current": "Syllabus version made current",
    "import.apply": "Import applied",
    "import.discard": "Import discarded",
    "datapack.apply": "Data pack loaded",
    "datapack.export": "Data pack downloaded",
    "help.standard": "Standard help loaded",
    "backup.create": "Backup made",
    "backup.download": "Backup downloaded",
    "backup.restore": "Backup restored",
    "updates.upload": "Update package uploaded",
    "updates.upload_refused": "Update package upload refused",
    "updates.verify": "Update package checked",
    "updates.remove": "Update package removed",
    "updates.download": "Update package downloaded",
    "updates.report": "System report downloaded",
    "audit.export": "Audit trail downloaded",
    "demo.load": "Demo data loaded",
    "batch.live_with_critical": "Made live with critical problems showing",
    "batch.onboarding_export": "Onboarding list downloaded",
    "batch.onboarding_names": "Onboarding names changed",
    "batch.onboarding_sync": "Chat and vault set-up run",
    "batch.lab_address": "Lab address changed",
    "batch.lab_names": "Lab user names changed",
    "batch.lab_vault": "Lab sign-ins put in the vault",
    "batch.lab_file": "Lab sign-in import file made",
    "batch.course_lead_add": lambda: f"{term('course_lead')} named",
    "batch.course_lead_remove": lambda: f"{term('course_lead')} removed",
    "user.supervisor_add": lambda: f"Named {term('flag.supervisor')}",
    "user.supervisor_remove": lambda: f"No longer {term('flag.supervisor')}",
    "user.approves_plans": lambda: f"{term('flag.plan_approver')} changed",
    "batch.override": "Step forced (override)",
    "plan_change.create": "Training-plan change started",
    "plan_change.submit": "Training-plan change submitted",
    "plan_change.recommend": "Training-plan change recommended",
    "plan_change.approve": "Training-plan change approved",
    "plan_change.return": "Training-plan change returned",
    "plan_change.override": "Training-plan change forced (override)",
    "plan_change.discard": "Training-plan change discarded",
    "topic_days.spread": "Topic days spread over the week",
    "catalogue.link": lambda: f"Course topics linked to the {term_form('catalogue', 'lower')}",
}
VERBS = {"create": "added", "update": "changed", "delete": "removed"}
# "<thing>.<verb>" things. A callable is used where the word is one an organisation can rename.
THINGS = {
    "user": "Account",
    "groupmapping": "Group mapping",
    "holiday": "Holiday",
    "helptopic": "Help topic",
    "activity": "Activity",
    "checklist": "Checklist item",
    "task": "Task",
    "subtask": "Subtask",
    "milestone": "Milestone",
    "project": "Project",
    "leave": "Time away",
    "course": "Course",
    "course_version": "Syllabus version",
    "week": "Course week",
    "topic_row": "Topic",
    "catalogue_topic": "Catalogue topic",
    "catalogue_group": lambda: term("catalogue.group"),
    "assignment": "Teaching assignment",
    "batch": lambda: term("batch"),
    "enrollment": lambda: f"{term('tier.student')} enrolment",
    "instructor_profile": lambda: f"{term('tier.instructor')} details",
}
# Stored record types ("app.model") whose plain name is not simply the model's own name.
RECORDS = {
    "accounts.user": "Account",
    "accounts.groupmapping": "Group mapping",
    "org.sitesettings": "Settings",
    "org.leaveentry": "Time away",
    "capacity.batch": lambda: term("batch"),
    "capacity.enrollment": lambda: f"{term('tier.student')} enrolment",
    "capacity.instructorprofile": lambda: f"{term('tier.instructor')} details",
    "capacity.assignment": "Teaching assignment",
    "capacity.courselead": lambda: term("course_lead"),
    "courses.planchange": "Training-plan change",
    "courses.topicrow": "Topic",
    "courses.cataloguetopic": "Catalogue topic",
    "courses.cataloguegroup": lambda: term("catalogue.group"),
    "courses.courseversion": "Syllabus version",
    "guide.helptopic": "Help topic",
    "ingest.importjob": "Import",
    "ops.backuprecord": "Backup",
    "planner.stalealert": "Stale task notice",
    "planner.transferrequest": "Hand-over request",
    "planner.taskupdate": "Task update",
    "planner.checklistitem": "Checklist item",
    "setup": "Setup",
}


def _word(value):
    return value() if callable(value) else value


def action_words(action):
    """A stored action code in words a person would use."""
    action = str(action or "")
    if action in ACTIONS:
        return _word(ACTIONS[action])
    thing, _, verb = action.partition(".")
    name = _word(THINGS.get(thing)) if thing in THINGS else thing.replace("_", " ").capitalize()
    if not verb:
        return name
    return f"{name} {VERBS.get(verb, verb.replace('_', ' '))}"


def record_words(entity_type, entity_id=""):
    """A stored record type and number in words, or "" when the entry is about no record."""
    entity_type = str(entity_type or "")
    if not entity_type:
        return ""
    if entity_type in RECORDS:
        name = _word(RECORDS[entity_type])
    else:
        try:
            name = str(apps.get_model(entity_type)._meta.verbose_name).capitalize()
        except (LookupError, ValueError):
            name = entity_type.rpartition(".")[2].replace("_", " ").capitalize()
    return f"{name}, record {entity_id}" if entity_id else name


# Stored fields (and keys inside a stored value such as the links) that exist only for a
# feature. With the feature off they are left off the screen: the stored row is not changed.
FIELD_FEATURES = {
    "external_group": "sso", "sso_account_url": "sso", "group_mappings": "sso", "group_mappings_held_back": "sso",
    "vault_collection": "vault", "vault_url": "vault",
    "chat_channel": "chat", "chat_url": "chat",
}


def field_shown(name):
    """False for a stored field of a feature this installation does not have."""
    from config.features import enabled

    feature = FIELD_FEATURES.get(str(name))
    return feature is None or enabled(feature)


def shown_value(value):
    """A stored value without the parts that belong to an absent feature."""
    if isinstance(value, dict):
        return {k: shown_value(v) for k, v in value.items() if field_shown(k)}
    return value


FIELD_NAMES = {
    "org_name": "Organisation name", "org_short_name": "Organisation short name",
    "org_unit": "Organisation unit line", "org_logo": "Organisation logo",
    "org_logo_dark": "Organisation logo for dark mode", "accent_custom": "Custom accent colour",
    "accent_custom_dark": "Custom accent colour for dark mode", "default_mode": "Light or dark by default",
    "landing_scene": "Moving scene on the sign-in page", "landing_headline": "Sign-in page headline",
    "landing_subline": "Sign-in page line under the headline", "home_hidden": "Hidden from Home",
    "nav_hidden": "Hidden from the menu", "nav_order": "Menu order",
    "pref_mode": "Light or dark", "pref_density": "Spacing", "start_page": "Page after signing in",
}


def field_words(name):
    """A stored column name in words: "display_name" -> "Display name"."""
    name = str(name or "")
    if name in FIELD_NAMES:
        return FIELD_NAMES[name]
    if name.endswith("_id"):
        name = name[:-3]
    return name.replace("_", " ").capitalize()


def codes_matching(text):
    """Action codes whose plain words contain `text`, so the search box understands words."""
    text = str(text or "").strip().lower()
    if not text:
        return []
    from .models import AuditEvent

    known = set(ACTIONS) | set(AuditEvent.objects.order_by().values_list("action", flat=True).distinct())
    return [code for code in known if text in action_words(code).lower()]

