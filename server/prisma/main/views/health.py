"""Lightweight liveness probe for Docker / load balancers."""
from django.http import HttpResponse
from django.views import View


class HealthView(View):
    """Return plain-text ``ok`` without touching the database."""

    authentication_classes = []  # unused for Django View; kept for clarity
    http_method_names = ["get", "head"]

    def get(self, request, *args, **kwargs):
        return HttpResponse("ok", content_type="text/plain", status=200)

    def head(self, request, *args, **kwargs):
        return HttpResponse(status=200)
