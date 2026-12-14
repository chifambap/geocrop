"""Geometry validation and safe repair for collected field boundaries.

Nothing checked the geometry of a drawn polygon before this, so a shape whose
edges cross itself saved and synced happily — and reported an area of zero,
because area is undefined for a self-intersecting ring. A field recorded that
way is silently wrong in every export and every area total.

The guiding rule here is that a correction may never change what was measured.
Repairs that have exactly one possible outcome are applied; anything that would
alter the recorded extent is refused and sent back to be redrawn.

Why not just repair everything:

  buffer(0)     on a bow-tie returns ONE lobe and discards the other — half the
                field, silently. Never used.
  make_valid()  returns both lobes, but as a MultiPolygon, which the model's
                PolygonField cannot store, and which is anyway not what the
                collector meant to draw.

So make_valid() is used only as a test: if it resolves to a single polygon the
shape had a recoverable defect (a spike, a repeated vertex, a hairline touch)
and the repair is kept. If it splits into pieces, the drawing is genuinely
ambiguous and only the person standing in the field can resolve it.
"""
import json

from django.contrib.gis.geos import GEOSGeometry

# Equal-area projection, so the size test is not distorted by latitude.
EQUAL_AREA_SRID = 6933

# Below this a "field" is a mis-tap or a double-click, not a boundary.
MIN_POLYGON_AREA_M2 = 1.0


class GeometryError(ValueError):
    """Raised when a geometry cannot be accepted or safely repaired."""


def _iter_coords(node):
    """Yield every [x, y] pair in a GeoJSON coordinates structure."""
    if not isinstance(node, (list, tuple)):
        return
    if node and isinstance(node[0], (int, float)):
        yield node
        return
    for child in node:
        yield from _iter_coords(child)


def _check_bounds(geojson):
    """Reject coordinates outside the valid lon/lat range.

    Catches malformed feeds and obviously corrupt values (a latitude of 95).

    NOTE: this does NOT catch transposed lat/lon for Zimbabwe. Swapping
    (31.0, -17.8) gives (-17.8, 31.0), and both numbers are still inside the
    valid global range — it simply plots off West Africa instead. Detecting
    that needs a geographic extent check against the survey area, which is a
    policy decision rather than a correctness one, so it is not done here.
    """
    for pair in _iter_coords(geojson.get('coordinates')):
        if len(pair) < 2:
            raise GeometryError('A coordinate is missing a value.')
        lon, lat = pair[0], pair[1]
        if not all(isinstance(v, (int, float)) for v in (lon, lat)):
            raise GeometryError('Coordinates must be numbers.')
        if not -180 <= lon <= 180 or not -90 <= lat <= 90:
            raise GeometryError(
                f'Coordinate ({lon}, {lat}) is outside the valid range. '
                'Longitude must be -180..180 and latitude -90..90 — this usually '
                'means latitude and longitude are the wrong way round.')


def _drop_repeated_points(ring):
    """Remove consecutive duplicate vertices, keeping the ring closed.

    A lossless correction: repeated points carry no shape information and are a
    common artefact of a double tap while drawing.
    """
    out = [ring[0]]
    for pt in ring[1:]:
        if pt != out[-1]:
            out.append(pt)
    if out[0] != out[-1]:
        out.append(out[0])
    return out


def _area_m2(geom):
    projected = geom.clone()
    projected.transform(EQUAL_AREA_SRID)
    return projected.area


def clean_geometry(geojson):
    """Validate and, where unambiguous, repair a GeoJSON geometry.

    Returns (geojson, corrections) where `corrections` lists what was changed,
    so a caller can tell the collector their drawing was adjusted.
    Raises GeometryError with a message meant to be shown to the person who
    drew it.
    """
    if not isinstance(geojson, dict) or 'type' not in geojson:
        raise GeometryError('Not a GeoJSON geometry.')

    geom_type = geojson.get('type')
    if geom_type not in ('Point', 'Polygon'):
        raise GeometryError('Only Point or Polygon geometries are supported.')

    _check_bounds(geojson)
    corrections = []

    if geom_type == 'Point':
        return geojson, corrections

    # ── Polygon ──────────────────────────────────────────────────────────────
    rings = geojson.get('coordinates') or []
    if not rings or not rings[0]:
        raise GeometryError('The polygon has no boundary.')

    cleaned_rings = []
    for ring in rings:
        if len(ring) < 3:
            raise GeometryError('A polygon needs at least three corners.')
        deduped = _drop_repeated_points([list(p) for p in ring])
        if len(deduped) != len(ring):
            corrections.append('removed repeated points')
        if len(deduped) < 4:   # 3 distinct corners + closing point
            raise GeometryError(
                'The shape collapses to a line — it needs at least three '
                'corners that are not on top of each other.')
        cleaned_rings.append(deduped)

    candidate = {'type': 'Polygon', 'coordinates': cleaned_rings}

    try:
        geom = GEOSGeometry(json.dumps(candidate), srid=4326)
    except Exception as exc:                      # malformed beyond parsing
        raise GeometryError(f'The shape could not be read: {exc}') from exc

    if not geom.valid:
        reason = geom.valid_reason
        repaired = geom.make_valid()

        if repaired.geom_type != 'Polygon' or not repaired.valid:
            # Splitting into pieces means the crossing was not incidental; any
            # automatic choice here would change the recorded field.
            raise GeometryError(
                f'The boundary crosses itself ({reason}). Please redraw it '
                'without crossing lines — correcting it automatically would '
                'change the size of the field.')

        geom = repaired
        corrections.append(f'repaired self-touching boundary ({reason})')

    area = _area_m2(geom)
    if area < MIN_POLYGON_AREA_M2:
        raise GeometryError(
            f'The polygon encloses almost no area ({area:.2f} m²). '
            'Please redraw the field boundary.')

    return json_from(geom), corrections


def json_from(geom):
    """GeoJSON dict for a GEOS geometry."""
    return json.loads(geom.geojson)
