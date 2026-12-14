from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.security import detection
from apps.security.models import Incident, SecurityEvent

User = get_user_model()
B = '/api/monitoring/security/'


@override_settings(SECURITY_ALERT_EMAILS=[])
class IncidentCreationTests(TestCase):
    def test_serious_event_opens_incident_and_repeats_extend_it(self):
        a = detection.record('probe_path', 'warning', ip='203.0.113.9')
        b = detection.record('probe_path', 'warning', ip='203.0.113.9')
        self.assertEqual(Incident.objects.count(), 1)
        inc = Incident.objects.get()
        self.assertEqual((inc.alerts, a.incident_id, b.incident_id), (2, inc.pk, inc.pk))
        self.assertEqual((inc.severity, inc.status, inc.source), ('Medium', 'New', 'Request watch'))

    def test_different_ip_or_closed_incident_opens_a_new_one(self):
        detection.record('probe_path', 'warning', ip='203.0.113.9')
        detection.record('probe_path', 'warning', ip='203.0.113.10')
        Incident.objects.filter(group_key='probe_path:203.0.113.9').update(status='Resolved')
        detection.record('probe_path', 'warning', ip='203.0.113.9')
        self.assertEqual(Incident.objects.count(), 3)

    def test_info_events_never_make_incidents(self):
        detection.record('admin_login_failed', 'info', ip='203.0.113.9')
        self.assertEqual(Incident.objects.count(), 0)

    def test_privilege_change_is_critical(self):
        detection.record('privilege_change', 'high', username='x')
        self.assertEqual(Incident.objects.get().severity, 'Critical')


class ConsoleApiTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user('adm', password='pw-adm-123456', role='admin')
        cls.col = User.objects.create_user('col', password='pw-col-123456', role='collector')

    def setUp(self):
        self.client.force_authenticate(self.admin)

    def test_every_endpoint_is_admin_only(self):
        self.client.force_authenticate(self.col)
        for method, url in [('get', 'events/'), ('get', 'incidents/'), ('post', 'incidents/'),
                            ('patch', 'incidents/INC-1001/'), ('get', 'workspace/'),
                            ('put', 'workspace/'), ('post', 'purge/')]:
            self.assertEqual(getattr(self.client, method)(B + url).status_code, 403, url)

    def test_events_feed_shape(self):
        SecurityEvent.objects.create(event_type='admin_login_failed', severity='info',
                                     ip='203.0.113.9', country='ZW', username='boss')
        d = self.client.get(B + 'events/?days=7').data
        e = d['events'][0]
        self.assertEqual((e['action'], e['source'], e['severity'], e['country']),
                         ('Failed admin login', 'Admin sign-in', 'Low', 'ZW'))
        self.assertEqual(len(d['sources']), 4)

    def test_incident_crud(self):
        r = self.client.post(B + 'incidents/', {'title': 'Manual', 'severity': 'High'}, format='json')
        self.assertEqual(r.status_code, 201)
        code = r.data['id']
        self.assertTrue(code.startswith('INC-'))
        r = self.client.patch(B + f'incidents/{code}/', {'status': 'In progress', 'owner': 'Sarah'}, format='json')
        self.assertEqual((r.data['status'], r.data['owner']), ('In progress', 'Sarah'))
        self.assertEqual(self.client.patch(B + f'incidents/{code}/', {'status': 'bogus'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(B + f'incidents/{code}/', {'title': '  '}, format='json').status_code, 400)
        self.assertEqual(self.client.delete(B + f'incidents/{code}/').status_code, 204)
        self.assertEqual(self.client.delete(B + f'incidents/{code}/').status_code, 404)
        self.assertEqual(self.client.patch(B + 'incidents/garbage/', {}, format='json').status_code, 404)

    def test_workspace_roundtrip_and_conflict(self):
        d = self.client.get(B + 'workspace/').data
        self.assertEqual(d['rev'], 0)
        ok = self.client.put(B + 'workspace/', {'rev': 0, 'data': {'rules': [{'id': 'R1'}], 'evil': 1}}, format='json')
        self.assertEqual(ok.data['rev'], 1)
        d = self.client.get(B + 'workspace/').data
        self.assertEqual(d['data'], {'rules': [{'id': 'R1'}]})  # unknown keys dropped
        stale = self.client.put(B + 'workspace/', {'rev': 0, 'data': {}}, format='json')
        self.assertEqual(stale.status_code, 409)

    def test_purge_removes_only_old_events(self):
        old = SecurityEvent.objects.create(event_type='not_found', severity='info')
        SecurityEvent.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=100))
        SecurityEvent.objects.create(event_type='not_found', severity='info')
        r = self.client.post(B + 'purge/', {'days': 90}, format='json')
        self.assertEqual(r.data['deleted'], 1)
        self.assertEqual(SecurityEvent.objects.count(), 1)
        self.assertEqual(self.client.post(B + 'purge/', {'days': 0}, format='json').status_code, 400)
