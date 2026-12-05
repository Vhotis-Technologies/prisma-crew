"""
JSON-safe exception handlers for DRF and Django.

Maps rate-limit and bad-UUID ValidationError cases to clean 429/400 JSON,
and avoids DEBUG HTML / filesystem path leaks on production 500s.
"""
from __future__ import annotations

import logging
import uuid

from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import JsonResponse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger("main.exceptions")


def _is_uuid_validation_error(exc: DjangoValidationError) -> bool:
    messages = []
    if hasattr(exc, "messages"):
        messages.extend(str(m) for m in exc.messages)
    messages.append(str(exc))
    blob = " ".join(messages).lower()
    return "uuid" in blob or "valid uuid" in blob


def prisma_exception_handler(exc, context):
    """
    DRF exception handler: UUID ValidationError → 400, Ratelimited → 429.
    """
    try:
        from django_ratelimit.exceptions import Ratelimited
    except ImportError:  # pragma: no cover
        Ratelimited = tuple()  # type: ignore

    if Ratelimited and isinstance(exc, Ratelimited):
        return Response(
            {"detail": "Too many requests. Try again later.", "rate_limited": True},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    if isinstance(exc, DjangoValidationError):
        if _is_uuid_validation_error(exc):
            return Response(
                {"error": "Invalid identifier.", "code": "invalid_uuid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {"error": "Invalid request.", "code": "validation_error"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    response = drf_exception_handler(exc, context)
    if response is not None:
        return response

    # Unhandled exception: log with opaque id; never return traceback to clients.
    error_id = uuid.uuid4().hex[:12]
    view = context.get("view")
    view_name = type(view).__name__ if view is not None else "unknown"
    logger.exception("unhandled_api_error error_id=%s view=%s", error_id, view_name)
    return Response(
        {"error": "Internal server error.", "error_id": error_id},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def ratelimited_handler403(request, exception=None):
    """
    Django ``handler403``: convert django-ratelimit ``Ratelimited`` to JSON 429.
    """
    try:
        from django_ratelimit.exceptions import Ratelimited
    except ImportError:  # pragma: no cover
        Ratelimited = tuple()  # type: ignore

    if Ratelimited and isinstance(exception, Ratelimited):
        return JsonResponse(
            {"detail": "Too many requests. Try again later.", "rate_limited": True},
            status=429,
        )
    return JsonResponse({"detail": "Forbidden."}, status=403)


def json_handler500(request):
    """Production 500 handler: opaque JSON, no DEBUG HTML or file paths."""
    error_id = uuid.uuid4().hex[:12]
    logger.error("unhandled_server_error error_id=%s path=%s", error_id, getattr(request, "path", ""))
    return JsonResponse(
        {"error": "Internal server error.", "error_id": error_id},
        status=500,
    )
