from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from rest_framework.test import APITestCase

from apps.fields.models import FieldEntry, ValidationRecord

User = get_user_model()
URL = '/api/fields/geojson/'


def feature_ids(res):
    import json
    body = json.loads(b''.join(res.streaming_content))
    return {f['properties']['id'] for f in body['features']}, body


class GeoJSONStatusFilterTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user('adm', password='pw-adm-123456', role='admin')
        cls.col = User.objects.create_user('col', password='pw-col-123456', role='collector')
        mk = lambda **k: FieldEntry.objects.create(crop_type='maize', collected_by=cls.col,
                                                  geom_point=Point(31.0, -17.8), **k)
        cls.a, cls.b, cls.c = mk(), mk(), mk()
        ValidationRecord.objects.create(field=cls.a, validated_by=cls.admin, status='correct', confidence=5, note='ok')
        ValidationRecord.objects.create(field=cls.b, validated_by=cls.admin, status='incorrect', confidence=2)

    def get(self, user, **params):
        self.client.force_authenticate(user)
        return self.client.get(URL, params)

    def test_no_filter_returns_everything(self):
        ids, _ = feature_ids(self.get(self.admin))
        self.assertEqual(ids, {self.a.pk, self.b.pk, self.c.pk})

    def test_validated_and_unvalidated_partition_the_records(self):
        v, _ = feature_ids(self.get(self.admin, status='validated'))
        u, _ = feature_ids(self.get(self.admin, status='unvalidated'))
        self.assertEqual(v, {self.a.pk, self.b.pk})
        self.assertEqual(u, {self.c.pk})
        self.assertFalse(v & u)

    def test_specific_verdict_filter(self):
        ids, _ = feature_ids(self.get(self.admin, status='incorrect'))
        self.assertEqual(ids, {self.b.pk})

    def test_unknown_status_is_a_400(self):
        self.assertEqual(self.get(self.admin, status='bogus').status_code, 400)

    def test_validation_block_names_the_validator_and_time(self):
        _, body = feature_ids(self.get(self.admin, status='correct'))
        v = body['features'][0]['properties']['validation']
        self.assertEqual((v['status'], v['confidence'], v['note'], v['validated_by']), ('correct', 5, 'ok', 'adm'))
        self.assertTrue(v['validated_at'])

    def test_collector_filter_is_still_scoped_to_their_own_records(self):
        other = User.objects.create_user('col2', password='pw-col-123456', role='collector')
        FieldEntry.objects.create(crop_type='maize', collected_by=other, geom_point=Point(31.1, -17.9))
        ids, _ = feature_ids(self.get(self.col, status='unvalidated'))
        self.assertEqual(ids, {self.c.pk})

    def test_collector_cannot_post_a_validation(self):
        self.client.force_authenticate(self.col)
        r = self.client.post(f'/api/fields/{self.c.pk}/validate/', {'status': 'correct', 'confidence': 5}, format='json')
        self.assertEqual(r.status_code, 403)
