import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
from functools import lru_cache

from django.conf import settings
from django.contrib.gis.gdal import DataSource, GDALException
from django.core.exceptions import SuspiciousOperation, RequestDataTooBig
from django.http import FileResponse, HttpResponse, Http404
from rest_framework import generics, permissions, status
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework import serializers

from .models import MBTilesFile, RouteOverlay


# ─── Serializer ──────────────────────────────────────────────────────────────

class MBTilesSerializer(serializers.ModelSerializer):
    file_size_mb       = serializers.ReadOnlyField()
    uploaded_by_name   = serializers.CharField(source='uploaded_by.username', read_only=True)
    file_url           = serializers.SerializerMethodField()
    tile_url           = serializers.SerializerMethodField()

    class Meta:
        model  = MBTilesFile
        fields = [
            'id', 'name', 'description', 'file_url', 'tile_url',
            'file_size', 'file_size_mb', 'min_zoom', 'max_zoom',
            'bounds', 'center', 'is_active',
            'uploaded_by', 'uploaded_by_name', 'uploaded_at',
        ]
        read_only_fields = ['id', 'file_size', 'uploaded_by', 'uploaded_at',
                            'min_zoom', 'max_zoom', 'bounds', 'center']

    def get_file_url(self, obj):
        request = self.context.get('request')
        if request and obj.file:
            return request.build_absolute_uri(obj.file.url)
        return None

    def get_tile_url(self, obj):
        request = self.context.get('request')
        if request:
            import urllib.parse
            # Use {z}/{x}/{y} as Leaflet template placeholders (not Python format vars)
            encoded_url = request.build_absolute_uri(
                f'/api/mbtiles/{obj.pk}/tiles/' + '{z}/{x}/{y}.png'
            )
            return urllib.parse.unquote(encoded_url)
        return None


# ─── Helpers ─────────────────────────────────────────────────────────────────

def extract_mbtiles_metadata(path):
    """Read min/max zoom, bounds, center from MBTiles SQLite file.

    When the metadata table omits minzoom/maxzoom — common in files exported by
    GIS tools — they are derived from the tiles themselves. Reporting a max
    zoom the file does not have makes the client request tiles that were never
    stored, and the basemap goes blank exactly when a collector zooms in to
    work. MIN/MAX(zoom_level) is answered from the tile index, so it is cheap
    even on a multi-GB file.
    """
    meta = {}
    try:
        conn = sqlite3.connect(path)
        cur  = conn.cursor()
        try:
            cur.execute("SELECT name, value FROM metadata")
            for name, value in cur.fetchall():
                meta[name] = value
        except Exception:
            pass  # no metadata table — fall through to the tiles table

        if not _valid_zoom(meta.get('minzoom')) or not _valid_zoom(meta.get('maxzoom')):
            try:
                cur.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles")
                row = cur.fetchone()
                if row and row[0] is not None:
                    if not _valid_zoom(meta.get('minzoom')):
                        meta['minzoom'] = row[0]
                    if not _valid_zoom(meta.get('maxzoom')):
                        meta['maxzoom'] = row[1]
            except Exception:
                pass
        conn.close()
    except Exception:
        pass
    return meta


def _valid_zoom(value):
    """True when a metadata zoom value is present and usable."""
    try:
        return value is not None and 0 <= int(value) <= 24
    except (TypeError, ValueError):
        return False


def flip_y(zoom, y):
    """MBTiles uses TMS (bottom-origin); Leaflet uses XYZ (top-origin)."""
    return (1 << zoom) - 1 - y


_TILE_CACHE_SIZE = int(os.environ.get('MBTILES_CACHE_SIZE', '512'))


@lru_cache(maxsize=_TILE_CACHE_SIZE)
def _get_tile_bytes(file_path: str, z: int, x: int, tms_y: int, mtime: float):
    """Read one tile from an MBTiles SQLite file.

    Cached in-process per worker. `mtime` is part of the key but unused in the
    body: re-uploading a basemap to the same path changes it, which retires the
    stale entries instead of serving tiles from the previous file forever.
    """
    try:
        conn = sqlite3.connect(file_path)
        cur  = conn.cursor()
        cur.execute(
            'SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?',
            (z, x, tms_y)
        )
        row = cur.fetchone()
        conn.close()
        return row[0] if row and row[0] else None
    except Exception:
        return None


# ─── Views ────────────────────────────────────────────────────────────────────

class MBTilesListCreateView(generics.ListCreateAPIView):
    """List all active MBTiles or upload a new one (upload = admin only).

    Upload size is INTENTIONALLY UNCAPPED — basemaps are multi-GB and get
    carried offline on collectors' phones. Nothing in this path may check
    settings.MBTILES_MAX_SIZE_MB (advisory only), and nginx keeps
    client_max_body_size 0. Large files stream to a temp file via
    FILE_UPLOAD_MAX_MEMORY_SIZE rather than being buffered in RAM.
    """
    serializer_class   = MBTilesSerializer
    parser_classes     = [MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method == 'POST':
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        return MBTilesFile.objects.filter(is_active=True)

    def create(self, request, *args, **kwargs):
        file = request.FILES.get('file')
        if not file:
            return Response({'detail': 'No file provided.'}, status=400)

        # Validate it's actually an MBTiles / SQLite file
        header = file.read(16)
        file.seek(0)
        if not header.startswith(b'SQLite format 3'):
            return Response({'detail': 'File does not appear to be a valid MBTiles (SQLite) file.'}, status=400)

        instance = MBTilesFile(
            name        = request.data.get('name', file.name),
            description = request.data.get('description', ''),
            file        = file,
            uploaded_by = request.user,
        )
        instance.save()

        # Extract metadata from the saved file
        meta = extract_mbtiles_metadata(instance.file.path)
        # int() on a malformed value would 500 the upload; fall back instead.
        instance.min_zoom = int(meta['minzoom']) if _valid_zoom(meta.get('minzoom')) else 0
        instance.max_zoom = int(meta['maxzoom']) if _valid_zoom(meta.get('maxzoom')) else 18
        instance.bounds   = meta.get('bounds', '')
        instance.center   = meta.get('center', '')
        instance.save(update_fields=['min_zoom', 'max_zoom', 'bounds', 'center'])

        return Response(
            MBTilesSerializer(instance, context={'request': request}).data,
            status=201
        )


class MBTilesDownloadView(APIView):
    """Stream the raw .mbtiles file to authenticated users."""
    permission_classes = []   # handled manually to support ?token= (Capacitor)

    def get(self, request, pk):
        from apps.accounts.auth import authenticate_header_or_query
        user = authenticate_header_or_query(request)
        if not user:
            return HttpResponse(status=401)
        try:
            mbt = MBTilesFile.objects.get(pk=pk, is_active=True)
        except MBTilesFile.DoesNotExist:
            raise Http404
        filename = f'{mbt.name}.mbtiles'
        response = FileResponse(
            open(mbt.file.path, 'rb'),
            content_type='application/x-sqlite3',
            as_attachment=True,
            filename=filename,
        )
        response['Content-Length'] = mbt.file_size
        response['X-Accel-Buffering'] = 'no'   # tell Nginx not to buffer this response
        return response


class MBTilesDetailView(generics.RetrieveDestroyAPIView):
    serializer_class   = MBTilesSerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset           = MBTilesFile.objects.all()

    def destroy(self, request, *args, **kwargs):
        obj = self.get_object()
        if request.user.role not in ('admin',) and obj.uploaded_by != request.user:
            return Response({'detail': 'Permission denied.'}, status=403)
        obj.delete()
        return Response(status=204)


class TileView(APIView):
    """
    Serve a single tile from an MBTiles file.
    Auth via Bearer header OR ?token= query param (needed for Leaflet img requests).
    Returns a 1x1 transparent PNG for missing tiles instead of 404 so the map renders cleanly.
    """
    permission_classes = []   # handled manually below to support ?token= param

    # 1x1 transparent PNG
    EMPTY_TILE = (
        b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
        b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01'
        b'\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
    )

    def get(self, request, pk, z, x, y):
        from apps.accounts.auth import authenticate_header_or_query
        user = authenticate_header_or_query(request)
        if not user:
            return HttpResponse(status=401)

        try:
            mbt = MBTilesFile.objects.get(pk=pk, is_active=True)
        except MBTilesFile.DoesNotExist:
            return HttpResponse(self.EMPTY_TILE, content_type='image/png')

        # Flip Y from XYZ (Leaflet) to TMS (MBTiles)
        tms_y = flip_y(z, y)

        path = str(mbt.file.path)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return HttpResponse(self.EMPTY_TILE, content_type='image/png')

        tile_data = _get_tile_bytes(path, z, x, tms_y, mtime)
        if not tile_data:
            return HttpResponse(self.EMPTY_TILE, content_type='image/png')

        content_type = 'image/png' if tile_data[:4] == b'\x89PNG' else 'image/jpeg'
        response = HttpResponse(tile_data, content_type=content_type)
        response['Cache-Control'] = 'public, max-age=86400'
        return response


# ═══════════════════════════════════════════════════════════════════════════════
# Route Overlay (vector overlays: GeoJSON, GPKG, KML)
# ═══════════════════════════════════════════════════════════════════════════════

class RouteOverlaySerializer(serializers.ModelSerializer):
    file_size_mb     = serializers.ReadOnlyField()
    uploaded_by_name = serializers.CharField(source='uploaded_by.username', read_only=True)
    geojson_url      = serializers.SerializerMethodField()

    class Meta:
        model  = RouteOverlay
        fields = [
            'id', 'name', 'description', 'file_format', 'file_size', 'file_size_mb',
            'feature_count', 'bounds', 'geojson_url', 'is_active',
            'uploaded_by', 'uploaded_by_name', 'uploaded_at',
        ]
        read_only_fields = [
            'id', 'file_format', 'file_size', 'feature_count',
            'bounds', 'uploaded_by', 'uploaded_at',
        ]

    def get_geojson_url(self, obj):
        request = self.context.get('request')
        if request and obj.geojson_file:
            return request.build_absolute_uri(f'/api/overlays/{obj.pk}/geojson/')
        return None


# ─── Conversion helpers ──────────────────────────────────────────────────────

def _read_vector_metadata(path):
    """Return (feature_count, bounds_string) for any OGR-readable vector file.

    Uses GDAL, which reads the format's own index/header, so cost is roughly
    constant in file size. The previous approach parsed the whole converted
    GeoJSON into Python and accumulated every vertex in a list to derive a
    bounding box: a 100 MB GPKG became ~4.8 million coordinate pairs and about
    1.4 GB of resident memory in a single request, which is what made large
    overlay uploads hang or get the worker OOM-killed.
    """
    ds = DataSource(path)

    count = 0
    bounds = None
    for layer in ds:
        layer_count = len(layer)
        count += layer_count
        if not layer_count:
            continue
        try:
            extent = layer.extent
        except GDALException:
            continue  # attribute-only layer, no geometry to bound
        box = (extent.min_x, extent.min_y, extent.max_x, extent.max_y)
        bounds = box if bounds is None else (
            min(bounds[0], box[0]), min(bounds[1], box[1]),
            max(bounds[2], box[2]), max(bounds[3], box[3]),
        )

    return count, (','.join(str(v) for v in bounds) if bounds else '')


def _convert_to_geojson(instance):
    """Convert uploaded overlay to GeoJSON. For .geojson files, just validate.

    Nothing here reads the file into Python — conversion streams through
    ogr2ogr and metadata comes from GDAL — so peak memory stays flat no matter
    how large the upload is.
    """
    src = instance.original_file.path

    if instance.file_format == 'geojson':
        # DataSource below both validates it is readable and reads its metadata.
        instance.geojson_file = instance.original_file
        meta_path = src
    else:
        fd, out_path = tempfile.mkstemp(suffix='.geojson')
        os.close(fd)
        os.unlink(out_path)  # ogr2ogr refuses to overwrite existing files
        try:
            result = subprocess.run(
                ['ogr2ogr', '-f', 'GeoJSON', out_path, src],
                capture_output=True, text=True
            )
            if result.returncode != 0:
                err_msg = (result.stderr or result.stdout or 'unknown error').strip()
                raise RuntimeError(f'ogr2ogr failed: {err_msg}')
            dest = f'overlays/geojson/{instance.pk}.geojson'
            dest_full = os.path.join(settings.MEDIA_ROOT, dest)
            os.makedirs(os.path.dirname(dest_full), exist_ok=True)
            shutil.move(out_path, dest_full)
            instance.geojson_file = dest
            meta_path = dest_full
        finally:
            if os.path.exists(out_path):
                os.unlink(out_path)

    instance.feature_count, instance.bounds = _read_vector_metadata(meta_path)
    instance.save(update_fields=['geojson_file', 'feature_count', 'bounds'])


# ─── Overlay views ───────────────────────────────────────────────────────────

class RouteOverlayListCreateView(generics.ListCreateAPIView):
    """List all active overlays or upload a new one (upload = admin only).

    Like MBTiles, overlay upload size is INTENTIONALLY UNCAPPED — route and
    boundary layers can be very large GeoJSON/GPKG/KML. Only the file *format*
    is validated here, never its length.
    """
    serializer_class  = RouteOverlaySerializer
    parser_classes     = [MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method == 'POST':
            return [permissions.IsAdminUser()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        return RouteOverlay.objects.filter(is_active=True)

    def create(self, request, *args, **kwargs):
        # Catch Django multipart parser exceptions (file count / memory limits)
        # before they escape as unformatted HTML responses
        try:
            file = request.FILES.get('file')
        except (SuspiciousOperation, RequestDataTooBig) as e:
            return Response({'detail': str(e)}, status=400)

        if not file:
            return Response({'detail': 'No file provided.'}, status=400)

        ext = file.name.rsplit('.', 1)[-1].lower()
        format_map = {'geojson': 'geojson', 'json': 'geojson', 'gpkg': 'gpkg', 'kml': 'kml'}
        fmt = format_map.get(ext)
        if not fmt:
            return Response(
                {'detail': 'Unsupported format. Use .geojson, .gpkg, or .kml'},
                status=400
            )

        instance = RouteOverlay(
            name=request.data.get('name', file.name.rsplit('.', 1)[0]),
            description=request.data.get('description', ''),
            original_file=file,
            file_format=fmt,
            file_size=file.size,
            uploaded_by=request.user,
        )
        instance.save()

        try:
            _convert_to_geojson(instance)
        except Exception as e:
            instance.delete()
            return Response({'detail': f'Conversion failed: {e}'}, status=400)

        return Response(
            RouteOverlaySerializer(instance, context={'request': request}).data,
            status=201
        )


class RouteOverlayDetailView(generics.RetrieveDestroyAPIView):
    serializer_class  = RouteOverlaySerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset           = RouteOverlay.objects.all()

    def destroy(self, request, *args, **kwargs):
        obj = self.get_object()
        if request.user.role not in ('admin',) and obj.uploaded_by != request.user:
            return Response({'detail': 'Permission denied.'}, status=403)
        obj.delete()
        return Response(status=204)


class RouteOverlayGeoJSONView(APIView):
    """Serve the GeoJSON content for a route overlay."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        try:
            overlay = RouteOverlay.objects.get(pk=pk, is_active=True)
        except RouteOverlay.DoesNotExist:
            raise Http404
        if not overlay.geojson_file:
            return Response({'detail': 'GeoJSON not available'}, status=404)
        try:
            handle = open(overlay.geojson_file.path, 'rb')
        except OSError:
            raise Http404
        # Streamed, not read().  Overlay uploads are deliberately unlimited in
        # size, so buffering one whole file per concurrent request is exactly
        # how a few large overlays take a worker's RAM down.
        return FileResponse(handle, content_type='application/json')
