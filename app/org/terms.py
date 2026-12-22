"""Terminology: one place for every label an organisation may want to rename.

Python:    from org.terms import term;  term("task.target_date")
Templates: {% load org_tags %}{% term "task.target_date" %}

Defaults are below; `SiteSettings.terminology` overrides them key by key.
Other forms: `term_form("batch", "plural")`, and in templates {% term "batch" "plural" %}.
Stored text (help, tours) writes {term:batch} or {term:batch:plural}; `resolve_terms` fills it in.
"""
import re


DEFAULT_TERMS = {
    "tier.student": "Student",
    "tier.instructor": "Teacher",
    "tier.super_admin": "Super Admin",
    "flag.supervisor": "Supervisor",
    "flag.coordinator": "Coordinator",
    # A supervisor the Super Admin marked to approve training-plan changes.
    "flag.plan_approver": "Plan approver",
    # Named per batch by a supervisor: its course lead (accountable for the batch).
    # The batch's lead teacher (day-to-day teaching) is "senior_instructor" below.
    "course_lead": "Course lead",
    "task.target_date": "Target date",
    "department": "Department",
    "batch": "Batch",
    "period.t": "Lesson",
    "period.d": "Demonstration",
    "period.p": "Practical",
    "period.e": "Assessment",
    "syllabus": "Syllabus plan",
    "senior_instructor": "Lead teacher",
    "assistant_instructor": "Assistant teacher",
    "lab": "Practice lab",  # the students' practice system behind the third launch button
    "leave.leave": "On leave",
    "leave.duty_away": "Away on other work",
    "leave.course_away": "On training",
    "leave.lab_duty": "Lab supervision",
    "leave.available": "Available",
    # The topic catalogue: what is taught across courses, as subject groups, topics and sub-topics.
    "catalogue": "Topic catalogue",
    "catalogue.group": "Subject group",
    "catalogue.sub_topic": "Sub-topic",
}


# Terms that screens use in the plural. An organisation may give its own plural under
# "<key>.plural" in `SiteSettings.terminology`; otherwise `pluralise` works one out.
PLURAL_KEYS = ["batch", "tier.student", "tier.instructor", "tier.super_admin", "flag.supervisor",
               "flag.coordinator", "department",
               "course_lead", "senior_instructor", "flag.plan_approver", "catalogue.group", "catalogue.sub_topic"]
PLURAL_SUFFIX = ".plural"
FORMS = ("lower", "plural", "plural_lower", "a", "a_cap")
_PLACEHOLDER = re.compile(r"\{term:([a-z_.]+)(?::([a-z_]+))?\}")


def all_terms(site=None):
    """Defaults merged with the site's overrides (blank overrides are ignored)."""
    if site is None:
        from .models import SiteSettings

        site = SiteSettings.get()
    overrides = site.terminology if isinstance(site.terminology, dict) else {}
    return {**DEFAULT_TERMS, **{k: str(v) for k, v in overrides.items() if v}}


def term(key, site=None):
    """The label for `key`. An unknown key comes back unchanged so it is easy to spot."""
    return all_terms(site).get(key, key)


_JOINING_WORDS = re.compile(r"\s+(?:of|for|in|at|to|on)\s+", re.I)


def pluralise(label):
    """"Batch" -> "Batches", "Cohort" -> "Cohorts", "Faculty" -> "Faculties"; in a name such
    as "Head of Training" the first part takes the plural: "Heads of Training"."""
    label = str(label or "")
    if not label:
        return label
    joined = _JOINING_WORDS.search(label)
    if joined and joined.start() > 0:
        return pluralise(label[:joined.start()]) + label[joined.start():]
    low = label.lower()
    if low.endswith(("s", "x", "z", "ch", "sh")):
        return label + "es"
    if low.endswith("y") and len(low) > 1 and low[-2] not in "aeiou":
        return label[:-1] + "ies"
    return label + "s"


def lower_label(label):
    """Lower-case the words written Like This; leave acronyms (HQ, IT) alone."""
    return re.sub(r"\b[A-Z][a-z]+\b", lambda m: m.group(0).lower(), str(label or ""))


# Letters whose spoken name starts with a vowel sound: "an MCQ", "an SME", "an SOP", "a QA".
_AN_LETTERS = "AEFHILMNORSX"
_A_BEFORE = ("uni", "use", "usu", "uti", "ure", "eu", "one", "once")   # "a unit", "a user", "a one-off"
_AN_BEFORE = ("hour", "honest", "honour", "honor", "heir")


def article(label):
    """"a" or "an" for `label` as it is said: an acronym (a word in capitals) is read letter by
    letter ("a QA", "an SME course", "a UX lead"); other words by their first sound ("an intake",
    "a unit", "an hour")."""
    word = re.sub(r"[^A-Za-z]", "", (str(label or "").split() or [""])[0])
    if not word:
        return "a"
    if word.isupper():
        return "an" if word[0] in _AN_LETTERS else "a"
    low = word.lower()
    if low.startswith(_A_BEFORE):
        return "a"
    if low.startswith(_AN_BEFORE):
        return "an"
    return "an" if low[0] in "aeiou" else "a"


def with_article(label):
    """"a cohort", "an intake", "an SME course" (acronyms keep their capitals)."""
    low = lower_label(label)
    return f"{article(label)} {low}" if low else low


def named_with_article(label):
    """A role's name kept as the organisation wrote it: "a Supervisor", "an Area Lead",
    "a Head of Training", "a QA"."""
    label = str(label or "")
    return f"{article(label)} {label}" if label else label


def form_of(terms, key, form=""):
    """The label for `key` in one of FORMS, from an `all_terms()` dictionary."""
    label = terms.get(key, DEFAULT_TERMS.get(key, key))
    if form in ("plural", "plural_lower"):
        label = terms.get(key + PLURAL_SUFFIX) or pluralise(label)
    if form in ("lower", "plural_lower"):
        return lower_label(label)
    if form == "a":
        return with_article(label)
    if form == "a_cap":  # for the start of a sentence: "A cohort", "An intake"
        text = with_article(label)
        return text[:1].upper() + text[1:] if text else text   # "An SME course", not "An sme course"
    return label


def term_form(key, form="", site=None):
    """`term()` in another form: "lower", "plural", "plural_lower", "a" (with a/an) or "a_cap" ("A batch")."""
    return form_of(all_terms(site), key, form)


def resolve_terms(text, site=None, terms=None):
    """Replace {term:KEY} and {term:KEY:FORM} in stored text (help pages, tour steps).
    A placeholder naming an unknown key or form is left as written, so it is easy to spot."""
    text = "" if text is None else str(text)
    if "{term:" not in text:
        return text
    if terms is None:
        terms = all_terms(site)

    def swap(match):
        key, form = match.group(1), match.group(2) or ""
        if key not in DEFAULT_TERMS or (form and form not in FORMS):
            return match.group(0)
        return form_of(terms, key, form)

    return _PLACEHOLDER.sub(swap, text)


def role_label(user, site=None):
    """Display name of a user's role, for example "Instructor · Supervisor"."""
    terms = all_terms(site)
    parts = [terms.get(f"tier.{user.tier}", "")] if user.tier else []
    if user.is_instructor and user.is_supervisor:
        parts.append(terms["flag.supervisor"])
    if user.is_instructor and user.is_coordinator:
        parts.append(terms["flag.coordinator"])
    return " · ".join(p for p in parts if p)
