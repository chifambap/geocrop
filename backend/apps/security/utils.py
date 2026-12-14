import ipaddress

from django.conf import settings


def valid_ip(value):
    """The address in canonical form, or None. Header values are attacker
    controlled; an unparseable one reaching an inet column raises DataError."""
    try:
        return str(ipaddress.ip_address((value or '').strip()))
    except ValueError:
        return None


def client_ip(request):
    """Real client address. Behind the Cloudflare tunnel REMOTE_ADDR is the
    local proxy, so prefer Cloudflare's header, then nginx's. CF-Connecting-IP
    is only trustworthy because the origin is reachable solely through the
    tunnel; do not expose gunicorn/nginx directly while relying on it.
    A header that is not a valid address is skipped, never stored."""
    meta = request.META
    for key in ('HTTP_CF_CONNECTING_IP', 'HTTP_X_REAL_IP', 'REMOTE_ADDR'):
        ip = valid_ip(meta.get(key))
        if ip:
            return ip
    return None


def admin_prefix():
    return '/' + settings.ADMIN_PATH.strip('/') + '/'


def is_admin_path(path):
    return path.startswith(admin_prefix()) or path.startswith('/admin/')
