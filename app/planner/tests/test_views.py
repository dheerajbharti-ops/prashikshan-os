import datetime
import re

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent, Notification
from accounts.testing import make_user
from config import home
from org.models import Department, Holiday
from planner.models import (
    Activity, Category, ChecklistItem, ChecklistTemplate, ChecklistTemplateItem, Phase, Project, StaleAlert, Tag, Task,
    TransferRequest,
)
from planner.services import propose_cover, run_daily


class ViewBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ops = Department.objects.create(code="OPS", name="Operations")
        cls.cat = Category.objects.create(key="workshop", label="Workshop", colour_token="cat-2")
        cls.phase = Phase.objects.create(key="before", label="Before", order=1)
        cls.lead = make_user("lead", is_supervisor=True)
        cls.coord = make_user("coord", is_coordinator=True)
        cls.asha = make_user("asha")
        cls.ravi = make_user("ravi")
        cls.student = make_user("stu", tier="student")
        cls.root = make_user("root", tier="super_admin")
        cls.today = timezone.localdate()

    def activity(self, owner=None, **extra):
        values = {"title": "Knife skills workshop", "category": self.cat, "start_date": self.today,
                  "end_date": self.today, "owner": owner or self.asha, "venue": "Lab 2"}
        values.update(extra)
        return Activity.objects.create(**values)

    def task(self, **extra):
        values = {"title": "Prepare the lab", "department": self.ops, "originator": self.lead,
                  "assignee": self.asha, "target_date": self.today + datetime.timedelta(days=5)}
        values.update(extra)
        return Task.objects.create(**values)

    def as_(self, user):
        self.client.force_login(user)
        return self.client


class PageAccessTests(ViewBase):
    def test_staff_pages_open_and_students_are_refused(self):
        a = self.activity()
        t = self.task()
        p = Project.objects.create(name="New lab", department=self.ops)
        urls = [
            reverse("planner:index"), reverse("planner:index") + "?past=1&q=lab&cat=workshop",
            reverse("planner:month"), reverse("planner:month") + f"?day={self.today.isoformat()}",
            reverse("planner:overview"), reverse("planner:print"),
            reverse("planner:activity", args=[a.pk]), reverse("planner:activity_print", args=[a.pk]),
            reverse("planner:activity_new"), reverse("tasks:index"), reverse("tasks:index") + "?status=any",
            reverse("tasks:new"), reverse("tasks:detail", args=[t.code]), reverse("tasks:projects"),
            reverse("tasks:project", args=[p.pk]), reverse("tasks:approvals"),
        ]
        for url in urls:
            self.assertEqual(self.as_(self.lead).get(url).status_code, 200, url)
            self.assertEqual(self.as_(self.root).get(url).status_code, 200, url)
            self.assertEqual(self.as_(self.student).get(url).status_code, 403, url)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("planner:index")).status_code, 302)

    def test_pages_have_no_inline_style_or_script(self):
        a = self.activity()
        t = self.task()
        for url in [reverse("planner:index"), reverse("planner:month"), reverse("planner:overview"),
                    reverse("planner:activity", args=[a.pk]), reverse("tasks:index"), reverse("tasks:detail", args=[t.code])]:
            html = self.as_(self.lead).get(url).content.decode()
            self.assertNotIn("style=", html, url)
            self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", html), url)

    def test_tour_targets_exist(self):
        a = self.activity()
        ChecklistItem.objects.create(activity=a, phase=self.phase, text="Book hall")
        t = self.task()
        html = self.as_(self.asha).get(reverse("planner:index")).content.decode()
        for key in ["planner-new", "planner-agenda", "planner-month"]:
            self.assertIn(f'data-tour="{key}"', html)
        self.assertIn('data-tour="checklist-item"', self.as_(self.asha).get(reverse("planner:activity", args=[a.pk])).content.decode())
        self.assertIn('data-tour="task-new"', self.as_(self.asha).get(reverse("tasks:index")).content.decode())
        detail = self.as_(self.asha).get(reverse("tasks:detail", args=[t.code])).content.decode()
        self.assertIn('data-tour="task-update"', detail)
        self.assertIn('data-tour="task-status"', detail)

    def test_empty_planner_explains_itself(self):
        self.assertContains(self.as_(self.asha).get(reverse("planner:index")), "No activities yet")
        self.assertContains(self.as_(self.asha).get(reverse("tasks:index")), "No open tasks")


class AgendaTests(ViewBase):
    def test_agenda_hides_past_until_asked_and_searches(self):
        self.activity(title="Old talk", start_date=self.today - datetime.timedelta(days=3),
                      end_date=self.today - datetime.timedelta(days=3))
        self.activity(title="Bread-making seminar", resource_person="Priya Nair", start_date=self.today + datetime.timedelta(days=2),
                      end_date=self.today + datetime.timedelta(days=2))
        c = self.as_(self.asha)
        html = c.get(reverse("planner:index")).content.decode()
        self.assertIn("Bread-making seminar", html)
        self.assertNotIn("Old talk", html)
        self.assertIn("Old talk", c.get(reverse("planner:index") + "?past=1").content.decode())
        self.assertNotIn("Knife skills", c.get(reverse("planner:index") + "?q=priya").content.decode().split("agenda")[-1])
        self.assertContains(c.get(reverse("planner:index") + "?q=priya"), "Bread-making seminar")

    def test_today_is_marked_and_month_shows_holiday(self):
        self.activity()
        Holiday.objects.create(date=self.today, name="Founders day")
        self.assertContains(self.as_(self.asha).get(reverse("planner:index")), "agenda-note\">Today")
        self.assertContains(self.as_(self.asha).get(reverse("planner:month")), "Founders day")
        resp = self.as_(self.asha).get(reverse("planner:month") + f"?day={self.today.isoformat()}")
        self.assertContains(resp, f"?date={self.today.isoformat()}")


class ActivityTests(ViewBase):
    def post_activity(self, user, **extra):
        data = {"title": "Garden talk", "category": self.cat.pk, "start_date": self.today.isoformat(),
                "end_date": "", "start_time": "", "end_time": "", "venue": "Hall", "resource_person": "", "notes": ""}
        data.update(extra)
        return self.as_(user).post(reverse("planner:activity_new"), data)

    def test_create_with_template_is_audited(self):
        tpl = ChecklistTemplate.objects.create(name="Standard")
        ChecklistTemplateItem.objects.create(template=tpl, phase=self.phase, text="Book hall")
        resp = self.post_activity(self.asha, template=tpl.pk)
        a = Activity.objects.get(title="Garden talk")
        self.assertRedirects(resp, reverse("planner:activity", args=[a.pk]))
        self.assertEqual((a.owner, a.end_date, a.checklist_items.count()), (self.asha, self.today, 1))
        self.assertTrue(AuditEvent.objects.filter(action="activity.create", entity_id=str(a.pk)).exists())

    def test_clash_warns_before_saving_and_never_blocks(self):
        self.activity(venue="Hall")
        resp = self.post_activity(self.asha)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Possible clash")
        self.assertContains(resp, "Save anyway")
        self.assertFalse(Activity.objects.filter(title="Garden talk").exists())
        resp = self.post_activity(self.asha, confirm_clash="True")
        a = Activity.objects.get(title="Garden talk")
        self.assertContains(self.client.get(reverse("planner:activity", args=[a.pk])), "Possible clash")

    def test_end_before_start_is_a_field_error(self):
        resp = self.post_activity(self.asha, end_date=(self.today - datetime.timedelta(days=1)).isoformat())
        self.assertContains(resp, "cannot be before the start date")

    def test_edit_own_only_unless_supervisor_or_coordinator(self):
        a = self.activity(owner=self.asha)
        url = reverse("planner:activity_edit", args=[a.pk])
        self.assertEqual(self.as_(self.ravi).get(url).status_code, 403)
        self.assertEqual(self.as_(self.ravi).post(reverse("planner:activity_delete", args=[a.pk])).status_code, 403)
        for user in (self.asha, self.lead, self.coord):
            self.assertEqual(self.as_(user).get(url).status_code, 200)
        self.assertNotContains(self.as_(self.ravi).get(reverse("planner:activity", args=[a.pk])), "Edit activity")

    def test_delete(self):
        a = self.activity()
        self.as_(self.asha).post(reverse("planner:activity_delete", args=[a.pk]))
        self.assertFalse(Activity.objects.exists())
        self.assertTrue(AuditEvent.objects.filter(action="activity.delete").exists())


class ChecklistViewTests(ViewBase):
    def test_add_tick_assign_and_reset(self):
        a = self.activity()
        c = self.as_(self.asha)
        c.post(reverse("planner:checklist_add", args=[a.pk]), {"phase": self.phase.pk, "text": "Book hall"})
        item = ChecklistItem.objects.get()
        c.post(reverse("planner:checklist_toggle", args=[item.pk]))
        item.refresh_from_db()
        self.assertTrue(item.done)
        c.post(reverse("planner:checklist_edit", args=[item.pk]),
               {"phase": self.phase.pk, "text": "Book hall", "assignee": self.ravi.pk, "due": self.today.isoformat()})
        item.refresh_from_db()
        self.assertEqual(item.assignee, self.ravi)
        self.assertTrue(Notification.objects.filter(user=self.ravi, kind="checklist.assigned").exists())
        tpl = ChecklistTemplate.objects.create(name="Standard")
        ChecklistTemplateItem.objects.create(template=tpl, phase=self.phase, text="Invite")
        c.post(reverse("planner:checklist_template", args=[a.pk]), {"template": tpl.pk, "reset": "True"})
        self.assertEqual(list(a.checklist_items.values_list("text", flat=True)), ["Invite"])

    def test_others_cannot_change_but_assignee_can_tick(self):
        a = self.activity(owner=self.asha)
        item = ChecklistItem.objects.create(activity=a, phase=self.phase, text="Book hall")
        c = self.as_(self.ravi)
        self.assertEqual(c.post(reverse("planner:checklist_toggle", args=[item.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("planner:checklist_add", args=[a.pk]), {"phase": self.phase.pk, "text": "x"}).status_code, 403)
        self.assertEqual(c.get(reverse("planner:checklist_edit", args=[item.pk])).status_code, 403)
        item.assignee = self.ravi
        item.save()
        self.assertEqual(c.post(reverse("planner:checklist_toggle", args=[item.pk])).status_code, 302)


class TaskViewTests(ViewBase):
    def task_data(self, **extra):
        data = {"title": "Image the lab", "description": "All twenty machines", "department": self.ops.pk,
                "target_date": (self.today + datetime.timedelta(days=3)).isoformat(), "priority": "normal",
                "activity": "", "project": "", "tag_text": "Lab, Urgent  Fix, lab"}
        data.update(extra)
        return data

    def test_instructor_creates_for_self_with_lowercase_tags(self):
        resp = self.as_(self.asha).post(reverse("tasks:new"), self.task_data(assignee=self.ravi.pk))
        t = Task.objects.get()
        self.assertRedirects(resp, reverse("tasks:detail", args=["OPS-001"]))
        self.assertEqual((t.originator, t.assignee), (self.asha, self.asha))
        self.assertEqual(sorted(Tag.objects.values_list("name", flat=True)), ["lab", "urgent fix"])
        self.assertTrue(AuditEvent.objects.filter(action="task.create").exists())

    def test_supervisor_assigns_and_assignee_is_notified(self):
        self.as_(self.lead).post(reverse("tasks:new"), self.task_data(assignee=self.ravi.pk))
        self.assertEqual(Task.objects.get().assignee, self.ravi)
        self.assertTrue(Notification.objects.filter(user=self.ravi, kind="task.assigned").exists())

    def test_required_fields(self):
        resp = self.as_(self.lead).post(reverse("tasks:new"), self.task_data(title="", target_date="", assignee=""))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Task.objects.exists())

    def test_visibility(self):
        t = self.task()
        url = reverse("tasks:detail", args=[t.code])
        self.assertEqual(self.as_(self.ravi).get(url).status_code, 403)
        for user in (self.asha, self.lead, self.coord, self.root):
            self.assertEqual(self.as_(user).get(url).status_code, 200)
        self.assertNotContains(self.as_(self.ravi).get(reverse("tasks:index") + "?scope=all"), t.code)
        self.assertContains(self.as_(self.lead).get(reverse("tasks:index") + "?scope=all"), t.code)

    def test_state_buttons_follow_role_and_rules(self):
        t = self.task()
        url = reverse("tasks:status", args=[t.code])
        self.assertContains(self.as_(self.asha).get(reverse("tasks:detail", args=[t.code])), "Acknowledge")
        self.assertEqual(self.as_(self.asha).post(url, {"status": "completed"}).status_code, 403)
        for status in ["acknowledged", "in_progress", "pending_approval"]:
            self.as_(self.asha).post(url, {"status": status})
        t.refresh_from_db()
        self.assertEqual(t.status, "pending_approval")
        self.assertEqual(self.as_(self.asha).post(url, {"status": "completed"}).status_code, 403)
        self.as_(self.lead).post(url, {"status": "completed"})
        t.refresh_from_db()
        self.assertEqual((t.status, t.progress), ("completed", 100))
        self.assertEqual(self.as_(self.ravi).post(url, {"status": "closed"}).status_code, 403)

    def test_update_subtask_milestone(self):
        t = self.task()
        c = self.as_(self.asha)
        c.post(reverse("tasks:update", args=[t.code]), {"text": "Imaged ten", "issues": "", "next_action": "Rest tomorrow"})
        self.assertEqual(t.updates.get().next_action, "Rest tomorrow")
        self.assertTrue(Notification.objects.filter(user=self.lead, kind="task.update").exists())
        c.post(reverse("tasks:subtask_add", args=[t.code]), {"title": "Half", "target_date": ""})
        c.post(reverse("tasks:subtask_add", args=[t.code]), {"title": "Rest", "target_date": ""})
        c.post(reverse("tasks:subtask_toggle", args=[t.subtasks.first().pk]))
        t.refresh_from_db()
        self.assertEqual(t.progress, 50)
        c.post(reverse("tasks:milestone_add", args=[t.code]), {"title": "Half way", "due_date": self.today.isoformat()})
        c.post(reverse("tasks:milestone_toggle", args=[t.milestones.get().pk]))
        self.assertTrue(t.milestones.get().done)
        self.assertEqual(self.as_(self.ravi).post(reverse("tasks:update", args=[t.code]), {"text": "x"}).status_code, 403)

    def test_edit_target_date_notifies_and_assignee_change_keeps_history(self):
        t = self.task()
        data = self.task_data(title=t.title, assignee=self.ravi.pk,
                              target_date=(self.today + datetime.timedelta(days=9)).isoformat())
        self.assertEqual(self.as_(self.asha).get(reverse("tasks:edit", args=[t.code])).status_code, 403)
        self.as_(self.lead).post(reverse("tasks:edit", args=[t.code]), data)
        t.refresh_from_db()
        self.assertEqual(t.assignee, self.ravi)
        self.assertTrue(Notification.objects.filter(user=self.asha, kind="task.target_changed").exists())
        self.assertEqual(TransferRequest.objects.get().status, "approved")

    def test_filters(self):
        self.task(title="Alpha")
        self.task(title="Beta", target_date=self.today - datetime.timedelta(days=1))
        resp = self.as_(self.asha).get(reverse("tasks:index") + "?status=overdue")
        self.assertContains(resp, "Beta")
        self.assertNotContains(resp, "Alpha")
        self.assertContains(resp, "gantt-bar")


class ApprovalAndStaleViewTests(ViewBase):
    def test_originator_decides_cover_and_others_cannot(self):
        t = self.task()
        tr = propose_cover(self.asha, self.today, self.today, self.ravi)[0]
        self.assertContains(self.as_(self.lead).get(reverse("tasks:approvals")), t.code)
        self.assertNotContains(self.as_(self.ravi).get(reverse("tasks:approvals")), t.code)
        url = reverse("tasks:transfer_decide", args=[tr.pk])
        self.assertEqual(self.as_(self.ravi).post(url, {"decision": "approve"}).status_code, 403)
        self.as_(self.lead).post(url, {"decision": "approve"})
        t.refresh_from_db()
        self.assertEqual(t.assignee, self.ravi)

    def test_instructor_originator_can_decide(self):
        t = self.task(originator=self.ravi, assignee=self.asha)
        cover = make_user("cover")
        tr = propose_cover(self.asha, self.today, self.today, cover)[0]
        self.as_(self.ravi).post(reverse("tasks:transfer_decide", args=[tr.pk]), {"decision": "reject"})
        tr.refresh_from_db()
        self.assertEqual(tr.status, "rejected")
        t.refresh_from_db()
        self.assertEqual(t.assignee, self.asha)

    def test_stale_queue_for_coordinators_and_reassign(self):
        t = self.task()
        run_daily(today=self.today + datetime.timedelta(days=30))
        alert = StaleAlert.objects.get()
        self.assertEqual(self.as_(self.asha).get(reverse("tasks:stale")).status_code, 403)
        self.assertEqual(self.as_(self.asha).post(reverse("tasks:stale_reassign", args=[alert.pk])).status_code, 403)
        self.assertContains(self.as_(self.lead).get(reverse("tasks:stale")), t.code)
        c = self.as_(self.coord)
        self.assertContains(c.get(reverse("tasks:stale")), t.code)
        c.post(reverse("tasks:stale_reassign", args=[alert.pk]), {f"a{alert.pk}-to_user": self.ravi.pk})
        t.refresh_from_db()
        self.assertEqual(t.assignee, self.ravi)
        self.assertTrue(StaleAlert.objects.get().is_open)
        self.as_(self.ravi).post(reverse("tasks:update", args=[t.code]), {"text": "On it"})
        self.assertFalse(StaleAlert.objects.get().is_open)


class ProjectViewTests(ViewBase):
    def test_only_supervisors_create_projects(self):
        data = {"name": "New lab", "description": "", "department": self.ops.pk, "status": "active"}
        self.assertEqual(self.as_(self.asha).post(reverse("tasks:project_new"), data).status_code, 403)
        self.as_(self.lead).post(reverse("tasks:project_new"), data)
        p = Project.objects.get()
        self.assertEqual(self.as_(self.asha).get(reverse("tasks:project", args=[p.pk])).status_code, 200)
        resp = self.as_(self.lead).post(reverse("tasks:project_new"), {**data, "name": "new LAB"})
        self.assertContains(resp, "already exists")


class HomeSectionTests(ViewBase):
    def test_sections_show_what_needs_the_user(self):
        self.activity(title="Bread-making seminar")
        t = self.task(target_date=self.today + datetime.timedelta(days=2))
        propose_cover(self.asha, self.today, self.today, self.ravi)
        html = self.as_(self.asha).get(reverse("home")).content.decode()
        self.assertIn("My tasks due soon", html)
        self.assertIn("1 task due in the next 7 days", html)
        self.assertNotIn(t.code, html)  # plain Home: the count and one link; the list is detail
        self.assertIn("Today and tomorrow", html)
        self.assertIn(t.code, self.as_(self.asha).get(reverse("home") + "?detail=1").content.decode())
        self.assertIn("Needs my approval", self.as_(self.lead).get(reverse("home")).content.decode())
        run_daily(today=self.today + datetime.timedelta(days=30))
        self.assertIn("Stale tasks to reassign", self.as_(self.coord).get(reverse("home")).content.decode())

    def test_sections_are_registered(self):
        for key in ["planner.today", "tasks.due_soon", "tasks.approvals", "tasks.stale"]:
            self.assertIn(key, home._sections)
