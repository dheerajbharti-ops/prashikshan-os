"""Screens, permissions, audit and the database side of the load rules."""
import datetime
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Notification
from accounts.testing import make_user, all_features
from capacity import services as svc
from capacity.models import Assignment, Batch, CourseLead, Enrollment, InstructorProfile
from courses.models import Course, CourseVersion, Domain, TopicRow, Week
from org.models import Holiday, LeaveEntry, SiteSettings


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.monday = svc.week_start(timezone.localdate())
        course = Course.objects.create(code="SCI07", title="Cooking from the ground up")
        cls.version = CourseVersion.objects.create(course=course, label="2026", is_current=True)
        w1 = Week.objects.create(version=cls.version, number=1)
        w2 = Week.objects.create(version=cls.version, number=2)
        cls.net = Domain.objects.create(code="SCI", name="Science")
        cls.routing = Domain.objects.create(code="SCI-SAU", name="Sauces", parent=cls.net)
        cls.web = Domain.objects.create(code="ART", name="Carpentry basics")
        cls.row1 = TopicRow.objects.create(week=w1, day=1, order=1, domain=cls.net, topic="Knife skills",
                                           t_periods=4, p_periods=2)
        cls.row2 = TopicRow.objects.create(week=w1, day=2, order=1, domain=cls.net, sub_domain=cls.routing,
                                           topic="Basic sauces", t_periods=3)
        cls.row3 = TopicRow.objects.create(week=w2, day=1, order=1, domain=cls.web, topic="Simple joints", d_periods=5)
        cls.asha = make_user("asha", display_name="Asha Rao")
        cls.ben = make_user("ben", display_name="Ben Ito")
        cls.sup = make_user("sup", is_supervisor=True, display_name="Sam Supervisor")
        cls.coord = make_user("coord", is_coordinator=True)
        cls.root = make_user("root", tier="super_admin")
        cls.student = make_user("kiran", tier="student")
        for u in (cls.asha, cls.ben):
            p = InstructorProfile.objects.create(user=u, max_periods_per_week=30, prep_pct=0, admin_periods_per_week=0,
                                                dev_periods_per_week=0)
            p.qualified_domains.add(cls.net)
        cls.batch = Batch.objects.create(code="SCI07-A", course_version=cls.version, senior_instructor=cls.asha,
                                         start_date=cls.monday, end_date=cls.monday + datetime.timedelta(days=30),
                                         status="live")


class GatherTests(Base):
    def test_slots_placed_and_load_across_batches(self):
        other = Batch.objects.create(code="SCI07-B", course_version=self.version, start_date=self.monday,
                                     end_date=self.monday + datetime.timedelta(days=30))
        Assignment.objects.create(batch=self.batch, topic_row=self.row1, main_instructor=self.asha)
        Assignment.objects.create(batch=other, topic_row=self.row2, main_instructor=self.asha)
        snap = svc.Snapshot(SiteSettings.get())
        self.assertEqual(len(snap.slots), 6)
        web = [s for s in snap.slots if s.row_id == self.row3.pk][0]
        self.assertEqual(web.week, self.monday + datetime.timedelta(weeks=1))
        self.assertEqual(snap.loads(self.monday)[self.asha.pk].contact, 9)

    def test_removed_rows_and_closed_batches_are_left_out(self):
        TopicRow.objects.filter(pk=self.row3.pk).update(change_status="removed")
        Batch.objects.create(code="OLD", course_version=self.version, start_date=self.monday,
                             end_date=self.monday, status="closed")
        snap = svc.Snapshot(SiteSettings.get())
        self.assertEqual({s.row_id for s in snap.slots}, {self.row1.pk, self.row2.pk})
        self.assertEqual({s.batch_code for s in snap.slots}, {"SCI07-A"})

    def test_leave_makes_away_issue(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.row1, main_instructor=self.asha,
                                  standby_instructor=self.ben)
        LeaveEntry.objects.create(user=self.asha, start=self.monday + datetime.timedelta(days=3),
                                  end=self.monday + datetime.timedelta(days=4))
        LeaveEntry.objects.create(user=self.ben, start=self.monday, end=self.monday, status="available")
        kinds = {(i.kind, i.row_id) for i in svc.Snapshot(SiteSettings.get()).issues()}
        self.assertIn(("away", self.row1.pk), kinds)

    def test_site_budget_uses_holidays(self):
        site = SiteSettings.get()
        full = svc.site_week_budget(site, self.monday)
        Holiday.objects.create(date=self.monday, name="Founders day")
        self.assertEqual(svc.site_week_budget(site, self.monday), full - site.week_pattern["mon"])


class PermissionTests(Base):
    def get(self, user, url):
        self.client.force_login(user)
        return self.client.get(url)

    def test_students_cannot_open_capacity_or_batches(self):
        for url in (reverse("capacity:index"), reverse("capacity:load"), reverse("batches:index"),
                    reverse("batches:detail", args=["SCI07-A"]), reverse("capacity:matrix", args=["SCI07-A"])):
            self.assertEqual(self.get(self.student, url).status_code, 403, url)

    def test_every_page_renders_for_supervisor(self):
        Enrollment.objects.create(batch=self.batch, username="kiran", display_name="Kiran Das")
        urls = [reverse("capacity:index"),
                reverse("capacity:matrix", args=["SCI07-A"]), reverse("capacity:load"),
                reverse("capacity:load_person", args=[self.asha.pk]), reverse("capacity:coverage"),
                reverse("capacity:coverage") + f"?unit=hours&domain={self.net.pk}&batch=SCI07-A",
                reverse("capacity:leave"), reverse("capacity:leave_new"), reverse("capacity:instructors"),
                reverse("capacity:instructor_edit", args=[self.asha.pk]), reverse("batches:index"),
                reverse("batches:new"), reverse("batches:detail", args=["SCI07-A"]),
                reverse("batches:edit", args=["SCI07-A"]), reverse("batches:onboarding", args=["SCI07-A"])]
        for url in urls:
            response = self.get(self.sup, url)
            self.assertEqual(response.status_code, 200, url)
            self.assertNotIn(b"style=", response.content, url)

    def test_instructor_sees_only_own_load(self):
        response = self.get(self.ben, reverse("capacity:load"))
        self.assertContains(response, "Ben Ito")
        self.assertNotContains(response, "Asha Rao")
        self.assertEqual(self.get(self.ben, reverse("capacity:load_person", args=[self.asha.pk])).status_code, 403)
        self.assertEqual(self.get(self.ben, reverse("capacity:instructors")).status_code, 403)

    def test_instructor_sees_only_batches_they_lead(self):
        self.assertEqual(self.get(self.ben, reverse("batches:detail", args=["SCI07-A"])).status_code, 403)
        self.assertEqual(self.get(self.asha, reverse("batches:detail", args=["SCI07-A"])).status_code, 200)
        self.assertNotContains(self.get(self.ben, reverse("batches:index")), "SCI07-A")

    def test_lead_instructor_assigns_their_own_batches_topics_others_only_read(self):
        response = self.get(self.asha, reverse("capacity:matrix", args=["SCI07-A"]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Save assignments")
        other = Batch.objects.create(code="SCI07-Z", course_version=self.version, senior_instructor=self.ben,
                                     assistant_instructor=self.asha, start_date=self.monday, end_date=self.monday)
        response = self.get(self.asha, reverse("capacity:matrix", args=[other.code]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'form="matrix-form"')
        self.assertNotContains(response, "Save assignments")
        save_all = reverse("capacity:assign_all", args=[other.code])
        self.assertEqual(self.client.post(save_all, {f"main_{self.row1.pk}": self.ben.pk}).status_code, 403)
        url = reverse("capacity:assign_row", args=[other.code, self.row1.pk])
        self.assertEqual(self.client.post(url, {"main": self.ben.pk}).status_code, 403)

    def test_only_supervisors_edit_profiles_and_create_batches(self):
        self.assertEqual(self.get(self.coord, reverse("capacity:instructor_edit", args=[self.asha.pk])).status_code,
                         403)
        self.assertEqual(self.get(self.coord, reverse("batches:new")).status_code, 403)
        self.assertEqual(self.get(self.root, reverse("batches:new")).status_code, 200)


class MatrixTests(Base):
    def setUp(self):
        self.client.force_login(self.sup)
        self.url = reverse("capacity:assign_row", args=["SCI07-A", self.row1.pk])

    def test_save_row_and_audit(self):
        response = self.client.post(self.url, {"main": self.asha.pk, "standby": self.ben.pk})
        self.assertRedirects(response, reverse("capacity:matrix", args=["SCI07-A"]) + f"#row-{self.row1.pk}",
                             fetch_redirect_response=False)
        a = Assignment.objects.get(batch=self.batch, topic_row=self.row1)
        self.assertEqual((a.main_instructor, a.standby_instructor), (self.asha, self.ben))
        self.assertTrue(AuditEvent.objects.filter(action="assignment.create").exists())
        self.client.post(self.url, {"main": self.ben.pk, "standby": ""})
        a.refresh_from_db()
        self.assertEqual((a.main_instructor, a.standby_instructor), (self.ben, None))
        self.assertTrue(AuditEvent.objects.filter(action="assignment.update").exists())

    def test_main_equal_standby_is_rejected_with_message(self):
        response = self.client.post(self.url, {"main": self.asha.pk, "standby": self.asha.pk}, follow=True)
        self.assertContains(response, "must be a different person")
        self.assertFalse(Assignment.objects.exists())

    def test_row_from_another_course_is_refused(self):
        other = CourseVersion.objects.create(course=Course.objects.create(code="X1", title="X"), label="1")
        row = TopicRow.objects.create(week=Week.objects.create(version=other, number=1), day=1, domain=self.net,
                                      topic="Elsewhere")
        response = self.client.post(reverse("capacity:assign_row", args=["SCI07-A", row.pk]), {"main": self.asha.pk})
        self.assertEqual(response.status_code, 404)

    def test_matrix_groups_options_and_badges(self):
        LeaveEntry.objects.create(user=self.ben, start=self.monday, end=self.monday)
        response = self.client.get(reverse("capacity:matrix", args=["SCI07-A"]))
        html = response.content.decode()
        self.assertIn('label="Qualified"', html)
        self.assertIn('label="Other teachers (cross-domain)"', html)
        self.assertIn("Ben Ito · 0/30 OK · away", html)
        self.assertIn('data-tour="matrix-main"', html)
        self.assertIn('data-tour="matrix-standby"', html)
        filtered = self.client.get(reverse("capacity:matrix", args=["SCI07-A"]) + f"?domain={self.web.pk}")
        self.assertContains(filtered, "Simple joints")
        self.assertNotContains(filtered, "Basic sauces")

    def test_capacity_home_lists_unassigned_first(self):
        response = self.client.get(reverse("capacity:index"))
        self.assertContains(response, "No main teacher for")
        self.assertContains(response, 'data-tour="capacity-attention"')
        self.assertEqual(response.context["issues"][0].kind, "unassigned")
        self.assertLessEqual(len(response.context["stats"]), 4)


class LeaveTests(Base):
    def test_instructor_records_own_leave_with_cover(self):
        self.client.force_login(self.ben)
        data = {"start": "2026-05-04", "end": "2026-05-06", "status": "leave", "notes": "",
                "recommended_cover": self.asha.pk}
        with mock.patch("capacity.views._propose_cover", return_value=[1]) as propose:
            response = self.client.post(reverse("capacity:leave_new"), data, follow=True)
        entry = LeaveEntry.objects.get()
        self.assertEqual((entry.user, entry.recommended_cover), (self.ben, self.asha))
        propose.assert_called_once_with(self.ben, datetime.date(2026, 5, 4), datetime.date(2026, 5, 6), self.asha)
        self.assertContains(response, "offered to Asha Rao")
        self.assertTrue(AuditEvent.objects.filter(action="leave.create").exists())

    def test_leave_saves_when_planner_hook_is_missing(self):
        self.client.force_login(self.ben)
        data = {"start": "2026-05-04", "end": "2026-05-04", "status": "course_away", "recommended_cover": self.asha.pk}
        with mock.patch.dict("sys.modules", {"planner.services": None}):
            response = self.client.post(reverse("capacity:leave_new"), data, follow=True)
        self.assertContains(response, "Leave saved.")
        self.assertEqual(LeaveEntry.objects.count(), 1)

    def test_end_before_start_and_self_cover_are_errors(self):
        self.client.force_login(self.ben)
        response = self.client.post(reverse("capacity:leave_new"), {"start": "2026-05-04", "end": "2026-05-01",
                                                                     "status": "leave", "recommended_cover": self.ben.pk})
        self.assertContains(response, "cannot be before the first day")
        self.assertContains(response, "someone other than")
        self.assertFalse(LeaveEntry.objects.exists())

    def test_instructor_cannot_edit_someone_elses_leave(self):
        entry = LeaveEntry.objects.create(user=self.asha, start=datetime.date(2026, 5, 4), end=datetime.date(2026, 5, 4))
        self.client.force_login(self.ben)
        self.assertEqual(self.client.get(reverse("capacity:leave_edit", args=[entry.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("capacity:leave_delete", args=[entry.pk])).status_code, 403)

    def test_coordinator_records_leave_for_anyone(self):
        self.client.force_login(self.coord)
        data = {"person": self.asha.pk, "start": "2026-05-04", "end": "2026-05-05", "status": "duty_away"}
        self.client.post(reverse("capacity:leave_new"), data)
        self.assertEqual(LeaveEntry.objects.get().user, self.asha)
        entry = LeaveEntry.objects.get()
        self.client.post(reverse("capacity:leave_delete", args=[entry.pk]))
        self.assertFalse(LeaveEntry.objects.exists())
        self.assertTrue(AuditEvent.objects.filter(action="leave.delete").exists())


class ProfileTests(Base):
    def test_supervisor_edits_profile(self):
        self.client.force_login(self.sup)
        url = reverse("capacity:instructor_edit", args=[self.asha.pk])
        self.client.post(url, {"qualified_domains": [self.web.pk], "max_periods_per_week": 24, "prep_pct": "",
                               "admin_periods_per_week": 2})
        p = InstructorProfile.objects.get(user=self.asha)
        self.assertEqual((p.max_periods_per_week, p.prep_pct, p.admin_periods_per_week), (24, None, 2))
        self.assertEqual(list(p.qualified_domains.all()), [self.web])
        event = AuditEvent.objects.get(action="instructor_profile.update")
        self.assertEqual(event.after["qualified_domains"], [self.web.pk])


class BatchTests(Base):
    def test_create_sets_default_names_and_audits(self):
        self.client.force_login(self.sup)
        response = self.client.post(reverse("batches:new"), {
            "code": "SCI07-B", "course_version": self.version.pk, "start_date": "2026-06-01",
            "end_date": "2026-07-01", "strength": 20, "senior_instructor": self.asha.pk})
        self.assertRedirects(response, reverse("batches:detail", args=["SCI07-B"]), fetch_redirect_response=False)
        b = Batch.objects.get(code="SCI07-B")
        self.assertEqual((b.status, b.external_group, b.chat_channel), ("draft", "batch-sci07-b", "batch-sci07-b"))
        self.assertTrue(AuditEvent.objects.filter(action="batch.create").exists())

    def test_lead_and_assistant_must_differ(self):
        self.client.force_login(self.sup)
        response = self.client.post(reverse("batches:new"), {
            "code": "X", "course_version": self.version.pk, "start_date": "2026-06-01", "end_date": "2026-05-01",
            "strength": 1, "senior_instructor": self.asha.pk, "assistant_instructor": self.asha.pk})
        self.assertContains(response, "Choose someone other than the lead teacher")
        self.assertContains(response, "cannot be before the start date")

    def test_lifecycle_moves(self):
        draft = Batch.objects.create(code="DR1", course_version=self.version, senior_instructor=self.asha,
                                     assistant_instructor=self.ben, start_date=self.monday, end_date=self.monday)
        move = reverse("batches:move", args=["DR1"])
        # Lead instructor can send for approval but not approve.
        self.client.force_login(self.asha)
        self.client.post(move, {"to": "pending_approval"})
        draft.refresh_from_db()
        self.assertEqual(draft.status, "pending_approval")
        self.assertTrue(Notification.objects.filter(user=self.sup, kind="batch.submit").exists())
        self.assertTrue(Notification.objects.filter(user=self.ben, kind="batch.submit").exists())
        self.assertEqual(self.client.post(move, {"to": "live"}).status_code, 403)
        # No course lead is named: a supervisor may approve only as an override, with a reason;
        # skipping a step is refused.
        self.client.force_login(self.sup)
        self.client.post(move, {"to": "closed"})
        self.client.post(move, {"to": "live"})
        draft.refresh_from_db()
        self.assertEqual(draft.status, "pending_approval")
        # Its topics have nobody assigned: the first press shows the warning and changes nothing.
        warned = self.client.post(move, {"to": "live", "comment": "No course lead yet; term starts Monday"})
        self.assertRedirects(warned, reverse("batches:detail", args=["DR1"]) + "?confirm=approve#go-live-warning",
                             fetch_redirect_response=False)
        draft.refresh_from_db()
        self.assertEqual(draft.status, "pending_approval")
        self.client.post(move, {"to": "live", "seen_critical": "1", "comment": "No course lead yet; term starts Monday"})
        draft.refresh_from_db()
        self.assertEqual(draft.status, "live")
        self.assertEqual(draft.status_note, "No course lead yet; term starts Monday")
        self.assertTrue(Notification.objects.filter(user=self.asha, kind="batch.approve",
                                                    text__contains="(override)").exists())
        self.client.post(move, {"to": "closed"})
        draft.refresh_from_db()
        self.assertEqual(draft.status, "closed")
        self.assertEqual(
            list(AuditEvent.objects.filter(entity_id=str(draft.pk)).values_list("action", flat=True).order_by("id")),
            ["batch.submit", "batch.approve", "batch.override", "batch.live_with_critical", "batch.close"])

    def test_go_live_gate_lead_instructor_submits_course_lead_approves_or_returns(self):
        draft = Batch.objects.create(code="DR2", course_version=self.version, senior_instructor=self.asha,
                                     start_date=self.monday, end_date=self.monday)
        CourseLead.objects.create(batch=draft, user=self.ben, nominated_by=self.sup)
        move = reverse("batches:move", args=["DR2"])
        self.client.force_login(self.asha)
        self.client.post(move, {"to": "pending_approval"})
        self.assertTrue(Notification.objects.filter(user=self.ben, kind="batch.submit").exists())
        self.assertFalse(Notification.objects.filter(user=self.sup, kind="batch.submit").exists(),
                         "with a course lead named, the go-live waits for them, not for the supervisors")
        self.client.force_login(self.ben)
        self.client.post(move, {"to": "draft"})  # a return needs a comment
        draft.refresh_from_db()
        self.assertEqual(draft.status, "pending_approval")
        self.client.post(move, {"to": "draft", "comment": "Add the lab week"})
        draft.refresh_from_db()
        self.assertEqual((draft.status, draft.status_note), ("draft", "Add the lab week"))
        self.assertTrue(Notification.objects.filter(user=self.asha, text__contains="Add the lab week").exists())
        self.client.force_login(self.asha)
        self.client.post(move, {"to": "pending_approval"})
        self.client.force_login(self.ben)
        self.client.post(move, {"to": "live", "seen_critical": "1"})
        draft.refresh_from_db()
        self.assertEqual(draft.status, "live")
        self.assertFalse(AuditEvent.objects.filter(action="batch.override", entity_id=str(draft.pk)).exists())

    def test_students_added_by_coordinator_not_by_lead(self):
        make_user("kiran2", tier="student")
        url = reverse("batches:student_add", args=["SCI07-A"])
        self.client.force_login(self.asha)
        self.assertEqual(self.client.post(url, {"username": "x"}).status_code, 403)
        self.client.force_login(self.coord)
        self.client.post(url, {"username": "kiran2", "display_name": "Kiran Two", "external_id": "S9"})
        e = Enrollment.objects.get(username="kiran2")
        self.assertEqual((e.status, e.student.username), ("invited", "kiran2"))
        response = self.client.post(url, {"username": "KIRAN2"}, follow=True)
        self.assertContains(response, "already in the batch")
        self.client.post(reverse("batches:student_status", args=["SCI07-A", e.pk]), {"status": "active"})
        e.refresh_from_db()
        self.assertEqual(e.status, "active")
        self.assertEqual(AuditEvent.objects.filter(action__startswith="enrollment.").count(), 2)

    @all_features
    def test_onboarding_downloads(self):
        Enrollment.objects.create(batch=self.batch, username="kiran", display_name="Kiran Das", external_id="S1",
                                  status="active")
        Enrollment.objects.create(batch=self.batch, username="gone", status="left")
        self.client.force_login(self.coord)
        page = self.client.get(reverse("batches:onboarding", args=["SCI07-A"]))
        self.assertContains(page, "batch-sci07-a")
        response = self.client.get(reverse("batches:onboarding_export", args=["SCI07-A", "vault"]))
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        text = response.content.decode("utf-8-sig")
        self.assertIn("collection,username,display_name,external_id", text)
        self.assertIn("Batch SCI07-A,kiran,Kiran Das,S1", text)
        self.assertNotIn("gone", text)
        directory = self.client.get(reverse("batches:onboarding_export", args=["SCI07-A", "directory"]))
        self.assertIn("batch-sci07-a,kiran,Kiran Das", directory.content.decode("utf-8-sig"))
        self.assertEqual(self.client.get(reverse("batches:onboarding_export", args=["SCI07-A", "other"])).status_code,
                         404)

    @all_features
    def test_onboarding_names_editable(self):
        self.client.force_login(self.sup)
        self.client.post(reverse("batches:onboarding", args=["SCI07-A"]),
                         {"external_group": "grp-a", "vault_collection": "Vault A", "chat_channel": "chan-a"})
        self.batch.refresh_from_db()
        self.assertEqual((self.batch.external_group, self.batch.chat_channel), ("grp-a", "chan-a"))
        self.client.force_login(self.asha)
        self.assertEqual(self.client.post(reverse("batches:onboarding", args=["SCI07-A"]),
                                          {"external_group": "z"}).status_code, 403)


class HomeTests(Base):
    def test_supervisor_home_shows_attention(self):
        self.client.force_login(self.sup)
        self.assertContains(self.client.get(reverse("home")), "Capacity needs attention")

    def test_instructor_home_shows_teaching_this_week(self):
        Assignment.objects.create(batch=self.batch, topic_row=self.row1, main_instructor=self.asha)
        self.client.force_login(self.asha)
        response = self.client.get(reverse("home"))
        self.assertContains(response, "My teaching this week")
        self.assertNotContains(response, "Knife skills")  # plain Home: how many and one link
        self.assertNotContains(response, "Capacity needs attention")
        self.assertContains(self.client.get(reverse("home") + "?detail=1"), "Knife skills")

    @all_features
    def test_student_home_guide_respects_links_and_portal_switch(self):
        site = SiteSettings.get()
        site.links = {"vault_url": "/vault-for-tests/", "chat_url": ""}
        site.save()
        self.student.source = "sso"  # the vault and chat buttons are for directory students
        self.student.save()
        Enrollment.objects.create(batch=self.batch, student=self.student, username="kiran", status="active")
        self.client.force_login(self.student)
        response = self.client.get(reverse("home"))
        self.assertContains(response, "First time here?")
        self.assertContains(response, 'data-tour="student-vault"')
        self.assertNotContains(response, 'data-tour="student-chat"')
        site.student_portal_enabled = False
        site.save()
        self.assertNotContains(self.client.get(reverse("home")), "First time here?")

    def test_timetable_shown_when_courses_offers_it(self):
        day = max(self.batch.start_date, timezone.localdate())
        fake = mock.Mock(timetable=lambda batch: [{"date": day, "rows": [{"topic": "Knife skills", "periods": 6}]}])
        self.client.force_login(self.sup)
        with mock.patch.dict("sys.modules", {"courses.services": fake}):
            response = self.client.get(reverse("batches:detail", args=["SCI07-A"]))
        self.assertContains(response, "<h2>Timetable</h2>")
        self.assertContains(response, "Knife skills (6)")
        with mock.patch.dict("sys.modules", {"courses.services": None}):
            response = self.client.get(reverse("batches:detail", args=["SCI07-A"]))
        self.assertNotContains(response, "<h2>Timetable</h2>")


class OneSaveForThePageTests(Base):
    """One Save for the whole assignments page."""

    def setUp(self):
        self.client.force_login(self.sup)
        self.url = reverse("capacity:assign_all", args=["SCI07-A"])

    def post(self, data):
        return self.client.post(self.url, data, follow=True)

    def test_page_has_one_form_and_no_save_per_row(self):
        html = self.client.get(reverse("capacity:matrix", args=["SCI07-A"])).content.decode()
        self.assertEqual(html.count("<form id=\"matrix-form\""), 1)
        self.assertEqual(html.count('class="btn btn-primary"'), 1)
        self.assertNotIn("assign_row", html)
        self.assertNotIn("/row/", html)
        self.assertIn(f'name="main_{self.row1.pk}"', html)

    def test_saves_every_changed_row_at_once_and_only_those(self):
        page = self.post({f"main_{self.row1.pk}": self.asha.pk, f"standby_{self.row1.pk}": self.ben.pk,
                          f"main_{self.row2.pk}": self.ben.pk, f"standby_{self.row2.pk}": ""})
        self.assertContains(page, "Saved 2 topics.")
        a = Assignment.objects.get(batch=self.batch, topic_row=self.row1)
        self.assertEqual((a.main_instructor, a.standby_instructor), (self.asha, self.ben))
        self.assertEqual(AuditEvent.objects.filter(action="assignment.create").count(), 2)
        # The same page saved again changes nothing and writes nothing.
        again = self.post({f"main_{self.row1.pk}": self.asha.pk, f"standby_{self.row1.pk}": self.ben.pk,
                           f"main_{self.row2.pk}": self.ben.pk, f"standby_{self.row2.pk}": ""})
        self.assertContains(again, "Nothing was changed")
        self.assertFalse(AuditEvent.objects.filter(action="assignment.update").exists())

    def test_a_row_with_a_problem_is_named_and_the_rest_are_saved(self):
        page = self.post({f"main_{self.row1.pk}": self.asha.pk, f"standby_{self.row1.pk}": self.asha.pk,
                          f"main_{self.row2.pk}": self.ben.pk, f"standby_{self.row2.pk}": ""})
        self.assertContains(page, "Not saved. Knife skills")
        self.assertContains(page, "Saved 1 topic.")
        self.assertFalse(Assignment.objects.filter(batch=self.batch, topic_row=self.row1).exists())
        self.assertTrue(Assignment.objects.filter(batch=self.batch, topic_row=self.row2).exists())

    def test_rows_of_another_course_are_ignored(self):
        other = CourseVersion.objects.create(course=Course.objects.create(code="X1", title="X"), label="1")
        row = TopicRow.objects.create(week=Week.objects.create(version=other, number=1), day=1, domain=self.net,
                                      topic="Elsewhere")
        self.post({f"main_{row.pk}": self.asha.pk})
        self.assertFalse(Assignment.objects.filter(topic_row=row).exists())


class CriticalCountsAgreeTests(Base):
    """An overload is about a person and a week, not one batch. Every page that counts a
    batch's critical problems includes the overloads that batch adds teaching to, so the
    batch page, the assignments page and Capacity never disagree."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        InstructorProfile.objects.filter(user=cls.asha).update(max_periods_per_week=4)
        cls.new = Batch.objects.create(code="SCI07-N", course_version=cls.version, senior_instructor=cls.asha,
                                       start_date=cls.monday, end_date=cls.monday + datetime.timedelta(days=30),
                                       status="pending_approval")
        for batch in (cls.batch, cls.new):
            for row in (cls.row1, cls.row2, cls.row3):
                Assignment.objects.create(batch=batch, topic_row=row, main_instructor=cls.asha,
                                          standby_instructor=cls.ben)

    def test_the_three_pages_give_the_same_critical_count(self):
        snap = svc.Snapshot(SiteSettings.get())
        overloads = [i for i in snap.issues() if i.kind == "overload" and i.is_red]
        self.assertEqual(len(overloads), 2, "asha is over capacity in both weeks")
        self.assertEqual(svc.count_levels(snap.batch_issues(self.new))[svc.RED], 2)
        self.client.force_login(self.sup)
        capacity = self.client.get(reverse("capacity:index"))
        self.assertEqual(capacity.context["stats"][0], {"label": "Critical", "value": 2, "note": "need action"})
        page = self.client.get(reverse("batches:detail", args=["SCI07-N"]))
        self.assertEqual(page.context["counts"][svc.RED], 2)
        self.assertContains(page, 'id="critical-warning"')
        self.assertContains(page, "2 critical problems")
        matrix = self.client.get(reverse("capacity:matrix", args=["SCI07-N"]))
        self.assertEqual(matrix.context["counts"][svc.RED], 2)
        self.assertContains(matrix, "2 critical")

    def test_an_overload_elsewhere_is_not_counted_against_a_batch_that_adds_nothing_to_it(self):
        Assignment.objects.filter(batch=self.new).update(main_instructor=self.ben, standby_instructor=self.asha)
        snap = svc.Snapshot(SiteSettings.get())
        self.assertEqual(svc.count_levels(snap.batch_issues(self.new))[svc.RED], 0)
        self.assertEqual(svc.count_levels(snap.batch_issues(self.batch))[svc.RED], 2)

    def test_going_live_shows_the_overloads_first_and_records_that_they_were_seen(self):
        CourseLead.objects.create(batch=self.new, user=self.sup)
        self.client.force_login(self.sup)
        move = reverse("batches:move", args=["SCI07-N"])
        first = self.client.post(move, {"to": "live"}, follow=True)
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, "pending_approval")
        self.assertContains(first, 'id="go-live-warning"')
        self.assertContains(first, "Asha Rao is at")
        self.assertContains(first, 'name="seen_critical" value="1"')
        self.assertContains(first, "Approve and go live anyway")
        self.client.post(move, {"to": "live", "seen_critical": "1"})
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, "live")
        event = AuditEvent.objects.get(action="batch.live_with_critical")
        self.assertEqual(event.after, {"critical_problems": 2})

    def test_a_batch_without_critical_problems_goes_live_at_once(self):
        InstructorProfile.objects.filter(user=self.asha).update(max_periods_per_week=60)
        CourseLead.objects.create(batch=self.new, user=self.sup)
        self.client.force_login(self.sup)
        self.client.post(reverse("batches:move", args=["SCI07-N"]), {"to": "live"})
        self.new.refresh_from_db()
        self.assertEqual(self.new.status, "live")
        self.assertFalse(AuditEvent.objects.filter(action="batch.live_with_critical").exists())
