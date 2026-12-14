"""User.save() keeps `role` and the Django auth flags consistent.

The failure this guards against: role defaults to COLLECTOR, so a user created
by `createsuperuser` used to have is_staff/is_superuser stripped on the very
save that created it, locking the operator out of the portal.
"""
from django.contrib.auth import get_user_model
from django.test import TestCase

User = get_user_model()


class UserRoleFlagTests(TestCase):

    def test_createsuperuser_keeps_its_privileges_and_becomes_admin_role(self):
        user = User.objects.create_superuser(
            username='root', email='root@example.com', password='pw-root-123')

        self.assertTrue(user.is_superuser, 'createsuperuser was demoted on save')
        self.assertTrue(user.is_staff)
        self.assertEqual(user.role, User.Role.ADMIN)

    def test_admin_role_grants_portal_access(self):
        user = User.objects.create_user(
            username='boss', password='pw-boss-123', role=User.Role.ADMIN)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)

    def test_collector_has_no_portal_access(self):
        user = User.objects.create_user(username='hand', password='pw-hand-123')
        self.assertEqual(user.role, User.Role.COLLECTOR)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_demoting_an_admin_revokes_privileges(self):
        user = User.objects.create_user(
            username='ex', password='pw-ex-123', role=User.Role.ADMIN)
        self.assertTrue(user.is_superuser)

        user.role = User.Role.VIEWER
        user.save()
        user.refresh_from_db()

        self.assertFalse(user.is_superuser, 'role change did not revoke superuser')
        self.assertFalse(user.is_staff)

    def test_promoting_a_collector_grants_privileges(self):
        user = User.objects.create_user(username='up', password='pw-up-123')
        user.role = User.Role.ADMIN
        user.save()
        user.refresh_from_db()

        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)

    def test_flag_promotion_only_applies_at_creation(self):
        """An existing non-admin cannot keep superuser by setting the flag alone."""
        user = User.objects.create_user(username='sneak', password='pw-sneak-123')
        user.is_superuser = True
        user.save()
        user.refresh_from_db()

        self.assertEqual(user.role, User.Role.COLLECTOR)
        self.assertFalse(user.is_superuser, 'role must remain the source of truth')
