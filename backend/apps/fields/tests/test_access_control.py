"""Access-control regression tests for the FieldEntry read paths.

Every one of these guards a rule that was previously missing or applied
inconsistently: a collector must never read, export, or write to another
collector's entries, and a viewer must not reach the collector endpoints at all.
"""
import json
import tempfile

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.fields.models import FieldEntry, Survey

User = get_user_model()

# Smallest valid PNG — ImageField runs it through Pillow.
ONE_PIXEL_PNG = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01'
    b'\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
)


class FieldAccessControlTests(APITestCase):
    """Two collectors, one validator, one viewer — nobody sees across the line."""

    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(
            username='alice', password='pw-alice-123', role='collector')
        cls.bob = User.objects.create_user(
            username='bob', password='pw-bob-123', role='collector')
        cls.validator = User.objects.create_user(
            username='val', password='pw-val-123', role='validator')
        cls.viewer = User.objects.create_user(
            username='viewer', password='pw-view-123', role='viewer')

        # Both collectors' entries share a survey, so ownership is the only
        # thing that can keep one out of the other's export.
        cls.survey = Survey.objects.create(name='shared2026', created_by=cls.alice)

        cls.alice_entry = FieldEntry.objects.create(
            crop_type='maize', collected_by=cls.alice, survey=cls.survey,
            geom_point=Point(31.0, -17.8))
        cls.bob_entry = FieldEntry.objects.create(
            crop_type='tobacco', collected_by=cls.bob, survey=cls.survey,
            geom_point=Point(31.1, -17.9))

    def bearer(self, user):
        """Real JWT — the export view authenticates by header, not force_authenticate."""
        token = str(RefreshToken.for_user(user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    # ── Export ───────────────────────────────────────────────────────────────

    def test_export_returns_only_own_entries_for_collector(self):
        self.bearer(self.alice)
        res = self.client.get(f'/api/fields/export/?export_format=geojson&survey={self.survey.pk}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        crops = {f['properties']['crop_type'] for f in json.loads(res.content)['features']}
        self.assertEqual(crops, {'maize'}, 'collector export leaked another user\'s entries')

    def test_export_returns_all_entries_for_validator(self):
        self.bearer(self.validator)
        res = self.client.get(f'/api/fields/export/?export_format=geojson&survey={self.survey.pk}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        crops = {f['properties']['crop_type'] for f in json.loads(res.content)['features']}
        self.assertEqual(crops, {'maize', 'tobacco'})

    def test_export_scoping_also_applies_to_token_query_param(self):
        """The ?token= path bypasses DRF auth, so it needs the same scoping."""
        token = str(RefreshToken.for_user(self.alice).access_token)
        res = self.client.get(
            f'/api/fields/export/?export_format=geojson&survey={self.survey.pk}&token={token}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        crops = {f['properties']['crop_type'] for f in json.loads(res.content)['features']}
        self.assertEqual(crops, {'maize'})

    def test_export_forbidden_for_viewer_role(self):
        self.bearer(self.viewer)
        res = self.client.get('/api/fields/export/?export_format=geojson')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_export_requires_authentication(self):
        res = self.client.get('/api/fields/export/?export_format=geojson')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    # ── GeoJSON / stats / list ───────────────────────────────────────────────

    def _geojson_body(self, res):
        return json.loads(b''.join(res.streaming_content).decode())

    def test_geojson_scoped_to_collector(self):
        self.client.force_authenticate(user=self.alice)
        res = self.client.get('/api/fields/geojson/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        body = self._geojson_body(res)
        self.assertEqual(body['total_count'], 1)
        self.assertEqual([f['properties']['crop_type'] for f in body['features']], ['maize'])

    def test_geojson_includes_geometry_and_photo_count(self):
        """Geometry now comes from PostGIS and photo_count from an aggregate."""
        self.client.force_authenticate(user=self.validator)
        res = self.client.get('/api/fields/geojson/')

        body = self._geojson_body(res)
        self.assertEqual(len(body['features']), 2)
        for feature in body['features']:
            self.assertEqual(feature['geometry']['type'], 'Point')
            self.assertEqual(feature['properties']['photo_count'], 0)
            self.assertFalse(body['truncated'])

    def test_geojson_bbox_filters_to_viewport(self):
        self.client.force_authenticate(user=self.validator)
        res = self.client.get('/api/fields/geojson/?bbox=30.9,-17.85,31.05,-17.75')

        body = self._geojson_body(res)
        self.assertEqual([f['properties']['crop_type'] for f in body['features']], ['maize'])

    def test_geojson_rejects_malformed_bbox(self):
        self.client.force_authenticate(user=self.validator)
        res = self.client.get('/api/fields/geojson/?bbox=not-a-bbox')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_stats_scoped_to_collector(self):
        self.client.force_authenticate(user=self.bob)
        res = self.client.get('/api/fields/stats/')
        self.assertEqual(res.data['total'], 1)

    def test_detail_of_another_users_entry_is_404(self):
        self.client.force_authenticate(user=self.alice)
        res = self.client.get(f'/api/fields/{self.bob_entry.pk}/')
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    # ── Photo upload ─────────────────────────────────────────────────────────

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_cannot_attach_photo_to_another_users_entry(self):
        self.client.force_authenticate(user=self.alice)
        res = self.client.post(
            f'/api/fields/{self.bob_entry.pk}/photos/',
            {'images': SimpleUploadedFile('x.png', ONE_PIXEL_PNG, content_type='image/png')},
            format='multipart',
        )
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.bob_entry.photos.count(), 0)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_can_attach_photo_to_own_entry(self):
        self.client.force_authenticate(user=self.alice)
        res = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': SimpleUploadedFile('x.png', ONE_PIXEL_PNG, content_type='image/png')},
            format='multipart',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.alice_entry.photos.count(), 1)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_validator_may_attach_photo_to_any_entry(self):
        self.client.force_authenticate(user=self.validator)
        res = self.client.post(
            f'/api/fields/{self.bob_entry.pk}/photos/',
            {'images': SimpleUploadedFile('x.png', ONE_PIXEL_PNG, content_type='image/png')},
            format='multipart',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_photo_download_requires_authentication(self):
        self.client.force_authenticate(user=self.alice)
        upload = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': SimpleUploadedFile('x.png', ONE_PIXEL_PNG, content_type='image/png')},
            format='multipart',
        )
        photo_id = upload.data[0]['id']
        self.client.force_authenticate(user=None)  # authenticate_header_or_query reads the
        self.client.credentials()                  # request directly, not request.user —
        res = self.client.get(f'/api/fields/photos/{photo_id}/download/')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_photo_download_uses_x_accel_redirect_not_a_direct_file_response(self):
        """Regression guard: the view must hand off to nginx via
        X-Accel-Redirect rather than reading/streaming the file itself —
        that's what lets the direct /media/field_photos/ path stay blocked
        at nginx without breaking legitimate access."""
        self.client.force_authenticate(user=self.alice)
        upload = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': SimpleUploadedFile('x.png', ONE_PIXEL_PNG, content_type='image/png')},
            format='multipart',
        )
        photo_id = upload.data[0]['id']

        self.bearer(self.alice)
        res = self.client.get(f'/api/fields/photos/{photo_id}/download/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertIn('X-Accel-Redirect', res)
        self.assertTrue(res['X-Accel-Redirect'].startswith('/protected-media/field_photos/'))
        self.assertEqual(res['Content-Type'], 'image/png')

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_cannot_download_another_users_photo(self):
        self.client.force_authenticate(user=self.alice)
        upload = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': SimpleUploadedFile('x.png', ONE_PIXEL_PNG, content_type='image/png')},
            format='multipart',
        )
        photo_id = upload.data[0]['id']

        self.bearer(self.bob)
        res = self.client.get(f'/api/fields/photos/{photo_id}/download/')
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_validator_can_download_any_photo(self):
        self.client.force_authenticate(user=self.alice)
        upload = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': SimpleUploadedFile('x.png', ONE_PIXEL_PNG, content_type='image/png')},
            format='multipart',
        )
        photo_id = upload.data[0]['id']

        self.bearer(self.validator)
        res = self.client.get(f'/api/fields/photos/{photo_id}/download/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_rejects_svg_masquerading_as_a_photo(self):
        """Security regression: .objects.create() skips ImageField's
        Pillow-based validation (only full_clean()/a ModelForm runs it), so
        an SVG carrying a <script> could previously be stored and served
        directly by nginx from /media/ with no auth — a stored-XSS path
        reachable by any collector's own upload. An SVG isn't a raster
        format Pillow decodes, so it must now be rejected outright."""
        malicious_svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg">'
            b'<script>alert(document.cookie)</script></svg>'
        )
        self.client.force_authenticate(user=self.alice)
        res = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': SimpleUploadedFile('evil.svg', malicious_svg, content_type='image/svg+xml')},
            format='multipart',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.alice_entry.photos.count(), 0)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_rejects_file_merely_renamed_to_look_like_a_photo(self):
        """A non-image file named photo.jpg must not pass on extension alone."""
        self.client.force_authenticate(user=self.alice)
        res = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': SimpleUploadedFile(
                'photo.jpg', b'#!/bin/sh\necho not actually a jpeg\n', content_type='image/jpeg')},
            format='multipart',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.alice_entry.photos.count(), 0)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_one_bad_file_in_a_batch_rejects_the_whole_upload(self):
        """Validated up front, before any file is saved — no partial writes."""
        self.client.force_authenticate(user=self.alice)
        res = self.client.post(
            f'/api/fields/{self.alice_entry.pk}/photos/',
            {'images': [
                SimpleUploadedFile('good.png', ONE_PIXEL_PNG, content_type='image/png'),
                SimpleUploadedFile('bad.png', b'not an image', content_type='image/png'),
            ]},
            format='multipart',
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.alice_entry.photos.count(), 0)
