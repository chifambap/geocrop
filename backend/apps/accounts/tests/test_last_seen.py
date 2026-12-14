"""last_seen heartbeat tests.

PasswordBoundJWTAuthentication.get_user() is the only place last_seen is
written (see apps/accounts/auth.py) — Django's MIDDLEWARE resolves
request.user via session auth *before* DRF ever runs JWT auth, so a
middleware-based approach would never see real API traffic. That also means
`force_authenticate` (which injects request.user directly, bypassing
get_user() entirely) exercises none of this — every test here goes through
a real Bearer token instead.
"""
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()


class LastSeenHeartbeatTests(APITestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username='heartbeat-user', password='pw-heartbeat-123', role='collector')

    def bearer(self, user):
        token = str(RefreshToken.for_user(user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    def test_authenticated_request_sets_last_seen(self):
        self.assertIsNone(self.user.last_seen)
        self.bearer(self.user)
        res = self.client.get('/api/sync/status/')
        self.assertEqual(res.status_code, 200)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_seen)

    def test_second_request_within_window_does_not_rewrite(self):
        self.bearer(self.user)
        self.client.get('/api/sync/status/')
        self.user.refresh_from_db()
        first = self.user.last_seen

        self.client.get('/api/sync/status/')
        self.user.refresh_from_db()
        self.assertEqual(self.user.last_seen, first)

    def test_request_after_staleness_window_updates_again(self):
        stale = timezone.now() - timezone.timedelta(seconds=61)
        User.objects.filter(pk=self.user.pk).update(last_seen=stale)

        self.bearer(self.user)
        self.client.get('/api/sync/status/')
        self.user.refresh_from_db()
        self.assertGreater(self.user.last_seen, stale)

    def test_force_authenticate_does_not_update_last_seen(self):
        """Regression guard for the resolved middleware/hook-point gotcha."""
        self.assertIsNone(self.user.last_seen)
        self.client.force_authenticate(user=self.user)
        res = self.client.get('/api/sync/status/')
        self.assertEqual(res.status_code, 200)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.last_seen)

    def test_heartbeat_does_not_touch_role_or_staff_sync(self):
        """The heartbeat uses queryset.update(), never user.save() — proves
        it can't accidentally re-run save()'s role -> is_staff/is_superuser
        reconciliation."""
        User.objects.filter(pk=self.user.pk).update(is_staff=True)
        self.bearer(self.user)
        self.client.get('/api/sync/status/')
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_staff)

    def test_authenticated_request_records_client_ip(self):
        self.bearer(self.user)
        self.client.get('/api/sync/status/', REMOTE_ADDR='203.0.113.5')
        self.user.refresh_from_db()
        self.assertEqual(self.user.last_seen_ip, '203.0.113.5')

    def test_x_real_ip_header_preferred_over_remote_addr(self):
        """nginx sets X-Real-IP to Cloudflare's connecting-IP header; behind
        that proxy REMOTE_ADDR is always nginx's own loopback address."""
        self.bearer(self.user)
        self.client.get('/api/sync/status/', REMOTE_ADDR='127.0.0.1', HTTP_X_REAL_IP='198.51.100.9')
        self.user.refresh_from_db()
        self.assertEqual(self.user.last_seen_ip, '198.51.100.9')
