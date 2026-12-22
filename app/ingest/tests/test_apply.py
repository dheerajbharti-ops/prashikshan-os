import datetime

from django.test import TestCase, override_settings

from accounts.models import User
from accounts.testing import make_user, with_features, no_features
from capacity.models import Assignment, Batch, Enrollment, InstructorProfile
from courses.models import Course, CourseVersion, Domain, TopicRow, Week
from ingest.apply import run_import
from ingest.parsers import parse
from org.models import Department, LeaveEntry
from planner.models import Activity, Category


def run(kind, text, actor, commit=True):
    parsed = parse(kind, text)
    assert not parsed.errors, parsed.errors
    return run_import(kind, parsed.rows, actor, commit)


class ApplyBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("root", tier="super_admin")
        Department.objects.create(code="ACAD", name="Academic")
        cls.net = Domain.objects.create(code="SCI", name="Science")
        cls.sys = Domain.objects.create(code="SST", name="Social science")
        cls.course = Course.objects.create(code="SCI07", title="Professional kitchen foundations")
        cls.v1 = CourseVersion.objects.create(course=cls.course, label="2026", is_current=True)
        cls.week = Week.objects.create(version=cls.v1, number=1)
        cls.row = TopicRow.objects.create(week=cls.week, day=1, order=1, domain=cls.net, topic="Intro", t_periods=2)


class RosterTests(ApplyBase):
    TEXT = ("username,display_name,title,department,qualified_domains,max_periods_per_week,prep_pct\n"
            "asha,Asha Verma,Teacher,ACAD,SCI;SST,24,\n")

    @no_features
    def test_create_change_unchanged(self):
        out = run("roster", self.TEXT, self.admin)
        self.assertEqual(out["counts"]["new"], 1)
        user = User.objects.get(username="asha")
        self.assertEqual(user.tier, "instructor")
        self.assertEqual(user.source, "local")
        self.assertFalse(user.has_usable_password())
        profile = InstructorProfile.objects.get(user=user)
        self.assertEqual(profile.max_periods_per_week, 24)
        self.assertIsNone(profile.prep_pct)
        self.assertEqual(sorted(profile.qualified_domains.values_list("code", flat=True)), ["SCI", "SST"])
        again = run("roster", self.TEXT, self.admin)
        self.assertEqual(again["counts"], {"new": 0, "changed": 0, "unchanged": 1, "error": 0})
        changed = run("roster", self.TEXT.replace("Teacher,ACAD,SCI;SST,24", "Senior teacher,ACAD,SCI,28"), self.admin)
        self.assertEqual(changed["counts"]["changed"], 1)
        fields = {c["field"]: (c["old"], c["new"]) for c in changed["outcomes"][0]["changes"]}
        self.assertEqual(fields["Title"], ("Teacher", "Senior teacher"))
        self.assertEqual(fields["Most periods a week"], ("24", "28"))
        self.assertEqual(fields["Domains"], ("SCI, SST", "SCI"))

    def test_empty_cells_keep_saved_values(self):
        run("roster", self.TEXT, self.admin)
        out = run("roster", "username,display_name,title\nasha,Asha Verma,\n", self.admin)
        self.assertEqual(out["counts"]["unchanged"], 1)
        self.assertEqual(User.objects.get(username="asha").title, "Teacher")

    def test_unknown_department_and_domain(self):
        out = run("roster", "username,display_name,department,qualified_domains\na,A,XYZ,\nb,B,,NOPE\n", self.admin)
        self.assertEqual(out["counts"]["error"], 2)
        self.assertIn("known: ACAD", out["outcomes"][0]["errors"][0]["expected"])
        self.assertEqual(out["outcomes"][1]["errors"][0]["column"], "qualified_domains")
        self.assertFalse(User.objects.filter(username__in=["a", "b"]).exists())

    @with_features(sso=True)
    def test_people_sign_in_through_sso_when_it_is_on(self):
        run("roster", self.TEXT, self.admin)
        self.assertEqual(User.objects.get(username="asha").source, "sso")

    def test_preview_keeps_nothing(self):
        out = run("roster", self.TEXT, self.admin, commit=False)
        self.assertEqual(out["counts"]["new"], 1)
        self.assertFalse(User.objects.filter(username="asha").exists())


class TrainingPlanTests(ApplyBase):
    HEAD = "batch_code,course_code,start_date,end_date,strength,senior_instructor,assistant_instructor\n"

    def test_create_change_and_errors(self):
        make_user("lead")
        make_user("pupil", tier="student")
        out = run("training_plan", self.HEAD + "B1,sci07,2026-01-05,2026-01-23,20,lead,\n"
                                               "B2,NOPE,2026-01-05,2026-01-23,,,\n"
                                               "B3,SCI07,2026-01-05,2026-01-23,,pupil,\n"
                                               "B4,SCI07,2026-01-05,2026-01-23,,ghost,\n", self.admin)
        self.assertEqual([o["status"] for o in out["outcomes"]], ["new", "error", "error", "error"])
        batch = Batch.objects.get(code="B1")
        self.assertEqual(batch.course_version, self.v1)
        self.assertEqual(batch.status, "draft")
        self.assertEqual(batch.senior_instructor.username, "lead")
        self.assertIn("import the roster first", out["outcomes"][3]["errors"][0]["expected"])
        changed = run("training_plan", self.HEAD + "B1,SCI07,2026-01-12,2026-01-30,22,,\n", self.admin)
        self.assertEqual(changed["counts"]["changed"], 1)
        batch.refresh_from_db()
        self.assertEqual(batch.start_date, datetime.date(2026, 1, 12))
        self.assertEqual(batch.senior_instructor.username, "lead")  # empty cell kept the lead

    def test_assignments_are_never_wiped(self):
        lead = make_user("lead")
        run("training_plan", self.HEAD + "B1,SCI07,2026-01-05,2026-01-23,20,lead,\n", self.admin)
        batch = Batch.objects.get(code="B1")
        Assignment.objects.create(batch=batch, topic_row=self.row, main_instructor=lead)
        run("training_plan", self.HEAD + "B1,SCI07,2026-01-05,2026-01-30,25,lead,\n", self.admin)
        self.assertEqual(Assignment.objects.filter(batch=batch).count(), 1)
        v2 = CourseVersion.objects.create(course=self.course, label="2027")
        out = run("training_plan", self.HEAD.rstrip("\n") + ",version\nB1,SCI07,2026-01-05,2026-01-30,25,lead,,2027\n",
                  self.admin)
        self.assertEqual(out["counts"]["error"], 1)
        self.assertIn("teaching assignments", out["outcomes"][0]["errors"][0]["expected"])
        batch.refresh_from_db()
        self.assertEqual(batch.course_version, self.v1)
        self.assertNotEqual(batch.course_version, v2)


class StudentsTests(ApplyBase):
    def test_enrol_creates_students_and_is_idempotent(self):
        Batch.objects.create(code="B1", course_version=self.v1, start_date=datetime.date(2026, 1, 5),
                             end_date=datetime.date(2026, 1, 23))
        make_user("staffer")
        text = "batch_code,username,display_name\nB1,meera,Meera Joshi\nB1,staffer,\nB9,zed,\n"
        out = run("students", text, self.admin)
        self.assertEqual([o["status"] for o in out["outcomes"]], ["new", "error", "error"])
        self.assertEqual(User.objects.get(username="meera").tier, "student")
        enrollment = Enrollment.objects.get(username="meera")
        self.assertEqual(enrollment.student.username, "meera")
        self.assertEqual(enrollment.display_name, "Meera Joshi")
        self.assertTrue(out["notes"])
        again = run("students", "batch_code,username,display_name\nB1,MEERA,Meera Joshi\n", self.admin)
        self.assertEqual(again["counts"]["unchanged"], 1)
        self.assertEqual(Enrollment.objects.count(), 1)


class LeaveTests(ApplyBase):
    def test_leave(self):
        make_user("asha")
        text = "username,start_date,end_date,status,notes\nasha,2026-04-06,2026-04-08,leave,Family\nnobody,2026-04-06,2026-04-08,,\n"
        out = run("leave", text, self.admin)
        self.assertEqual([o["status"] for o in out["outcomes"]], ["new", "error"])
        out = run("leave", text.replace("leave,Family", "course_away,Family"), self.admin)
        self.assertEqual(out["outcomes"][0]["changes"][0]["new"], "course_away")
        self.assertEqual(LeaveEntry.objects.get().status, "course_away")


class SyllabusApplyTests(ApplyBase):
    HEAD = "course_code,version,week,day,domain,sub_domain,topic,theory,demonstration,practical,evaluation\n"

    def test_update_existing_and_create_new_course(self):
        lead = make_user("lead")
        batch = Batch.objects.create(code="B1", course_version=self.v1, start_date=datetime.date(2026, 1, 5),
                                     end_date=datetime.date(2026, 1, 23))
        Assignment.objects.create(batch=batch, topic_row=self.row, main_instructor=lead)
        text = self.HEAD + ("SCI07,2026,1,1,SCI,,Intro,2,0,0,0\n"
                            "SCI07,2026,1,1,SCI,,Knives,0,1,2,0\n"
                            "ART09,1,1,1,SCI,,Hello,1,0,0,0\n"
                            "ART09,1,1,2,BAD,,Oops,1,0,0,0\n")
        out = run("syllabus", text, self.admin)
        self.assertEqual([o["status"] for o in out["outcomes"]], ["unchanged", "new", "new", "error"])
        self.assertIn("known: SCI, SST", out["outcomes"][3]["errors"][0]["expected"])
        self.assertTrue(any("ART09" in n for n in out["notes"]))
        self.assertTrue(Course.objects.get(code="ART09").current_version)
        changed = run("syllabus", self.HEAD + "SCI07,2026,1,1,SST,,Intro again,3,0,0,0\n", self.admin)
        self.assertEqual(changed["counts"]["changed"], 1)
        fields = {c["field"] for c in changed["outcomes"][0]["changes"]}
        self.assertEqual(fields, {"Domain", "Topic", "Lesson"})
        self.row.refresh_from_db()
        self.assertEqual(self.row.t_periods, 3)
        self.assertEqual(Assignment.objects.filter(topic_row=self.row).count(), 1)  # assignment kept
        self.assertEqual(TopicRow.objects.filter(week=self.week).count(), 2)  # nothing deleted

    def test_reimport_is_idempotent(self):
        text = self.HEAD + "SCI07,2027,1,1,SCI,,A,1,0,0,0\nSCI07,2027,2,3,SST,,B,0,0,2,1\n"
        run("syllabus", text, self.admin)
        out = run("syllabus", text, self.admin)
        self.assertEqual(out["counts"], {"new": 0, "changed": 0, "unchanged": 2, "error": 0})
        self.assertEqual(self.course.current_version, self.v1)  # a new version does not take over


class ActivitiesTests(ApplyBase):
    def test_activities(self):
        Category.objects.create(key="guest-talk", label="Guest talk")
        text = "title,category,start_date,start_time,end_time,venue\nTalk,guest talk,2026-05-09,10:00,11:00,Hall\nX,Nope,2026-05-09,,,\n"
        out = run("activities", text, self.admin)
        self.assertEqual([o["status"] for o in out["outcomes"]], ["new", "error"])
        activity = Activity.objects.get()
        self.assertEqual(activity.owner, self.admin)
        self.assertEqual(activity.end_date, datetime.date(2026, 5, 9))
        out = run("activities", text.replace("Hall", "Lab"), self.admin)
        self.assertEqual(out["outcomes"][0]["changes"], [{"field": "Venue", "old": "Hall", "new": "Lab"}])
        self.assertEqual(Activity.objects.count(), 1)


class ShippedExampleFilesTests(TestCase):
    """The filled example files are one consistent set: on top of the sample pack, each one
    imports completely, and the people, batches and courses they name are in the others."""

    ORDER = ("roster", "syllabus", "training_plan", "students", "leave", "activities")

    @no_features
    def test_every_example_file_imports_every_row_without_a_problem(self):
        import csv
        import json
        from pathlib import Path

        from django.conf import settings

        from ingest.datapack import apply_data_pack
        from ingest.kinds import KINDS

        samples = Path(settings.BASE_DIR) / "sample_data"
        apply_data_pack(json.loads((samples / "sample-pack.json").read_text(encoding="utf-8")))
        admin = make_user("root", tier="super_admin")
        for kind in self.ORDER:
            text = (samples / KINDS[kind].sample_file).read_text(encoding="utf-8")
            wanted = len([r for r in list(csv.reader(text.splitlines()))[1:] if any(r)])
            parsed = parse(kind, text)
            self.assertEqual(parsed.errors, [], kind)
            self.assertEqual(parsed.example_rows, [], kind)
            out = run_import(kind, parsed.rows, admin, commit=True)
            self.assertEqual(out["counts"]["error"], 0, (kind, out["outcomes"]))
            self.assertEqual(out["counts"]["new"] + out["counts"]["changed"] + out["counts"]["unchanged"], wanted, kind)
        self.assertTrue(User.objects.filter(username="asha.verma", tier="instructor").exists())
        self.assertEqual(Batch.objects.get(code="SCI07-27A").senior_instructor.username, "asha.verma")
