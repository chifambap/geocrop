"""Regression guards for a real privilege-escalation bug found in a security
review: UserSerializer (backing MeView, a RetrieveUpdateAPIView any
authenticated user can PATCH on their own record) had `role` writable, so
`PATCH /api/auth/me/ {"role": "admin"}` let any collector grant themselves
Django-admin/superuser access via User.save()'s role -> is_staff/is_superuser
sync. Fixed by adding `role` to UserSerializer's read_only_fields.

Also covers email uniqueness on update, a related gap in the same serializer
(no DB-level unique constraint on User.email, and the update path didn't
reuse RegisterSerializer's uniqueness check).
"""
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()


class MeViewPrivilegeEscalationTests(APITestCase):

    @classmethod
    def setUpTestData(cls):
        cls.collector = User.objects.create_user(
            username='esc-collector', password='pw-esc-123', role='collector')

    def bearer(self, user):
        token = str(RefreshToken.for_user(user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    def test_patching_own_role_to_admin_is_rejected(self):
        self.bearer(self.collector)
        res = self.client.patch('/api/auth/me/', {'role': 'admin'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        self.collector.refresh_from_db()
        self.assertEqual(self.collector.role, 'collector', 'role must not change via MeView')
        self.assertFalse(self.collector.is_staff, 'is_staff must not follow a rejected role change')
        self.assertFalse(self.collector.is_superuser)

    def test_put_with_role_field_also_rejected(self):
        """PUT (not just PATCH) must not accept role either."""
        self.bearer(self.collector)
        res = self.client.put('/api/auth/me/', {
            'username': self.collector.username,
            'email': 'esc-collector@example.com',
            'role': 'admin',
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.collector.refresh_from_db()
        self.assertEqual(self.collector.role, 'collector')
        self.assertFalse(self.collector.is_staff)

    def test_legitimate_profile_fields_still_editable(self):
        """The fix must not make MeView entirely read-only."""
        self.bearer(self.collector)
        res = self.client.patch('/api/auth/me/', {'phone': '0771234567'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.collector.refresh_from_db()
        self.assertEqual(self.collector.phone, '0771234567')


class UserSerializerEmailUniquenessTests(APITestCase):

    @classmethod
    def setUpTestData(cls):
        cls.taken = User.objects.create_user(
            username='email-taken', password='pw-taken-123',
            email='shared@example.com', role='collector')
        cls.editor = User.objects.create_user(
            username='email-editor', password='pw-editor-123',
            email='mine@example.com', role='collector')

    def bearer(self, user):
        token = str(RefreshToken.for_user(user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    def test_cannot_update_email_to_one_already_in_use(self):
        self.bearer(self.editor)
        res = self.client.patch('/api/auth/me/', {'email': 'shared@example.com'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.editor.refresh_from_db()
        self.assertEqual(self.editor.email, 'mine@example.com')

    def test_can_resave_own_unchanged_email(self):
        """Excluding self from the uniqueness check — must not self-conflict."""
        self.bearer(self.editor)
        res = self.client.patch('/api/auth/me/', {'email': 'mine@example.com'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
