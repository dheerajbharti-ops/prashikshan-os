from django.core.exceptions import SuspiciousOperation
from django.test import TestCase

from accounts.backends import GroupMappingOIDCBackend
from accounts.models import AuditEvent, GroupMapping, User
from accounts.services import resolve_access
from accounts.testing import make_user


class GroupMappingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        GroupMapping.objects.create(external_group="trn-students", tier="student")
        GroupMapping.objects.create(external_group="trn-instructors", tier="instructor")
        GroupMapping.objects.create(external_group="trn-supervisors", tier="instructor", is_supervisor=True)
        GroupMapping.objects.create(external_group="trn-coordinators", tier="instructor", is_coordinator=True)
        GroupMapping.objects.create(external_group="trn-admins", tier="super_admin")

    def test_no_mapped_group_means_no_access(self):
        self.assertIsNone(resolve_access([]))
        self.assertIsNone(resolve_access(None))
        self.assertIsNone(resolve_access(["staff-canteen"]))

    def test_single_group(self):
        self.assertEqual(resolve_access(["trn-students"]), ("student", False, False))
        self.assertEqual(resolve_access(["trn-instructors"]), ("instructor", False, False))

    def test_flags_combine(self):
        groups = ["trn-instructors", "trn-supervisors", "trn-coordinators"]
        self.assertEqual(resolve_access(groups), ("instructor", True, True))
        self.assertEqual(resolve_access(["trn-supervisors"]), ("instructor", True, False))

    def test_highest_tier_wins_and_flags_stay_with_instructors(self):
        self.assertEqual(resolve_access(["trn-students", "trn-instructors"]), ("instructor", False, False))
        self.assertEqual(resolve_access(["trn-supervisors", "trn-admins"]), ("super_admin", False, False))

    def test_group_names_ignore_case_and_leading_slash(self):
        self.assertEqual(resolve_access(["/TRN-Instructors "]), ("instructor", False, False))


class SignOnBackendTests(TestCase):
    def setUp(self):
        GroupMapping.objects.create(external_group="trn-instructors", tier="instructor")
        GroupMapping.objects.create(external_group="trn-supervisors", tier="instructor", is_supervisor=True)
        self.backend = GroupMappingOIDCBackend.__new__(GroupMappingOIDCBackend)  # no provider settings needed

    def claims(self, **extra):
        return {"preferred_username": "mira", "name": "Mira Rao", "email": "mira@example.test", **extra}

    def test_a_user_name_is_required(self):
        self.assertFalse(self.backend.verify_claims({"email": "x@example.test"}))
        self.assertTrue(self.backend.verify_claims(self.claims()))

    def test_first_sign_in_creates_a_mapped_user(self):
        user = self.backend.create_user(self.claims(groups=["trn-instructors", "trn-supervisors"]))
        self.assertEqual((user.tier, user.is_supervisor, user.is_coordinator), ("instructor", True, False))
        self.assertEqual((user.source, user.display_name), ("sso", "Mira Rao"))
        self.assertFalse(user.has_usable_password())
        self.assertTrue(AuditEvent.objects.filter(action="user.create", entity_id=str(user.pk)).exists())

    def test_unmapped_user_is_created_without_a_role(self):
        user = self.backend.create_user(self.claims(groups=["other"]))
        self.assertEqual(user.tier, "")

    def test_later_sign_in_follows_group_changes(self):
        user = self.backend.create_user(self.claims(groups=["trn-supervisors"]))
        self.assertEqual(list(self.backend.filter_users_by_claims(self.claims(preferred_username="MIRA"))), [user])
        self.backend.update_user(user, self.claims(groups=["trn-instructors"]))
        user.refresh_from_db()
        self.assertEqual((user.tier, user.is_supervisor), ("instructor", False))
        self.assertTrue(AuditEvent.objects.filter(action="user.role_change").exists())
        self.backend.update_user(user, self.claims(groups=[]))
        user.refresh_from_db()
        self.assertEqual(user.tier, "")

    def test_local_account_is_never_taken_over(self):
        local = make_user("mira", tier="super_admin")
        with self.assertRaises(SuspiciousOperation):
            self.backend.update_user(local, self.claims(groups=["trn-instructors"]))
        local.refresh_from_db()
        self.assertEqual((local.tier, local.source), ("super_admin", "local"))
        self.assertEqual(User.objects.count(), 1)
