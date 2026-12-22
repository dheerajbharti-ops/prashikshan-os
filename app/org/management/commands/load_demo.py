"""Operational demo data for the invented school in the sample pack.

    python manage.py load_sample      # courses, categories, help (once)
    python manage.py load_demo        # people, batches, assignments, leave, activities, tasks

Everything is placed relative to today's date, so the screens always have something
happening this week. Running it again moves the same records to the new dates and adds
nothing twice. Demo people get no password: a Super Admin sets one, or they are only
used as names. Refuses to run on a system that is set up and holds real records unless
`--force` is given.
"""
import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

D = datetime.timedelta

# username, name, title, department, domains, max periods, supervisor, coordinator
PEOPLE = [
    ("asha.verma", "Asha Verma", "Senior teacher", "ACAD", "SCI;SST", 24, True, False),
    ("ravi.nair", "Ravi Nair", "Teacher", "ACAD", "SCI;HIN", 26, False, False),
    ("leela.fernandes", "Leela Fernandes", "Teacher", "ACAD", "ENG;SST", 26, False, False),
    ("omar.siddiqui", "Omar Siddiqui", "Teacher", "ACAD", "ENG;MAT", 24, False, False),
    ("priya.menon", "Priya Menon", "Maths teacher", "ACAD", "MAT;CSC", 24, False, False),
    ("daniel.dsouza", "Daniel D'Souza", "Student support lead", "SUPP", "LSK", 16, False, True),
    ("meenal.kapoor", "Meenal Kapoor", "Teacher", "ACAD", "SCI;ENG", 26, False, False),
    ("tariq.hussain", "Tariq Hussain", "Social science teacher", "ACAD", "SST;HIN", 26, False, False),
    ("grace.mathew", "Grace Mathew", "Computer teacher", "ACAD", "CSC;ART", 24, False, False),
    ("vikram.shetty", "Vikram Shetty", "Student counsellor", "SUPP", "LSK;ENG", 20, False, False),
]

# code, course, weeks from this Monday, status, lead, assistant, strength
BATCHES = [
    ("SCI07-DEMO", "SCI07", -1, "live", "asha.verma", "ravi.nair", 12),
    ("ENG10-DEMO", "ENG10", 2, "pending_approval", "leela.fernandes", "omar.siddiqui", 10),
    ("SST06-DEMO", "SST06", 4, "draft", "tariq.hussain", "", 14),
]

STUDENTS = {
    "SCI07-DEMO": [("meera.joshi", "Meera Joshi"), ("arjun.pillai", "Arjun Pillai"), ("sara.thomas", "Sara Thomas"),
                    ("dev.banerjee", "Dev Banerjee"), ("farah.khan", "Farah Khan"), ("joel.pereira", "Joel Pereira"),
                    ("anita.desai", "Anita Desai"), ("rohan.gupta", "Rohan Gupta")],
    "ENG10-DEMO": [("kabir.malhotra", "Kabir Malhotra"), ("nisha.rao", "Nisha Rao"), ("irfan.sheikh", "Irfan Sheikh"),
                    ("tara.iyer", "Tara Iyer"), ("neil.dcosta", "Neil D'Costa"), ("pooja.bhatt", "Pooja Bhatt")],
}

# username, start, end (days from this Monday; "today" entries from today), status, notes, cover
LEAVE = [
    ("ravi.nair", 7, 9, "leave", "Demo: family event", "meenal.kapoor", False),
    ("omar.siddiqui", 35, 39, "course_away", "Demo: short course on lab safety", "", False),
    ("leela.fernandes", 35, 36, "duty_away", "Demo: visiting a partner school", "", False),
    ("vikram.shetty", 24, 24, "lab_duty", "Demo: lab supervision for the science fair", "", False),
    ("priya.menon", -1, 1, "leave", "Demo: unwell", "grace.mathew", True),
]

# title, category key, day offset, length in days, start, end, venue, resource person, owner, batch, checklist ticks
ACTIVITIES = [
    ("SCI07 week 2 practical: separating mixtures", "practical-session", 0, 1, "10:00", "13:00", "Science lab", "Ravi Nair", "ravi.nair", "SCI07-DEMO", 6),
    ("Weekly staff meeting", "staff-meeting", 1, 1, "15:00", "16:00", "Staff room", "", "asha.verma", "", 0),
    ("Guest talk: careers in science", "guest-talk", 2, 1, "14:00", "15:30", "Assembly hall", "Visiting speaker", "daniel.dsouza", "SCI07-DEMO", 9),
    ("SCI07 end-of-unit test", "assessment", 9, 1, "09:30", "12:30", "Science lab", "Asha Verma", "asha.verma", "SCI07-DEMO", 4),
    ("Science lab clean-up morning", "practical-session", 9, 1, "09:00", "11:00", "Science lab", "Tariq Hussain", "tariq.hussain", "", 0),
    ("ENG10 board-year orientation", "orientation", 14, 1, "09:00", "11:00", "Assembly hall", "Leela Fernandes", "leela.fernandes", "ENG10-DEMO", 3),
    ("Workshop: writing clear reports", "workshop", 16, 1, "14:00", "16:30", "Staff room", "Omar Siddiqui", "omar.siddiqui", "ENG10-DEMO", 0),
    ("Visit to the city museum", "field-visit", 18, 1, "", "", "City museum", "Tariq Hussain", "tariq.hussain", "ENG10-DEMO", 5),
    ("Monthly staff meeting", "staff-meeting", 20, 1, "15:00", "16:00", "Staff room", "", "asha.verma", "", 0),
    ("Lecture series: water in our city", "lecture-series", 22, 3, "16:00", "17:00", "Assembly hall", "Meenal Kapoor", "meenal.kapoor", "", 2),
    ("ENG10 mid-term test", "assessment", 25, 1, "09:30", "11:30", "Computer room", "Leela Fernandes", "leela.fernandes", "ENG10-DEMO", 0),
    ("SST06 orientation", "orientation", 28, 1, "09:00", "11:00", "Assembly hall", "Tariq Hussain", "tariq.hussain", "SST06-DEMO", 1),
    ("Parents' open day", "community-event", 31, 1, "10:00", "13:00", "Assembly hall", "Daniel D'Souza", "daniel.dsouza", "", 7),
    ("Workshop: spreadsheets for teachers", "workshop", 35, 1, "14:00", "16:00", "Computer room", "Priya Menon", "priya.menon", "", 0),
    ("SST06 map-making day", "practical-session", 38, 1, "10:00", "15:00", "School garden", "Tariq Hussain", "tariq.hussain", "SST06-DEMO", 0),
]

PROJECTS = [
    ("Science lab refresh", "ACAD", "New equipment and a tidy store room for the science lab."),
    ("Student handbook", "SUPP", "One short handbook every new student receives."),
]

# title, dept, originator, assignee, target (days from today), status, priority, progress,
# activity title or "", project or "", latest update or ""
TASKS = [
    ("Order chemicals for SCI07 week 3", "ACAD", "asha.verma", "ravi.nair", 3, "in_progress", "high", 60, "", "Science lab refresh", "Two of three orders placed and confirmed."),
    ("Print test papers for SCI07", "ACAD", "asha.verma", "meenal.kapoor", 7, "assigned", "normal", 0, "SCI07 end-of-unit test", "", ""),
    ("Book the assembly hall for the guest talk", "SUPP", "daniel.dsouza", "vikram.shetty", -1, "in_progress", "normal", 50, "Guest talk: careers in science", "", "Hall is held; waiting for written confirmation."),
    ("Send joining notes to ENG10 students", "SUPP", "leela.fernandes", "daniel.dsouza", 8, "acknowledged", "normal", 0, "ENG10 board-year orientation", "", ""),
    ("Review the ENG10 lesson plan", "ACAD", "asha.verma", "leela.fernandes", 5, "pending_approval", "high", 90, "", "", "Plan updated for the new week 3 topics. Ready for review."),
    ("Check projector in the staff room", "SUPP", "daniel.dsouza", "vikram.shetty", -4, "assigned", "low", 0, "", "", ""),
    ("Replace two burners in the science lab", "ACAD", "asha.verma", "tariq.hussain", 12, "on_hold", "normal", 20, "", "Science lab refresh", "Waiting for the new burners to arrive."),
    ("Update the student handbook: lab rules", "SUPP", "daniel.dsouza", "vikram.shetty", 14, "in_progress", "normal", 40, "", "Student handbook", "First draft of the lab rules page written."),
    ("Collect feedback forms from SCI07", "SUPP", "asha.verma", "daniel.dsouza", 10, "assigned", "normal", 0, "SCI07 end-of-unit test", "", ""),
    ("Arrange transport for the museum visit", "SUPP", "tariq.hussain", "daniel.dsouza", 11, "in_progress", "high", 30, "Visit to the city museum", "", "Two quotes received."),
    ("Write the SST06 map worksheet", "ACAD", "tariq.hussain", "tariq.hussain", 30, "acknowledged", "normal", 0, "SST06 map-making day", "", ""),
    ("Label the store room shelves", "ACAD", "asha.verma", "grace.mathew", 20, "assigned", "low", 0, "", "Science lab refresh", ""),
    ("Draft the parents' day programme", "SUPP", "daniel.dsouza", "vikram.shetty", 16, "in_progress", "normal", 25, "Parents' open day", "", "Outline agreed with the class teachers."),
    ("Order certificates for SCI07", "SUPP", "asha.verma", "daniel.dsouza", 9, "completed", "normal", 100, "", "", "Certificates ordered and due on Thursday."),
    ("Set up the sign-in sheet for the guest talk", "SUPP", "daniel.dsouza", "vikram.shetty", 1, "completed", "low", 100, "Guest talk: careers in science", "", "Sheet printed and at the desk."),
    ("Archive last term's marks", "ACAD", "asha.verma", "omar.siddiqui", -14, "closed", "normal", 100, "", "", "Marks archived and checked."),
    ("Mark the SCI07 week 1 quiz", "ACAD", "asha.verma", "priya.menon", 2, "in_progress", "normal", 70, "", "", "Fourteen of twenty marked."),
    ("Prepare spreadsheet exercises", "ACAD", "priya.menon", "priya.menon", 28, "assigned", "normal", 0, "Workshop: spreadsheets for teachers", "", ""),
    ("Refresh the report-writing template", "ACAD", "leela.fernandes", "omar.siddiqui", 13, "acknowledged", "normal", 0, "Workshop: writing clear reports", "", ""),
    ("Check fire exit signs in the lab and computer room", "SUPP", "daniel.dsouza", "meenal.kapoor", 6, "in_progress", "urgent", 10, "", "", "Walked both rooms. One sign is missing."),
]
# Planned hours given to some of the tasks above (assigned duties in the load).
PLANNED_HOURS = {"Print test papers for SCI07": 4, "Update the student handbook: lab rules": 10,
                 "Draft the parents' day programme": 6, "Write the SST06 map worksheet": 5}
# Capability development items: title, originator, assignee, target domain, planned hours, start and
# target (days from today), status. The finished one is marked as qualified (a gained domain).
DEVELOPMENT = [
    ("Spoken English course for teachers", "asha.verma", "ravi.nair", "ENG", 24, -60, -21, "completed"),
    ("Hindi teaching certificate, level 2", "asha.verma", "meenal.kapoor", "HIN", 16, -10, 30, "in_progress"),
    ("Self-study: data handling basics", "grace.mathew", "grace.mathew", "MAT", 12, -5, 40, "acknowledged"),
    ("Mentoring skills for teachers", "asha.verma", "priya.menon", "LSK", 10, 7, 60, "assigned"),
]
GAINED_AFTER = "Spoken English course for teachers"
STALE_TASK = "Check fire exit signs in the lab and computer room"
TRANSFER_TASK = "Mark the SCI07 week 1 quiz"  # priya is away: asks grace to cover

# ---------------------------------------------------------------- coaching institute profile
# python manage.py load_sample --path sample_data/coaching-pack.json
# python manage.py load_demo --profile coaching
COACHING = {
    "PEOPLE": [
        ("sunil.bhat", "Sunil Bhat", "Head of physics", "ACAD", "PHY;MTH", 24, True, False),
        ("ritu.saxena", "Ritu Saxena", "Chemistry teacher", "ACAD", "CHE", 26, False, False),
        ("arif.qureshi", "Arif Qureshi", "Maths teacher", "ACAD", "MTH;PHY", 26, False, False),
        ("nandini.pillai", "Nandini Pillai", "Biology teacher", "ACAD", "BIO;CHE", 24, False, False),
        ("harsh.vora", "Harsh Vora", "Physics teacher", "ACAD", "PHY", 20, False, False),
        ("lata.krishnan", "Lata Krishnan", "Chemistry teacher", "ACAD", "CHE;BIO", 24, False, False),
        ("manoj.kulkarni", "Manoj Kulkarni", "Academic coordinator", "ACAD", "MTH;APT", 18, False, True),
        ("zoya.mirza", "Zoya Mirza", "Student counsellor", "SUPP", "APT", 16, False, False),
    ],
    "BATCHES": [
        ("JEE11-MORNING", "JEE11", -1, "live", "sunil.bhat", "arif.qureshi", 30),
        ("NEET12-EVENING", "NEET12", 2, "pending_approval", "nandini.pillai", "lata.krishnan", 24),
        ("BRD10-WEEKEND", "BRD10", 4, "draft", "manoj.kulkarni", "", 18),
    ],
    "STUDENTS": {
        "JEE11-MORNING": [("aditya.rane", "Aditya Rane"), ("bhavna.shah", "Bhavna Shah"), ("chetan.das", "Chetan Das"),
                          ("diya.kamath", "Diya Kamath"), ("eshan.gill", "Eshan Gill"), ("fatima.ansari", "Fatima Ansari")],
        "NEET12-EVENING": [("gauri.patil", "Gauri Patil"), ("hamid.lone", "Hamid Lone"), ("isha.bose", "Isha Bose"),
                           ("jatin.arora", "Jatin Arora")],
    },
    "LEAVE": [
        ("arif.qureshi", 7, 8, "leave", "Demo: family wedding", "harsh.vora", False),
        ("ritu.saxena", 21, 22, "course_away", "Demo: workshop on new exam pattern", "", False),
        ("zoya.mirza", 10, 10, "lab_duty", "Demo: supervising the mock test", "", False),
        ("harsh.vora", -1, 1, "leave", "Demo: unwell", "sunil.bhat", True),
    ],
    "ACTIVITIES": [
        ("JEE11 weekly test 2", "assessment", 3, 1, "09:00", "11:00", "Test hall", "Manoj Kulkarni", "manoj.kulkarni", "JEE11-MORNING", 4),
        ("Faculty meeting", "staff-meeting", 1, 1, "18:00", "19:00", "Room B", "", "sunil.bhat", "", 0),
        ("Parents' meeting: JEE11 progress", "community-event", 8, 1, "17:00", "18:30", "Room A", "Sunil Bhat", "sunil.bhat", "JEE11-MORNING", 6),
        ("Doubt-clearing marathon", "workshop", 10, 1, "10:00", "14:00", "Library corner", "Arif Qureshi", "arif.qureshi", "JEE11-MORNING", 0),
        ("NEET12 orientation", "orientation", 14, 1, "16:00", "17:00", "Room A", "Nandini Pillai", "nandini.pillai", "NEET12-EVENING", 3),
        ("Guest talk: managing exam stress", "guest-talk", 17, 1, "16:00", "17:00", "Room A", "Visiting counsellor", "zoya.mirza", "", 2),
        ("Full-length mock test", "assessment", 22, 1, "09:00", "12:00", "Test hall", "Manoj Kulkarni", "manoj.kulkarni", "JEE11-MORNING", 0),
        ("BRD10 orientation", "orientation", 28, 1, "10:00", "11:00", "Room B", "Manoj Kulkarni", "manoj.kulkarni", "BRD10-WEEKEND", 1),
    ],
    "PROJECTS": [
        ("Question bank", "ACAD", "One shared bank of practice questions, tagged by chapter."),
    ],
    "TASKS": [
        ("Set the JEE11 weekly test 2 paper", "ACAD", "manoj.kulkarni", "arif.qureshi", 1, "in_progress", "high", 60, "JEE11 weekly test 2", "Question bank", "Maths and physics sections done."),
        ("Print answer sheets for the weekly test", "SUPP", "manoj.kulkarni", "zoya.mirza", 2, "assigned", "normal", 0, "JEE11 weekly test 2", "", ""),
        ("Send progress cards to JEE11 parents", "SUPP", "sunil.bhat", "zoya.mirza", 6, "acknowledged", "normal", 0, "Parents' meeting: JEE11 progress", "", ""),
        ("Review the NEET12 course plan", "ACAD", "sunil.bhat", "nandini.pillai", 5, "pending_approval", "high", 90, "", "", "Week 2 now starts with ecosystems. Ready for review."),
        ("Tag 50 chemistry questions by chapter", "ACAD", "sunil.bhat", "ritu.saxena", 12, "in_progress", "normal", 40, "", "Question bank", "Twenty tagged."),
        ("Book the test hall for the mock test", "SUPP", "manoj.kulkarni", "zoya.mirza", -2, "in_progress", "normal", 50, "Full-length mock test", "", "Hall held; waiting for the caretaker to confirm."),
        ("Fix the projector in Room B", "SUPP", "manoj.kulkarni", "zoya.mirza", -5, "assigned", "low", 0, "", "", ""),
        ("Mark JEE11 weekly test 1", "ACAD", "sunil.bhat", "harsh.vora", 1, "in_progress", "normal", 70, "", "", "Twenty-one of thirty marked."),
        ("Collect fees reminders list", "SUPP", "manoj.kulkarni", "zoya.mirza", 9, "completed", "normal", 100, "", "", "List shared with the office."),
        ("Archive last session's test scores", "ACAD", "sunil.bhat", "lata.krishnan", -14, "closed", "normal", 100, "", "", "Scores archived and checked."),
        ("Draft the BRD10 weekend timetable", "ACAD", "manoj.kulkarni", "manoj.kulkarni", 20, "on_hold", "normal", 20, "", "", "Waiting for room bookings."),
        ("Update the error-log template", "ACAD", "manoj.kulkarni", "arif.qureshi", 4, "in_progress", "urgent", 10, "", "", "Started; one column still unclear."),
    ],
    "PLANNED_HOURS": {"Set the JEE11 weekly test 2 paper": 6, "Tag 50 chemistry questions by chapter": 8},
    "DEVELOPMENT": [
        ("Organic chemistry refresher", "sunil.bhat", "lata.krishnan", "CHE", 12, -40, -10, "completed"),
        ("Biology question-setting workshop", "sunil.bhat", "ritu.saxena", "BIO", 8, -5, 25, "in_progress"),
    ],
    "GAINED_AFTER": "Organic chemistry refresher",
    "STALE_TASK": "Update the error-log template",
    "TRANSFER_TASK": "Mark JEE11 weekly test 1",  # Harsh is away: asks Sunil to cover
    "COVER": "sunil.bhat",
    "FALLBACK": ("arif.qureshi", "sunil.bhat"),
}
SCHOOL = {"PEOPLE": PEOPLE, "BATCHES": BATCHES, "STUDENTS": STUDENTS, "LEAVE": LEAVE, "ACTIVITIES": ACTIVITIES,
          "PROJECTS": PROJECTS, "TASKS": TASKS, "PLANNED_HOURS": PLANNED_HOURS, "DEVELOPMENT": DEVELOPMENT,
          "GAINED_AFTER": GAINED_AFTER, "STALE_TASK": STALE_TASK, "TRANSFER_TASK": TRANSFER_TASK,
          "COVER": "grace.mathew", "FALLBACK": ("asha.verma", "meenal.kapoor")}
PROFILES = {"school": SCHOOL, "coaching": COACHING}


class Command(BaseCommand):
    help = "Load operational demo data for the sample school (people, batches, leave, activities, tasks)."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true",
                            help="Load even though setup is finished and real records exist.")
        parser.add_argument("--profile", choices=sorted(PROFILES), default="school",
                            help="school (the default sample pack) or coaching (sample_data/coaching-pack.json).")

    def handle(self, *args, force=False, profile="school", **options):
        self.d = PROFILES[profile]
        from org.timezones import activate_site_zone

        activate_site_zone()
        from capacity.models import Batch
        from courses.models import Course
        from org.models import SiteSettings
        from planner.models import Activity, Task

        missing = [code for _, code, *_ in self.d["BATCHES"] if not Course.objects.filter(code=code).exists()]
        if missing:
            raise CommandError("The sample pack is not loaded (no course %s). Run: python manage.py load_sample%s"
                               % (", ".join(missing), "" if profile == "school" else " --path sample_data/coaching-pack.json"))
        site = SiteSettings.get()
        real = (
            Batch.objects.exclude(code__in=[b[0] for b in self.d["BATCHES"]]).exists()
            or Activity.objects.exclude(title__in=[a[0] for a in self.d["ACTIVITIES"]]).exists()
            or Task.objects.exclude(title__in=[t[0] for t in self.d["TASKS"]] + [t[0] for t in self.d["DEVELOPMENT"]]).exists()
        )
        if site.setup_done and real and not force:
            raise CommandError("This system is set up and holds real records, so demo data was not loaded. "
                               "Use --force only on a system you can throw away.")
        with transaction.atomic():
            counts = self.load(timezone.localdate())
        from accounts.audit import audit

        audit(None, "demo.load", after=counts, summary="Demo data loaded")
        self.stdout.write(self.style.SUCCESS("Demo data loaded: " + ", ".join(f"{v} {k}" for k, v in counts.items())))

    # ------------------------------------------------------------------ parts

    def load(self, today):
        monday = today - D(days=today.weekday())
        users = self.people()
        batches = self.batches(monday, users)
        self.assignments(batches, users)
        students = self.students(batches)
        leave = self.leave(today, users)
        activities = self.activities(today, users, batches)
        tasks = self.tasks(today, users, activities)
        development = self.development(today, users)
        return {"teachers": len(users), "batches": len(batches), "students": students, "leave entries": leave,
                "activities": len(activities), "tasks": tasks, "development items": development}

    def people(self):
        from accounts.models import User
        from capacity.models import InstructorProfile
        from courses.models import Domain
        from org.models import Department

        users = {}
        for username, name, title, dept, domains, max_periods, supervisor, coordinator in self.d["PEOPLE"]:
            user = User.objects.filter(username=username).first()
            if user is None:
                user = User(username=username, source=User.Source.LOCAL)
                user.set_unusable_password()
            user.display_name, user.title, user.tier = name, title, "instructor"
            user.is_supervisor, user.is_coordinator = supervisor, coordinator
            user.department = Department.objects.filter(code=dept).first()
            user.staff_id = user.staff_id or f"T-{len(users) + 101}"
            user.save()
            profile, _ = InstructorProfile.objects.get_or_create(user=user)
            profile.max_periods_per_week = max_periods
            profile.save()
            profile.qualified_domains.set(Domain.objects.filter(code__in=domains.split(";")))
            users[username] = user
        return users

    def batches(self, monday, users):
        from capacity.models import Batch
        from capacity.services import default_names
        from courses.models import CourseVersion

        found = {}
        for code, course, offset, status, lead, assistant, strength in self.d["BATCHES"]:
            version = (CourseVersion.objects.filter(course__code=course, is_current=True).first()
                       or CourseVersion.objects.filter(course__code=course).order_by("-label").first())
            weeks = version.weeks.count() or 1
            start = monday + D(weeks=offset)
            values = {
                "course_version": version, "start_date": start, "end_date": start + D(weeks=weeks) - D(days=3),
                "strength": strength, "status": status, "senior_instructor": users[lead],
                "assistant_instructor": users.get(assistant), **default_names(code),
            }
            found[code], _ = Batch.objects.update_or_create(code=code, defaults=values)
        return found

    def assignments(self, batches, users):
        """Mostly sound, with one of each problem the capacity checks look for."""
        from capacity.models import Assignment
        from courses.models import TopicRow

        qualified = {}
        for username, _, _, _, domains, *_ in self.d["PEOPLE"]:
            for code in domains.split(";"):
                qualified.setdefault(code, []).append(username)

        def pick(domain_code, turn, avoid=()):
            names = [n for n in qualified.get(domain_code[:3], []) if n not in avoid] or [
                n for n in self.d["FALLBACK"] if n not in avoid]
            return names[turn % len(names)]

        for code, batch in batches.items():
            rows = list(TopicRow.objects.filter(week__version=batch.course_version).exclude(change_status="removed")
                        .select_related("week", "domain").order_by("week__number", "day", "order"))
            Assignment.objects.filter(batch=batch).exclude(topic_row__in=rows).delete()
            for i, row in enumerate(rows):
                week, domain = row.week.number, row.domain.code
                main = pick(domain, i // 3)
                standby = pick(domain, i // 3 + 1, avoid=(main,))
                if code == "SCI07-DEMO":
                    if week == 3 and i % 2 == 0:
                        main, standby = "ravi.nair", "meenal.kapoor"      # Ravi is on leave that week: use standby
                    if week == 3 and row.day == 5:
                        standby = ""                                       # no standby yet
                    if week == 2 and row.day == 4:
                        main = "grace.mathew"                              # covering outside her domains
                elif code == "ENG10-DEMO":
                    if week == 1:
                        main, standby = "leela.fernandes", "meenal.kapoor"  # one person carries the week: overload
                    if week == 2 and row.day <= 3:
                        main, standby = "omar.siddiqui", "vikram.shetty"   # steady, high load
                    if week == 4 and row.day <= 2:
                        main, standby = "omar.siddiqui", "leela.fernandes"  # both away that week
                elif code == "SST06-DEMO":
                    if week >= 2:
                        main = standby = ""                                # draft: not assigned yet
                elif code == "JEE11-MORNING":
                    # The batch started last week: week 2 is this week, week 3 is next week.
                    if week == 2 and row.day <= 3:
                        main, standby = "harsh.vora", "sunil.bhat"        # Harsh is away around today: standby
                    if week == 2 and row.day == 5:
                        standby = ""                                       # no standby yet
                    if week == 3 and row.day == 1:
                        main = "zoya.mirza"                                # covering outside her subjects
                    if week == 3 and row.day == 2:
                        main, standby = "arif.qureshi", "harsh.vora"      # Arif is away next Monday and Tuesday
                elif code == "NEET12-EVENING":
                    if week == 1:
                        main, standby = "lata.krishnan", "nandini.pillai"  # one person carries the week: overload
                elif code == "BRD10-WEEKEND":
                    if week >= 2:
                        main = standby = ""                                # draft: not assigned yet
                Assignment.objects.update_or_create(batch=batch, topic_row=row, defaults={
                    "main_instructor": users.get(main), "standby_instructor": users.get(standby)})

    def students(self, batches):
        from accounts.models import User
        from capacity.models import Enrollment

        count = 0
        for code, people in self.d["STUDENTS"].items():
            batch = batches[code]
            for n, (username, name) in enumerate(people, 1):
                account = User.objects.filter(username=username, tier="student").first()
                Enrollment.objects.update_or_create(batch=batch, username=username, defaults={
                    "display_name": name, "external_id": f"S-{code[:3]}-{n:03d}", "student": account,
                    "status": "active" if batch.status == "live" else "invited"})
                count += 1
        return count

    def leave(self, today, users):
        from org.models import LeaveEntry

        monday = today - D(days=today.weekday())
        for username, start, end, status, notes, cover, from_today in self.d["LEAVE"]:
            user, base = users[username], today if from_today else monday
            LeaveEntry.objects.filter(user=user, notes=notes).delete()
            LeaveEntry.objects.update_or_create(user=user, start=base + D(days=start), end=base + D(days=end), defaults={
                "status": status, "notes": notes, "recommended_cover": users.get(cover)})
        return len(self.d["LEAVE"])

    def activities(self, today, users, batches):
        from planner.models import Activity, Category, ChecklistItem, ChecklistTemplate
        from planner.services import apply_template

        template = ChecklistTemplate.objects.order_by("name").first()
        fallback = Category.objects.order_by("label").first()
        found = {}
        for title, cat, offset, days, start, end, venue, person, owner, batch, ticks in self.d["ACTIVITIES"]:
            first = today + D(days=offset)
            if first.weekday() + days > 5:  # keep demo events on working days
                first += D(days=7 - first.weekday())
            values = {
                "category": Category.objects.filter(key=cat).first() or fallback,
                "start_date": first, "end_date": first + D(days=days - 1),
                "start_time": datetime.time.fromisoformat(start) if start else None,
                "end_time": datetime.time.fromisoformat(end) if end else None,
                "venue": venue, "resource_person": person, "owner": users[owner], "batch": batches.get(batch),
                "notes": "Demo activity.",
            }
            activity = Activity.objects.filter(title=title).order_by("pk").first()
            if activity is None:
                activity = Activity.objects.create(title=title, **values)
            else:
                for key, value in values.items():
                    setattr(activity, key, value)
                activity.save()
            if ticks and template and not activity.checklist_items.exists():
                apply_template(activity, template)
            if ticks:
                items = list(ChecklistItem.objects.filter(activity=activity).order_by("phase__order", "id"))
                for n, item in enumerate(items):
                    item.done = n < ticks
                    item.assignee = item.assignee or users[owner]
                    item.save(update_fields=["done", "assignee", "updated_at"])
            found[title] = activity
        return found

    def tasks(self, today, users, activities):
        from org.models import Department
        from planner.models import Project, StaleAlert, Task, TaskUpdate, TransferRequest

        now = timezone.now()
        projects = {}
        for name, dept, text in self.d["PROJECTS"]:
            projects[name], _ = Project.objects.update_or_create(
                name=name, department=Department.objects.get(code=dept), defaults={"description": text})
        for (title, dept, originator, assignee, target, status, priority, progress, activity, project,
             update) in self.d["TASKS"]:
            values = {
                "department": Department.objects.get(code=dept), "originator": users[originator],
                "assignee": users[assignee], "target_date": today + D(days=target),
                "start_date": today + D(days=min(target, 0) - 6), "status": status, "priority": priority,
                "progress": progress, "activity": activities.get(activity), "project": projects.get(project),
                "description": "Demo task.",
            }
            task = Task.objects.filter(title=title).order_by("pk").first()
            if task is None:
                task = Task.objects.create(title=title, **values)
            else:
                for key, value in values.items():
                    if key != "department":  # the code keeps its first department
                        setattr(task, key, value)
                task.save()
            if update and not task.updates.exists():
                TaskUpdate.objects.create(task=task, author=users[assignee], text=update)
            if title == self.d["STALE_TASK"]:
                # Quiet for longer than the stale limit, with the alert the daily job would raise.
                quiet = now - D(days=12)
                Task.objects.filter(pk=task.pk).update(created_at=quiet)
                TaskUpdate.objects.filter(task=task).update(created_at=quiet)
                if not StaleAlert.objects.filter(task=task, resolved_at__isnull=True).exists():
                    StaleAlert.objects.create(task=task, raised_at=now - D(hours=20))
            if title == self.d["TRANSFER_TASK"]:
                back = today + D(days=2)
                if not TransferRequest.objects.filter(task=task, status="pending").exists():
                    TransferRequest.objects.create(
                        task=task, from_user=users[assignee], to_user=users[self.d["COVER"]], kind="temporary",
                        reason="Away for a few days", revert_on=back)
        return len(self.d["TASKS"])

    def development(self, today, users):
        """Planned hours on a few tasks, development items, and one domain gained after one."""
        from capacity.models import InstructorProfile, QualificationChange
        from courses.models import Domain
        from org.models import Department
        from planner.models import Task

        for title, hours in self.d["PLANNED_HOURS"].items():
            Task.objects.filter(title=title).update(planned_hours=hours)
        dept = Department.objects.get(code="ACAD")  # both packs name their teaching department ACAD
        for title, originator, assignee, domain, hours, start, target, status in self.d["DEVELOPMENT"]:
            values = {"department": dept, "originator": users[originator], "assignee": users[assignee],
                      "development": True, "target_domain": Domain.objects.get(code=domain), "planned_hours": hours,
                      "start_date": today + D(days=start), "target_date": today + D(days=target), "status": status,
                      "progress": 100 if status == "completed" else 0, "description": "Demo development item.",
                      "finished_on": today + D(days=target) if status == "completed" else None}
            task = Task.objects.filter(title=title).order_by("pk").first()
            if task is None:
                task = Task.objects.create(title=title, **values)
            else:
                for key, value in values.items():
                    if key != "department":
                        setattr(task, key, value)
                task.save()
            if title == self.d["GAINED_AFTER"]:
                profile = InstructorProfile.objects.get(user=users[assignee])
                profile.qualified_domains.add(task.target_domain)
                change = (QualificationChange.objects.filter(user=users[assignee], domain=task.target_domain,
                                                             kind="gained").order_by("-id").first())
                if change:
                    change.on, change.task, change.by = today + D(days=target + 1), task, users[originator]
                    change.save(update_fields=["on", "task", "by", "updated_at"])
        return len(self.d["DEVELOPMENT"])
