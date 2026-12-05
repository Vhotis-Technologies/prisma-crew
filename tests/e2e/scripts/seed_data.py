#!/usr/bin/env python3
"""ORM seeders for local deep-test harness (isolated per-process)."""
from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from decimal import Decimal

PASSWORD = "DeepTestPass123!"


def seed_crew() -> dict:
    sys.path.insert(0, "/agent/repos/prisma-crew/server/prisma")
    sys.path.insert(0, "/agent/repos/prisma-crew/tests/e2e")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "e2e_local_settings.crew")
    import django

    django.setup()
    from main.models import Availability, Detailer, ServiceType, User

    email = "detailer1@deepest.test"
    user, created = User.objects.get_or_create(
        email=email,
        defaults={
            "first_name": "Dee",
            "last_name": "Tailer",
            "phone": "0851111001",
            "is_detailer": True,
        },
    )
    if created or not user.check_password(PASSWORD):
        user.set_password(PASSWORD)
        user.is_detailer = True
        user.save()

    detailer, _ = Detailer.objects.get_or_create(
        user=user,
        defaults={
            "city": "Dublin",
            "country": "Ireland",
            "latitude": 53.3498,
            "longitude": -6.2603,
            "is_active": True,
            "is_verified": True,
            "is_available": True,
            "rating": 4.8,
        },
    )
    detailer.is_active = True
    detailer.is_verified = True
    detailer.is_available = True
    detailer.latitude = 53.3498
    detailer.longitude = -6.2603
    detailer.save()

    today = date.today()
    for offset in range(0, 60):
        Availability.objects.update_or_create(
            detailer=detailer,
            date=today + timedelta(days=offset),
            defaults={
                "start_time": "08:00:00",
                "end_time": "20:00:00",
                "is_available": True,
            },
        )

    svc, _ = ServiceType.objects.get_or_create(
        name="Prisma Quick Sparkle",
        defaults={"duration": 60, "price": Decimal("80.00")},
    )

    email2 = "detailer2@deepest.test"
    user2, created2 = User.objects.get_or_create(
        email=email2,
        defaults={
            "first_name": "Other",
            "last_name": "Detailer",
            "phone": "0851111002",
            "is_detailer": True,
        },
    )
    if created2 or not user2.check_password(PASSWORD):
        user2.set_password(PASSWORD)
        user2.is_detailer = True
        user2.save()
    detailer2, _ = Detailer.objects.get_or_create(
        user=user2,
        defaults={
            "city": "Dublin",
            "country": "Ireland",
            "latitude": 53.35,
            "longitude": -6.26,
            "is_active": True,
            "is_verified": True,
            "is_available": True,
        },
    )

    try:
        from main.utils.redis_geo import update_detailer_location
        for d in (detailer, detailer2):
            if d.latitude is not None and d.longitude is not None:
                update_detailer_location(d.id, float(d.longitude), float(d.latitude))
    except Exception as exc:
        print(f"[seed_crew] geo index skipped: {exc}", flush=True)

    return {
        "detailer_id": str(detailer.id),
        "detailer_email": email,
        "detailer2_id": str(detailer2.id),
        "detailer2_email": email2,
        "service_name": svc.name,
        "service_id": str(svc.id),
    }


def seed_client() -> dict:
    sys.path.insert(0, "/agent/repos/prisma-client/server/prisma")
    sys.path.insert(0, "/agent/repos/prisma-crew/tests/e2e")
    os.environ["DJANGO_SETTINGS_MODULE"] = "e2e_local_settings.client"
    import django

    django.setup()
    from main.models import (
        Address,
        ServiceType,
        SuvSurcharge,
        User,
        ValetType,
        Vehicle,
        VehicleOwnership,
    )

    email = "customer1@deepest.test"
    user, created = User.objects.get_or_create(
        email=email,
        defaults={"name": "Customer One", "has_signup_promotions": False},
    )
    if created or not user.check_password(PASSWORD):
        user.set_password(PASSWORD)
        user.save()

    email2 = "customer2@deepest.test"
    user2, created2 = User.objects.get_or_create(
        email=email2,
        defaults={"name": "Customer Two", "has_signup_promotions": False},
    )
    if created2 or not user2.check_password(PASSWORD):
        user2.set_password(PASSWORD)
        user2.save()

    svc, _ = ServiceType.objects.get_or_create(
        name="Prisma Quick Sparkle",
        defaults={
            "description": ["Interior", "Exterior"],
            "price": Decimal("80.00"),
            "duration": 60,
        },
    )
    valet, _ = ValetType.objects.get_or_create(
        name="Mobile Valet", defaults={"description": "On-site"}
    )
    addr, _ = Address.objects.get_or_create(
        user=user,
        address="1 O'Connell Street",
        defaults={
            "post_code": "D01",
            "city": "Dublin",
            "country": "Ireland",
            "latitude": Decimal("53.3498"),
            "longitude": Decimal("-6.2603"),
        },
    )
    vehicle, _ = Vehicle.objects.get_or_create(
        registration_number="191D12345",
        defaults={
            "country": "Ireland",
            "make": "Toyota",
            "model": "Corolla",
            "year": 2020,
            "color": "Blue",
            "body_style": "Saloon",
        },
    )
    VehicleOwnership.objects.get_or_create(
        vehicle=vehicle,
        owner=user,
        defaults={
            "ownership_type": "private",
            "start_date": date.today() - timedelta(days=30),
        },
    )
    row = SuvSurcharge.current()
    row.suv_surcharge_percent = Decimal("15.00")
    row.save()

    return {
        "customer_email": email,
        "customer2_email": email2,
        "service_id": str(svc.id),
        "service_name": svc.name,
        "valet_id": str(valet.id),
        "address_id": str(addr.id),
        "vehicle_id": str(vehicle.id),
        "lat": float(addr.latitude),
        "lng": float(addr.longitude),
        "price": float(svc.price),
    }


def seed_support() -> dict:
    sys.path.insert(0, "/agent/repos/prisma-support/server/prisma")
    sys.path.insert(0, "/agent/repos/prisma-crew/tests/e2e")
    os.environ["DJANGO_SETTINGS_MODULE"] = "e2e_local_settings.support"
    import django

    django.setup()
    from main.models import SupportStaff, User

    email = "support1@deepest.test"
    user, created = User.objects.get_or_create(
        email=email,
        defaults={
            "first_name": "Support",
            "last_name": "Agent",
            "is_support": True,
            "is_staff": True,
            "username": email,
        },
    )
    if created or not user.check_password(PASSWORD):
        user.set_password(PASSWORD)
        user.is_support = True
        user.is_staff = True
        user.save()
    # role choices vary; try admin then fall back
    staff, _ = SupportStaff.objects.get_or_create(user=user)
    for role in ("admin", "Admin", "support_admin", "agent", "staff"):
        try:
            staff.role = role
            staff.save()
            break
        except Exception:
            continue

    return {"support_email": email}


if __name__ == "__main__":
    import json

    which = sys.argv[1] if len(sys.argv) > 1 else "crew"
    fn = {"crew": seed_crew, "client": seed_client, "support": seed_support}[which]
    print(json.dumps(fn()))
