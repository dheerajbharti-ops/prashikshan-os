"""supervisors named by the Super Admin, course leads per batch, the go-live gate and the
three-step training-plan gate, with overrides. Vault and chat rights are in test_integrations."""
import datetime

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Notification, User
from accounts.testing import make_user, no_features, all_features
from capacity.models import Assignment, Batch, CourseLead, Enrollment
from courses.models import Course, CourseVersion, Domain, PlanChange, TopicRow, Week
from courses import plan_changes as gates


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = make_user("root", tier="super_admin", display_name="Root Admin")
        cls.sup = make_user("sup", is_supervisor=True, display_name="Sam Supervisor")
        cls.sup2 = make_user("sup2", is_supervisor=True, display_name="Sue Second")
        cls.coord = make_user("coord", is_coordinator=True, display_name="Cora Coordinator")
        cls.iic = make_user("iic", display_name="Ira Lead")
        cls.oic = make_user("oic", display_name="Omar Course")
        cls.other = make_user("other", display_name="Otto Other")
        cls.domain = Domain.objects.create(code="D1", name="Basics")
        cls.course = Course.objects.create(code="SCI07", title="Cooking")
        cls.version = CourseVersion.objects.create(course=cls.course, label="2026", is_current=True)
        week = Week.objects.create(version=cls.version, number=1)
        cls.row1 = TopicRow.objects.create(week=week, day=1, order=1, domain=cls.domain, topic="Knives", t_periods=2)
        cls.row2 = TopicRow.objects.create(week=week, day=1, order=2, domain=cls.domain, topic="Filtration", t_periods=2)
        today = timezone.localdate()
        cls.batch = Batch.objects.create(code="SCI07-A", course_version=cls.version, senior_instructor=cls.iic,
                                         start_date=today, end_date=today + datetime.timedelta(days=30))
        Assignment.objects.create(batch=cls.batch, topic_row=cls.row1, main_instructor=cls.iic)
        Assignment.objects.create(batch=cls.batch, topic_row=cls.row2, main_instructor=cls.other)

    def as_(self, user):
        self.client.force_login(user)
        return self.client


class SupervisorNominationTests(Base):
    def test_super_admin_names_supervisors_up_to_the_limit_and_takes_them_back(self):
        page = self.as_(self.root).get(reverse("ops:supervisors"))
        self.assertContains(page, "2 of 4")
        self.client.post(reverse("ops:supervisor_add"), {"user": self.oic.pk})
        self.oic.refresh_from_db()
        self.assertTrue(self.oic.is_supervisor)
        self.assertEqual(self.oic.supervisor_nominated_by, self.root)
        self.assertTrue(AuditEvent.objects.filter(action="user.supervisor_add", entity_id=str(self.oic.pk)).exists())
        self.assertTrue(Notification.objects.filter(user=self.oic, kind="role").exists())
        self.client.post(reverse("ops:supervisor_add"), {"user": self.other.pk})
        self.client.post(reverse("ops:supervisor_add"), {"user": self.iic.pk})  # a fifth: refused
        self.iic.refresh_from_db()
        self.assertFalse(self.iic.is_supervisor)
        self.client.post(reverse("ops:supervisor_remove", args=[self.oic.pk]))
        self.oic.refresh_from_db()
        self.assertFalse(self.oic.is_supervisor)
        self.assertIsNone(self.oic.supervisor_nominated_at)

    @override_settings(SUPERVISOR_LIMIT=2)
    def test_the_user_form_keeps_the_limit_too(self):
        url = reverse("ops:user", args=[self.oic.pk])
        self.as_(self.root).post(url, {"username": "oic", "display_name": "Omar Course", "tier": "instructor",
                                       "is_supervisor": "on", "is_active": "on"})
        self.oic.refresh_from_db()
        self.assertFalse(self.oic.is_supervisor)

    def test_a_directory_supervisor_is_changed_in_the_directory_not_here(self):
        dirsup = make_user("dir.sup", source="sso", is_supervisor=True)
        self.as_(self.root).post(reverse("ops:supervisor_remove", args=[dirsup.pk]))
        dirsup.refresh_from_db()
        self.assertTrue(dirsup.is_supervisor)

    def test_a_named_supervisor_survives_the_directory_recheck(self):
        from accounts.services import keep_nomination

        self.oic.supervisor_nominated_at = timezone.now()
        self.assertEqual(keep_nomination(self.oic, ("instructor", False, False)), ("instructor", True, False))
        self.assertEqual(keep_nomination(self.oic, ("student", False, False)), ("student", False, False))
        self.assertEqual(keep_nomination(self.other, ("instructor", False, False)), ("instructor", False, False))

    def test_only_the_super_admin_opens_the_page(self):
        self.assertEqual(self.as_(self.sup).get(reverse("ops:supervisors")).status_code, 403)
        self.assertEqual(self.as_(self.sup).post(reverse("ops:supervisor_add"), {"user": self.oic.pk}).status_code,
                         403)

    def test_approving_training_plans_can_be_kept_to_named_supervisors(self):
        self.assertTrue(self.sup.can_approve_plans and self.sup2.can_approve_plans)
        self.assertFalse(self.coord.can_approve_plans)
        self.as_(self.root).post(reverse("ops:supervisor_approves", args=[self.sup.pk]), {"approves": "1"})
        self.assertTrue(User.objects.get(pk=self.sup.pk).can_approve_plans)
        self.assertFalse(User.objects.get(pk=self.sup2.pk).can_approve_plans)
        # Playbook run-through: the Super Admin approves only when marked a plan approver.
        self.assertFalse(self.root.can_approve_plans)
        self.root.approves_plans = True
        self.assertTrue(self.root.can_approve_plans)


class CourseLeadTests(Base):
    def test_a_supervisor_names_a_course_lead_from_the_list_and_removes_them(self):
        AuditEvent.objects.create(actor=self.coord, action="batch.create", entity_type="capacity.batch",
                                  entity_id=str(self.batch.pk))
        page = self.as_(self.sup).get(reverse("batches:detail", args=[self.batch.code]))
        self.assertContains(page, "Proposed: <strong>Cora Coordinator</strong>")
        self.client.post(reverse("batches:course_lead_add", args=[self.batch.code]), {"user": self.oic.pk})
        self.assertTrue(CourseLead.objects.filter(batch=self.batch, user=self.oic, nominated_by=self.sup).exists())
        self.assertTrue(Notification.objects.filter(user=self.oic, kind="course_lead").exists())
        event = AuditEvent.objects.get(action="batch.course_lead_add")
        self.assertEqual((event.after["person"], event.after["named_by"], event.after["proposed"]),
                         ("oic", "sup", False))
        self.client.post(reverse("batches:course_lead_add", args=[self.batch.code]), {"user": self.coord.pk})
        self.assertTrue(AuditEvent.objects.filter(action="batch.course_lead_add", after__proposed=True).exists())
        lead = CourseLead.objects.get(user=self.oic)
        self.client.post(reverse("batches:course_lead_remove", args=[self.batch.code, lead.pk]))
        self.assertFalse(CourseLead.objects.filter(user=self.oic).exists())
        self.assertTrue(AuditEvent.objects.filter(action="batch.course_lead_remove").exists())

    def test_only_supervisors_name_course_leads(self):
        url = reverse("batches:course_lead_add", args=[self.batch.code])
        for person in (self.iic, self.coord):
            self.as_(person).post(url, {"user": self.oic.pk})
        self.assertFalse(CourseLead.objects.exists())

    def test_a_course_lead_runs_onboarding_of_their_batch_only(self):
        CourseLead.objects.create(batch=self.batch, user=self.oic)
        today = timezone.localdate()
        other = Batch.objects.create(code="SCI07-B", course_version=self.version, start_date=today, end_date=today)
        self.assertEqual(self.as_(self.oic).get(reverse("batches:detail", args=[self.batch.code])).status_code, 200)
        self.assertEqual(self.client.get(reverse("batches:detail", args=[other.code])).status_code, 403)
        self.client.post(reverse("batches:student_add", args=[self.batch.code]), {"username": "new.one"})
        self.assertTrue(Enrollment.objects.filter(batch=self.batch, username="new.one").exists())

    def test_the_lead_instructor_keeps_lab_entries_but_not_onboarding(self):
        e = Enrollment.objects.create(batch=self.batch, username="stu", status="active")
        self.as_(self.iic).post(reverse("batches:student_lab_name", args=[self.batch.code, e.pk]),
                                {"lab_username": "lab.stu"})
        e.refresh_from_db()
        self.assertEqual(e.lab_username, "lab.stu")
        self.assertEqual(self.client.post(reverse("batches:student_add", args=[self.batch.code]),
                                          {"username": "x"}).status_code, 403)

    @no_features
    def test_standalone_course_lead_card_has_no_vault_or_chat_words(self):
        page = self.as_(self.sup).get(reverse("batches:detail", args=[self.batch.code])).content.decode()
        card = page[page.index('id="course-leads"'):page.index('id="plan-changes"')]
        for word in ("vault", "Vault", "chat", "Chat"):
            self.assertNotIn(word, card)

    @all_features
    def test_full_edition_course_lead_card_says_what_they_get_in_vault_and_chat(self):
        page = self.as_(self.sup).get(reverse("batches:detail", args=[self.batch.code])).content.decode()
        card = page[page.index('id="course-leads"'):page.index('id="plan-changes"')]
        self.assertIn("vault collection", card)
        self.assertIn("chat channel", card)

    def test_role_marker_and_terms_are_renamable(self):
        from org.models import SiteSettings

        site = SiteSettings.get()
        site.terminology = {"course_lead": "Zq Lead Word"}
        site.save()
        CourseLead.objects.create(batch=self.batch, user=self.oic)
        page = self.as_(self.sup).get(reverse("batches:detail", args=[self.batch.code]))
        self.assertContains(page, "Zq Lead Words")


class PlanChangeTests(Base):
    def setUp(self):
        CourseLead.objects.create(batch=self.batch, user=self.oic)

    def start(self):
        self.as_(self.iic).post(reverse("courses:plan_start", args=[self.batch.code]), {"title": "Swap day 1"})
        return PlanChange.objects.filter(batch=self.batch).latest("pk")

    def step(self, user, change, action, **data):
        return self.as_(user).post(reverse("courses:plan_step", args=[change.pk, action]), data)

    def test_lead_instructor_drafts_course_lead_recommends_supervisor_approves(self):
        change = self.start()
        draft = change.version
        self.assertTrue(draft.is_draft)
        self.assertFalse(draft.is_current)
        self.assertEqual(draft.weeks.get().rows.count(), 2)
        # The lead instructor edits the draft, not the version in use.
        new_row = reverse("courses:row_new", args=[draft.weeks.get().pk])
        self.as_(self.iic).post(new_row, {"day": 1, "order": 3, "domain": self.domain.pk, "topic": "Sauces",
                                          "t_periods": 1, "d_periods": 0, "p_periods": 0, "e_periods": 0})
        self.assertTrue(draft.weeks.get().rows.filter(topic="Sauces").exists())
        live_row = reverse("courses:row_edit", args=[self.row1.pk])
        self.assertEqual(self.as_(self.iic).get(live_row).status_code, 403)
        self.assertEqual(self.as_(self.other).get(new_row).status_code, 403)
        # Steps out of turn are refused.
        self.step(self.oic, change, "recommend")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "draft")
        self.step(self.iic, change, "submit")
        change.refresh_from_db()
        self.assertEqual(change.status, "pending_recommendation")
        self.assertTrue(Notification.objects.filter(user=self.oic, kind="plan_change").exists())
        self.assertEqual(self.as_(self.iic).post(new_row, {"day": 1, "order": 4, "domain": self.domain.pk,
                                                           "topic": "Late"}).status_code, 403, "locked once submitted")
        self.step(self.sup, change, "approve")  # not at this step without a reason
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_recommendation")
        home = self.as_(self.oic).get(reverse("home") + "?detail=1")  # the list is behind Show detail
        self.assertContains(home, "to recommend")
        self.step(self.oic, change, "recommend")
        change.refresh_from_db()
        self.assertEqual(change.status, "pending_approval")
        self.assertContains(self.as_(self.sup).get(reverse("home") + "?detail=1"), "to approve")
        self.step(self.coord, change, "approve")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_approval")
        self.step(self.sup, change, "approve")
        change.refresh_from_db()
        self.assertEqual(change.status, "approved")
        self.batch.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(self.batch.course_version, draft)
        self.assertTrue(draft.is_current and not draft.is_draft)
        self.assertTrue(CourseVersion.objects.filter(pk=self.version.pk).exists(), "history kept")
        rows = {a.topic_row.topic: a.main_instructor for a in Assignment.objects.filter(batch=self.batch)}
        self.assertEqual(rows, {"Knives": self.iic, "Filtration": self.other})
        self.assertTrue(all(a.topic_row.week.version_id == draft.pk for a in Assignment.objects.filter(batch=self.batch)))
        self.assertEqual([h["step"] for h in change.history],
                         ["started", "submitted", "recommended", "approved"])
        self.assertTrue(Notification.objects.filter(user=self.other, text__contains="approved").exists())

    def test_a_return_needs_a_comment_and_reopens_the_draft(self):
        change = self.start()
        self.step(self.iic, change, "submit")
        self.step(self.oic, change, "return")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_recommendation")
        self.step(self.oic, change, "return", comment="Keep stocks on day 1")
        change.refresh_from_db()
        self.assertEqual((change.status, change.comment), ("returned", "Keep stocks on day 1"))
        self.assertTrue(Notification.objects.filter(user=self.iic, text__contains="Keep stocks").exists())
        self.assertTrue(gates.can_edit(self.iic, change))

    def test_only_named_approvers_approve_once_some_are_named(self):
        self.sup2.approves_plans = True
        self.sup2.save()
        change = self.start()
        self.step(self.iic, change, "submit")
        self.step(self.oic, change, "recommend")
        self.step(self.sup, change, "approve")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_approval")
        self.step(self.sup2, change, "approve")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "approved")

    def test_a_supervisor_or_super_admin_may_force_it_with_a_reason(self):
        change = self.start()
        self.step(self.iic, change, "submit")
        self.step(self.sup, change, "override")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_recommendation")
        self.step(self.sup, change, "override", comment="Exam board date moved")
        change.refresh_from_db()
        self.assertEqual(change.status, "approved")
        event = AuditEvent.objects.get(action="plan_change.override")
        self.assertIn("Exam board date moved", event.summary)
        for person in (self.iic, self.oic, self.other):
            self.assertTrue(Notification.objects.filter(user=person, text__contains="(override)").exists(), person)
        self.assertFalse(gates.can_override(self.coord, change))

    def approve_all(self, change):
        self.step(self.iic, change, "submit")
        self.step(self.oic, change, "recommend")
        self.step(self.sup, change, "approve")
        change.refresh_from_db()
        self.assertEqual(change.status, "approved")

    def test_repeat_changes_do_not_stack_the_version_name(self):
        """B10 deploy: a second change made "Revised-DEMO-01-1-DEMO-01-1"."""
        first = self.start()
        self.assertEqual(first.version.label, "2026-SCI07-A-1")
        self.approve_all(first)
        second = self.start()
        self.assertEqual(second.version.label, "2026-SCI07-A-2")
        self.approve_all(second)
        third = self.start()
        self.assertEqual(third.version.label, "2026-SCI07-A-3")
        self.assertEqual(third.base_version_id, second.version_id)

    def test_override_also_tells_the_plan_approvers_but_not_the_one_who_forced_it(self):
        """Owner decision (B10 fixes): a change forced through is news for the plan approvers."""
        approver = make_user("ci", is_supervisor=True, approves_plans=True, display_name="Cid Approver")
        change = self.start()
        self.step(self.iic, change, "submit")
        Notification.objects.all().delete()
        self.step(self.sup, change, "override", comment="Board moved")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "approved")
        told = set(Notification.objects.filter(kind="plan_change", text__contains="(override)")
                   .values_list("user__username", flat=True))
        self.assertEqual(told, {"iic", "oic", "other", "ci", "root"})
        # An approver forcing it from an earlier step is not told about their own action.
        CourseLead.objects.filter(batch=self.batch).delete()
        change = self.start()
        self.step(self.iic, change, "submit")
        Notification.objects.all().delete()
        self.step(approver, change, "override", comment="Urgent")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "approved")
        told = set(Notification.objects.filter(kind="plan_change").values_list("user__username", flat=True))
        self.assertNotIn("ci", told)
        self.assertIn("iic", told)

    def test_refusals_keep_the_organisations_terms_and_articles(self):
        """B10 deploy: acronym terms came out lower-cased and with "a" before a vowel sound."""
        from org.models import SiteSettings

        site = SiteSettings.get()
        site.terminology = {"flag.plan_approver": "QA", "course_lead": "SME course",
                            "senior_instructor": "FTO course"}
        site.save()
        change = self.start()
        with self.assertRaisesMessage(gates.GateError, "Only a QA approves it, once an SME course has recommended it."):
            gates.approve(change, self.other)
        with self.assertRaisesMessage(gates.GateError, "Only an SME course of SCI07-A recommends it"):
            gates.recommend(change, self.other)
        with self.assertRaisesMessage(gates.GateError, "Only the FTO course submits this change."):
            gates.submit(change, self.other)

    def test_rows_not_taught_are_not_copied_and_counts_stay(self):
        """Note A of the B10 deploy: a row marked "removed" in the version in use came back as an
        unassigned "same" row in the draft (one more topic and one more critical problem)."""
        from capacity import services as svc
        from org.models import SiteSettings

        TopicRow.objects.create(week=self.row1.week, day=1, order=3, domain=self.domain, topic="Old drill",
                                t_periods=1, change_status=TopicRow.Change.REMOVED)

        def counts():
            snap = svc.Snapshot(SiteSettings.get(), batches=[Batch.objects.get(pk=self.batch.pk)])
            return (sum(1 for s in snap.slots if s.batch_id == self.batch.pk),
                    svc.count_levels(snap.batch_issues(self.batch))["red"])

        before = counts()
        change = self.start()
        self.assertEqual(sorted(change.version.weeks.get().rows.values_list("topic", flat=True)), ["Filtration", "Knives"])
        self.approve_all(change)
        self.assertEqual(counts(), before)
        self.assertEqual(Assignment.objects.filter(batch=self.batch).count(), 2)

    def test_an_assignment_on_a_removed_row_is_dropped_not_revived(self):
        hidden = TopicRow.objects.create(week=self.row1.week, day=1, order=3, domain=self.domain, topic="Old knives",
                                         t_periods=1, change_status=TopicRow.Change.REMOVED)
        Assignment.objects.create(batch=self.batch, topic_row=hidden, main_instructor=self.oic)
        change = self.start()
        draft_week = change.version.weeks.get()
        TopicRow.objects.create(week=draft_week, day=1, order=3, domain=self.domain, topic="New sauces", t_periods=1)
        self.assertEqual(gates.put_in_use(change), (2, 1))
        rows = {a.topic_row.topic: a.main_instructor for a in Assignment.objects.filter(batch=self.batch)}
        self.assertEqual(rows, {"Knives": self.iic, "Filtration": self.other})

    def test_lead_instructor_imports_topics_into_their_draft_only(self):
        from ingest.apply import run_import

        change = self.start()
        row = {"course_code": "SCI07", "version": change.version.label, "week": 2, "day": 1, "domain": "D1",
               "sub_domain": "", "topic": "Plating", "theory": 1, "demonstration": 0, "practical": 0, "evaluation": 0,
               "order": 1, "detail": "", "course_title": ""}
        done = run_import("syllabus", [{"line": 2, "values": row}], self.iic, commit=True)
        self.assertEqual(done["counts"]["new"], 1)
        done = run_import("syllabus", [{"line": 2, "values": {**row, "version": "2026"}}], self.iic, commit=True)
        self.assertEqual(done["counts"]["error"], 1, "the version in use is changed only through a draft")
        done = run_import("syllabus", [{"line": 2, "values": row}], self.other, commit=True)
        self.assertEqual(done["counts"]["error"], 1)
        self.assertEqual(self.as_(self.iic).get(reverse("ingest:kind", args=["syllabus"])).status_code, 200)
        self.assertEqual(self.client.get(reverse("ingest:kind", args=["roster"])).status_code, 403)
        self.assertEqual(self.client.get(reverse("ingest:index")).status_code, 403)

    def test_discard_removes_the_draft(self):
        change = self.start()
        draft_pk = change.version_id
        self.step(self.iic, change, "discard")
        self.assertFalse(PlanChange.objects.exists())
        self.assertFalse(CourseVersion.objects.filter(pk=draft_pk).exists())


class RunThroughR1Tests(Base):
    """Found in the playbook run-through: who approves, starts and forces a
    change, who hears of a forced go-live and what the audit says."""

    setUp = PlanChangeTests.setUp
    start = PlanChangeTests.start
    step = PlanChangeTests.step

    def waiting_for_approval(self):
        change = self.start()
        self.step(self.iic, change, "submit")
        self.step(self.oic, change, "recommend")
        change.refresh_from_db()
        self.assertEqual(change.status, "pending_approval")
        return change

    def may(self, user, change):
        from capacity.batch_views import _plan_context

        return next(c.may for c in _plan_context(user, self.batch)["plan_changes"] if c.pk == change.pk)

    def test_super_admin_gets_only_the_override_unless_marked_plan_approver(self):
        change = self.waiting_for_approval()
        may = self.may(self.root, change)
        self.assertFalse(may["approve"])
        self.assertTrue(may["override"])
        page = self.as_(self.root).get(reverse("batches:detail", args=[self.batch.code]))
        self.assertContains(page, "Override: approve now")
        self.assertNotContains(page, ">Approve</button>")
        with self.assertRaisesMessage(gates.GateError, "Only a plan approver approves it"):
            gates.approve(change, self.root)
        self.step(self.root, change, "approve")  # a plain approve, no reason: refused
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_approval")
        self.step(self.root, change, "override")  # forcing needs the reason
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_approval")
        # Marked as a plan approver, the Super Admin approves plainly.
        self.root.approves_plans = True
        self.root.save()
        self.assertTrue(self.may(self.root, change)["approve"])
        self.step(self.root, change, "approve")
        change.refresh_from_db()
        self.assertEqual((change.status, change.history[-1]["step"]), ("approved", "approved"))
        self.assertFalse(AuditEvent.objects.filter(action="plan_change.override").exists())

    def test_only_the_lead_instructor_or_a_course_lead_starts_a_change(self):
        self.assertFalse(gates.can_start(self.root, self.batch))
        self.assertFalse(gates.can_start(self.sup, self.batch))
        self.assertTrue(gates.can_start(self.iic, self.batch))
        self.assertTrue(gates.can_start(self.oic, self.batch))
        with self.assertRaisesMessage(gates.GateError, "Only the lead teacher or a course lead of SCI07-A starts"):
            gates.start(self.batch, self.root, "By the admin")
        self.as_(self.root).post(reverse("courses:plan_start", args=[self.batch.code]), {"title": "By the admin"})
        self.assertFalse(PlanChange.objects.exists())
        page = self.as_(self.root).get(reverse("batches:detail", args=[self.batch.code]))
        self.assertNotContains(page, "Start a change")
        self.as_(self.oic).post(reverse("courses:plan_start", args=[self.batch.code]), {"title": "By the lead"})
        self.assertEqual(PlanChange.objects.get().created_by, self.oic)

    def test_a_non_supervisor_forcing_gets_the_supervisor_only_refusal(self):
        from org.models import SiteSettings

        change = self.waiting_for_approval()
        with self.assertRaisesMessage(gates.GateError, "Only a supervisor can do this."):
            gates.approve(change, self.other, reason="Both leads away", force=True)
        with self.assertRaisesMessage(gates.GateError, "Only a supervisor can do this."):
            gates.approve(change, self.coord, reason="", force=True)
        page = self.as_(self.oic).post(reverse("courses:plan_step", args=[change.pk, "override"]),
                                       {"comment": "Both leads away"}, follow=True)
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "pending_approval")
        self.assertContains(page, "Only a supervisor can do this.")
        site = SiteSettings.get()
        site.terminology = {"flag.supervisor": "XO board member"}
        site.save()
        with self.assertRaisesMessage(gates.GateError, "Only an XO board member can do this."):
            gates.approve(change, self.other, reason="x", force=True)

    def test_override_only_while_submitted_and_waiting(self):
        change = self.start()
        self.assertFalse(gates.can_override(self.sup, change))
        self.assertFalse(self.may(self.sup, change)["override"])
        self.assertNotContains(self.as_(self.sup).get(reverse("batches:detail", args=[self.batch.code])),
                               "Override: approve now")
        with self.assertRaisesMessage(gates.GateError, "Only a change that was submitted and waits"):
            gates.approve(change, self.sup, reason="Too slow")
        self.step(self.sup, change, "override", comment="Too slow")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "draft")
        # Returned: back with its drafter, not waiting.
        self.step(self.iic, change, "submit")
        self.step(self.oic, change, "return", comment="Fix day 1")
        change.refresh_from_db()
        self.assertEqual(change.status, "returned")
        self.assertFalse(gates.can_override(self.root, change))
        self.step(self.root, change, "override", comment="Too slow")
        self.assertEqual(PlanChange.objects.get(pk=change.pk).status, "returned")
        # Waiting for a recommendation: may be forced.
        self.step(self.iic, change, "submit")
        change.refresh_from_db()
        self.assertTrue(gates.can_override(self.sup, change))
        self.assertTrue(self.may(self.sup, change)["override"])
        self.step(self.sup, change, "override", comment="Board moved")
        change.refresh_from_db()
        self.assertEqual(change.status, "approved")
        # Closed: nothing more to force.
        self.assertFalse(gates.can_override(self.sup, change))
        with self.assertRaisesMessage(gates.GateError, "Only a change that was submitted and waits"):
            gates.approve(change, self.sup2, reason="Again")


class GoLiveOverrideTests(Base):
    def setUp(self):
        self.batch.status = Batch.Status.PENDING_APPROVAL
        self.batch.save()

    def force(self, user):
        move = reverse("batches:move", args=[self.batch.code])
        self.as_(user).post(move, {"to": "live", "seen_critical": "1", "comment": "Leads away, term starts"})
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.status, "live")

    def told(self):
        return list(Notification.objects.filter(kind="batch.approve", text__contains="(override)")
                    .values_list("user__username", flat=True))

    def test_forced_go_live_tells_plan_approvers_and_super_admins_once_not_the_forcer(self):
        CourseLead.objects.create(batch=self.batch, user=self.oic, nominated_by=self.sup)
        approver = make_user("ci", is_supervisor=True, approves_plans=True)
        root2 = make_user("root2", tier="super_admin")
        self.force(self.sup2)
        told = self.told()
        self.assertEqual(len(told), len(set(told)), "nobody is told twice")
        self.assertEqual(set(told), {"iic", "oic", "other", approver.username, "root", root2.username})
        self.assertNotIn("sup2", told)
        self.assertNotIn("sup", told, "a supervisor not marked plan approver is not told once one is marked")
        event = AuditEvent.objects.get(action="batch.override")
        self.assertIn("SCI07-A: go-live forced by Sue Second over course lead Omar Course: Leads away", event.summary)
        self.assertNotIn("without", event.summary)

    def test_with_no_approver_marked_every_supervisor_hears_and_audit_says_no_lead(self):
        self.force(self.root)
        told = self.told()
        self.assertEqual(len(told), len(set(told)))
        self.assertEqual(set(told), {"iic", "other", "sup", "sup2"})
        event = AuditEvent.objects.get(action="batch.override")
        self.assertIn("go-live forced by Root Admin with no course lead named: Leads away", event.summary)
