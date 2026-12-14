"""
Monitoring API — admin-only visibility into who is using the system and
where field data is coming from. Read-only aggregates over User and
FieldEntry; this app has no models of its own.
"""
import os
import re
import socket
import ssl
import subprocess
import time

import psutil
from django.conf import settings
from django.core.cache import cache
from django.urls import path
from django.utils import timezone
from django.db.models import Count
from rest_framework import permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.accounts.models import RegistrationRequest, User
from apps.fields.models import FieldEntry

DEFAULT_ACTIVE_WINDOW_MINUTES = 5

ERROR_LOG_PATH = '/var/log/geocrop/error.log'
ERROR_LOG_TAIL_BYTES = 50_000
SYSTEMD_UNIT = 'geocrop.service'

INTERNET_PROBE_HOST = '1.1.1.1'
INTERNET_PROBE_PORT = 443
WHOIS_CACHE_TTL = 60 * 60 * 24  # domain expiry changes once a year — cache hard


def _active_cutoff(request):
    try:
        minutes = int(request.query_params.get('minutes', DEFAULT_ACTIVE_WINDOW_MINUTES))
    except (TypeError, ValueError):
        minutes = DEFAULT_ACTIVE_WINDOW_MINUTES
    minutes = max(1, minutes)
    return timezone.now() - timezone.timedelta(minutes=minutes), minutes


@api_view(['GET'])
@permission_classes([permissions.IsAdminUser])
def summary_view(request):
    cutoff, minutes = _active_cutoff(request)
    day_ago = timezone.now() - timezone.timedelta(hours=24)

    users_by_role = list(User.objects.values('role').annotate(count=Count('id')).order_by('role'))
    active_now = User.objects.filter(last_seen__gte=cutoff).count()
    # Approximate and collector-only: only entries carry a device_id, so this
    # undercounts admins/validators/viewers who never submit field data.
    devices_synced = (FieldEntry.objects.exclude(device_id='')
                                         .values('device_id').distinct().count())

    hour_ago = timezone.now() - timezone.timedelta(hours=1)

    return Response({
        'users_total': User.objects.count(),
        'users_by_role': users_by_role,
        'active_now': active_now,
        'active_window_minutes': minutes,
        'devices_synced': devices_synced,
        'entries_total': FieldEntry.objects.count(),
        'entries_last_hour': FieldEntry.objects.filter(collected_at__gte=hour_ago).count(),
        'entries_last_24h': FieldEntry.objects.filter(collected_at__gte=day_ago).count(),
        'pending_registrations': RegistrationRequest.objects.count(),
        'server_ts': timezone.now().isoformat(),
    })


@api_view(['GET'])
@permission_classes([permissions.IsAdminUser])
def active_users_view(request):
    cutoff, _minutes = _active_cutoff(request)
    rows = (User.objects.filter(last_seen__gte=cutoff)
                         .order_by('-last_seen')
                         .values('username', 'role', 'last_seen', 'last_seen_ip'))
    return Response([
        {**r, 'last_seen': r['last_seen'].isoformat()} for r in rows
    ])


def _geocrop_master_pid():
    """PID of the geocrop.service master process, read from systemd (a plain
    read, no sudo needed)."""
    try:
        out = subprocess.run(
            ['systemctl', 'show', '-p', 'MainPID', '--value', SYSTEMD_UNIT],
            capture_output=True, text=True, timeout=2,
        )
        pid = int(out.stdout.strip())
        return pid if pid > 0 else None
    except Exception:
        return None


def _service_uptime_seconds():
    """Seconds since the geocrop.service master process started."""
    pid = _geocrop_master_pid()
    if pid is None:
        return None
    try:
        return time.time() - psutil.Process(pid).create_time()
    except psutil.Error:
        return None


def _app_resource_stats():
    """Resource usage of the app's own process tree (gunicorn master +
    workers) rather than the whole host — answers "how much of the box is
    actually GeoCrop" as distinct from system_view's host-wide numbers."""
    pid = _geocrop_master_pid()
    if pid is None:
        return {'workers': None, 'memory_rss_mb': None, 'cpu_percent': None, 'load_avg': list(os.getloadavg())}
    try:
        master = psutil.Process(pid)
        procs = [master] + master.children(recursive=True)
        # First call seeds psutil's internal CPU-time sample; it always
        # returns 0.0 immediately after, so it's read again after a short
        # blocking sleep below to get a real, comparable percentage.
        for p in procs:
            try:
                p.cpu_percent(interval=None)
            except psutil.Error:
                pass
        time.sleep(0.15)
        cpu_total = 0.0
        rss_total = 0
        alive = 0
        for p in procs:
            try:
                cpu_total += p.cpu_percent(interval=None)
                rss_total += p.memory_info().rss
                alive += 1
            except psutil.Error:
                continue
        return {
            'workers': max(0, alive - 1),  # exclude the master itself from the "worker" count
            'memory_rss_mb': round(rss_total / (1024 * 1024), 1),
            'cpu_percent': round(cpu_total, 1),
            'load_avg': list(os.getloadavg()),
        }
    except psutil.Error:
        return {'workers': None, 'memory_rss_mb': None, 'cpu_percent': None, 'load_avg': list(os.getloadavg())}


_GUNICORN_LIFECYCLE_NOISE = ('was sent SIGTERM', 'Worker exiting', 'Booting worker')


def _recent_error_lines(max_lines=20):
    """Last few ERROR/CRITICAL/Traceback lines from the tail of the error
    log — a bounded read (never loads the whole file; access.log alone is
    hundreds of MB) and an approximate signal, not a precise time window.

    Excludes gunicorn's own worker-restart chatter, which it logs at ERROR
    level on every graceful reload (e.g. after a deploy) even though it's
    routine, not a real application failure.
    """
    try:
        size = os.path.getsize(ERROR_LOG_PATH)
        with open(ERROR_LOG_PATH, 'rb') as f:
            if size > ERROR_LOG_TAIL_BYTES:
                f.seek(size - ERROR_LOG_TAIL_BYTES)
            data = f.read().decode('utf-8', errors='replace')
        flagged = [l for l in data.splitlines()
                   if ('ERROR' in l or 'CRITICAL' in l or 'Traceback' in l)
                   and not any(noise in l for noise in _GUNICORN_LIFECYCLE_NOISE)]
        return flagged[-max_lines:]
    except OSError:
        return []


ACCESS_LOG_PATH = '/var/log/geocrop/access.log'
TRAFFIC_CACHE_TTL = 120
_ACCESS_LOG_LINE_RE = re.compile(r'\[(\d{2}/\w{3}/\d{4}):[^\]]*\].*?"\s+\d{3}\s+(\d+|-)\s+"')


def _traffic_stats():
    """Requests/bytes served by the app itself, from gunicorn's access log —
    every Django-handled request passes through it exactly once (nginx
    serves /static/ and /media/ directly, so those never appear here).

    Caveats, both intentional trade-offs rather than oversights: (1) a full
    pass over the whole file every call would only get slower as the log
    grows with no rotation configured, so results are cached for two
    minutes; (2) if the log ever rotates, "all time" restarts from whatever
    the current file holds — there's no separate persisted counter.
    """
    cache_key = 'monitoring:traffic'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    today_str = time.strftime('%d/%b/%Y')
    result = {
        'requests_today': 0, 'bytes_today': 0,
        'requests_alltime': 0, 'bytes_alltime': 0,
        'error': None,
    }
    try:
        with open(ACCESS_LOG_PATH, 'r', errors='replace') as f:
            for line in f:
                m = _ACCESS_LOG_LINE_RE.search(line)
                if not m:
                    continue
                date_str, bytes_str = m.groups()
                size = int(bytes_str) if bytes_str.isdigit() else 0
                result['requests_alltime'] += 1
                result['bytes_alltime'] += size
                if date_str == today_str:
                    result['requests_today'] += 1
                    result['bytes_today'] += size
    except OSError as e:
        result['error'] = str(e)

    cache.set(cache_key, result, TRAFFIC_CACHE_TTL)
    return result


@api_view(['GET'])
@permission_classes([permissions.IsAdminUser])
def system_view(request):
    """Host-level resource usage — CPU/memory/disk/network, service uptime,
    and a recent-errors log excerpt. Independent of the User/FieldEntry
    aggregates in summary_view, so a slow log read never blocks those."""
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage('/')
    net = psutil.net_io_counters()
    recent_errors = _recent_error_lines()
    app = _app_resource_stats()

    return Response({
        'cpu_percent': psutil.cpu_percent(interval=0.2),
        'memory': {
            'total_mb': vm.total // (1024 * 1024),
            'used_mb': vm.used // (1024 * 1024),
            'percent': vm.percent,
        },
        'disk': {
            'total_gb': round(disk.total / (1024 ** 3), 1),
            'used_gb': round(disk.used / (1024 ** 3), 1),
            'percent': disk.percent,
        },
        # Cumulative since boot — the page diffs successive polls to show a rate.
        'network': {
            'bytes_sent': net.bytes_sent,
            'bytes_recv': net.bytes_recv,
        },
        'service_uptime_seconds': _service_uptime_seconds(),
        # GeoCrop's own process tree, distinct from the host-wide numbers above.
        'app': app,
        'recent_errors': recent_errors,
        'recent_errors_window_note': f'last ~{ERROR_LOG_TAIL_BYTES // 1000}KB of the error log',
        'server_ts': timezone.now().isoformat(),
    })


def _check_internet():
    """Can this host reach the public internet at all? A real signal here —
    this app is also served straight off a dev laptop through a Cloudflare
    tunnel (see project deploy notes), so the box's own connectivity is
    itself a thing worth watching, not a given."""
    start = time.monotonic()
    try:
        with socket.create_connection((INTERNET_PROBE_HOST, INTERNET_PROBE_PORT), timeout=2):
            pass
        return True, round((time.monotonic() - start) * 1000, 1)
    except OSError:
        return False, None


_WHOIS_TLD_SERVERS = {
    'com': 'whois.verisign-grs.com',
    'net': 'whois.verisign-grs.com',
    'org': 'whois.pir.org',
}
_WHOIS_EXPIRY_RE = re.compile(
    r'(?:Registry Expiry Date|Registrar Registration Expiration Date|paid-till):\s*(\S+)',
    re.IGNORECASE,
)


def _registrable_domain(host):
    """Best-effort root domain for a WHOIS lookup — 'app.your-domain.com'
    has no registration of its own, only 'your-domain.com' does. A naive
    last-two-labels heuristic; fine for the .com/.net/.org domains this app
    is actually deployed under, not a general public-suffix-list parser."""
    parts = host.split('.')
    return '.'.join(parts[-2:]) if len(parts) > 2 else host


def _domain_registry_expiry(domain):
    """Registration expiry date via a raw WHOIS query (port 43), cached for
    a day — WHOIS providers rate-limit and explicitly ask callers not to
    poll automated/high-volume, and this value only ever changes once a
    year, so a page-load-frequency check is already far more than needed.
    """
    domain = _registrable_domain(domain)
    cache_key = f'monitoring:whois:{domain}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    tld = domain.rsplit('.', 1)[-1].lower()
    server = _WHOIS_TLD_SERVERS.get(tld, 'whois.iana.org')
    result = {'domain': domain, 'expires': None, 'days_remaining': None, 'error': None}
    try:
        with socket.create_connection((server, 43), timeout=5) as sock:
            sock.sendall(f'{domain}\r\n'.encode())
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        text = b''.join(chunks).decode(errors='replace')
        match = _WHOIS_EXPIRY_RE.search(text)
        if match:
            from datetime import datetime, timezone as dt_timezone
            raw = match.group(1).rstrip('Z')
            expires = datetime.fromisoformat(raw.replace('Z', '+00:00')) if 'T' in raw else None
            if expires:
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=dt_timezone.utc)
                result['expires'] = expires.isoformat()
                result['days_remaining'] = (expires - timezone.now()).days
        else:
            result['error'] = 'expiry date not found in WHOIS response'
    except OSError as e:
        result['error'] = str(e)

    cache.set(cache_key, result, WHOIS_CACHE_TTL)
    return result


def _ssl_cert_expiry(domain):
    """Expiry of the certificate actually served for `domain` right now —
    cheap enough (one TLS handshake) to run on every call, no caching."""
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((domain, 443), timeout=5) as sock:
            with ctx.wrap_socket(sock, server_hostname=domain) as ssock:
                cert = ssock.getpeercert()
        from datetime import datetime, timezone as dt_timezone
        not_after = datetime.strptime(cert['notAfter'], '%b %d %H:%M:%S %Y %Z')
        not_after = not_after.replace(tzinfo=dt_timezone.utc)
        issuer = dict(x[0] for x in cert.get('issuer', []))
        return {
            'expires': not_after.isoformat(),
            'days_remaining': (not_after - timezone.now()).days,
            'issuer': issuer.get('organizationName', issuer.get('commonName', '?')),
            'error': None,
        }
    except (OSError, ssl.SSLError, ValueError) as e:
        return {'expires': None, 'days_remaining': None, 'issuer': None, 'error': str(e)}


@api_view(['GET'])
@permission_classes([permissions.IsAdminUser])
def network_view(request):
    """Internet reachability, domain-registration/SSL-certificate expiry,
    and app traffic totals — all slow-changing or expensive-to-recompute,
    so the page fetches this once on load/refresh, not on the fast
    presence-polling interval (the access-log scan alone can take ~2s
    uncached, which would stall a 30s heartbeat poll)."""
    online, latency_ms = _check_internet()
    domain = settings.MONITORED_DOMAIN
    traffic = _traffic_stats()

    return Response({
        'internet_online': online,
        'internet_latency_ms': latency_ms,
        'domain': domain,
        'domain_registration': _domain_registry_expiry(domain),
        'ssl_certificate': _ssl_cert_expiry(domain),
        'traffic': {
            'requests_today': traffic['requests_today'],
            'bytes_today_mb': round(traffic['bytes_today'] / (1024 * 1024), 2),
            'requests_alltime': traffic['requests_alltime'],
            'bytes_alltime_mb': round(traffic['bytes_alltime'] / (1024 * 1024), 2),
            'error': traffic['error'],
        },
        'server_ts': timezone.now().isoformat(),
    })


from apps.security import console

urlpatterns = [
    path('security/events/', console.events_view, name='security-events'),
    path('security/incidents/', console.incidents_view, name='security-incidents'),
    path('security/incidents/<str:code>/', console.incident_detail_view, name='security-incident'),
    path('security/workspace/', console.workspace_view, name='security-workspace'),
    path('security/purge/', console.purge_view, name='security-purge'),
    path('summary/', summary_view, name='monitoring-summary'),
    path('active-users/', active_users_view, name='monitoring-active-users'),
    path('system/', system_view, name='monitoring-system'),
    path('network/', network_view, name='monitoring-network'),
]
