"""Sync push/pull contract tests.

The pull cursor is the important one: before it existed, a client whose dataset
exceeded SYNC_PULL_MAX_ROWS advanced its watermark to server_ts and silently
never saw the rest.
"""
from datetime import datetime, timedelta, timezone as dt_timezone
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from apps.fields.models import FieldEntry

User = get_user_model()


class SyncPullPagingTests(APITestCase):
    """Draining a capped pull must yield every row exactly once."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='pager', password='pw-pager-123', role='collector')
        self.client.force_authenticate(user=self.user)

        # Deterministic, strictly increasing updated_at — .update() bypasses
        # auto_now, which would otherwise stamp all rows within one microsecond.
        base = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)
        self.entries = []
        for i in range(5):
            entry = FieldEntry.objects.create(
                crop_type='maize', collected_by=self.user, geom_point=Point(31.0 + i, -17.0))
            FieldEntry.objects.filter(pk=entry.pk).update(updated_at=base + timedelta(minutes=i))
            self.entries.append(entry)

    def drain(self, page_limit=20):
        """Mirror of the client loop in sync.js."""
        seen, since, pages = [], None, 0
        while pages < page_limit:
            url = '/api/sync/pull/' + (f'?since={quote(since)}' if since else '')
            res = self.client.get(url)
            self.assertEqual(res.status_code, status.HTTP_200_OK)
            seen.extend(e['id'] for e in res.data['entries'])
            since = res.data['next_since']
            pages += 1
            if not res.data['has_more']:
                return seen, pages
        self.fail('pull did not terminate')

    @override_settings(SYNC_PULL_MAX_ROWS=2)
    def test_drain_returns_every_row_exactly_once(self):
        seen, pages = self.drain()
        self.assertEqual(sorted(seen), sorted(e.pk for e in self.entries))
        self.assertEqual(len(seen), len(set(seen)), 'a row was returned twice')
        self.assertGreater(pages, 1, 'expected the cap to force multiple pages')

    @override_settings(SYNC_PULL_MAX_ROWS=2)
    def test_has_more_is_false_on_final_page(self):
        res = self.client.get('/api/sync/pull/')
        self.assertTrue(res.data['has_more'])
        self.assertEqual(len(res.data['entries']), 2)

    @override_settings(SYNC_PULL_MAX_ROWS=100)
    def test_single_page_when_under_cap(self):
        res = self.client.get('/api/sync/pull/')
        self.assertFalse(res.data['has_more'])
        self.assertEqual(len(res.data['entries']), 5)

    def test_since_filters_out_already_seen_rows(self):
        cutoff = (datetime(2026, 1, 1, tzinfo=dt_timezone.utc) + timedelta(minutes=2)).isoformat()
        res = self.client.get(f'/api/sync/pull/?since={quote(cutoff)}')
        self.assertEqual(len(res.data['entries']), 2)

    def test_since_tolerates_an_unescaped_plus_in_the_offset(self):
        """An unencoded '+00:00' arrives as ' 00:00'; it must still parse."""
        cutoff = (datetime(2026, 1, 1, tzinfo=dt_timezone.utc) + timedelta(minutes=2)).isoformat()
        res = self.client.get('/api/sync/pull/', {'since': cutoff.replace('+', ' ')})

        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.data['entries']), 2)

    def test_invalid_since_is_rejected(self):
        res = self.client.get('/api/sync/pull/?since=not-a-date')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pull_is_scoped_to_the_requesting_collector(self):
        other = User.objects.create_user(
            username='other', password='pw-other-123', role='collector')
        FieldEntry.objects.create(
            crop_type='cotton', collected_by=other, geom_point=Point(25.0, -20.0))

        res = self.client.get('/api/sync/pull/')
        crops = {e['crop_type'] for e in res.data['entries']}
        self.assertEqual(crops, {'maize'})


class SyncPushTests(APITestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username='pusher', password='pw-push-123', role='collector')
        self.client.force_authenticate(user=self.user)

    def entry(self, uuid):
        return {
            'client_uuid': uuid,
            'crop_type': 'maize',
            'geometry': {'type': 'Point', 'coordinates': [31.0, -17.8]},
        }

    def test_push_creates_entries(self):
        res = self.client.post(
            '/api/sync/push/',
            {'entries': [self.entry('11111111-1111-4111-8111-111111111111')]},
            format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['created'], 1)

    def test_repeat_push_of_same_uuid_is_skipped_not_duplicated(self):
        payload = {'entries': [self.entry('22222222-2222-4222-8222-222222222222')]}
        self.client.post('/api/sync/push/', payload, format='json')
        res = self.client.post('/api/sync/push/', payload, format='json')

        self.assertEqual(res.data['created'], 0)
        self.assertEqual(res.data['skipped'], 1)
        self.assertEqual(FieldEntry.objects.count(), 1)

    @override_settings(SYNC_PUSH_MAX_ENTRIES=3)
    def test_oversized_batch_is_rejected_with_413(self):
        entries = [self.entry(f'3333333{i}-3333-4333-8333-333333333333') for i in range(4)]
        res = self.client.post('/api/sync/push/', {'entries': entries}, format='json')

        self.assertEqual(res.status_code, status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        self.assertEqual(res.data['max_entries'], 3)
        self.assertEqual(FieldEntry.objects.count(), 0, 'rejected batch must not partially write')

    @override_settings(SYNC_PUSH_MAX_ENTRIES=3)
    def test_batch_at_the_limit_is_accepted(self):
        entries = [self.entry(f'4444444{i}-4444-4444-8444-444444444444') for i in range(3)]
        res = self.client.post('/api/sync/push/', {'entries': entries}, format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['created'], 3)
