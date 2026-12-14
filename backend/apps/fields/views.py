from rest_framework import generics, permissions, status, filters
from rest_framework.decorators import api_view, permission_classes, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response
from rest_framework.views import APIView
from django_filters.rest_framework import DjangoFilterBackend
from django.contrib.gis.db.models.functions import AsGeoJSON
from django.contrib.gis.geos import Polygon
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.functions import Coalesce
from urllib.parse import quote
from django.http import HttpResponse, FileResponse, StreamingHttpResponse
import json
import os
import re
import unicodedata
import shutil
import tempfile
import subprocess
from PIL import Image, UnidentifiedImageError
import zipfile

from rest_framework import viewsets

from .models import FieldEntry, FieldPhoto, ValidationRecord, Survey
from .serializers import FieldEntrySerializer, ValidationSerializer, FieldPhotoSerializer, SurveySerializer


COLLECTOR_ROLES = ('admin', 'collector', 'validator')
FULL_ACCESS_ROLES = ('admin', 'validator')


class IsCollectorOrAbove(permissions.BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in COLLECTOR_ROLES


class IsValidatorOrAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.role in FULL_ACCESS_ROLES


def export_basename(survey):
    """Filename stem for an export — the survey name, made safe for a header.

    Survey names are free text, so they can carry spaces, punctuation, quotes or
    non-ASCII characters. A quote or newline in Content-Disposition is a header
    injection, and non-latin-1 bytes make Django refuse to send the response at
    all, so the name is reduced to an ASCII slug for `filename=`. The original
    is still offered via RFC 5987 `filename*` for clients that understand it.
    """
    raw = (getattr(survey, 'name', '') or '').strip()
    ascii_form = unicodedata.normalize('NFKD', raw).encode('ascii', 'ignore').decode()
    slug = re.sub(r'[^A-Za-z0-9._-]+', '_', ascii_form).strip('._-')
    return slug or 'geocrop_export', raw


def attachment_headers(basename, original, ext):
    """Content-Disposition offering an ASCII name plus the exact original."""
    disposition = f'attachment; filename="{basename}.{ext}"'
    # Only add filename* when it actually differs, to keep the header tidy.
    if original and original != basename:
        quoted = quote(f'{original}.{ext}', safe='')
        disposition += f"; filename*=UTF-8''{quoted}"
    return {'Content-Disposition': disposition}


def scope_to_user(qs, user):
    """Restrict a FieldEntry queryset to what `user` may see.

    Admins and validators review everyone's work; collectors see only their own.
    Every read path must go through this — an endpoint that filters by survey or
    crop but forgets the owner filter exposes the whole dataset.
    """
    if user.role not in FULL_ACCESS_ROLES:
        return qs.filter(collected_by=user)
    return qs


# ─── Surveys ─────────────────────────────────────────────────────────────────

class SurveyViewSet(viewsets.ModelViewSet):
    serializer_class = SurveySerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = Survey.objects.annotate(entry_count=Count('entries'))
        if self.request.user.role != 'admin':
            qs = qs.filter(is_active=True)
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def create(self, request, *args, **kwargs):
        if request.user.role != 'admin':
            return Response({"detail": "Admin only"}, status=403)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role != 'admin':
            return Response({"detail": "Admin only"}, status=403)
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        if request.user.role != 'admin':
            return Response({"detail": "Admin only"}, status=403)
        survey = self.get_object()
        if survey.entries.exists():
            return Response({"detail": "Cannot delete survey with entries"}, status=400)
        return super().destroy(request, *args, **kwargs)


# ─── Field Entries ────────────────────────────────────────────────────────────

class FieldEntryListCreateView(generics.ListCreateAPIView):
    serializer_class = FieldEntrySerializer
    permission_classes = [IsCollectorOrAbove]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['crop_type', 'season', 'growth_stage', 'irrigation', 'collected_by', 'survey']
    search_fields    = ['crop_type', 'notes']
    ordering_fields  = ['collected_at', 'crop_type']

    def get_queryset(self):
        qs = FieldEntry.objects.select_related('collected_by', 'validation', 'survey') \
                               .prefetch_related('photos')
        return scope_to_user(qs, self.request.user)

    def perform_create(self, serializer):
        serializer.save(collected_by=self.request.user)


class FieldEntryDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = FieldEntrySerializer
    permission_classes = [IsCollectorOrAbove]

    def get_queryset(self):
        qs = FieldEntry.objects.select_related('collected_by', 'validation', 'survey') \
                               .prefetch_related('photos')
        return scope_to_user(qs, self.request.user)


# ─── GeoJSON export ───────────────────────────────────────────────────────────

class FieldsGeoJSONView(APIView):
    """Stream a FeatureCollection for map consumption.

    This is the highest-concurrency read path in the system, so it avoids the
    three things that used to make it expensive per request:
      * geometry is serialised by PostGIS (ST_AsGeoJSON) instead of being loaded
        into a GEOS object and re-encoded in Python;
      * photo counts come from an aggregate rather than prefetching every row;
      * features are streamed, so a worker holds one feature at a time instead
        of the whole FeatureCollection plus its JSON encoding.
    Optional `bbox=minLng,minLat,maxLng,maxLat` limits results to a viewport.
    """
    permission_classes = [IsCollectorOrAbove]

    def get(self, request):
        from django.conf import settings

        qs = scope_to_user(FieldEntry.objects.all(), request.user)

        survey_id = request.query_params.get('survey')
        if survey_id:
            try:
                survey_id = int(survey_id)
            except (ValueError, TypeError):
                return HttpResponse('{"error":"Invalid survey id."}',
                                    content_type='application/json', status=400)
            qs = qs.filter(survey_id=survey_id)

        vstatus = request.query_params.get('status')
        if vstatus:
            # validated / unvalidated, or one specific verdict
            if vstatus == 'unvalidated':
                qs = qs.filter(validation__isnull=True)
            elif vstatus == 'validated':
                qs = qs.filter(validation__isnull=False)
            elif vstatus in ('correct', 'incorrect', 'uncertain'):
                qs = qs.filter(validation__status=vstatus)
            else:
                return HttpResponse(
                    '{"error":"Invalid status. Use validated, unvalidated, correct, incorrect or uncertain."}',
                    content_type='application/json', status=400)

        bbox = request.query_params.get('bbox')
        if bbox:
            try:
                min_lng, min_lat, max_lng, max_lat = (float(v) for v in bbox.split(','))
                envelope = Polygon.from_bbox((min_lng, min_lat, max_lng, max_lat))
                envelope.srid = 4326
            except (ValueError, TypeError):
                return HttpResponse(
                    '{"error":"Invalid bbox. Use minLng,minLat,maxLng,maxLat."}',
                    content_type='application/json', status=400)
            qs = qs.filter(Q(geom_polygon__intersects=envelope) |
                           Q(geom_point__intersects=envelope))

        total_count = qs.count()
        cap = settings.GEOJSON_MAX_FEATURES
        truncated = total_count > cap

        rows = (qs.select_related('collected_by', 'validation', 'validation__validated_by', 'survey')
                  .annotate(
                      photo_count=Count('photos'),
                      geom_json=Coalesce(AsGeoJSON('geom_polygon'),
                                         AsGeoJSON('geom_point')),
                  )
                  .defer('geom_polygon', 'geom_point')[:cap])

        chunk_size = settings.ITERATOR_CHUNK_SIZE

        def stream():
            # total_count/truncated lead so a client can react before the
            # feature array finishes arriving.
            yield ('{"type":"FeatureCollection","total_count":%d,"truncated":%s,"features":['
                   % (total_count, 'true' if truncated else 'false'))
            first = True
            for f in rows.iterator(chunk_size=chunk_size):
                if not f.geom_json:
                    continue
                val = None
                try:
                    v = f.validation
                    val = {'status': v.status, 'confidence': v.confidence, 'note': v.note,
                           'validated_by': v.validated_by.username if v.validated_by else None,
                           'validated_at': v.validated_at.isoformat() if v.validated_at else None}
                except ValidationRecord.DoesNotExist:
                    pass

                props = {
                    'id':           f.pk,
                    'survey':       f.survey.name if f.survey else None,
                    'survey_id':    f.survey_id,
                    'crop_type':    f.crop_type,
                    'sector':       f.sector,
                    'crop_condition': f.crop_condition,
                    'season':       f.season,
                    'growth_stage': f.growth_stage,
                    'irrigation':   f.irrigation,
                    'planting_date':str(f.planting_date) if f.planting_date else None,
                    'harvest_date': str(f.harvest_date)  if f.harvest_date  else None,
                    'notes':        f.notes,
                    'area_ha':      str(f.area_ha) if f.area_ha is not None else None,
                    'seed_used_kg': str(f.seed_used_kg) if f.seed_used_kg is not None else None,
                    'fertiliser_used_kg': str(f.fertiliser_used_kg) if f.fertiliser_used_kg is not None else None,
                    'yield_tonnes': str(f.yield_tonnes) if f.yield_tonnes is not None else None,
                    'prev_yield_tonnes': str(f.prev_yield_tonnes) if f.prev_yield_tonnes is not None else None,
                    'collected_by': f.collected_by.username if f.collected_by else None,
                    'collected_at': f.collected_at.isoformat(),
                    'validation':   val,
                    'photo_count':  f.photo_count,
                }
                # geom_json is already-valid JSON from PostGIS — splice, don't re-encode.
                yield ('' if first else ',') + \
                      '{"type":"Feature","geometry":%s,"properties":%s}' % (
                          f.geom_json, json.dumps(props))
                first = False
            yield ']}'

        return StreamingHttpResponse(stream(), content_type='application/geo+json')


# ─── Photos ───────────────────────────────────────────────────────────────────

ALLOWED_PHOTO_FORMATS = {'JPEG', 'PNG', 'WEBP', 'GIF'}


def _validated_image_format(f):
    """Pillow-decode the upload and return its real format, or None if it
    isn't a raster image Pillow recognises.

    ImageField only runs this check via full_clean()/a ModelForm — a plain
    .objects.create() (what this view used to do) skips it entirely, so a
    file merely named photo.svg or photo.jpg could carry an SVG/HTML payload
    with an embedded <script>. nginx serves /media/ directly with no auth and
    infers Content-Type from the extension, so that payload would execute in
    whichever browser opens the photo URL — a stored-XSS/session-theft path
    reachable by any collector, not just an admin-facing surface.
    """
    try:
        img = Image.open(f)
        fmt = img.format
        img.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    finally:
        f.seek(0)  # Image.open()/verify() consume the stream; storage needs it from the start
    return fmt if fmt in ALLOWED_PHOTO_FORMATS else None


class FieldPhotoUploadView(APIView):
    parser_classes = [MultiPartParser, FormParser]
    permission_classes = [IsCollectorOrAbove]

    def post(self, request, pk):
        # Scoped lookup: a collector may only attach photos to their own entries,
        # otherwise any sequential pk would be a writable target.
        try:
            field = scope_to_user(FieldEntry.objects.all(), request.user).get(pk=pk)
        except FieldEntry.DoesNotExist:
            return Response({'detail': 'Field not found.'}, status=404)

        images = request.FILES.getlist('images')
        if not images:
            return Response({'detail': 'No images provided.'}, status=400)

        for img in images:
            if not _validated_image_format(img):
                return Response(
                    {'detail': f'"{img.name}" is not a valid JPEG/PNG/WEBP/GIF image.'},
                    status=400,
                )

        created = []
        for img in images:
            photo = FieldPhoto.objects.create(
                field=field, image=img,
                caption=request.data.get('caption', '')
            )
            created.append(FieldPhotoSerializer(photo, context={'request': request}).data)

        return Response(created, status=201)


_PHOTO_CONTENT_TYPES = {
    'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png',
    'webp': 'image/webp', 'gif': 'image/gif',
}


class FieldPhotoDownloadView(APIView):
    """Serves a field photo via nginx X-Accel-Redirect after checking auth
    and scope_to_user() ownership.

    nginx blocks the direct /media/field_photos/ path (see nginx config) —
    serving it unauthenticated let anyone who knew or guessed a path read
    any collector's photos regardless of scoping, which mattered even more
    before the upload-side Pillow validation existed (a malicious upload
    would have gone live with no auth in front of it at all). This view is
    the only way to reach a photo's bytes now; nginx's `internal;` on
    /protected-media/ means that path 404s for anyone who tries it directly.
    """
    permission_classes = []

    def get(self, request, pk):
        from apps.accounts.auth import authenticate_header_or_query
        user = authenticate_header_or_query(request)
        if not user:
            return HttpResponse(status=401)

        try:
            photo = FieldPhoto.objects.get(pk=pk)
        except FieldPhoto.DoesNotExist:
            return HttpResponse(status=404)

        owned = scope_to_user(FieldEntry.objects.filter(pk=photo.field_id), user).exists()
        if not owned:
            return HttpResponse(status=404)  # 404, not 403 — don't confirm the id exists

        ext = photo.image.name.rsplit('.', 1)[-1].lower() if '.' in photo.image.name else ''
        response = HttpResponse(content_type=_PHOTO_CONTENT_TYPES.get(ext, 'application/octet-stream'))
        response['X-Accel-Redirect'] = '/protected-media/' + photo.image.name
        return response


# ─── Validation ───────────────────────────────────────────────────────────────

class ValidationCreateView(generics.CreateAPIView):
    serializer_class = ValidationSerializer
    permission_classes = [IsValidatorOrAdmin]

    def create(self, request, *args, **kwargs):
        pk = self.kwargs['pk']
        try:
            field = FieldEntry.objects.get(pk=pk)
        except FieldEntry.DoesNotExist:
            return Response({'detail': 'Field not found.'}, status=404)

        # Upsert — validate before touching the existing record, and do both in
        # one transaction so a bad payload can't leave the entry unvalidated.
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            ValidationRecord.objects.filter(field=field).delete()
            serializer.save(field=field, validated_by=request.user)
        return Response(serializer.data, status=201)


# ─── Stats ────────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def stats_view(request):
    qs = scope_to_user(FieldEntry.objects.all(), request.user)
    survey_id = request.query_params.get('survey')
    if survey_id:
        try:
            survey_id = int(survey_id)
        except (ValueError, TypeError):
            return Response({'error': 'Invalid survey id.'}, status=400)
        qs = qs.filter(survey_id=survey_id)

    by_crop = list(qs.values('crop_type').annotate(count=Count('id')).order_by('-count'))
    validated = qs.filter(validation__isnull=False).count()

    return Response({
        'total':     qs.count(),
        'validated': validated,
        'polygons':  qs.filter(geom_polygon__isnull=False).count(),
        'points':    qs.filter(geom_point__isnull=False).count(),
        'by_crop':   by_crop,
        'validation_breakdown': {
            'correct':   qs.filter(validation__status='correct').count(),
            'incorrect': qs.filter(validation__status='incorrect').count(),
            'uncertain': qs.filter(validation__status='uncertain').count(),
        }
    })


# ─── Exports ──────────────────────────────────────────────────────────────────

class ExportFieldsView(APIView):
    permission_classes = []

    def get(self, request):
        from apps.accounts.auth import authenticate_header_or_query
        user = authenticate_header_or_query(request)
        if not user:
            return HttpResponse('Unauthorized', status=401)
        # This view authenticates by hand (to support ?token=), so it must also
        # apply by hand the role gate and owner scoping that permission_classes
        # and get_queryset give the other endpoints.
        if user.role not in COLLECTOR_ROLES:
            return Response({'detail': 'Permission denied.'}, status=403)

        # Use 'export_format' to avoid DRF's built-in ?format= content negotiation
        ALLOWED_FORMATS = {'geojson', 'gpkg', 'kml', 'shp'}
        fmt = request.query_params.get('export_format', 'geojson').lower()
        if fmt not in ALLOWED_FORMATS:
            return Response({'error': 'Invalid export_format. Use: geojson, gpkg, kml, shp'}, status=400)
        crop = request.query_params.get('crop_type', '')
        status_filter = request.query_params.get('status', '')

        # Filter queryset
        qs = scope_to_user(FieldEntry.objects.all(), user)

        # A survey is required: the export is named after it, so the file a user
        # downloads says what it contains without them having to rename it.
        # Rejecting here rather than only in the dashboard means a hand-built URL
        # or a script cannot quietly produce an unlabelled dump of everything.
        survey_id = request.query_params.get('survey')
        if not survey_id:
            return Response(
                {'error': 'A survey is required. Pass ?survey=<id> — exports are '
                          'named after the survey they contain.'},
                status=400)
        try:
            survey_id = int(survey_id)
        except (ValueError, TypeError):
            return Response({'error': 'Invalid survey id.'}, status=400)

        survey = Survey.objects.filter(pk=survey_id).first()
        if survey is None:
            # Without this, an unknown id would export an empty file under the
            # generic name, which looks like a successful export of nothing.
            return Response({'error': f'Survey {survey_id} not found.'}, status=404)

        qs = qs.filter(survey_id=survey_id)
        base_name, original_name = export_basename(survey)
        if crop:
            qs = qs.filter(crop_type=crop)
        if status_filter == 'none':
            qs = qs.filter(validation__isnull=True)
        elif status_filter:
            qs = qs.filter(validation__status=status_filter)

        # Adaptive row cap — prevents RAM exhaustion on large datasets
        from django.conf import settings
        qs = qs.select_related('collected_by', 'validation', 'survey')
        total_count = qs.count()
        cap = settings.EXPORT_MAX_ROWS
        truncated = total_count > cap

        # Build GeoJSON — iterator() is safe here (no prefetch_related)
        features = []
        for entry in qs[:cap].iterator(chunk_size=settings.ITERATOR_CHUNK_SIZE):
            # Build geometry from geom_polygon or geom_point
            geom = entry.geom_polygon or entry.geom_point
            if not geom:
                continue
            geom_json = json.loads(geom.geojson)

            props = {
                'id': entry.id,
                'survey': entry.survey.name if entry.survey else None,
                'crop_type': entry.crop_type,
                'sector': entry.sector,
                'season': entry.season,
                'growth_stage': entry.growth_stage,
                'crop_condition': entry.crop_condition,
                'irrigation': entry.irrigation,
                'planting_date': str(entry.planting_date) if entry.planting_date else None,
                'area_ha': str(entry.area_ha) if entry.area_ha is not None else None,
                'seed_used_kg': str(entry.seed_used_kg) if entry.seed_used_kg is not None else None,
                'fertiliser_used_kg': str(entry.fertiliser_used_kg) if entry.fertiliser_used_kg is not None else None,
                'yield_tonnes': str(entry.yield_tonnes) if entry.yield_tonnes is not None else None,
                'prev_yield_tonnes': str(entry.prev_yield_tonnes) if entry.prev_yield_tonnes is not None else None,
                'collected_by': entry.collected_by.username if entry.collected_by else None,
                'collected_at': entry.collected_at.isoformat() if entry.collected_at else None,
            }
            try:
                props['validation_status'] = entry.validation.status
                props['validation_confidence'] = entry.validation.confidence
            except ValidationRecord.DoesNotExist:
                pass

            features.append({
                'type': 'Feature',
                'geometry': geom_json,
                'properties': props
            })

        geojson_data = {
            'type': 'FeatureCollection',
            'features': features,
            'truncated': truncated,
            'total_count': total_count,
        }

        if fmt == 'geojson':
            content = json.dumps(geojson_data)
            return HttpResponse(content, content_type='application/geo+json',
                                headers=attachment_headers(base_name, original_name, 'geojson'))

        # For GDAL formats, write GeoJSON to temp file then use ogr2ogr
        fd, temp_json = tempfile.mkstemp(suffix='.geojson')
        out_file = out_dir = zip_path = None
        with os.fdopen(fd, 'w') as f:
            json.dump(geojson_data, f)

        try:
            if fmt == 'gpkg':
                out_file = temp_json.replace('.geojson', '.gpkg')
                subprocess.run(['ogr2ogr', '-f', 'GPKG', out_file, temp_json], check=True)
                data = open(out_file, 'rb').read()
                return HttpResponse(data, content_type='application/geopackage+sqlite3',
                                    headers=attachment_headers(base_name, original_name, 'gpkg'))

            elif fmt == 'kml':
                out_file = temp_json.replace('.geojson', '.kml')
                subprocess.run(['ogr2ogr', '-f', 'KML', out_file, temp_json], check=True)
                data = open(out_file, 'rb').read()
                return HttpResponse(data, content_type='application/vnd.google-earth.kml+xml',
                                    headers=attachment_headers(base_name, original_name, 'kml'))

            elif fmt == 'shp':
                out_dir  = tempfile.mkdtemp()
                zip_path = temp_json.replace('.geojson', '.zip')

                # Split features by geometry type (Shapefiles only support one type per file)
                points = [f for f in features if f['geometry']['type'] == 'Point']
                polys  = [f for f in features if f['geometry']['type'] in ('Polygon', 'MultiPolygon')]

                shp_files_created = False
                for label, subset in [('points', points), ('polygons', polys)]:
                    if not subset:
                        continue
                    fc_subset = {'type': 'FeatureCollection', 'features': subset}
                    fd2, tmp2 = tempfile.mkstemp(suffix='.geojson')
                    try:
                        with os.fdopen(fd2, 'w') as f2:
                            json.dump(fc_subset, f2)
                        out_shp = os.path.join(out_dir, f'{base_name}_{label}.shp')
                        subprocess.run(['ogr2ogr', '-f', 'ESRI Shapefile', out_shp, tmp2], check=True)
                        shp_files_created = True
                    finally:
                        if os.path.exists(tmp2):
                            os.unlink(tmp2)

                if not shp_files_created:
                    return Response({"error": "No exportable features"}, status=400)

                # Zip all shapefile components
                with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                    for root, _, files in os.walk(out_dir):
                        for file in files:
                            zf.write(os.path.join(root, file), file)
                data = open(zip_path, 'rb').read()
                return HttpResponse(data, content_type='application/zip',
                                    headers=attachment_headers(base_name, original_name, 'zip'))

            else:
                return Response({"error": "Unsupported export_format"}, status=400)

        except subprocess.CalledProcessError as e:
            return Response({"error": f"Export failed: {e}"}, status=500)

        finally:
            if temp_json and os.path.exists(temp_json):
                os.unlink(temp_json)
            if out_file and os.path.exists(out_file):
                os.unlink(out_file)
            if zip_path and os.path.exists(zip_path):
                os.unlink(zip_path)
            if out_dir and os.path.exists(out_dir):
                shutil.rmtree(out_dir, ignore_errors=True)

