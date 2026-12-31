"""Client local overlay: filesystem media + optional Stripe stub."""
from pathlib import Path

from prisma.settings import *  # noqa: F403

_MEDIA_ROOT = Path("/agent/repos/prisma-local/media/client")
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

# Install Stripe stub when PRISMA_STRIPE_STUB=1 (no live/test Stripe account required).
import os

if os.getenv("PRISMA_STRIPE_STUB", "").strip() in ("1", "true", "yes"):
    from e2e_local_settings.stripe_stub import install_stripe_stub

    install_stripe_stub()
