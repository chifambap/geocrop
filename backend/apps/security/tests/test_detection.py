from django.conf import settings
from django.core import mail
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from apps.security.models import SecurityEvent

User = get_user_model()
LOGIN = '/' + settings.ADMIN_PATH + '/login/'
CF = {'HTTP_CF_CONNECTING_IP': '203.0.113.9'}


def types():
    return set(SecurityEvent.objects.values_list('event_type', flat=True))


@override_settings(SECURITY_ALERT_EMAILS=['ops@example.com'])
class AdminLoginDetectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user('boss', password='pw-boss-12345', role='admin')

    def fail(self, name='boss', **extra):
        return self.client.post(LOGIN, {'username': name, 'password': 'nope'}, **{**CF, **extra})

    def test_failed_login_recorded_with_cloudflare_ip(self):
        self.fail()
        ev = SecurityEvent.objects.get(event_type='admin_login_failed')
        self.assertEqual(ev.ip, '203.0.113.9')
        self.assertEqual(ev.username, 'boss')

    def test_brute_force_alerts_once_and_blocks_nothing(self):
        for _ in range(7):
            r = self.fail()
            self.assertEqual(r.status_code, 200)  # still just the login form
        self.assertIn('brute_force', types())
        # de-duplicated: one email for the whole burst
        self.assertEqual(len([m for m in mail.outbox]), 1)

    def test_password_spray_detected(self):
        for n in ('a', 'b', 'c'):
            self.fail(n)
        self.assertIn('password_spray', types())

    def test_success_after_failures_is_high_severity(self):
        for _ in range(3):
            self.fail()
        self.client.post(LOGIN, {'username': 'boss', 'password': 'pw-boss-12345'}, **CF)
        self.assertIn('login_after_failures', types())

    def test_api_login_failures_are_not_admin_events(self):
        self.client.post('/api/auth/login/', {'username': 'boss', 'password': 'x'},
                         content_type='application/json')
        self.assertNotIn('admin_login_failed', types())

    def test_new_location_flags_only_after_a_baseline(self):
        ok = {'username': 'boss', 'password': 'pw-boss-12345'}
        self.client.post(LOGIN, ok, HTTP_CF_CONNECTING_IP='198.51.100.1')
        self.assertNotIn('new_login_location', types())
        self.client.logout()
        self.client.post(LOGIN, ok, HTTP_CF_CONNECTING_IP='198.51.100.2')
        self.assertIn('new_login_location', types())


@override_settings(SECURITY_ALERT_EMAILS=['ops@example.com'])
class PrivilegeAndScannerTests(TestCase):
    def test_role_change_always_alerts(self):
        u = User.objects.create_user('worker', password='pw-worker-123', role='collector')
        u.role = 'admin'
        u.save()
        ev = SecurityEvent.objects.get(event_type='privilege_change')
        self.assertEqual(ev.username, 'worker')
        self.assertEqual(ev.detail['role'], ['collector', 'admin'])

    def test_creating_a_user_is_not_a_privilege_change(self):
        User.objects.create_user('new', password='pw-new-123456', role='collector')
        self.assertNotIn('privilege_change', types())

    def test_probe_path_flagged(self):
        self.client.get('/.env', **CF)
        self.assertIn('probe_path', types())

    def test_404_flood_flags_scanner(self):
        for i in range(21):
            self.client.get(f'/nothing-{i}/', **CF)
        self.assertIn('scanner', types())
