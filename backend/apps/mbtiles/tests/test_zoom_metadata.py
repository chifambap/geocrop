"""Zoom range reported for an MBTiles file must match what it actually holds.

The client uses max_zoom as Leaflet's maxNativeZoom. If it is reported higher
than the file goes, Leaflet requests tiles that were never stored and the
basemap turns blank the moment a collector zooms past the real maximum —
instead of holding the last real tile scaled up.
"""
import os
import sqlite3
import tempfile

from django.test import SimpleTestCase

from apps.mbtiles.views import extract_mbtiles_metadata


def build_mbtiles(zooms, metadata=None):
    """An MBTiles containing tiles at `zooms`, with optional metadata rows."""
    fd, path = tempfile.mkstemp(suffix='.mbtiles')
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE tiles (zoom_level INT, tile_column INT, '
                 'tile_row INT, tile_data BLOB)')
    conn.execute('CREATE UNIQUE INDEX tile_index ON tiles '
                 '(zoom_level, tile_column, tile_row)')
    if metadata is not None:
        conn.execute('CREATE TABLE metadata (name TEXT, value TEXT)')
        conn.executemany('INSERT INTO metadata VALUES (?, ?)', list(metadata.items()))
    for z in zooms:
        conn.execute('INSERT INTO tiles VALUES (?, ?, ?, ?)', (z, 1, 1, b'\x00'))
    conn.commit()
    conn.close()
    return path


class MBTilesZoomMetadataTests(SimpleTestCase):

    def _meta(self, *args, **kwargs):
        path = build_mbtiles(*args, **kwargs)
        try:
            return extract_mbtiles_metadata(path)
        finally:
            os.unlink(path)

    def test_metadata_zooms_are_used_when_present(self):
        meta = self._meta([10, 11, 12], {'minzoom': '10', 'maxzoom': '12', 'name': 'x'})
        self.assertEqual(int(meta['minzoom']), 10)
        self.assertEqual(int(meta['maxzoom']), 12)

    def test_missing_zooms_are_derived_from_the_tiles(self):
        """The case that broke the map: no zoom metadata at all."""
        meta = self._meta([8, 9, 10, 11], {'name': 'no-zooms'})
        self.assertEqual(int(meta['minzoom']), 8)
        self.assertEqual(int(meta['maxzoom']), 11,
                         'max zoom must come from the tiles, not default to 18')

    def test_no_metadata_table_at_all(self):
        meta = self._meta([5, 6, 7], metadata=None)
        self.assertEqual(int(meta['minzoom']), 5)
        self.assertEqual(int(meta['maxzoom']), 7)

    def test_malformed_zoom_values_fall_back_to_the_tiles(self):
        meta = self._meta([13, 14], {'minzoom': '', 'maxzoom': 'null'})
        self.assertEqual(int(meta['minzoom']), 13)
        self.assertEqual(int(meta['maxzoom']), 14)

    def test_out_of_range_zoom_is_rejected(self):
        meta = self._meta([12, 13], {'minzoom': '0', 'maxzoom': '99'})
        self.assertEqual(int(meta['maxzoom']), 13, 'nonsensical max zoom should be re-derived')

    def test_single_zoom_level_file(self):
        meta = self._meta([16], {'name': 'single'})
        self.assertEqual(int(meta['minzoom']), 16)
        self.assertEqual(int(meta['maxzoom']), 16)

    def test_unreadable_file_does_not_raise(self):
        fd, path = tempfile.mkstemp(suffix='.mbtiles')
        os.close(fd)
        with open(path, 'wb') as fh:
            fh.write(b'not a database')
        try:
            self.assertEqual(extract_mbtiles_metadata(path), {})
        finally:
            os.unlink(path)
