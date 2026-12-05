"""Shared factories and fixtures for backend tests."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.utils import timezone

from main.models import Detailer, Job, ServiceType, User

# Near the Spire of Dublin (inside free zone).
SPIRE_AREA_LAT = 53.3498
SPIRE_AREA_LNG = -6.2603

# ~30 km north of Spire (surcharge zone).
SURCHARGE_ZONE_LAT = 53.6200
SURCHARGE_ZONE_LNG = -6.2603

# Far outside service area (~100 km).
OUT_OF_AREA_LAT = 54.2500
OUT_OF_AREA_LNG = -6.2603


def make_user(**overrides) -> User:
    """Create a detailer app user with unique email/phone."""
    suffix = uuid4().hex[:8]
    defaults = {
        "email": f"crew-{suffix}@example.com",
        "first_name": "Test",
        "last_name": "Detailer",
        "phone": f"08{suffix[:8]}",
        "is_detailer": True,
    }
    defaults.update(overrides)
    password = defaults.pop("password", "test-pass-123")
    with patch("main.models.send_welcome_email.delay"):
        user = User.objects.create_user(password=password, **defaults)
    return user


def make_detailer(**overrides) -> Detailer:
    """Create an active, verified, available detailer near the Spire."""
    user = overrides.pop("user", None) or make_user()
    defaults = {
        "user": user,
        "city": "Dublin",
        "country": "Ireland",
        "latitude": SPIRE_AREA_LAT + 0.01,
        "longitude": SPIRE_AREA_LNG + 0.01,
        "is_active": True,
        "is_verified": True,
        "is_available": True,
        "rating": 4.5,
    }
    defaults.update(overrides)
    return Detailer.objects.create(**defaults)


def make_service_type(**overrides) -> ServiceType:
    """Create a catalog service type."""
    suffix = uuid4().hex[:6]
    defaults = {
        "name": f"Exterior Wash {suffix}",
        "duration": 60,
        "price": 49.0,
    }
    defaults.update(overrides)
    return ServiceType.objects.create(**defaults)


def future_appointment(days: int = 2, hour: int = 10, minute: int = 0) -> datetime:
    """Aware Europe/London datetime a few days ahead."""
    day = timezone.localdate() + timedelta(days=days)
    return datetime(
        day.year,
        day.month,
        day.day,
        hour,
        minute,
        tzinfo=ZoneInfo("Europe/London"),
    )


def make_job(detailer: Detailer | None = None, **overrides) -> Job:
    """Create a job assigned to a detailer."""
    detailer = detailer or make_detailer()
    service = overrides.pop("service_type", None) or make_service_type()
    appt = overrides.pop("appointment_date", None) or future_appointment()
    appt_time = overrides.pop("appointment_time", None) or time(appt.hour, appt.minute)
    defaults = {
        "booking_reference": f"BK-{uuid4().hex[:10].upper()}",
        "primary_detailer": detailer,
        "service_type": service,
        "client_name": "Client Name",
        "client_phone": "0850000000",
        "vehicle_registration": "191-D-12345",
        "vehicle_make": "Toyota",
        "vehicle_model": "Corolla",
        "vehicle_color": "Blue",
        "address": "1 O'Connell Street",
        "city": "Dublin",
        "post_code": "D01",
        "country": "Ireland",
        "latitude": SPIRE_AREA_LAT,
        "longitude": SPIRE_AREA_LNG,
        "appointment_date": appt,
        "appointment_time": appt_time,
        "duration": service.duration,
        "total_amount": Decimal("49.00"),
        "status": "accepted",
        "valet_type": "standard",
    }
    defaults.update(overrides)
    job = Job.objects.create(**defaults)
    job.detailers.add(detailer)
    return job
