from datetime import datetime, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.fields.models import FieldEntry, Survey

User = get_user_model()


class MonitoringApiTests(APITestCase):

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(
            username='mon-admin', password='pw-admin-123', role='admin')
        cls.collector = User.objects.create_user(
            username='mon-collector', password='pw-collector-123', role='collector')
        cls.validator = User.objects.create_user(
            username='mon-validator', password='pw-validator-123', role='validator')

        now = timezone.now()
        User.objects.filter(pk=cls.admin.pk).update(last_seen=now)
        User.objects.filter(pk=cls.collector.pk).update(
            last_seen=now - timezone.timedelta(minutes=30))
        # validator has never authenticated -> last_seen stays None

        survey = Survey.objects.create(name='mon-survey', created_by=cls.admin)
        FieldEntry.objects.create(
            crop_type='maize', collected_by=cls.collector, survey=survey, device_id='device-a')
        FieldEntry.objects.create(
            crop_type='maize', collected_by=cls.collector, survey=survey, device_id='device-a')
        FieldEntry.objects.create(
            crop_type='tobacco', collected_by=cls.collector, survey=survey, device_id='device-b')
        FieldEntry.objects.create(
            crop_type='tobacco', collected_by=cls.collector, survey=survey, device_id='')

    def bearer(self, user):
        token = str(RefreshToken.for_user(user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    # ── Access control ──────────────────────────────────────────────────

    def test_summary_requires_authentication(self):
        res = self.client.get('/api/monitoring/summary/')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_summary_forbidden_for_non_admin(self):
        self.bearer(self.collector)
        res = self.client.get('/api/monitoring/summary/')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_active_users_forbidden_for_non_admin(self):
        self.bearer(self.validator)
        res = self.client.get('/api/monitoring/active-users/')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    # ── Summary aggregates ──────────────────────────────────────────────

    def test_summary_counts(self):
        self.bearer(self.admin)
        res = self.client.get('/api/monitoring/summary/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data

        self.assertEqual(data['users_total'], 3)
        roles = {r['role']: r['count'] for r in data['users_by_role']}
        self.assertEqual(roles, {'admin': 1, 'collector': 1, 'validator': 1})

        # admin authenticated just now (bearer() call above also counts as active
        # for admin); collector was active 30 min ago -> outside a 5-min window.
        self.assertEqual(data['active_now'], 1)
        self.assertEqual(data['active_window_minutes'], 5)

        # Only device-a and device-b are non-blank and distinct.
        self.assertEqual(data['devices_synced'], 2)
        self.assertEqual(data['entries_total'], 4)
        self.assertEqual(data['entries_last_hour'], 4)
        self.assertEqual(data['pending_registrations'], 0)

    def test_summary_minutes_param_widens_window(self):
        self.bearer(self.admin)
        res = self.client.get('/api/monitoring/summary/?minutes=60')
        self.assertEqual(res.data['active_now'], 2)
        self.assertEqual(res.data['active_window_minutes'], 60)

    # ── Active users list ───────────────────────────────────────────────

    def test_active_users_default_window(self):
        self.bearer(self.admin)
        res = self.client.get('/api/monitoring/active-users/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        usernames = [row['username'] for row in res.data]
        self.assertIn('mon-admin', usernames)
        self.assertNotIn('mon-collector', usernames)
        self.assertNotIn('mon-validator', usernames)
        self.assertIn('last_seen_ip', res.data[0])

    def test_active_users_reports_last_seen_ip(self):
        User.objects.filter(pk=self.admin.pk).update(last_seen_ip='203.0.113.200')
        self.bearer(self.admin)
        res = self.client.get('/api/monitoring/active-users/')
        row = next(r for r in res.data if r['username'] == 'mon-admin')
        self.assertEqual(row['last_seen_ip'], '203.0.113.200')

    def test_active_users_widened_window_includes_collector(self):
        self.bearer(self.admin)
        res = self.client.get('/api/monitoring/active-users/?minutes=60')
        usernames = [row['username'] for row in res.data]
        self.assertIn('mon-collector', usernames)

    # ── System resource endpoint ─────────────────────────────────────────

    def test_system_requires_admin(self):
        res = self.client.get('/api/monitoring/system/')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

        self.bearer(self.collector)
        res = self.client.get('/api/monitoring/system/')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_system_shape(self):
        """psutil/systemctl/log-file calls run for real here (no mocking) —
        assert shape and types, not exact values, since those vary by host.
        Must degrade gracefully (None/[]) rather than error when systemctl
        or the log file aren't available, e.g. in a CI container."""
        self.bearer(self.admin)
        res = self.client.get('/api/monitoring/system/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data

        self.assertIsInstance(data['cpu_percent'], (int, float))
        self.assertIn('percent', data['memory'])
        self.assertIn('percent', data['disk'])
        self.assertIn('bytes_sent', data['network'])
        self.assertIn('bytes_recv', data['network'])
        self.assertTrue(data['service_uptime_seconds'] is None
                         or data['service_uptime_seconds'] >= 0)
        self.assertIsInstance(data['recent_errors'], list)

        app = data['app']
        self.assertIn('workers', app)
        self.assertIn('memory_rss_mb', app)
        self.assertIn('cpu_percent', app)
        self.assertEqual(len(app['load_avg']), 3)

    # ── Network / domain / SSL endpoint ──────────────────────────────────
    # Mocked at the module boundary — no test here ever makes a real WHOIS,
    # TLS, or internet-probe call, so the suite stays fast and offline-safe.

    def test_network_requires_admin(self):
        res = self.client.get('/api/monitoring/network/')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

        self.bearer(self.collector)
        res = self.client.get('/api/monitoring/network/')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    @patch('apps.monitoring.urls._traffic_stats')
    @patch('apps.monitoring.urls._ssl_cert_expiry')
    @patch('apps.monitoring.urls._domain_registry_expiry')
    @patch('apps.monitoring.urls._check_internet')
    def test_network_shape(self, mock_internet, mock_whois, mock_ssl, mock_traffic):
        mock_internet.return_value = (True, 42.0)
        mock_whois.return_value = {
            'domain': 'your-domain.com', 'expires': '2027-03-27T00:00:00+00:00',
            'days_remaining': 200, 'error': None,
        }
        mock_ssl.return_value = {
            'expires': '2026-10-22T00:00:00+00:00', 'days_remaining': 55,
            'issuer': "Let's Encrypt", 'error': None,
        }
        mock_traffic.return_value = {
            'requests_today': 100, 'bytes_today': 419430,
            'requests_alltime': 5000, 'bytes_alltime': 41943000, 'error': None,
        }

        self.bearer(self.admin)
        res = self.client.get('/api/monitoring/network/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data

        self.assertTrue(data['internet_online'])
        self.assertEqual(data['internet_latency_ms'], 42.0)
        self.assertEqual(data['domain_registration']['days_remaining'], 200)
        self.assertEqual(data['ssl_certificate']['issuer'], "Let's Encrypt")
        self.assertEqual(data['traffic']['requests_today'], 100)
        self.assertEqual(data['traffic']['bytes_today_mb'], 0.4)
        self.assertEqual(data['traffic']['requests_alltime'], 5000)

    def test_domain_registry_expiry_caches_whois_lookup(self):
        from apps.monitoring.urls import _domain_registry_expiry
        cache.clear()
        fake_response = (
            b'Domain Name: EXAMPLE.COM\r\n'
            b'Registry Expiry Date: 2030-01-01T00:00:00Z\r\n'
        )
        with patch('apps.monitoring.urls.socket.create_connection') as mock_conn:
            mock_socket = mock_conn.return_value.__enter__.return_value
            mock_socket.recv.side_effect = [fake_response, b'']

            first = _domain_registry_expiry('example.com')
            second = _domain_registry_expiry('example.com')

        self.assertEqual(mock_conn.call_count, 1, 'second call should hit the cache, not the network')
        self.assertEqual(first, second)
        expected_days = (datetime(2030, 1, 1, tzinfo=dt_timezone.utc) - timezone.now()).days
        self.assertEqual(first['days_remaining'], expected_days)
        self.assertIsNone(first['error'])

    def test_traffic_stats_parses_access_log(self):
        import time as time_module
        from apps.monitoring.urls import _traffic_stats

        cache.clear()
        today = time_module.strftime('%d/%b/%Y')
        fake_log = (
            f'127.0.0.1 - - [{today}:10:00:00 +0000] "GET /api/x/ HTTP/1.0" 200 100 "-" "-"\n'
            f'127.0.0.1 - - [{today}:10:00:05 +0000] "GET /api/y/ HTTP/1.0" 200 200 "-" "-"\n'
            '127.0.0.1 - - [01/Jan/2020:10:00:00 +0000] "GET /api/old/ HTTP/1.0" 200 50 "-" "-"\n'
            f'malformed line with no bracketed date at all\n'
        )
        with patch('builtins.open', __import__('unittest.mock', fromlist=['mock_open']).mock_open(read_data=fake_log)):
            result = _traffic_stats()

        self.assertEqual(result['requests_today'], 2)
        self.assertEqual(result['bytes_today'], 300)
        self.assertEqual(result['requests_alltime'], 3)
        self.assertEqual(result['bytes_alltime'], 350)
        self.assertIsNone(result['error'])

    def test_traffic_stats_caches_result(self):
        from apps.monitoring.urls import _traffic_stats
        cache.clear()
        with patch('builtins.open', side_effect=OSError('no log file in this env')) as mock_open_call:
            first = _traffic_stats()
            second = _traffic_stats()
        self.assertEqual(mock_open_call.call_count, 1, 'second call should hit the cache')
        self.assertEqual(first, second)
        self.assertIn('no log file', first['error'])
