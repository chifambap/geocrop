"""Alert-only detection rules for the admin portal.

Each rule records a SecurityEvent and asks `alert()` to email the operators.
Nothing here rejects or delays a request: admins review alerts and act.
"""
import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from .catalog import LABEL, SOURCE, severity_label
from .models import Incident, SecurityEvent

log = logging.getLogger('geocrop.security')

WINDOW = timedelta(minutes=10)
ALERT_COOLDOWN = timedelta(minutes=30)
BRUTE_FORCE_FAILS = 5
SPRAY_USERNAMES = 3
SCANNER_404S = 20
MASS_DELETES = 10
# Hard ceiling on rows one address can add per window. Past this the evidence is
# already conclusive and more rows only let an attacker bloat the table.
ROW_CAP = 100
PROBE_ROW_CAP = 20
PROBE_MARKERS = ('/.env', '/.git', 'wp-admin', 'wp-login', 'phpmyadmin',
                 '/etc/passwd', '../', '%2e%2e', 'xmlrpc.php', '/cgi-bin')


def record(event_type, severity, request=None, ip=None, username='', detail=None):
    from .utils import client_ip
    country = ''
    if request is not None:
        ip = ip or client_ip(request)
        # Cloudflare's country header; XX/T1 mean unknown/Tor.
        country = request.META.get('HTTP_CF_IPCOUNTRY', '').upper()
        if country in ('XX', 'T1'):
            country = ''
    ev = SecurityEvent.objects.create(
        event_type=event_type, severity=severity, ip=ip, country=country[:2], username=username[:150],
        path=(request.path[:300] if request is not None else ''),
        user_agent=(request.META.get('HTTP_USER_AGENT', '')[:300] if request is not None else ''),
        detail=detail or {},
    )
    if severity in ('warning', 'high'):
        attach_incident(ev)
    return ev


def attach_incident(ev):
    """Open an incident for a serious event, or extend the open one for the same
    rule and address, so an ongoing attack is one incident with a growing count."""
    key = f'{ev.event_type}:{ev.ip or ev.username}'
    since = timezone.now() - timedelta(hours=24)
    inc = Incident.objects.filter(group_key=key, created__gte=since,
                                  status__in=['New', 'In progress']).first()
    if inc:
        inc.alerts += 1
        inc.save(update_fields=['alerts'])
    else:
        inc = Incident.objects.create(
            title=LABEL.get(ev.event_type, ev.event_type), group_key=key,
            severity=severity_label(ev.event_type, ev.severity),
            user=ev.username, source=SOURCE.get(ev.event_type, 'Admin portal'),
            notes=f'Detected from {ev.ip or "unknown address"}'
                  + (f' ({ev.country})' if ev.country else '') + '.')
    ev.incident = inc
    ev.save(update_fields=['incident'])


def alert(event, key):
    """Email once per `key` per cooldown, so one attack is one email."""
    since = timezone.now() - ALERT_COOLDOWN
    if SecurityEvent.objects.filter(alert_key=key, alerted_at__gte=since).exists():
        return
    event.alert_key, event.alerted_at = key, timezone.now()
    event.save(update_fields=['alert_key', 'alerted_at'])
    recipients = settings.SECURITY_ALERT_EMAILS
    if not recipients:
        return
    body = (f'{event.get_severity_display()} security event on {settings.MONITORED_DOMAIN}\n\n'
            f'Type:  {event.event_type}\nTime:  {event.created_at:%Y-%m-%d %H:%M:%S} UTC\n'
            f'IP:    {event.ip or "unknown"}\nUser:  {event.username or "-"}\n'
            f'Path:  {event.path or "-"}\nAgent: {event.user_agent or "-"}\n'
            f'Detail: {event.detail}\n\nNo action was taken automatically. Review it and act.')

    def _send():
        try:
            send_mail(f'[GeoCrop security] {event.event_type} ({event.severity})', body,
                      settings.DEFAULT_FROM_EMAIL, recipients, fail_silently=False)
        except Exception:
            log.exception('security alert email failed')

    # Off-thread: a slow SMTP relay must never slow a login response.
    if 'locmem' in settings.EMAIL_BACKEND:  # tests: keep it deterministic
        _send()
    else:
        threading.Thread(target=_send, daemon=True).start()


def _recent(**filters):
    return SecurityEvent.objects.filter(created_at__gte=timezone.now() - WINDOW, **filters)


def on_login_failed(request, username):
    from .utils import client_ip
    ip = client_ip(request)
    if ip and _recent(event_type='admin_login_failed', ip=ip).count() >= ROW_CAP:
        return
    ev = record('admin_login_failed', 'info', request, username=username)
    if not ev.ip:
        return
    fails = _recent(event_type='admin_login_failed', ip=ev.ip)
    if fails.count() >= BRUTE_FORCE_FAILS:
        e = record('brute_force', 'high', request, detail={'failures': fails.count(), 'window_min': 10})
        alert(e, f'brute_force:{ev.ip}')
    names = fails.exclude(username='').values('username').distinct().count()
    if names >= SPRAY_USERNAMES:
        e = record('password_spray', 'high', request, detail={'usernames': names, 'window_min': 10})
        alert(e, f'spray:{ev.ip}')


def on_login_success(request, user):
    ev = record('admin_login', 'info', request, username=user.get_username())
    if ev.ip and _recent(event_type='admin_login_failed', ip=ev.ip).count() >= 3:
        e = record('login_after_failures', 'high', request, username=user.get_username())
        alert(e, f'after_fail:{ev.ip}:{user.pk}')
    # Previously-seen address for this account?
    if ev.ip and not SecurityEvent.objects.filter(
            event_type='admin_login', username=user.get_username(), ip=ev.ip
    ).exclude(pk=ev.pk).exists():
        had_history = SecurityEvent.objects.filter(
            event_type='admin_login', username=user.get_username()).exclude(pk=ev.pk).exists()
        if had_history:  # first-ever login is not "new"; it is the baseline
            e = record('new_login_location', 'warning', request, username=user.get_username())
            alert(e, f'new_ip:{user.pk}:{ev.ip}')


def on_privilege_change(user, changes, request=None):
    e = record('privilege_change', 'high', request, username=user.get_username(), detail=changes)
    alert(e, f'priv:{user.pk}:{e.pk}')  # never de-duplicated across changes


def on_response(request, response):
    """Scanner heuristics from the request/response pair.

    Each rule writes a bounded number of rows per address per window: an
    attacker's request rate must not turn into our write rate."""
    from .utils import client_ip
    ip = client_ip(request)
    path = request.get_full_path().lower()
    if any(m in path for m in PROBE_MARKERS):
        if not ip or _recent(event_type='probe_path', ip=ip).count() < PROBE_ROW_CAP:
            e = record('probe_path', 'warning', request, ip=ip, detail={'status': response.status_code})
            alert(e, f'probe:{ip}')
    if response.status_code == 404 and ip:
        n = _recent(event_type='not_found', ip=ip).count()
        if n < SCANNER_404S:
            record('not_found', 'info', request, ip=ip)
            if n + 1 == SCANNER_404S:
                e = record('scanner', 'warning', request, ip=ip, detail={'404s': SCANNER_404S, 'window_min': 10})
                alert(e, f'scanner:{ip}')


def on_admin_delete(user):
    n = _recent(event_type='admin_delete', username=user.get_username()).count()
    if n >= MASS_DELETES:
        e = record('mass_delete', 'high', username=user.get_username(), detail={'deletes': n})
        alert(e, f'mass_delete:{user.pk}')
