import datetime

from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.audit import audit, snapshot
from accounts.models import AppendOnlyError, AuditEvent, Notification, User
from accounts.notify import mark_all_read, notify, unread_count
from accounts.testing import make_user
from org.models import Department


class AuditTests(TestCase):
    def setUp(self):
        self.user = make_user("asha")
        self.dept = Department.objects.create(code="OPS", name="Operations")

    def test_audit_records_who_what_and_where(self):
        request = RequestFactory().post("/x/", REMOTE_ADDR="10.0.0.7")
        before = snapshot(self.dept)
        self.dept.name = "Operations team"
        self.dept.save()
        event = audit(self.user, "department.update", self.dept, before, snapshot(self.dept), request)
        self.assertEqual(event.actor, self.user)
        self.assertEqual((event.entity_type, event.entity_id), ("org.department", str(self.dept.pk)))
        self.assertEqual((event.before["name"], event.after["name"]), ("Operations", "Operations team"))
        self.assertEqual(event.ip, "10.0.0.7")
        self.assertIn("OPS", event.summary)

    def test_forwarded_address_is_used_behind_the_proxy(self):
        request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="10.1.2.3, 172.16.0.1", REMOTE_ADDR="172.16.0.1")
        self.assertEqual(audit(None, "system.note", request=request).ip, "10.1.2.3")

    def test_values_are_made_json_safe(self):
        event = audit(None, "x", after={"when": datetime.date(2026, 1, 5), "who": self.user, "n": [1, {2}]})
        self.assertEqual(event.after, {"when": "2026-01-05", "who": str(self.user.pk), "n": [1, [2]]})

    def test_snapshot_never_includes_the_password(self):
        self.assertNotIn("password", snapshot(self.user))
        self.assertEqual(snapshot(self.user)["username"], "asha")

    def test_events_cannot_be_changed(self):
        event = audit(self.user, "x")
        event.summary = "edited"
        with self.assertRaises(AppendOnlyError):
            event.save()
        with self.assertRaises(AppendOnlyError):
            AuditEvent.objects.filter(pk=event.pk).update(summary="edited")
        with self.assertRaises(AppendOnlyError):
            AuditEvent.objects.bulk_update([event], ["summary"])
        self.assertEqual(AuditEvent.objects.get(pk=event.pk).summary, "")

    def test_events_cannot_be_deleted(self):
        event = audit(self.user, "x")
        with self.assertRaises(AppendOnlyError):
            event.delete()
        with self.assertRaises(AppendOnlyError):
            AuditEvent.objects.all().delete()
        self.assertTrue(AuditEvent.objects.filter(pk=event.pk).exists())

    def test_a_user_with_history_cannot_be_deleted(self):
        audit(self.user, "x")
        with self.assertRaises(Exception):
            self.user.delete()
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())


class NotificationTests(TestCase):
    def setUp(self):
        self.user = make_user("asha")
        self.other = make_user("ben")

    def test_notify_one_or_many(self):
        notify(self.user, "task.assigned", "You have a new task")
        notify([self.user, self.other, self.user], "info", "The timetable changed", link="/courses/")
        self.assertEqual(unread_count(self.user), 2)
        self.assertEqual(unread_count(self.other), 1)

    def test_list_and_mark_read(self):
        notify(self.user, "info", "The timetable changed", link="/courses/")
        notify(self.other, "info", "Only for Ben")
        self.client.force_login(self.user)
        response = self.client.get(reverse("notifications"))
        self.assertContains(response, "The timetable changed")
        self.assertNotContains(response, "Only for Ben")
        self.assertContains(response, "1 new")
        self.client.post(reverse("notifications"))
        self.assertEqual(unread_count(self.user), 0)
        self.assertEqual(unread_count(self.other), 1)

    def test_mark_all_read_only_touches_unread(self):
        notify(self.user, "info", "One")
        self.assertEqual(mark_all_read(self.user), 1)
        self.assertEqual(mark_all_read(self.user), 0)
        self.assertIsNotNone(Notification.objects.get().read_at)
