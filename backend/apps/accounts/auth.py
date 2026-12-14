"""Password-bound JWT authentication.

Collectors work for days in areas with no signal, so a session that quietly
expires strands them at a login form they cannot complete. Refresh tokens are
therefore long-lived, and the thing that ends a session is a password change
rather than the clock.

Every token carries a `pwd` claim: a short fingerprint of the user's stored
password hash. Django rewrites that hash whenever the password changes, so the
fingerprint stops matching and every token issued beforehand is refused at the
next request. That gives "logged in until the password changes" without the app
ever storing the password itself, which is what Basic Auth would have required.
"""
import hashlib

from django.utils import timezone
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import UntypedToken

PWD_CLAIM = 'pwd'
LAST_SEEN_STALE_AFTER = timezone.timedelta(seconds=60)


def _client_ip(request):
    """Real visitor IP for the monitoring page's active-users list. nginx
    sets X-Real-IP to Cloudflare's connecting-IP header, so prefer that —
    REMOTE_ADDR behind that proxy is always nginx's own loopback address.
    Validated: last_seen_ip is an inet column, and a malformed header would
    otherwise fail every authenticated request that tries to store it."""
    from apps.security.utils import valid_ip
    return valid_ip(request.META.get('HTTP_X_REAL_IP')) or valid_ip(request.META.get('REMOTE_ADDR'))


def _touch_last_seen(user, ip=None):
    """Cheap presence heartbeat for the monitoring page, throttled so an
    active user isn't a DB write on every single API call.

    Uses a bare queryset .update(), not user.save(), so this never re-runs
    User.save()'s role -> is_staff/is_superuser sync on a hot path.
    """
    now = timezone.now()
    if user.last_seen and now - user.last_seen < LAST_SEEN_STALE_AFTER:
        return
    updates = {'last_seen': now}
    if ip:
        updates['last_seen_ip'] = ip
    type(user).objects.filter(pk=user.pk).update(**updates)


def password_fingerprint(user):
    """Short, non-reversible marker of the user's current password hash.

    Only a fingerprint is stored in the token: the hash itself never leaves the
    database, and 16 hex chars is far too little to attack the hash with while
    still being specific enough that any password change changes it.
    """
    raw = (user.password or '').encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


class PasswordBoundJWTAuthentication(JWTAuthentication):
    """Reject tokens issued before the user's current password."""

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            user, _validated_token = result
            _touch_last_seen(user, _client_ip(request))
        return result

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        claim = validated_token.get(PWD_CLAIM)

        # Tokens minted before this claim existed have no fingerprint. They are
        # accepted so the change does not log the whole field team out at once;
        # each is replaced by a bound token at its next refresh.
        if claim is None:
            return user

        if claim != password_fingerprint(user):
            raise InvalidToken('Password changed — please sign in again.')
        return user


def authenticate_header_or_query(request):
    """Authenticate via a normal Authorization header, falling back to a
    `?token=` query param — for the handful of download views a browser
    reaches via window.open()/a plain <a href>, where no request header can
    be set. Both paths go through this SAME PasswordBoundJWTAuthentication
    instance, so both get its is_active and password-fingerprint checks.

    Three call sites (MBTiles download, tile serving, field export) used to
    each hand-roll the query-param fallback as a bare
    User.objects.get(id=token['user_id']) — valid signature/expiry, but no
    is_active check and no password-fingerprint check, so a deactivated
    account or a token issued before a password change kept working via
    ?token= for the rest of its 12h life even though the header path
    correctly rejected it.
    """
    from rest_framework_simplejwt.exceptions import TokenError

    auth = PasswordBoundJWTAuthentication()
    try:
        result = auth.authenticate(request)
        if result:
            return result[0]
    except (InvalidToken, TokenError):
        pass

    token_str = request.query_params.get('token')
    if token_str:
        try:
            validated_token = auth.get_validated_token(token_str)
            return auth.get_user(validated_token)
        except Exception:
            pass
    return None


class PasswordBoundTokenRefreshSerializer(TokenRefreshSerializer):
    """Refuse to refresh a token that predates a password change.

    Without this the refresh endpoint would happily mint access tokens that the
    authentication class then rejects, which reads to the user as a session
    that half works.
    """

    def validate(self, attrs):
        data = super().validate(attrs)

        token = UntypedToken(attrs['refresh'])
        claim = token.get(PWD_CLAIM)
        if claim is None:
            return data   # pre-existing token, as above

        from django.contrib.auth import get_user_model
        User = get_user_model()
        try:
            user = User.objects.get(pk=token.get('user_id'))
        except User.DoesNotExist:
            raise InvalidToken('User no longer exists.')

        if claim != password_fingerprint(user):
            raise InvalidToken('Password changed — please sign in again.')
        if not user.is_active:
            raise InvalidToken('Account is disabled.')
        return data
