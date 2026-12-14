"""Bad polygons must not be storable, and safe fixes must not change the field.

Before this, a self-intersecting boundary saved and synced without complaint and
reported an area of zero — wrong in every export and every area total.
"""
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.fields.geometry import GeometryError, clean_geometry

User = get_user_model()

SQUARE = {'type': 'Polygon', 'coordinates': [[
    [31.000, -17.800], [31.001, -17.800], [31.001, -17.799], [31.000, -17.799], [31.000, -17.800]]]}
BOWTIE = {'type': 'Polygon', 'coordinates': [[
    [31.000, -17.800], [31.001, -17.799], [31.001, -17.800], [31.000, -17.799], [31.000, -17.800]]]}


class CleanGeometryTests(APITestCase):

    def test_valid_square_passes_untouched(self):
        cleaned, corrections = clean_geometry(SQUARE)
        self.assertEqual(cleaned['type'], 'Polygon')
        self.assertEqual(corrections, [])

    def test_point_passes(self):
        cleaned, _ = clean_geometry({'type': 'Point', 'coordinates': [31.0, -17.8]})
        self.assertEqual(cleaned['type'], 'Point')

    def test_bowtie_is_rejected_not_silently_halved(self):
        """buffer(0) would keep one lobe and drop the other. Refuse instead."""
        with self.assertRaises(GeometryError) as ctx:
            clean_geometry(BOWTIE)
        self.assertIn('crosses itself', str(ctx.exception))

    def test_repeated_points_are_removed_losslessly(self):
        doubled = {'type': 'Polygon', 'coordinates': [[
            [31.000, -17.800], [31.000, -17.800], [31.001, -17.800],
            [31.001, -17.799], [31.000, -17.799], [31.000, -17.800]]]}
        cleaned, corrections = clean_geometry(doubled)
        self.assertIn('removed repeated points', corrections)
        # Same shape, one fewer vertex.
        self.assertEqual(len(cleaned['coordinates'][0]), 5)

    def test_collapsed_to_a_line_is_rejected(self):
        with self.assertRaises(GeometryError):
            clean_geometry({'type': 'Polygon', 'coordinates': [[
                [31.0, -17.8], [31.1, -17.8], [31.0, -17.8], [31.0, -17.8]]]})

    def test_too_few_corners_is_rejected(self):
        with self.assertRaises(GeometryError) as ctx:
            clean_geometry({'type': 'Polygon', 'coordinates': [[[31.0, -17.8], [31.1, -17.8]]]})
        self.assertIn('three corners', str(ctx.exception))

    def test_near_zero_area_is_rejected(self):
        tiny = {'type': 'Polygon', 'coordinates': [[
            [31.0000000, -17.8000000], [31.0000001, -17.8000000],
            [31.0000001, -17.8000001], [31.0000000, -17.8000000]]]}
        with self.assertRaises(GeometryError) as ctx:
            clean_geometry(tiny)
        self.assertIn('almost no area', str(ctx.exception))

    def test_out_of_range_coordinates_are_rejected(self):
        """Catches corrupt values, e.g. a latitude of 95 from a malformed feed."""
        bad = {'type': 'Polygon', 'coordinates': [[
            [31.000, -17.800], [31.001, 95.0], [31.001, -17.799], [31.000, -17.800]]]}
        with self.assertRaises(GeometryError) as ctx:
            clean_geometry(bad)
        self.assertIn('outside the valid range', str(ctx.exception))

    def test_transposed_zimbabwe_coordinates_are_NOT_caught(self):
        """Documents a real limitation rather than hiding it.

        Swapping (31.0, -17.8) yields (-17.8, 31.0) — both still inside the
        valid global range, so it is accepted. Catching this needs an extent
        check against the survey area, which is a policy choice.
        """
        swapped = {'type': 'Polygon', 'coordinates': [[
            [-17.800, 31.000], [-17.800, 31.001], [-17.799, 31.001], [-17.800, 31.000]]]}
        cleaned, _ = clean_geometry(swapped)      # no exception
        self.assertEqual(cleaned['type'], 'Polygon')

    def test_unsupported_type_is_rejected(self):
        with self.assertRaises(GeometryError):
            clean_geometry({'type': 'LineString', 'coordinates': [[31.0, -17.8], [31.1, -17.8]]})


class GeometryApiTests(APITestCase):
    """The same rules apply on both write paths."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='drawer', password='pw-draw-123', role='collector')
        self.client.force_authenticate(user=self.user)

    def payload(self, geometry):
        return {'crop_type': 'maize', 'geometry': geometry}

    def test_api_accepts_a_valid_polygon(self):
        res = self.client.post('/api/fields/', self.payload(SQUARE), format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)

    def test_api_rejects_a_bowtie(self):
        res = self.client.post('/api/fields/', self.payload(BOWTIE), format='json')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('geometry', res.data)

    def test_sync_push_rejects_a_bowtie_per_entry(self):
        """A bad shape fails its own entry without failing the whole batch."""
        res = self.client.post('/api/sync/push/', {'entries': [
            {'client_uuid': '11111111-1111-4111-8111-111111111111', **self.payload(SQUARE)},
            {'client_uuid': '22222222-2222-4222-8222-222222222222', **self.payload(BOWTIE)},
        ]}, format='json')
        # 207 Multi-Status: the good entry saved, the bad one is reported back.
        self.assertEqual(res.status_code, 207)
        self.assertEqual(res.data['created'], 1)
        self.assertEqual(len(res.data['errors']), 1)
        self.assertEqual(res.data['errors'][0]['index'], 1)
