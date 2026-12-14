"""
Django settings for Geo-Crop Collector
PostgreSQL + PostGIS | JWT Auth | MBTiles upload | Device Sync
"""
import os
from pathlib import Path
from datetime import timedelta

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env natively since we aren't using docker-compose anymore
env_file = BASE_DIR / '.env'
if env_file.exists():
    with open(env_file, 'r') as f:
        for line in f:
            if line.strip() and not line.startswith('#'):
                k, v = line.strip().split('=', 1)
                os.environ.setdefault(k, v)

# ─── Adaptive capacity (auto-set by deploy.sh via capacity.py) ───────────────
from geo_crop import capacity as _cap

GEOJSON_MAX_FEATURES = int(os.environ.get('GEOJSON_MAX_FEATURES', _cap.GEOJSON_MAX_FEATURES))
EXPORT_MAX_ROWS      = int(os.environ.get('EXPORT_MAX_ROWS',      _cap.EXPORT_MAX_ROWS))
SYNC_PULL_MAX_ROWS   = int(os.environ.get('SYNC_PULL_MAX_ROWS',   _cap.SYNC_PULL_MAX_ROWS))
ITERATOR_CHUNK_SIZE  = int(os.environ.get('ITERATOR_CHUNK_SIZE',  _cap.ITERATOR_CHUNK_SIZE))

# ─── Security ────────────────────────────────────────────────────────────────
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', 'change-me-in-production')
DEBUG = os.environ.get('DJANGO_DEBUG', 'False') == 'True'
ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', 'localhost 127.0.0.1').split()

# Public hostname the monitoring page checks for domain-registration and
# SSL-certificate expiry (see apps/monitoring/urls.py). Not necessarily the
# first entry in ALLOWED_HOSTS, so it's explicit rather than inferred.
MONITORED_DOMAIN = os.environ.get('MONITORED_DOMAIN', 'app.your-domain.com')

# Nginx terminates TLS and forwards over plain HTTP. Without this Django thinks
# every request is insecure and build_absolute_uri() hands clients http:// tile
# and photo URLs, which an https:// page then blocks as mixed content.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Cookies are only used by the Django admin portal, which is HTTPS-only in
# production (nginx redirects 80 → 443). Left off in DEBUG so local plain-HTTP
# development still works.
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE    = not DEBUG

# ─── Apps ─────────────────────────────────────────────────────────────────────
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.gis',           # PostGIS support
    'django_otp',
    'django_otp.plugins.otp_totp',

    # Third-party
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'django_filters',

    # Local
    'apps.accounts',
    'apps.fields',
    'apps.mbtiles',
    'apps.sync',
    'apps.monitoring',
    'apps.security',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django_otp.middleware.OTPMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'geo_crop.middleware.DisableInspectMiddleware',
    'apps.security.middleware.SecurityWatchMiddleware',
]

ROOT_URLCONF = 'geo_crop.urls'
WSGI_APPLICATION = 'geo_crop.wsgi.application'
AUTH_USER_MODEL = 'accounts.User'

TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [BASE_DIR / 'templates'],
    'APP_DIRS': True,
    'OPTIONS': {
        'context_processors': [
            'django.template.context_processors.debug',
            'django.template.context_processors.request',
            'django.contrib.auth.context_processors.auth',
            'django.contrib.messages.context_processors.messages',
        ],
    },
}]

# ─── Database (PostGIS) ───────────────────────────────────────────────────────
DATABASES = {
    'default': {
        'ENGINE': 'django.contrib.gis.db.backends.postgis',
        'NAME':     os.environ.get('DB_NAME',     'geocrop'),
        'USER':     os.environ.get('DB_USER',     'geocrop'),
        'PASSWORD': os.environ.get('DB_PASSWORD', 'geocrop'),
        'HOST':         os.environ.get('DB_HOST',     'localhost'),
        'PORT':         os.environ.get('DB_PORT',     '5432'),
        'CONN_MAX_AGE': 60,
    }
}

# ─── DRF + JWT ────────────────────────────────────────────────────────────────
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        # Long-lived tokens that a password change invalidates.
        'apps.accounts.auth.PasswordBoundJWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': int(os.environ.get('PAGE_SIZE', _cap.PAGE_SIZE)),
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': os.environ.get('THROTTLE_ANON', _cap.THROTTLE_ANON),
        'user': os.environ.get('THROTTLE_USER', _cap.THROTTLE_USER),
        # Separate, IP-keyed scopes for LoginView/RegisterView — the anon rate
        # above scales with server capacity and is shared across every
        # unauthenticated endpoint, so on a bigger box it's too loose to slow
        # a credential-stuffing run against login specifically.
        'login':    os.environ.get('THROTTLE_LOGIN', '20/min'),
        'register': os.environ.get('THROTTLE_REGISTER', '10/min'),
    },
}

# Sessions are ended by a password change, not by the clock — see
# apps.accounts.auth. Collectors spend days out of signal, and an expiry that
# lands mid-survey strands them at a login form they cannot submit.
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME':  timedelta(hours=int(os.environ.get('JWT_ACCESS_HOURS', 12))),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=int(os.environ.get('JWT_REFRESH_DAYS', 365))),

    # Rotation is OFF deliberately. With rotation plus blacklisting, a refresh
    # whose response is lost — a dropped connection, or two requests refreshing
    # at once — leaves the device holding a token the server has already
    # retired, and the next call logs the collector out for good. That is the
    # daily re-login: not the lifetime expiring, but rotation racing a bad
    # network. A stable long-lived refresh token has no such failure mode.
    'ROTATE_REFRESH_TOKENS':  False,
    'BLACKLIST_AFTER_ROTATION': False,

    'AUTH_HEADER_TYPES': ('Bearer',),
}

# ─── CORS ─────────────────────────────────────────────────────────────────────
# DEBUG=True: allow any origin (local dev). DEBUG=False: never wildcard; set
# CORS_ALLOWED_ORIGINS to a comma-separated list of front-end origins (https://…).
_cors_origins_env = (os.environ.get('CORS_ALLOWED_ORIGINS') or '').strip()
if DEBUG:
    CORS_ALLOW_ALL_ORIGINS = True
elif _cors_origins_env:
    CORS_ALLOW_ALL_ORIGINS = False
    CORS_ALLOWED_ORIGINS = [o.strip() for o in _cors_origins_env.split(',') if o.strip()]
else:
    CORS_ALLOW_ALL_ORIGINS = False
    CORS_ALLOWED_ORIGINS = []
CORS_ALLOW_CREDENTIALS = True

# ─── Static & Media ───────────────────────────────────────────────────────────
STATIC_URL  = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
MEDIA_URL   = '/media/'
MEDIA_ROOT  = BASE_DIR / 'media'

# MBTiles stored inside MEDIA_ROOT/mbtiles/
MBTILES_ROOT = MEDIA_ROOT / 'mbtiles'
MBTILES_MAX_SIZE_MB = int(os.environ.get('MBTILES_MAX_SIZE_MB', _cap.MBTILES_MAX_SIZE_MB))

# ─── i18n ─────────────────────────────────────────────────────────────────────
LANGUAGE_CODE = 'en-us'
TIME_ZONE     = 'UTC'
USE_I18N      = True
USE_TZ        = True

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ─── Upload limits ────────────────────────────────────────────────────────────
# FILE uploads (MBTiles basemaps, GeoJSON/GPKG/KML route overlays) are
# DELIBERATELY UNLIMITED IN SIZE — collectors carry multi-GB basemaps on-device
# and no view enforces a byte cap. Nginx sets client_max_body_size 0 to match.
#
# DATA_UPLOAD_MAX_MEMORY_SIZE does NOT apply to multipart file data: Django
# computes it "against the total request size excluding any file upload data",
# so uploading a 40 GB .mbtiles is unaffected by it.
#
# Note it also does NOT bound DRF's JSON endpoints — DRF reads the WSGI stream
# directly rather than going through request.body, so this check never runs for
# /api/sync/push/. Byte-level enforcement for that lives in nginx
# (client_max_body_size on the push location); the app-level guard is
# SYNC_PUSH_MAX_ENTRIES below. This setting still covers classic form posts
# such as the Django admin.
DATA_UPLOAD_MAX_MEMORY_SIZE  = int(os.environ.get(
    'MAX_JSON_BODY_MB', _cap.MAX_JSON_BODY_MB)) * 1024 * 1024

# Number of file PARTS per request (not their size). Generous enough for a
# multi-photo field upload; stops a request with millions of empty parts.
DATA_UPLOAD_MAX_NUMBER_FILES = int(os.environ.get('MAX_UPLOAD_FILE_PARTS', 1000))

# Spill-to-disk threshold, NOT a cap. Files larger than this stream to a temp
# file instead of being buffered in memory — this is what keeps big MBTiles
# uploads cheap. Raising it costs RAM; lowering it costs disk I/O.
FILE_UPLOAD_MAX_MEMORY_SIZE  = 10 * 1024 * 1024  # 10 MB

# Max entries a client should put in one /api/sync/push/ request.
SYNC_PUSH_MAX_ENTRIES = int(os.environ.get(
    'SYNC_PUSH_MAX_ENTRIES', _cap.SYNC_PUSH_MAX_ENTRIES))

# ─── Password validation ──────────────────────────────────────────────────────
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# ─── Email (SMTP) ────────────────────────────────────────────────────────────
EMAIL_BACKEND       = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST          = os.environ.get('EMAIL_HOST', 'smtp.example.com')
EMAIL_PORT          = int(os.environ.get('EMAIL_PORT', 587))
EMAIL_USE_TLS       = True
EMAIL_HOST_USER     = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL  = os.environ.get('DEFAULT_FROM_EMAIL', 'noreply@app.your-domain.com')

# Where new-registration notifications are sent.
REGISTRATION_NOTIFY_EMAIL = os.environ.get('REGISTRATION_NOTIFY_EMAIL', '')

# Public base URL used in outgoing email links.
SITE_URL = os.environ.get('SITE_URL', 'https://app.your-domain.com')

# ─── Admin portal security ───────────────────────────────────────────────────
# URL prefix of the Django admin. Set a hard-to-guess value in production via DJANGO_ADMIN_PATH.
ADMIN_PATH = os.environ.get('DJANGO_ADMIN_PATH', 'admin').strip('/')

# Alert-only intrusion detection (apps.security). Comma-separated recipients.
SECURITY_ALERT_EMAILS = [e.strip() for e in os.environ.get(
    'SECURITY_ALERT_EMAILS', REGISTRATION_NOTIFY_EMAIL).split(',') if e.strip()]

# TOTP 2FA for every account that can open the admin portal. Leave off until
# each admin is enrolled (`manage.py add_totp <username>`), or they are locked out.
ADMIN_REQUIRE_2FA = os.environ.get('ADMIN_REQUIRE_2FA', 'false').lower() == 'true'
OTP_TOTP_ISSUER = 'ZINGSA GeoCrop'
