import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from apps.fields.models import ValidationRecord
from apps.security.models import SecurityEvent
from apps.security.utils import valid_ip

User = get_user_model()
LOGIN = '/' + settings.ADMIN_PATH + '/login/'


def entry(**extra):
    return {'client_uuid': str(uuid.uuid4()), 'crop_type': 'maize',
            'geometry': {'type': 'Point', 'coordinates': [31.0, -17.8]}, **extra}


class SyncPushHardeningTests(APITestCase):
    VALIDATION = {'status': 'correct', 'confidence': 5}

    def push(self, user, entries):
        self.client.force_authenticate(user)
        return self.client.post('/api/sync/push/', {'entries': entries}, format='json')

    def test_collector_cannot_validate_own_entry_via_push(self):
        c = User.objects.create_user('col', password='pw-col-123456', role='collector')
        r = self.push(c, [entry(validation=self.VALIDATION)])
        self.assertEqual((r.status_code, r.data['created'], r.data['validations_ignored']), (201, 1, 1))
        self.assertEqual(ValidationRecord.objects.count(), 0)

    def test_validator_validation_still_applies(self):
        v = User.objects.create_user('val', password='pw-val-123456', role='validator')
        r = self.push(v, [entry(validation=self.VALIDATION)])
        self.assertEqual(r.data['validations_ignored'], 0)
        self.assertEqual(ValidationRecord.objects.get().validated_by, v)

    def test_non_object_entries_are_per_entry_errors_not_a_500(self):
        c = User.objects.create_user('col2', password='pw-col-123456', role='collector')
        r = self.push(c, ['junk', 5, None, entry()])
        self.assertEqual(r.status_code, 207)
        self.assertEqual(r.data['created'], 1)
        self.assertEqual([e['index'] for e in r.data['errors']], [0, 1, 2])

    def test_non_string_client_uuid_does_not_crash(self):
        c = User.objects.create_user('col3', password='pw-col-123456', role='collector')
        r = self.push(c, [{**entry(), 'client_uuid': {'a': 1}}, entry()])
        self.assertIn(r.status_code, (201, 207))


class ClientIpHardeningTests(TestCase):
    def test_valid_ip_accepts_v4_v6_and_rejects_junk(self):
        self.assertEqual(valid_ip(' 203.0.113.9 '), '203.0.113.9')
        self.assertEqual(valid_ip('2001:db8::1'), '2001:db8::1')
        for bad in ('not-an-ip', '', None, '1.2.3.4, 5.6.7.8', '999.1.1.1'):
            self.assertIsNone(valid_ip(bad))

    def test_malformed_ip_header_does_not_break_admin_login(self):
        User.objects.create_user('boss', password='pw-boss-12345', role='admin')
        r = self.client.post(LOGIN, {'username': 'boss', 'password': 'x'},
                             HTTP_CF_CONNECTING_IP='not-an-ip')
        self.assertEqual(r.status_code, 200)
        # the bad header is skipped, so the connection address is used instead
        self.assertEqual(SecurityEvent.objects.get(event_type='admin_login_failed').ip, '127.0.0.1')

    def test_malformed_header_falls_back_to_next_source(self):
        User.objects.create_user('boss2', password='pw-boss-12345', role='admin')
        self.client.post(LOGIN, {'username': 'boss2', 'password': 'x'},
                         HTTP_CF_CONNECTING_IP='junk', HTTP_X_REAL_IP='198.51.100.4')
        self.assertEqual(SecurityEvent.objects.get(event_type='admin_login_failed').ip, '198.51.100.4')

    def test_malformed_real_ip_does_not_break_authenticated_api(self):
        u = User.objects.create_user('col4', password='pw-col-123456', role='collector')
        self.client.force_login(u)
        from rest_framework.test import APIClient
        c = APIClient(); c.force_authenticate(u)
        self.assertEqual(c.get('/api/sync/status/', HTTP_X_REAL_IP='bogus').status_code, 200)


@override_settings(SECURITY_ALERT_EMAILS=[])
class WriteAmplificationTests(TestCase):
    H = {'HTTP_CF_CONNECTING_IP': '203.0.113.5'}

    def test_404_flood_stores_a_bounded_number_of_rows(self):
        for i in range(300):
            self.client.get(f'/nope-{i}/', **self.H)
        n = SecurityEvent.objects.filter(ip='203.0.113.5').count()
        self.assertLessEqual(n, 25)  # capped, not 300
        self.assertTrue(SecurityEvent.objects.filter(event_type='scanner').exists())

    def test_requests_past_the_cap_cost_one_query(self):
        for i in range(30):
            self.client.get(f'/nope-{i}/', **self.H)
        with CaptureQueriesContext(connection) as q:
            self.client.get('/nope-after/', **self.H)
        self.assertLessEqual(len(q), 3)

    def test_probe_flood_is_bounded_but_still_one_incident(self):
        for i in range(200):
            self.client.get(f'/.env?{i}', **self.H)
        self.assertLessEqual(SecurityEvent.objects.filter(event_type='probe_path').count(), 20)
        from apps.security.models import Incident
        self.assertEqual(Incident.objects.filter(group_key='probe_path:203.0.113.5').count(), 1)

    def test_failed_login_flood_is_capped(self):
        User.objects.create_user('boss3', password='pw-boss-12345', role='admin')
        for _ in range(130):
            self.client.post(LOGIN, {'username': 'boss3', 'password': 'x'}, **self.H)
        self.assertLessEqual(SecurityEvent.objects.filter(event_type='admin_login_failed').count(), 100)
