"""Support local overlay: filesystem media."""
from pathlib import Path

from prisma.settings import *  # noqa: F403

_MEDIA_ROOT = Path("/agent/repos/prisma-local/media/support")
_MEDIA_ROOT.mkdir(parents=True, exist_ok=True)

MEDIA_ROOT = _MEDIA_ROOT
MEDIA_URL = "/media/"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": str(_MEDIA_ROOT)},
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
