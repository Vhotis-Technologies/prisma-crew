from pathlib import Path
from datetime import timedelta
from urllib.parse import quote_plus, urlparse
import json
import os
import sys
import dj_database_url
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from google.oauth2 import service_account


BASE_DIR = Path(__file__).resolve().parent.parent

PRISMA_ENV = os.getenv('PRISMA_ENV', 'production').strip().lower()
IS_STAGING = PRISMA_ENV == 'staging'
# Docker image build runs collectstatic without secrets/env files — skip GCS for that step.
_IS_COLLECTSTATIC = any(
    arg == 'collectstatic' or arg.endswith('/collectstatic') for arg in sys.argv
)
# Staging shares one Redis (client_staging_redis); use separate logical DBs from client (0–2).
_DEFAULT_REDIS_HOST = 'client_staging_redis' if IS_STAGING else 'prisma_redis'

SECRET_KEY = os.getenv('DJANGO_SECRET_KEY')
# DEBUG must be explicitly enabled; defaults off so prod never ships traceback HTML.
DEBUG = os.getenv('DEBUG', '').strip().lower() in ('1', 'true', 'yes')

_DEFAULT_API = (
    'https://staging.crew.prismavalet.com'
    if IS_STAGING
    else 'https://crew.prismavalet.com'
)
BASE_URL = (
    os.getenv('BASE_URL') or os.getenv('DETAILER_ORIGIN') or _DEFAULT_API
).strip().rstrip('/')


def _origin_only(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return value.strip().rstrip("/")


def _split_origins(raw: str | None, fallback: list[str]) -> list[str]:
    sources = raw.split(",") if raw and raw.strip() else fallback
    seen: set[str] = set()
    out: list[str] = []
    for origin in sources:
        value = _origin_only(origin) if isinstance(origin, str) else ""
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


_STAGING_NGROK_CSRF_ORIGINS = [
    'https://*.ngrok-free.app',
    'https://*.ngrok.io',
    'https://*.ngrok.app',
]
_STAGING_NGROK_CORS_REGEXES = [
    r'^https://[\w-]+\.ngrok-free\.app$',
    r'^https://[\w-]+\.ngrok\.io$',
    r'^https://[\w-]+\.ngrok\.app$',
]


def _append_unique(dest: list[str], values: list[str]) -> None:
    for value in values:
        if value and value not in dest:
            dest.append(value)


_api_origin = _origin_only(BASE_URL)
CORS_ALLOWED_ORIGINS = _split_origins(
    os.getenv('CORS_ALLOWED_ORIGINS') or os.getenv('ALLOWED_ORIGINS'),
    [_api_origin],
)
CSRF_TRUSTED_ORIGINS = _split_origins(
    os.getenv('CSRF_TRUSTED_ORIGINS'),
    CORS_ALLOWED_ORIGINS,
)
_append_unique(CSRF_TRUSTED_ORIGINS, [_api_origin])
if IS_STAGING:
    _append_unique(CSRF_TRUSTED_ORIGINS, _STAGING_NGROK_CSRF_ORIGINS)
    CORS_ALLOWED_ORIGIN_REGEXES = list(_STAGING_NGROK_CORS_REGEXES)
CORS_ALLOW_CREDENTIALS = True

# Prefer ALLOWED_HOSTS; accept DJANGO_ALLOWED_HOSTS for older compose files.
# Never default to '*' — Host-header attacks / poisoned password-reset links.
_allowed_hosts_env = (
    os.getenv('ALLOWED_HOSTS') or os.getenv('DJANGO_ALLOWED_HOSTS') or ''
).strip()
if _allowed_hosts_env:
    ALLOWED_HOSTS = [h.strip() for h in _allowed_hosts_env.split(',') if h.strip()]
elif IS_STAGING:
    ALLOWED_HOSTS = [
        'staging.crew.prismavalet.com',
        'localhost',
        '127.0.0.1',
        'detailer_staging_server',
    ]
else:
    ALLOWED_HOSTS = [
        'crew.prismavalet.com',
        'localhost',
        '127.0.0.1',
        'detailer_server',
    ]
if IS_STAGING and '*' not in ALLOWED_HOSTS:
    for suffix in ('.ngrok-free.app', '.ngrok.io', '.ngrok.app'):
        if suffix not in ALLOWED_HOSTS:
            ALLOWED_HOSTS.append(suffix)

USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

INSTALLED_APPS = [
    'daphne',  # <-- Move this to the first position
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'main',
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'channels',
    'channels_redis',
    'storages',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'prisma.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

# Database
# https://docs.djangoproject.com/en/5.2/ref/settings/#databases
# DATABASE_URL or POSTGRES_* required (Postgres only for this project).


def _resolve_database_url():
    explicit = os.getenv('DATABASE_URL', '').strip()
    if explicit:
        return explicit
    user = os.getenv('POSTGRES_USER')
    password = os.getenv('POSTGRES_PASSWORD')
    host = os.getenv('POSTGRES_HOST')
    port = os.getenv('POSTGRES_PORT', '5432')
    db = os.getenv('POSTGRES_DB')
    if user and password and host and db:
        url = (
            f'postgresql://{quote_plus(user)}:{quote_plus(password)}'
            f'@{host}:{port}/{db}'
        )
        sslmode = os.getenv('POSTGRES_SSLMODE', '').strip()
        if sslmode:
            sep = '&' if '?' in url else '?'
            url = f'{url}{sep}sslmode={quote_plus(sslmode)}'
        return url
    return ''


_database_url = _resolve_database_url()
if not _database_url:
    raise ImproperlyConfigured(
        'Set DATABASE_URL or POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_HOST, and POSTGRES_DB '
        f'(PRISMA_ENV={PRISMA_ENV!r}).'
    )
DATABASES = {
    'default': dj_database_url.config(
        default=_database_url,
        conn_max_age=int(os.getenv('DATABASE_CONN_MAX_AGE', '0')),
    ),
}


def _gcs_raw_from_env(*env_names) -> str:
    for name in env_names:
        raw = (os.getenv(name) or '').strip()
        if raw:
            return raw
    names = ', '.join(env_names)
    raise ImproperlyConfigured(
        f'Set one of {names} to a service-account JSON blob or a credentials file path.'
    )


def _load_gcs_credentials(raw: str):
    """Accept a JSON blob or a path to a service-account file (resolve relative to BASE_DIR)."""
    value = raw.strip()
    if value.startswith('{'):
        return service_account.Credentials.from_service_account_info(
            json.loads(value),
            scopes=['https://www.googleapis.com/auth/cloud-platform'],
        )
    path = Path(value)
    if not path.is_file():
        path = BASE_DIR / value
    if not path.is_file():
        raise ImproperlyConfigured(f'GCS credentials file not found: {value}')
    return service_account.Credentials.from_service_account_file(
        str(path),
        scopes=['https://www.googleapis.com/auth/cloud-platform'],
    )


# Media storage. collectstatic only needs staticfiles — never load GCS secrets during image build.
_STATICFILES_STORAGE = {
    'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
}

if _IS_COLLECTSTATIC:
    STORAGES = {
        'default': {
            'BACKEND': 'django.core.files.storage.FileSystemStorage',
        },
        'staticfiles': _STATICFILES_STORAGE,
    }
elif IS_STAGING:
    GS_CREDENTIALS_STAGING = _load_gcs_credentials(
        _gcs_raw_from_env('GS_CREDENTIALS_STAGING_JSON', 'GS_CREDENTIALS_PATH_STAGING')
    )
    GS_BUCKET_NAME_STAGING = os.getenv('GS_BUCKET_NAME_STAGING', 'prisma_staging_bucket')
    GS_LOCATION_STAGING = os.getenv('GS_LOCATION_STAGING', 'detailer-app')
    STORAGES = {
        'default': {
            'BACKEND': 'storages.backends.gcloud.GoogleCloudStorage',
            'OPTIONS': {
                'bucket_name': GS_BUCKET_NAME_STAGING,
                'location': GS_LOCATION_STAGING,
                'credentials': GS_CREDENTIALS_STAGING,
                'default_acl': None,
            },
        },
        'staticfiles': _STATICFILES_STORAGE,
    }
else:
    GS_CREDENTIALS = _load_gcs_credentials(
        _gcs_raw_from_env(
            'GS_CREDENTIALS_JSON',
            'GS_CREDENTIALS_STAGING_JSON',
            'GS_CREDENTIALS_PATH',
        )
    )
    GS_BUCKET_NAME = (
        os.getenv('GS_BUCKET_NAME')
        or os.getenv('GS_BUCKET_NAME_STAGING')
        or 'prisma-valet-bucket'
    )
    GS_LOCATION = os.getenv('GS_LOCATION') or os.getenv('GS_LOCATION_STAGING') or 'detailer-app'
    MEDIA_URL = f'https://storage.googleapis.com/{GS_BUCKET_NAME}/{GS_LOCATION}/'
    MEDIA_ROOT = BASE_DIR / 'media'
    STORAGES = {
        'default': {
            'BACKEND': 'storages.backends.gcloud.GoogleCloudStorage',
            'OPTIONS': {
                'bucket_name': GS_BUCKET_NAME,
                'location': GS_LOCATION,
                'credentials': GS_CREDENTIALS,
                'default_acl': None,
            },
        },
        'staticfiles': _STATICFILES_STORAGE,
    }


# Password validation
# https://docs.djangoproject.com/en/5.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/5.2/topics/i18n/

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Europe/London'
USE_I18N = True
USE_TZ = True

_redis_host = os.getenv('REDIS_HOST', _DEFAULT_REDIS_HOST)
_redis_port = int(os.getenv('REDIS_PORT', '6379'))
_redis_password = (os.getenv('REDIS_PASSWORD') or '').strip()
if IS_STAGING:
    _redis_db_broker = int(os.getenv('REDIS_CELERY_BROKER_DB', '3'))
    _redis_db_result = int(os.getenv('REDIS_CELERY_RESULT_DB', '4'))
    _redis_db_cache = int(os.getenv('REDIS_CACHE_DB', '5'))
    _redis_db_channels = int(os.getenv('REDIS_CHANNELS_DB', '6'))
else:
    _redis_db_broker, _redis_db_result, _redis_db_cache = 0, 1, 2
    _redis_db_channels = 0


def _build_redis_url(db: int) -> str:
    """Build a redis:// URL, including requirepass when REDIS_PASSWORD is set."""
    if _redis_password:
        return (
            f'redis://:{quote_plus(_redis_password)}'
            f'@{_redis_host}:{_redis_port}/{db}'
        )
    return f'redis://{_redis_host}:{_redis_port}/{db}'


_redis_url_cache = os.getenv('REDIS_URL', '').strip() or _build_redis_url(_redis_db_cache)
_redis_url_broker = os.getenv('CELERY_BROKER_URL', '').strip() or _build_redis_url(_redis_db_broker)
_redis_url_result = os.getenv('CELERY_RESULT_BACKEND', '').strip() or _build_redis_url(_redis_db_result)
_redis_url_channels = os.getenv('REDIS_CHANNELS_URL', '').strip() or _build_redis_url(_redis_db_channels)

# Cache (for django-ratelimit; Redis shared with Celery/Channels, different DB index)
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': _redis_url_cache,
        'OPTIONS': {},
    },
}
RATELIMIT_USE_CACHE = 'default'

# REST Framework Configuration
_rest_renderers = ['rest_framework.renderers.JSONRenderer']
if IS_STAGING and DEBUG:
    _rest_renderers.append('rest_framework.renderers.BrowsableAPIRenderer')
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': tuple(_rest_renderers),
    'EXCEPTION_HANDLER': 'main.exception_handlers.prisma_exception_handler',
}


CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [
                {
                    "address": _redis_url_channels,
                    "socket_timeout": None,
                    "socket_connect_timeout": 10,
                    "retry_on_timeout": True,
                },
            ],
        },
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=120),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": False,
    "ALGORITHM": "HS256",
    "SIGNING_KEY": SECRET_KEY,
    "VERIFYING_KEY": "",
    "AUDIENCE": None,
    "ISSUER": None,
    "JSON_ENCODER": None,
    "JWK_URL": None,
    "LEEWAY": 0,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "AUTH_HEADER_NAME": "HTTP_AUTHORIZATION",
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
    "USER_AUTHENTICATION_RULE": "rest_framework_simplejwt.authentication.default_user_authentication_rule",
    "AUTH_TOKEN_CLASSES": ("rest_framework_simplejwt.tokens.AccessToken",),
    "TOKEN_TYPE_CLAIM": "token_type",
    "TOKEN_USER_CLASS": "rest_framework_simplejwt.models.TokenUser",
    "JTI_CLAIM": "jti",
    "SLIDING_TOKEN_REFRESH_EXP_CLAIM": "refresh_exp",
    "SLIDING_TOKEN_LIFETIME": timedelta(minutes=60),
    "SLIDING_TOKEN_REFRESH_LIFETIME": timedelta(days=1),
    "TOKEN_OBTAIN_SERIALIZER": "rest_framework_simplejwt.serializers.TokenObtainPairSerializer",
    "TOKEN_REFRESH_SERIALIZER": "rest_framework_simplejwt.serializers.TokenRefreshSerializer",
    "TOKEN_VERIFY_SERIALIZER": "rest_framework_simplejwt.serializers.TokenVerifySerializer",
    "TOKEN_BLACKLIST_SERIALIZER": "rest_framework_simplejwt.serializers.TokenBlacklistSerializer",
    "SLIDING_TOKEN_OBTAIN_SERIALIZER": "rest_framework_simplejwt.serializers.TokenObtainSlidingSerializer",
    "SLIDING_TOKEN_REFRESH_SERIALIZER": "rest_framework_simplejwt.serializers.TokenRefreshSlidingSerializer",
}

CELERY_BEAT_SCHEDULE = {
    # 'Job starting soon' reminder disabled: was causing notifications with no job / duplicates.
    # Previously: 'check-upcoming-jobs' ran main.tasks.check_upcoming_jobs (crontab every 15 min).
    'send-daily-schedule': {
        'task': 'main.tasks.check_daily_schedule',
        'schedule': crontab(hour=7, minute=0),  # Daily at 7 AM
    },
}


CELERY_BROKER_URL = _redis_url_broker
CELERY_RESULT_BACKEND = _redis_url_result
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = TIME_ZONE
CELERY_DEFAULT_QUEUE = 'detailer_queue'
CELERY_TASK_DEFAULT_QUEUE = 'detailer_queue'
CELERY_WORKER_CONCURRENCY = os.getenv('CELERY_WORKER_CONCURRENCY', '1')

# Auth model for the detailer database
AUTH_USER_MODEL = 'main.User'

# Static files configuration
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [
    BASE_DIR / 'static',
]

# Whitenoise configuration
WHITENOISE_USE_FINDERS = DEBUG



DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Legacy SMTP settings. Transactional mail is sent through Microsoft Graph
# (main.util.graph_mail), not this backend.
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
EMAIL_HOST = os.getenv('EMAIL_HOST')
EMAIL_PORT = 587
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD')
EMAIL_USE_TLS = True
EMAIL_USE_SSL = False
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL')

# Microsoft Graph transactional mail (see main.util.graph_mail).
# GRAPH_USER is the real mailbox in POST /users/{GRAPH_USER}/sendMail.
# GRAPH_FROM_* is the visible From alias (tenant send-from-alias must be on).
# Client id, secret, and tenant id stay in the environment; graph_mail reads them directly.
GRAPH_USER = os.getenv('GRAPH_USER')
GRAPH_FROM_EMAIL = os.getenv('GRAPH_FROM_EMAIL', 'noreply@prismavalet.com')
GRAPH_FROM_NAME = os.getenv('GRAPH_FROM_NAME', 'Prisma Car Care')
GRAPH_REPLY_TO = os.getenv('GRAPH_REPLY_TO', 'support@prismavalet.com')

ASGI_APPLICATION = "prisma.asgi.application"


# Ensure log directory exists to prevent FileHandler failures in containers
LOG_DIR = BASE_DIR / 'logs'
os.makedirs(LOG_DIR, exist_ok=True)

SUPPORT_INTERNAL_API_KEY = (os.getenv('SUPPORT_INTERNAL_API_KEY') or '').strip()
SUPPORT_API_URL = (os.getenv('SUPPORT_API_URL') or '').strip()
# Shared secret from the client server (header X-Client-Internal-Key).
CLIENT_SERVER_SECRET = (os.getenv('CLIENT_SERVER_SECRET') or '').strip()
FIELD_ENCRYPTION_KEY = (os.getenv('FIELD_ENCRYPTION_KEY') or '').strip()
# Google Places proxy for address autocomplete/details (detailer app).
GOOGLE_PLACES_API_KEY = os.getenv('GOOGLE_PLACES_API_KEY', '')
# Routes API for drive-time gaps. Falls back to the Places key when unset.
GOOGLE_ROUTES_API_KEY = os.getenv('GOOGLE_ROUTES_API_KEY', '')


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == '':
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or '').strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or '').strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# Drive-time gaps between home jobs. Flag off restores the old fixed 30 minutes.
DRIVE_TIME_GAPS_ENABLED = _env_bool('DRIVE_TIME_GAPS_ENABLED', True)
DRIVE_TIME_CUSHION_MINUTES = _env_int('DRIVE_TIME_CUSHION_MINUTES', 5)
DRIVE_TIME_ROUND_TO_MINUTES = _env_int('DRIVE_TIME_ROUND_TO_MINUTES', 5)
DRIVE_TIME_MIN_MINUTES = _env_int('DRIVE_TIME_MIN_MINUTES', 15)
DRIVE_TIME_MAX_MINUTES = _env_int('DRIVE_TIME_MAX_MINUTES', 120)
DRIVE_TIME_FALLBACK_MINUTES = _env_int('DRIVE_TIME_FALLBACK_MINUTES', 30)
DRIVE_TIME_TIMEOUT_SECONDS = _env_float('DRIVE_TIME_TIMEOUT_SECONDS', 4)
DRIVE_TIME_CACHE_TTL_SECONDS = _env_int('DRIVE_TIME_CACHE_TTL_SECONDS', 3600)
DRIVE_TIME_COORD_DECIMALS = _env_int('DRIVE_TIME_COORD_DECIMALS', 3)
DRIVE_TIME_HAVERSINE_ROAD_FACTOR = _env_float('DRIVE_TIME_HAVERSINE_ROAD_FACTOR', 1.4)
DRIVE_TIME_URBAN_SPEED_KMH = _env_float('DRIVE_TIME_URBAN_SPEED_KMH', 25)
SLOT_STEP_MINUTES = _env_int('SLOT_STEP_MINUTES', 15)

# Pricing / tax: single source of truth is main.utils.business_constants
# (VAT 13.5%, travel surcharge EUR 10). Do not hard-code these elsewhere.

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'file': {
            'level': 'INFO',
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': BASE_DIR / 'logs' / 'django.log',
            'maxBytes': 20 * 1024 * 1024,
            'backupCount': 5,
            'formatter': 'verbose',
        },
        'error_file': {
            'level': 'ERROR',
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': BASE_DIR / 'logs' / 'django_error.log',
            'maxBytes': 20 * 1024 * 1024,
            'backupCount': 5,
            'formatter': 'verbose',
        },
        'console': {
            'level': 'INFO',
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
        },
    },
    'root': {
        'handlers': ['console', 'file', 'error_file'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console', 'file', 'error_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console', 'file', 'error_file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'django.security': {
            'handlers': ['console', 'file', 'error_file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'main': {
            'handlers': ['console', 'file', 'error_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'main.observability': {
            'handlers': ['console', 'file', 'error_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'main.views.booking': {
            'handlers': ['console', 'file', 'error_file'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}