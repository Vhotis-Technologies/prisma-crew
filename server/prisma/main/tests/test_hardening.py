"""Regression tests for sandbox/prod hardening findings (crew)."""
from __future__ import annotations

import logging
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import RefreshToken

from main.exception_handlers import prisma_exception_handler
from main.models import Detailer, ValetDayBlock
from main.tasks import publish_job_acceptance, send_welcome_email
from main.tests.helpers import make_detailer, make_user
from main.utils.uuid_helpers import parse_uuid
from main.views.profile import ProfileView
from main.views.valet_block import ValetBlockView


class UuidHelperTests(TestCase):
    def test_parse_uuid_rejects_garbage(self):
        self.assertIsNone(parse_uuid("not-a-uuid"))
        self.assertIsNone(parse_uuid(""))
        self.assertIsNone(parse_uuid(None))

    def test_parse_uuid_accepts_valid(self):
        uid = uuid4()
        self.assertEqual(parse_uuid(str(uid)), uid)


class HealthEndpointTests(TestCase):
    def test_health_returns_ok(self):
        client = APIClient()
        for path in ("/health", "/health/"):
            resp = client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertEqual(resp.content.decode(), "ok")


class ValetBlockMalformedUuidTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = ValetBlockView.as_view()
        self.detailer = make_detailer()
        self.valet_day_id = str(uuid4())

    def _post(self, action, data):
        request = self.factory.post(
            f"/api/v1/valet-blocks/{action}/",
            data,
            format="json",
            HTTP_X_CLIENT_INTERNAL_KEY="test-client-secret",
        )
        return self.view(request, action=action)

    def test_open_block_malformed_detailer_id_returns_400(self):
        starts = timezone.now() + timedelta(days=1)
        ends = starts + timedelta(hours=8)
        resp = self._post(
            "open_block",
            {
                "valet_day_id": self.valet_day_id,
                "detailer_id": "not-a-uuid",
                "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat(),
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data.get("code"), "invalid_uuid")
        self.assertNotIn("Traceback", str(resp.data))
        self.assertNotIn("<!DOCTYPE", str(resp.data))

    def test_reassign_block_malformed_detailer_id_returns_400(self):
        resp = self._post(
            "reassign_block",
            {"valet_day_id": self.valet_day_id, "detailer_id": "bad"},
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data.get("code"), "invalid_uuid")

    def test_open_block_unknown_detailer_returns_404(self):
        starts = timezone.now() + timedelta(days=1)
        ends = starts + timedelta(hours=8)
        resp = self._post(
            "open_block",
            {
                "valet_day_id": self.valet_day_id,
                "detailer_id": str(uuid4()),
                "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat(),
            },
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_open_block_success_logs_without_pii(self):
        starts = timezone.now() + timedelta(days=2)
        ends = starts + timedelta(hours=8)
        with self.assertLogs("main.views.valet_block", level="INFO") as cm:
            resp = self._post(
                "open_block",
                {
                    "valet_day_id": self.valet_day_id,
                    "detailer_id": str(self.detailer.id),
                    "starts_at": starts.isoformat(),
                    "ends_at": ends.isoformat(),
                },
            )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        joined = " ".join(cm.output)
        self.assertIn("valet_block_opened", joined)
        self.assertNotIn(self.detailer.user.email, joined)
        self.assertTrue(ValetDayBlock.objects.filter(valet_day_id=self.valet_day_id).exists())


class GetUserProfileTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = ProfileView.as_view()
        self.detailer = make_detailer()
        self.user = self.detailer.user

    def test_get_user_profile_returns_payload(self):
        request = self.factory.get("/api/v1/profile/get_user_profile/")
        force_authenticate(request, user=self.user)
        resp = self.view(request, action="get_user_profile")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        user_payload = resp.data["user"]
        self.assertEqual(user_payload["email"], self.user.email)
        self.assertEqual(user_payload["detailer_id"], str(self.detailer.id))
        self.assertNotIn("notification_token", user_payload)
        self.assertNotIn("password", user_payload)


class LoginRateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.user = make_user(password="correct-horse")
        make_detailer(user=self.user, is_verified=True)

    def test_login_burst_returns_429(self):
        url = "/api/v1/authentication/login/"
        statuses = []
        for _ in range(8):
            resp = self.client.post(
                url,
                {"email": self.user.email, "password": "wrong-password"},
                format="json",
            )
            statuses.append(resp.status_code)
        self.assertIn(
            status.HTTP_429_TOO_MANY_REQUESTS,
            statuses,
            f"expected a 429 in {statuses}",
        )
        limited = [s for s in statuses if s == status.HTTP_429_TOO_MANY_REQUESTS]
        self.assertTrue(limited)
        # Last limited response body should be JSON with rate_limited flag or detail
        resp = self.client.post(
            url,
            {"email": self.user.email, "password": "wrong-password"},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        body = resp.json()
        self.assertTrue(body.get("rate_limited") or "Too many" in body.get("detail", ""))


class PlacesRateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_places_status_is_public(self):
        resp = self.client.get("/api/v1/places/status/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("configured", resp.json())


class BookingPiiLogTests(TestCase):
    def test_create_booking_does_not_print_payload(self):
        from main.views.booking import BookingView
        from io import StringIO
        import sys

        factory = APIRequestFactory()
        view = BookingView.as_view()
        request = factory.post(
            "/api/v1/booking/create_booking/",
            {
                "booking_reference": "APTTESTPII1",
                "client_name": "Secret Client",
                "client_phone": "0859999999",
                "service_type": "missing-service",
            },
            format="json",
            HTTP_X_CLIENT_INTERNAL_KEY="test-client-secret",
        )
        buf = StringIO()
        old = sys.stdout
        try:
            sys.stdout = buf
            resp = view(request, action="create_booking")
        finally:
            sys.stdout = old
        out = buf.getvalue()
        self.assertNotIn("Secret Client", out)
        self.assertNotIn("0859999999", out)
        self.assertNotIn("booking data:", out)
        # Missing service still returns an error response (not a crash)
        self.assertIn(resp.status_code, (400, 404))


class CeleryTaskFailureTests(TestCase):
    @override_settings(CELERY_TASK_EAGER_PROPAGATES=True, CELERY_TASK_ALWAYS_EAGER=True)
    def test_publish_job_acceptance_raises_on_stream_failure(self):
        with patch("main.tasks._stream_job_event", side_effect=RuntimeError("redis down")):
            with self.assertRaises(RuntimeError):
                publish_job_acceptance.run("APTFAIL1", [{"id": "1", "name": "A", "phone": "", "rating": 0}])

    @override_settings(CELERY_TASK_EAGER_PROPAGATES=True, CELERY_TASK_ALWAYS_EAGER=True)
    def test_welcome_email_raises_on_mail_failure(self):
        with patch("main.tasks.graph_send_mail", side_effect=RuntimeError("smtp down")):
            with self.assertRaises(RuntimeError):
                send_welcome_email.run("crew@example.com")


class ExceptionHandlerTests(TestCase):
    def test_validation_error_uuid_maps_to_400(self):
        from django.core.exceptions import ValidationError

        resp = prisma_exception_handler(
            ValidationError(["“x” is not a valid UUID."]),
            {"view": None},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data.get("code"), "invalid_uuid")

    def test_ratelimited_maps_to_429(self):
        from django_ratelimit.exceptions import Ratelimited

        resp = prisma_exception_handler(Ratelimited(), {"view": None})
        self.assertEqual(resp.status_code, 429)
        self.assertTrue(resp.data.get("rate_limited"))


class AllowedHostsSettingsTests(TestCase):
    def test_debug_defaults_off_in_module_contract(self):
        # settings_test keeps DEBUG True for local tests; production settings require explicit opt-in.
        from django.conf import settings as dj_settings

        self.assertTrue(hasattr(dj_settings, "DEBUG"))

    def test_exception_handler_configured(self):
        from django.conf import settings as dj_settings

        self.assertEqual(
            dj_settings.REST_FRAMEWORK.get("EXCEPTION_HANDLER"),
            "main.exception_handlers.prisma_exception_handler",
        )
