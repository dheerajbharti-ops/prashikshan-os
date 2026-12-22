"""The spreadsheet kinds: what each is for and the columns it takes.

One definition drives the parsers, the column guide on screen and the checks that the
template files in `sample_data/` match.
"""
from dataclasses import dataclass, field


def _resolved(cls):
    """Text on these definitions may hold {term:batch} placeholders for words an organisation
    can rename. Reading a text attribute gives the site's own words, so every screen,
    message and download that shows a kind or column uses the one terminology lookup."""
    plain = cls.__getattribute__

    def read(self, name):
        value = plain(self, name)
        if isinstance(value, str) and "{term:" in value:
            from org.terms import resolve_terms

            return resolve_terms(value)
        if name == "notes":
            return tuple(read_text(v) for v in value)
        return value

    def read_text(value):
        if "{term:" in value:
            from org.terms import resolve_terms

            return resolve_terms(value)
        return value

    cls.__getattribute__ = read
    return cls


@_resolved
@dataclass(frozen=True)
class Column:
    name: str
    required: bool
    format: str
    example: str
    aliases: tuple = ()


@_resolved
@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    purpose: str
    matched_on: str
    columns: tuple
    order_hint: str = ""
    notes: tuple = field(default_factory=tuple)

    @property
    def column_names(self):
        return [c.name for c in self.columns]

    @property
    def template_file(self):
        return f"{self.key}-template.csv"

    @property
    def sample_file(self):
        return f"{self.key}-sample.csv"


DATE = "Date, for example 2026-03-16 (15-03-2026 and 15/03/2026 also work)"
USER = "User name as people sign in with it"

KINDS = {
    "roster": Kind(
        key="roster",
        label="{term:tier.instructor} roster",
        purpose="Adds {term:tier.instructor:plural_lower} and updates their details, whether they are a {term:flag.supervisor:lower} or {term:flag.coordinator:lower}, how they sign in, the subjects they can teach and how many periods they can take each week.",
        matched_on="user name",
        order_hint="Import this first: other files refer to these people.",
        columns=(
            Column("username", True, USER, "first.last", ("user", "user_name", "login")),
            Column("display_name", True, "Name as shown on screen", "First Last", ("name", "full_name")),
            Column("title", False, "Job title", "Senior teacher"),
            Column("department", False, "{term:department} code", "OPS", ("dept",)),
            Column("supervisor", False, "yes or no; empty means no", "no", ("is_supervisor",)),
            Column("coordinator", False, "yes or no; empty means no", "no", ("is_coordinator",)),
            Column("sign_in", False,
                   "local (a password kept here, given on a slip) or directory (their organisation account); "
                   "empty means directory when directory sign-on is on, otherwise local",
                   "local", ("signin", "sign_in_way", "login_type")),
            Column("qualified_domains", False, "Domain codes separated by ;", "D1;D2", ("domains",)),
            Column("max_periods_per_week", False, "Whole number", "24", ("max_periods",)),
            Column("prep_pct", False, "Whole number (percent); empty means the site default", "25", ("prep",)),
            Column("admin_periods_per_week", False, "Whole number; empty means the site default", "4", ("admin_periods",)),
            Column("dev_periods_per_week", False, "Whole number; development time each week; empty means the site "
                   "default", "2", ("dev_periods", "development_periods")),
        ),
    ),
    "training_plan": Kind(
        key="training_plan",
        label="Training plan",
        purpose="Adds the {term:batch:plural_lower} you plan to run: which course, when, how many people and who leads them.",
        matched_on="{term:batch:lower} code",
        order_hint="Import after the courses and the {term:tier.instructor:lower} roster.",
        columns=(
            Column("batch_code", True, "Short code, unique for each {term:batch:lower}", "2026-A", ("batch",)),
            Column("course_code", True, "Code of a course in Courses", "C101", ("course",)),
            Column("start_date", True, DATE, "2026-03-16", ("start",)),
            Column("end_date", True, DATE, "2026-04-03", ("end",)),
            Column("strength", False, "Number of people expected", "24", ("size", "students")),
            Column("senior_instructor", False, USER, "first.last", ("lead_instructor", "lead")),
            Column("assistant_instructor", False, USER, "second.person", ("assistant",)),
            Column("version", False, "Syllabus version; empty means the current one", "2026", ("course_version",)),
        ),
    ),
    "students": Kind(
        key="students",
        label="{term:tier.student:plural}",
        purpose="Enrols {term:tier.student:plural_lower} in {term:batch:a}. People who have no account yet get one.",
        matched_on="{term:batch:lower} code and user name",
        order_hint="Import after the training plan.",
        columns=(
            Column("batch_code", True, "Code of {term:batch:a}", "2026-A", ("batch",)),
            Column("username", True, USER, "first.last", ("user", "user_name", "login")),
            Column("display_name", False, "Name as shown on screen", "First Last", ("name", "full_name")),
            Column("external_id", False, "Any reference number you use", "ST-2026-014", ("id", "reference")),
            Column("lab_username", False, "Their user name in the {term:lab:lower} (never a password)", "lab.first",
                   ("lab_user", "lab_login")),
        ),
    ),
    "leave": Kind(
        key="leave",
        label="Leave and availability",
        purpose="Records when {term:tier.instructor:plural_lower} are away, so plans can show who is free.",
        matched_on="user name, start date and end date",
        columns=(
            Column("username", True, USER, "first.last", ("user", "user_name")),
            Column("start_date", True, DATE, "2026-04-06", ("start", "from")),
            Column("end_date", True, DATE, "2026-04-08", ("end", "to")),
            Column(
                "status", False,
                "{term:leave.leave}, {term:leave.duty_away}, {term:leave.course_away}, {term:leave.lab_duty} or "
                "{term:leave.available}; empty means {term:leave.leave}",
                "leave", ("type",),
            ),
            Column("notes", False, "Short note", "Family event", ("note", "remarks")),
        ),
    ),
    "syllabus": Kind(
        key="syllabus",
        label="{term:syllabus}",
        purpose="Adds or updates a course's topics, week by week and day by day, with the periods for each.",
        matched_on="course, version, week, day and the row's place in that day",
        order_hint="A course or version that does not exist yet is created. Domains must already exist.",
        notes=("You can also paste a table copied from a document (rows that start and end with |).",),
        columns=(
            Column("course_code", True, "Course code", "C101", ("course",)),
            Column("version", True, "Version name", "2026", ("course_version",)),
            Column("week", True, "Week number, 1 or more", "1", ("week_no",)),
            Column("day", True, "Day of the week in the course, 1 to 7", "1", ("day_no",)),
            Column("domain", True, "Domain code from Courses", "D1"),
            Column("sub_domain", False, "Sub-domain code", "D1-A", ("subdomain",)),
            Column("topic", True, "Topic title", "Introduction to the course", ("title",)),
            Column("theory", False, "Periods, whole number", "2", ("t",)),
            Column("demonstration", False, "Periods, whole number", "1", ("d", "demo")),
            Column("practical", False, "Periods, whole number", "2", ("p", "prac")),
            Column("evaluation", False, "Periods, whole number", "0", ("e", "eval")),
            Column("order", False, "Place in the day, 1 for the first; empty means file order", "1", ("seq",)),
            Column("detail", False, "One or two lines on what is covered", "Aims and how the weeks are laid out", ("details",)),
            Column("course_title", False, "Only used when the course is new", "Full name of the course"),
        ),
    ),
    "catalogue": Kind(
        key="catalogue",
        label="{term:catalogue}",
        purpose="Adds or updates the {term:catalogue:lower}: each {term:catalogue.group:lower}, its topics and "
                "{term:catalogue.sub_topic:plural_lower}, the hours planned for each topic and who teaches it.",
        matched_on="{term:catalogue.group:lower} and topic (a topic written twice in one group is matched by its "
                   "place: the first, the second and so on)",
        order_hint="Import after the {term:tier.instructor:lower} roster if you name who teaches each topic. "
                   "Course topics with the same title are then linked to it.",
        notes=("You can also upload the spreadsheet itself (.xlsx): its first sheet is read.",
               "A new topic goes to the end of its group, in file order; a group that does not exist yet is added."),
        columns=(
            Column("group", True, "Name of the {term:catalogue.group:lower}", "Core skills",
                   ("subject_group", "subject")),
            Column("topic", True, "Topic title", "Introduction to the subject", ("title",)),
            Column("sub_topics", False, "{term:catalogue.sub_topic:plural} in teaching order, separated by ;",
                   "Key ideas; Worked example; Practice", ("subtopics", "sub_topic")),
            Column("planned_hours", False, "Hours, for example 6 or 7.5", "6", ("hours", "planned")),
            Column("instructor", False, USER + " of the {term:tier.instructor:lower} who leads the topic",
                   "first.last", ("lead_instructor",)),
            Column("notes", False, "Anything else", "Short note", ("note", "remarks")),
        ),
    ),
    "topic_links": Kind(
        key="topic_links",
        label="Links to the {term:catalogue:lower}",
        purpose="Links many course topics to the {term:catalogue:lower} at once: download the mapping sheet from "
                "the {term:catalogue:lower}, fill in its catalogue topic column and upload it here.",
        matched_on="row id from the mapping sheet",
        order_hint="Import after the {term:catalogue:lower} and the courses.",
        notes=("Write a topic as its title, or as {term:catalogue.group} / Topic where the topic list shows it that "
               "way. Capitals and extra spaces do not matter.",
               "Leave a catalogue topic cell empty to keep that row as it is. Write - to remove its link.",
               "Nothing is saved unless every row can be used: fix the rows with problems and upload the file again.",
               "The other columns are there to help you choose. They are not imported."),
        columns=(
            Column("row id", True, "The number from the mapping sheet; do not change it", "101", ("id",)),
            Column("course", False, "For reading only", "C101"),
            Column("version", False, "For reading only", "2026"),
            Column("week", False, "For reading only", "1"),
            Column("row order", False, "For reading only: the row's place in its week", "1"),
            Column("row title", False, "For reading only", "Introduction to the course"),
            Column("currently linked to", False, "For reading only", ""),
            Column("suggested topic", False, "For reading only", "Introduction to the subject"),
            Column("confidence", False, "For reading only: high, check or none", "check"),
            Column("catalogue topic", True,
                   "The topic to link the row to; empty keeps the row as it is; - removes its link",
                   "Introduction to the subject"),
        ),
    ),
    "activities": Kind(
        key="activities",
        label="Activities",
        purpose="Adds events and sessions to the planner, such as workshops, visits and meetings.",
        matched_on="title and start date",
        order_hint="You become the owner of the activities you import.",
        columns=(
            Column("title", True, "Name of the activity", "Welcome session", ("name",)),
            Column("category", True, "A category name or key from the Planner", "Workshop"),
            Column("start_date", True, DATE, "2026-05-09", ("date", "start")),
            Column("end_date", False, "Date; empty means the same day", "2026-05-09", ("end",)),
            Column("start_time", False, "Time, for example 09:30", "10:00", ("from",)),
            Column("end_time", False, "Time, for example 13:00", "13:00", ("to",)),
            Column("venue", False, "Place", "Room 1", ("place", "location")),
            Column("resource_person", False, "Who runs it", "First Last", ("speaker", "resource")),
            Column("notes", False, "Anything else", "Bring a notebook", ("note", "remarks")),
        ),
    ),
}

ORDER = ["roster", "training_plan", "students", "leave", "syllabus", "catalogue", "topic_links", "activities"]

# Kinds that whoever edits the catalogue may import (the rest are for the Super Admin).
CATALOGUE_KINDS = ("topic_links",)


def get_kind(key):
    return KINDS.get(key)
