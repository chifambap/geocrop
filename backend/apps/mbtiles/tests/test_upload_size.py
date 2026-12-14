"""Proof that MBTiles and route-overlay uploads are NOT size-limited.

DATA_UPLOAD_MAX_MEMORY_SIZE is now a finite value so an unbounded JSON sync
body cannot exhaust a worker. Django excludes multipart FILE data from that
check, so basemap and overlay uploads must stay unlimited — these tests pin
that down by uploading a file many times larger than the configured cap.

If someone later adds a byte check to an upload view, or swaps the cap for one
that does cover file data, these fail.
"""
import json
import os
import resource
import sqlite3
import subprocess
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()

# Deliberately smaller than the payloads below.
TINY_BODY_CAP = 1 * 1024 * 1024          # 1 MB
UPLOAD_SIZE   = 4 * 1024 * 1024          # 4 MB


def build_mbtiles(payload_bytes):
    """A real SQLite MBTiles whose size is dominated by one large tile blob."""
    fd, path = tempfile.mkstemp(suffix='.mbtiles')
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE metadata (name TEXT, value TEXT)')
    conn.execute('CREATE TABLE tiles (zoom_level INT, tile_column INT, '
                 'tile_row INT, tile_data BLOB)')
    conn.executemany('INSERT INTO metadata VALUES (?, ?)', [
        ('name', 'test'), ('minzoom', '3'), ('maxzoom', '9'),
        ('bounds', '25.0,-22.0,33.0,-15.0'), ('center', '29.0,-19.0,6'),
    ])
    conn.execute('INSERT INTO tiles VALUES (?, ?, ?, ?)',
                 (3, 1, 1, b'\x00' * payload_bytes))
    conn.commit()
    conn.close()

    with open(path, 'rb') as fh:
        blob = fh.read()
    os.unlink(path)
    return blob


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), DATA_UPLOAD_MAX_MEMORY_SIZE=TINY_BODY_CAP)
class UploadsAreNotSizeLimitedTests(APITestCase):

    def setUp(self):
        self.admin = User.objects.create_user(
            username='mapadmin', password='pw-admin-123', role='admin')
        self.client.force_authenticate(user=self.admin)

    def test_mbtiles_upload_far_exceeding_the_body_cap_succeeds(self):
        blob = build_mbtiles(UPLOAD_SIZE)
        self.assertGreater(len(blob), TINY_BODY_CAP,
                           'test payload must exceed the cap to be meaningful')

        res = self.client.post('/api/mbtiles/', {
            'name': 'Big Basemap',
            'file': SimpleUploadedFile('big.mbtiles', blob,
                                       content_type='application/x-sqlite3'),
        }, format='multipart')

        self.assertEqual(res.status_code, status.HTTP_201_CREATED,
                         f'large basemap upload was rejected: {res.data}')
        self.assertEqual(res.data['file_size'], len(blob))
        # Metadata still parsed off the uploaded file.
        self.assertEqual(res.data['min_zoom'], 3)
        self.assertEqual(res.data['max_zoom'], 9)

    def test_overlay_upload_far_exceeding_the_body_cap_succeeds(self):
        # A GeoJSON padded past the cap with real features.
        features = [{
            'type': 'Feature',
            'geometry': {'type': 'Point', 'coordinates': [31.0, -17.8]},
            'properties': {'note': 'x' * 200, 'i': i},
        } for i in range(6000)]
        blob = json.dumps({'type': 'FeatureCollection', 'features': features}).encode()
        self.assertGreater(len(blob), TINY_BODY_CAP,
                           'test payload must exceed the cap to be meaningful')

        res = self.client.post('/api/overlays/', {
            'name': 'Big Route Overlay',
            'file': SimpleUploadedFile('routes.geojson', blob,
                                       content_type='application/geo+json'),
        }, format='multipart')

        self.assertEqual(res.status_code, status.HTTP_201_CREATED,
                         f'large overlay upload was rejected: {res.data}')
        self.assertEqual(res.data['feature_count'], 6000)

    def test_gpkg_overlay_metadata_does_not_scale_with_vertex_count(self):
        """Guards the fix for large-overlay uploads hanging.

        Metadata used to come from parsing the converted GeoJSON and collecting
        every vertex into a Python list, so cost grew with geometry size — a
        100 MB GPKG needed ~1.4 GB of RAM and stalled the worker. It now comes
        from GDAL. This overlay has few features but very dense geometry, which
        is exactly the shape that broke the old path.
        """
        # A GPKG with 200 features x 500 vertices = 100k coordinate pairs.
        fd, path = tempfile.mkstemp(suffix='.geojson')
        os.close(fd)
        features = [{
            'type': 'Feature',
            'geometry': {'type': 'LineString',
                         'coordinates': [[25.0 + j * 0.001, -20.0 + j * 0.001]
                                         for j in range(500)]},
            'properties': {'road': i},
        } for i in range(200)]
        with open(path, 'w') as fh:
            json.dump({'type': 'FeatureCollection', 'features': features}, fh)

        gpkg = path.replace('.geojson', '.gpkg')
        subprocess.run(['ogr2ogr', '-f', 'GPKG', gpkg, path], check=True)
        with open(gpkg, 'rb') as fh:
            blob = fh.read()
        os.unlink(path)
        os.unlink(gpkg)

        before_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        res = self.client.post('/api/overlays/', {
            'name': 'Dense Routes',
            'file': SimpleUploadedFile('dense.gpkg', blob,
                                       content_type='application/geopackage+sqlite3'),
        }, format='multipart')
        growth_mb = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before_kb) / 1024

        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        self.assertEqual(res.data['feature_count'], 200)
        self.assertTrue(res.data['bounds'], 'bounds should be populated from GDAL')
        # The old vertex-accumulating path grew memory in step with the geometry.
        self.assertLess(growth_mb, 150,
                        f'upload grew RSS by {growth_mb:.0f} MB — metadata is '
                        f'scaling with vertex count again')

    @override_settings(SYNC_PUSH_MAX_ENTRIES=100)
    def test_oversized_json_batch_is_still_refused(self):
        """The counterpart to the uploads above.

        Note DATA_UPLOAD_MAX_MEMORY_SIZE does NOT bound this endpoint — DRF
        reads the WSGI stream directly instead of via request.body, so Django's
        check never runs. Byte-level enforcement is nginx's client_max_body_size
        on the push location; this asserts the app-level entry-count guard,
        which is what a Django test can actually observe.
        """
        payload = {'entries': [{'notes': 'y' * 64} for _ in range(500)]}
        res = self.client.post('/api/sync/push/', payload, format='json')

        self.assertEqual(res.status_code, status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                         'oversized batch should be refused before any DB write')
