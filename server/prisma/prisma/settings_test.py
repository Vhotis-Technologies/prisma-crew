"""
Lightweight Django settings for local/CI tests.

No Postgres, Redis, GCS, or other external services required.
Use via: ``DJANGO_SETTINGS_MODULE=prisma.settings_test``.
"""
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "test-secret-key-not-for-production"
DEBUG = True
ALLOWED_HOSTS = ["*"]
PRISMA_ENV = "test"
IS_STAGING = False
BASE_URL = "http://testserver"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "main",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "prisma.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "prisma-test-cache",
    }
}
RATELIMIT_USE_CACHE = "default"

AUTH_PASSWORD_VALIDATORS = []
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Europe/London"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "test_media"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "main.User"

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",),
    "EXCEPTION_HANDLER": "main.exception_handlers.prisma_exception_handler",
}
GOOGLE_PLACES_API_KEY = ""
GOOGLE_ROUTES_API_KEY = ""
DRIVE_TIME_GAPS_ENABLED = True
DRIVE_TIME_CUSHION_MINUTES = 5
DRIVE_TIME_ROUND_TO_MINUTES = 5
DRIVE_TIME_MIN_MINUTES = 15
DRIVE_TIME_MAX_MINUTES = 120
DRIVE_TIME_FALLBACK_MINUTES = 30
DRIVE_TIME_TIMEOUT_SECONDS = 4
DRIVE_TIME_CACHE_TTL_SECONDS = 3600
DRIVE_TIME_COORD_DECIMALS = 3
DRIVE_TIME_HAVERSINE_ROAD_FACTOR = 1.4
DRIVE_TIME_URBAN_SPEED_KMH = 25
SLOT_STEP_MINUTES = 15

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "ROTATE_REFRESH_TOKENS": False,
    "BLACKLIST_AFTER_ROTATION": False,
    "SIGNING_KEY": SECRET_KEY,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
# Legacy SMTP from-address. Transactional mail uses the Graph identity below.
DEFAULT_FROM_EMAIL = "test@prismavalet.com"
GRAPH_USER = "support@prismavalet.com"
GRAPH_FROM_EMAIL = "noreply@prismavalet.com"
GRAPH_FROM_NAME = "Prisma Car Care"
GRAPH_REPLY_TO = "support@prismavalet.com"

# Celery: run tasks inline; no broker needed.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"

SUPPORT_INTERNAL_API_KEY = "test-support-key"
SUPPORT_API_URL = "http://support.test"
CLIENT_SERVER_SECRET = "test-client-secret"
FIELD_ENCRYPTION_KEY = ""

LOGGING = {
    "version": 1,
    "disable_existing_loggers": True,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
}
