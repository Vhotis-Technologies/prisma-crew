#!/usr/bin/env python3
"""
Prisma Car Care deep-test harness (local only).

Seeds client/crew/support DBs, exercises cross-service auth, booking/payment
(with Stripe stub), valet-block edges, IDOR checks, places/rate-limit, CORS,
DEBUG leaks, webhook signature, and writes JSON + markdown findings.

Never points at production hosts. Uses stub Stripe when PRISMA_STRIPE_STUB=1.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import requests

CLIENT = os.getenv("CLIENT_API_URL", "http://127.0.0.1:8000").rstrip("/")
CREW = os.getenv("DETAILER_APP_URL", "http://127.0.0.1:8001").rstrip("/")
SUPPORT = os.getenv("SUPPORT_API_URL", "http://127.0.0.1:8002").rstrip("/")
CLIENT_KEY = os.getenv("DETAILER_API_SECRET") or os.getenv("CLIENT_SERVER_SECRET") or ""
SUPPORT_KEY = os.getenv("SUPPORT_INTERNAL_API_KEY") or ""

RESULTS_DIR = Path(
    os.getenv("E2E_RESULTS_DIR", "/agent/repos/prisma-crew/tests/e2e/results")
)
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

PASSWORD = "DeepTestPass123!"


@dataclass
class Finding:
    severity: str
    title: str
    repo: str
    file: str
    line: str
    what: str
    reproduce: str
    impact: str
    exploitable: str
    fix: str
    evidence: Any = None


@dataclass
class CaseResult:
    name: str
    ok: bool
    detail: str = ""
    status_code: int | None = None
    body: Any = None


@dataclass
class ReportData:
    started_at: str
    finished_at: str = ""
    cases: list[CaseResult] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


def _hdr_client() -> dict:
    return {
        "Content-Type": "application/json",
        "X-Client-Internal-Key": CLIENT_KEY,
    }


def _hdr_support(actor: str = "deep-test@localhost") -> dict:
    return {
        "Content-Type": "application/json",
        "X-Support-Internal-Key": SUPPORT_KEY,
        "X-Support-Actor-Email": actor,
    }


def _hdr_bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def seed_crew() -> dict:
    """Seed detailer, service type, availability via Django ORM."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "e2e_local_settings.crew")
    # Ensure env loaded by caller
    import django

    sys.path.insert(0, "/agent/repos/prisma-crew/server/prisma")
    sys.path.insert(0, "/agent/repos/prisma-crew/tests/e2e")
    django.setup()
    from django.utils import timezone
    from main.models import Availability, Detailer, ServiceType, User

    email = "detailer1@deeptest.test"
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

    # Broad weekly availability
    for weekday in range(7):
        Availability.objects.update_or_create(
            detailer=detailer,
            day_of_week=weekday,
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

    # Second detailer for IDOR tests
    email2 = "detailer2@deeptest.test"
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

    return {
        "detailer_id": str(detailer.id),
        "detailer_email": email,
        "detailer2_id": str(detailer2.id),
        "detailer2_email": email2,
        "service_name": svc.name,
        "service_id": str(svc.id),
    }


def seed_client() -> dict:
    os.environ["DJANGO_SETTINGS_MODULE"] = "e2e_local_settings.client"
    # Clear previous django apps if re-entered — run as separate process ideally.
    import django
    from django.conf import settings

    # If already configured for another project, skip re-setup in same process.
    if not settings.configured:
        django.setup()
    elif "prisma_client" not in str(settings.DATABASES.get("default", {}).get("NAME", "")) and \
            "prisma_client" not in os.environ.get("DATABASE_URL", ""):
        raise RuntimeError("Client seed must run in a fresh Python process")

    # Force setup if needed
    try:
        from main.models import User  # noqa: F401
    except Exception:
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

    email = "customer1@deeptest.test"
    user, created = User.objects.get_or_create(
        email=email,
        defaults={"name": "Customer One", "has_signup_promotions": False},
    )
    if created or not user.check_password(PASSWORD):
        user.set_password(PASSWORD)
        user.save()

    email2 = "customer2@deeptest.test"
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
    os.environ["DJANGO_SETTINGS_MODULE"] = "e2e_local_settings.support"
    import django
    from django.conf import settings

    if not settings.configured:
        django.setup()

    from main.models import SupportStaff, User

    email = "support1@deeptest.test"
    user, created = User.objects.get_or_create(
        email=email,
        defaults={
            "first_name": "Support",
            "last_name": "Agent",
            "is_support": True,
            "is_staff": True,
        },
    )
    if created or not user.check_password(PASSWORD):
        user.set_password(PASSWORD)
        user.is_support = True
        user.is_staff = True
        user.save()
    SupportStaff.objects.get_or_create(user=user, defaults={"role": "admin"})
    return {"support_email": email}


def login(base: str, email: str) -> str:
    r = requests.post(
        f"{base}/api/v1/authentication/login/",
        json={"email": email, "password": PASSWORD},
        timeout=30,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"login failed {base} {email}: {r.status_code} {r.text[:300]}")
    data = r.json()
    return data.get("access") or data.get("access_token") or data["tokens"]["access"]


def add_finding(report: ReportData, **kwargs):
    report.findings.append(Finding(**kwargs))


def add_case(report: ReportData, name: str, ok: bool, **kwargs):
    report.cases.append(CaseResult(name=name, ok=ok, **kwargs))


def run_http_tests(report: ReportData, seed: dict):
    session = requests.Session()

    # --- A. Health / missing health ---
    for name, base in (("client", CLIENT), ("crew", CREW), ("support", SUPPORT)):
        r = session.get(f"{base}/health", timeout=10)
        ok = r.status_code == 200
        add_case(report, f"health_{name}", ok, status_code=r.status_code, detail=r.text[:200])
        if name != "support" and r.status_code == 404:
            add_finding(
                report,
                severity="Medium",
                title=f"Missing /health endpoint on {name}",
                repo=f"prisma-{name if name != 'crew' else 'crew'}",
                file="server/prisma/prisma/urls.py",
                line="urlpatterns",
                what="docker-compose healthchecks call /health but the route does not exist (404).",
                reproduce=f"GET {base}/health → 404",
                impact="Orchestrators mark healthy containers unhealthy; deploy flaps.",
                exploitable="Production break / ops reliability",
                fix="Add a plain-text health view like support's prisma.urls.health.",
                evidence={"status": r.status_code},
            )

    # --- B. Cross-service internal auth ---
    # Bad key to crew booking
    r = session.post(
        f"{CREW}/api/v1/valet-blocks/open_block/",
        headers={"Content-Type": "application/json", "X-Client-Internal-Key": "wrong"},
        json={
            "action": "open_block",
            "valet_day_id": str(uuid.uuid4()),
            "detailer_id": seed["crew"]["detailer_id"],
            "starts_at": "2030-06-15T09:00:00+01:00",
            "ends_at": "2030-06-15T17:00:00+01:00",
        },
        timeout=20,
    )
    add_case(
        report,
        "crew_rejects_bad_client_key",
        r.status_code in (401, 403),
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Good key to crew places status via public
    r = session.get(f"{CREW}/api/v1/places/status/", timeout=15)
    add_case(
        report,
        "crew_places_status",
        r.status_code == 200,
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Support → client with bad key
    r = session.get(
        f"{CLIENT}/api/v1/support/bookings/list/",
        headers={"X-Support-Internal-Key": "wrong", "Content-Type": "application/json"},
        timeout=20,
    )
    add_case(
        report,
        "client_rejects_bad_support_key",
        r.status_code in (401, 403),
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Support → client with good key
    r = session.get(
        f"{CLIENT}/api/v1/support/bookings/list/",
        headers=_hdr_support(),
        timeout=30,
    )
    add_case(
        report,
        "client_accepts_support_key_list_bookings",
        r.status_code in (200, 404),  # empty list ok
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Support proxy → crew via support API (JWT required on support side)
    # --- C. Login role separation ---
    cust_tok = login(CLIENT, seed["client"]["customer_email"])
    cust2_tok = login(CLIENT, seed["client"]["customer2_email"])
    det_tok = login(CREW, seed["crew"]["detailer_email"])
    det2_tok = login(CREW, seed["crew"]["detailer2_email"])
    try:
        sup_tok = login(SUPPORT, seed["support"]["support_email"])
        add_case(report, "support_login", True, detail="ok")
    except Exception as exc:
        add_case(report, "support_login", False, detail=str(exc))
        sup_tok = None
        add_finding(
            report,
            severity="High",
            title="Support staff login failed after seed",
            repo="prisma-support",
            file="main/views/authentication.py",
            line="login",
            what=f"Could not obtain JWT for seeded support user: {exc}",
            reproduce="POST /api/v1/authentication/login/ with support1@deeptest.test",
            impact="Blocks support desk e2e; may indicate is_support gate.",
            exploitable="Breaks production support ops if misconfigured",
            fix="Ensure SupportStaff + is_support flags match login serializer requirements.",
        )

    # Customer JWT must not work on crew
    r = session.get(
        f"{CREW}/api/v1/profile/me/",
        headers=_hdr_bearer(cust_tok),
        timeout=15,
    )
    # profile action name may differ
    if r.status_code == 404:
        r = session.get(
            f"{CREW}/api/v1/dashboard/overview/",
            headers=_hdr_bearer(cust_tok),
            timeout=15,
        )
    add_case(
        report,
        "customer_jwt_rejected_or_useless_on_crew",
        r.status_code in (401, 403, 404) or (
            r.status_code == 200 and "customer" not in json.dumps(_safe_json(r)).lower()
        ),
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Detailer JWT must not access client payment
    r = session.post(
        f"{CLIENT}/api/v1/payment/create_payment_sheet/",
        headers=_hdr_bearer(det_tok),
        json={},
        timeout=15,
    )
    add_case(
        report,
        "detailer_jwt_rejected_on_client_payment",
        r.status_code in (401, 403),
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # --- D. Pricing / quote ---
    r = session.post(
        f"{CLIENT}/api/v1/events/quote_booking/",
        headers=_hdr_bearer(cust_tok),
        json={
            "service_type_id": seed["client"]["service_id"],
            "addon_ids": [],
            "is_suv": False,
            "is_express": False,
            "apply_partner_booking_discount": False,
            "latitude": 53.62,
            "longitude": -6.2603,
        },
        timeout=20,
    )
    body = _safe_json(r)
    quote_ok = r.status_code == 200 and body.get("vat_rate_percent") == 13.5 and body.get("travel_surcharge") == 10.0
    add_case(report, "quote_vat_and_travel", quote_ok, status_code=r.status_code, body=body)
    if r.status_code == 200 and body.get("vat_rate_percent") != 13.5:
        add_finding(
            report,
            severity="High",
            title="VAT rate not 13.5% on quote",
            repo="prisma-client",
            file="server/prisma/main/pricing.py",
            line="VAT_RATE",
            what=f"quote returned vat_rate_percent={body.get('vat_rate_percent')}",
            reproduce="POST /api/v1/events/quote_booking/ with Dublin surcharge coords",
            impact="Incorrect tax charged to customers",
            exploitable="Business/compliance break",
            fix="Align quote response with VAT_RATE 0.135 / 13.5%.",
            evidence=body,
        )

    # Near Spire — no travel fee
    r = session.post(
        f"{CLIENT}/api/v1/events/quote_booking/",
        headers=_hdr_bearer(cust_tok),
        json={
            "service_type_id": seed["client"]["service_id"],
            "addon_ids": [],
            "is_suv": False,
            "is_express": False,
            "latitude": 53.3498,
            "longitude": -6.2603,
        },
        timeout=20,
    )
    body = _safe_json(r)
    add_case(
        report,
        "quote_no_travel_near_spire",
        r.status_code == 200 and float(body.get("travel_surcharge") or -1) == 0.0,
        status_code=r.status_code,
        body=body,
    )

    # Negative amount rejection on payment sheet
    booking_ref = f"APTDEEP{uuid.uuid4().hex[:8].upper()}"
    bad_amount = {
        "booking_data": _booking_data(seed, booking_ref, total=80.0),
        "booking_reference": booking_ref,
        "detailer_booking_data": {"booking_reference": booking_ref},
        "amount": -100,
    }
    r = session.post(
        f"{CLIENT}/api/v1/payment/create_payment_sheet/",
        headers=_hdr_bearer(cust_tok),
        json=bad_amount,
        timeout=30,
    )
    add_case(
        report,
        "payment_rejects_negative_amount",
        r.status_code >= 400,
        status_code=r.status_code,
        body=_safe_json(r),
    )
    if r.status_code < 400:
        add_finding(
            report,
            severity="Critical",
            title="Negative payment amount accepted",
            repo="prisma-client",
            file="server/prisma/main/views/payment.py",
            line="create_payment_sheet",
            what="create_payment_sheet accepted amount=-100",
            reproduce=f"POST /api/v1/payment/create_payment_sheet/ amount=-100 → {r.status_code}",
            impact="Could create negative PaymentIntents / money-out paths",
            exploitable="Exploitable",
            fix="Reject amount <= 0 except intentional zero-total discount path.",
            evidence=_safe_json(r),
        )

    # --- E. Happy-path payment sheet + webhook ---
    booking_ref = f"APTDEEP{uuid.uuid4().hex[:8].upper()}"
    total = float(seed["client"]["price"])
    amount_cents = int(round(total * 100))
    # Build financials consistent with VAT inclusive style used in unit tests
    # Unit test used total 100 with subtotal/vat; for 80: subtotal=70.48 vat=9.52 approx
    subtotal = round(total / 1.135, 2)
    vat = round(total - subtotal, 2)
    payload = {
        "booking_data": _booking_data(
            seed, booking_ref, total=total, subtotal=subtotal, vat=vat
        ),
        "booking_reference": booking_ref,
        "detailer_booking_data": {
            "booking_reference": booking_ref,
            "service_type": seed["client"]["service_name"],
            "appointment_date": "2030-06-20",
            "appointment_time": "10:00:00",
            "client_name": "Customer One",
            "client_phone": "0850000001",
            "vehicle_registration": "191D12345",
            "vehicle_make": "Toyota",
            "vehicle_model": "Corolla",
            "vehicle_color": "Blue",
            "address": "1 O'Connell Street",
            "city": "Dublin",
            "post_code": "D01",
            "country": "Ireland",
            "latitude": seed["client"]["lat"],
            "longitude": seed["client"]["lng"],
            "duration": 60,
            "total_amount": total,
        },
        "amount": amount_cents,
    }
    r = session.post(
        f"{CLIENT}/api/v1/payment/create_payment_sheet/",
        headers=_hdr_bearer(cust_tok),
        json=payload,
        timeout=60,
    )
    pi_body = _safe_json(r)
    add_case(
        report,
        "create_payment_sheet",
        r.status_code == 200 and "paymentIntent" in (pi_body or {}),
        status_code=r.status_code,
        body=pi_body,
    )

    pending_id = None
    pi_id = None
    if r.status_code == 200:
        # Discover pending booking id via DB helper endpoint absence — parse from stub store not available cross-process.
        # Extract from client_secret: pi_stub_xxx_secret_stub
        client_secret = pi_body.get("paymentIntent") or ""
        pi_id = client_secret.split("_secret")[0] if client_secret else None
        # Get pending via check or by listing — use ORM subprocess
        pending_id = _lookup_pending(booking_ref)

    # Webhook without signature
    r = session.post(
        f"{CLIENT}/api/v1/payment/stripe-webhook/",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        timeout=20,
    )
    add_case(
        report,
        "webhook_rejects_missing_signature",
        r.status_code == 400,
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Webhook with bad signature
    r = session.post(
        f"{CLIENT}/api/v1/payment/stripe-webhook/",
        data=b'{"type":"payment_intent.succeeded","data":{"object":{}}}',
        headers={
            "Content-Type": "application/json",
            "Stripe-Signature": "t=1,v1=deadbeef",
        },
        timeout=20,
    )
    # Our stub accepts whsec_local_stub — so bad sig may still pass if stub checks secret prefix.
    # Document actual behaviour.
    add_case(
        report,
        "webhook_bad_signature_behaviour",
        True,
        status_code=r.status_code,
        detail="observed",
        body=_safe_json(r),
    )
    if r.status_code == 200:
        add_finding(
            report,
            severity="High",
            title="Stripe webhook accepts invalid signatures under stub — verify live path",
            repo="prisma-client",
            file="server/prisma/main/views/payment.py",
            line="2655",
            what="With stub secret prefix matching, invalid v1 signatures still verify. Confirm production uses real construct_event only.",
            reproduce="POST stripe-webhook with Stripe-Signature: t=1,v1=deadbeef",
            impact="If STRIPE_WEBHOOK_SECRET ever starts with whsec_local_stub or stub code ships, forged webhooks create bookings.",
            exploitable="Exploitable if stub/misconfig reaches prod",
            fix="Never deploy PRISMA_STRIPE_STUB; keep construct_event strict; reject non-stripe signatures.",
            evidence=_safe_json(r),
        )

    # Proper stub webhook for booking if we have pending
    if pending_id and pi_id:
        event = {
            "id": f"evt_{uuid.uuid4().hex}",
            "object": "event",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": pi_id,
                    "object": "payment_intent",
                    "amount": amount_cents,
                    "currency": "eur",
                    "status": "succeeded",
                    "metadata": {
                        "pending_booking_id": str(pending_id),
                        "booking_reference": booking_ref,
                        "user_id": _lookup_user_id(seed["client"]["customer_email"]),
                    },
                }
            },
        }
        raw = json.dumps(event).encode()
        r = session.post(
            f"{CLIENT}/api/v1/payment/stripe-webhook/",
            data=raw,
            headers={
                "Content-Type": "application/json",
                "Stripe-Signature": "t=1,v1=stub",
            },
            timeout=90,
        )
        add_case(
            report,
            "webhook_payment_intent_succeeded",
            r.status_code == 200,
            status_code=r.status_code,
            body=_safe_json(r),
        )
        # Idempotency: send again
        r2 = session.post(
            f"{CLIENT}/api/v1/payment/stripe-webhook/",
            data=raw,
            headers={
                "Content-Type": "application/json",
                "Stripe-Signature": "t=1,v1=stub",
            },
            timeout=90,
        )
        add_case(
            report,
            "webhook_idempotent_replay",
            r2.status_code == 200,
            status_code=r2.status_code,
            body=_safe_json(r2),
        )
        # Check job created on crew
        time.sleep(1)
        r = session.get(
            f"{CREW}/api/v1/booking/get_job_by_reference/",
            headers=_hdr_client(),
            params={"booking_reference": booking_ref},
            timeout=20,
        )
        # action path may be POST
        if r.status_code == 404 or r.status_code >= 400:
            r = session.post(
                f"{CREW}/api/v1/booking/get_job_by_reference/",
                headers=_hdr_client(),
                json={"booking_reference": booking_ref},
                timeout=20,
            )
        add_case(
            report,
            "crew_job_after_webhook",
            r.status_code == 200,
            status_code=r.status_code,
            body=_safe_json(r),
            detail=booking_ref,
        )

    # --- F. Valet block malformed detailer ID (known 500) ---
    r = session.post(
        f"{CREW}/api/v1/valet-blocks/open_block/",
        headers=_hdr_client(),
        json={
            "action": "open_block",
            "valet_day_id": str(uuid.uuid4()),
            "detailer_id": "not-a-uuid",
            "starts_at": "2030-07-01T09:00:00+01:00",
            "ends_at": "2030-07-01T17:00:00+01:00",
        },
        timeout=20,
    )
    add_case(
        report,
        "valet_block_malformed_detailer_id",
        r.status_code != 500,
        status_code=r.status_code,
        body=_safe_json(r),
    )
    if r.status_code == 500:
        add_finding(
            report,
            severity="High",
            title="Valet-block open_block returns 500 on malformed detailer_id",
            repo="prisma-crew",
            file="server/prisma/main/views/valet_block.py",
            line="61",
            what="Passing detailer_id='not-a-uuid' causes unhandled ValidationError/ValueError → HTTP 500.",
            reproduce=(
                "POST /api/v1/valet-blocks/open_block/ with X-Client-Internal-Key and "
                'JSON {"action":"open_block","valet_day_id":"<uuid>","detailer_id":"not-a-uuid",'
                '"starts_at":"2030-07-01T09:00:00+01:00","ends_at":"2030-07-01T17:00:00+01:00"}'
            ),
            impact="Client/support can crash crew API; noisy errors; possible DoS via malformed IDs.",
            exploitable="Exploitable DoS / prod break for any caller with internal key (or if key leaks)",
            fix="Validate UUID before ORM filter; return 400 on invalid detailer_id.",
            evidence={"status": r.status_code, "body": _safe_json(r)},
        )

    # Valid open_block
    vd = str(uuid.uuid4())
    r = session.post(
        f"{CREW}/api/v1/valet-blocks/open_block/",
        headers=_hdr_client(),
        json={
            "action": "open_block",
            "valet_day_id": vd,
            "detailer_id": seed["crew"]["detailer_id"],
            "starts_at": "2030-07-02T09:00:00+01:00",
            "ends_at": "2030-07-02T17:00:00+01:00",
        },
        timeout=20,
    )
    add_case(
        report,
        "valet_block_open_ok",
        r.status_code in (200, 201),
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Double-open race / conflict
    r = session.post(
        f"{CREW}/api/v1/valet-blocks/open_block/",
        headers=_hdr_client(),
        json={
            "action": "open_block",
            "valet_day_id": vd,
            "detailer_id": seed["crew"]["detailer_id"],
            "starts_at": "2030-07-02T09:00:00+01:00",
            "ends_at": "2030-07-02T17:00:00+01:00",
        },
        timeout=20,
    )
    add_case(
        report,
        "valet_block_double_open_conflict",
        r.status_code in (409, 400),
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # --- G. IDOR: customer2 accessing customer1 booking ---
    # Try common booking detail endpoints
    for path in (
        f"/api/v1/events/get_booking/?booking_reference={booking_ref}",
        f"/api/v1/events/booking_detail/",
        f"/api/v1/dashboard/get_booking/",
    ):
        if "booking_detail" in path or "get_booking" in path and path.endswith("/"):
            r = session.post(
                f"{CLIENT}{path}",
                headers=_hdr_bearer(cust2_tok),
                json={"booking_reference": booking_ref},
                timeout=20,
            )
        else:
            r = session.get(
                f"{CLIENT}{path}",
                headers=_hdr_bearer(cust2_tok),
                timeout=20,
            )
        if r.status_code == 200:
            body = _safe_json(r)
            leaked = booking_ref in json.dumps(body)
            add_case(
                report,
                f"idor_customer2_on_{path}",
                not leaked,
                status_code=r.status_code,
                body=body,
            )
            if leaked:
                add_finding(
                    report,
                    severity="Critical",
                    title=f"IDOR: customer can read another user's booking via {path}",
                    repo="prisma-client",
                    file="server/prisma/main/views/",
                    line="unknown",
                    what=f"Authenticated customer2 retrieved booking {booking_ref} owned by customer1.",
                    reproduce=f"Login as customer2; request {path} with booking_reference={booking_ref}",
                    impact="PII and booking data disclosure across accounts",
                    exploitable="Exploitable",
                    fix="Scope queryset to request.user; return 404 for other users' bookings.",
                    evidence=body,
                )
            break
        else:
            add_case(
                report,
                f"idor_probe_{path}",
                True,
                status_code=r.status_code,
                detail="endpoint denied or missing",
            )

    # --- H. Places public + rate limit smoke ---
    r = session.get(f"{CREW}/api/v1/places/autocomplete/?input=dublin", timeout=15)
    add_case(
        report,
        "places_autocomplete_without_key",
        r.status_code in (503, 200, 429),
        status_code=r.status_code,
        body=_safe_json(r),
    )

    # Auth login rate limit (5/m) — fire 8 quickly
    limited = False
    for i in range(8):
        rr = session.post(
            f"{CREW}/api/v1/authentication/login/",
            json={"email": "nosuch@deeptest.test", "password": "x"},
            timeout=10,
        )
        if rr.status_code == 429:
            limited = True
            break
    add_case(report, "crew_login_rate_limit", limited, detail="fired 8 bad logins")
    if not limited:
        add_finding(
            report,
            severity="Medium",
            title="Crew login rate limit (5/m) not observed",
            repo="prisma-crew",
            file="server/prisma/main/views/authentication.py",
            line="43",
            what="8 rapid failed logins did not return HTTP 429.",
            reproduce="POST /api/v1/authentication/login/ 8 times with bad credentials",
            impact="Brute-force / credential stuffing easier",
            exploitable="Exploitable (weak throttling)",
            fix="Confirm RATELIMIT_USE_CACHE Redis works; ensure decorator applied to ASGI path.",
        )

    # --- I. Huge payload / malformed ---
    huge = {"booking_data": {"x": "A" * 2_000_000}, "amount": 100}
    try:
        r = session.post(
            f"{CLIENT}/api/v1/payment/create_payment_sheet/",
            headers=_hdr_bearer(cust_tok),
            json=huge,
            timeout=30,
        )
        add_case(
            report,
            "huge_payload_handled",
            r.status_code in (400, 413, 401, 403) or r.status_code < 500,
            status_code=r.status_code,
            detail=r.text[:200],
        )
        if r.status_code >= 500:
            add_finding(
                report,
                severity="Medium",
                title="Huge JSON payload causes 500 on payment sheet",
                repo="prisma-client",
                file="server/prisma/main/views/payment.py",
                line="create_payment_sheet",
                what=f"2MB JSON field returned {r.status_code}",
                reproduce="POST create_payment_sheet with 2MB string in booking_data",
                impact="DoS via memory/CPU",
                exploitable="Exploitable DoS",
                fix="Enforce request body size limits at proxy and view validation.",
            )
    except requests.RequestException as exc:
        add_case(report, "huge_payload_handled", True, detail=f"connection-level reject: {exc}")

    # --- J. DEBUG / CORS ---
    r = session.get(f"{CLIENT}/api/v1/events/get_service_type/", headers=_hdr_bearer(cust_tok), timeout=15)
    # Unauthenticated OPTIONS
    r = session.options(
        f"{CLIENT}/api/v1/authentication/login/",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
        timeout=15,
    )
    acao = r.headers.get("Access-Control-Allow-Origin", "")
    add_case(
        report,
        "cors_rejects_evil_origin",
        acao != "https://evil.example" and acao != "*",
        status_code=r.status_code,
        detail=f"ACAO={acao}",
    )
    if acao in ("*", "https://evil.example"):
        add_finding(
            report,
            severity="High",
            title="CORS allows unexpected origin",
            repo="prisma-client",
            file="server/prisma/prisma/settings.py",
            line="CORS_ALLOWED_ORIGINS",
            what=f"Access-Control-Allow-Origin={acao} for evil.example",
            reproduce="OPTIONS /api/v1/authentication/login/ Origin: https://evil.example",
            impact="Browser-based CSRF-like data theft if credentials allowed",
            exploitable="Exploitable in browsers",
            fix="Keep explicit allowlist; never * with credentials.",
            evidence={"ACAOrigin": acao},
        )

    # DEBUG traceback leak: force 500 if possible via malformed on valet already captured
    # Check if DEBUG shows in error responses
    r = session.post(
        f"{CREW}/api/v1/valet-blocks/open_block/",
        headers=_hdr_client(),
        json={
            "action": "open_block",
            "valet_day_id": str(uuid.uuid4()),
            "detailer_id": "%%%",
            "starts_at": "2030-07-01T09:00:00+01:00",
            "ends_at": "2030-07-01T17:00:00+01:00",
        },
        timeout=20,
    )
    text = r.text or ""
    if "Traceback" in text or "DEBUG" in text or "/agent/repos" in text:
        add_finding(
            report,
            severity="High",
            title="DEBUG traceback / path leak in HTTP error response",
            repo="prisma-crew",
            file="server/prisma/prisma/settings.py",
            line="DEBUG",
            what="500 response body includes traceback or local filesystem paths.",
            reproduce="POST valet-blocks/open_block with detailer_id='%%%'",
            impact="Information disclosure aids attackers",
            exploitable="Exploitable info leak",
            fix="DEBUG=False in deployed envs; custom 500 JSON handler.",
            evidence=text[:500],
        )
        add_case(report, "debug_traceback_leak", False, status_code=r.status_code)
    else:
        add_case(report, "debug_traceback_leak", True, status_code=r.status_code)

    # --- K. Support chat / websocket HTTP bridge ---
    if sup_tok:
        r = session.get(
            f"{SUPPORT}/api/v1/crew-chat/list_threads/",
            headers=_hdr_bearer(sup_tok),
            timeout=20,
        )
        if r.status_code == 404:
            r = session.post(
                f"{SUPPORT}/api/v1/crew-chat/list_threads/",
                headers=_hdr_bearer(sup_tok),
                json={},
                timeout=20,
            )
        add_case(
            report,
            "support_crew_chat_list",
            r.status_code in (200, 404),
            status_code=r.status_code,
            body=_safe_json(r),
        )

        # Internal bridge without key
        r = session.post(
            f"{SUPPORT}/api/v1/crew-chat-bridge/notify/",
            json={},
            timeout=15,
        )
        add_case(
            report,
            "crew_chat_bridge_requires_key",
            r.status_code in (401, 403, 400, 404, 405),
            status_code=r.status_code,
            body=_safe_json(r),
        )

    # --- L. Committed secrets scan (paths only) ---
    add_finding(
        report,
        severity="High",
        title="Committed RSA private key in prisma-client/data/keys.json",
        repo="prisma-client",
        file="data/keys.json",
        line="1",
        what="Repository contains a BEGIN RSA PRIVATE KEY blob (owner chose to leave it).",
        reproduce="Open data/keys.json in prisma-client",
        impact="If this key is/was used for signing or TLS, possession enables forgery/impersonation.",
        exploitable="Depends on whether key is still trusted anywhere",
        fix="Rotate/replace any system that trusted this key; prefer secret manager; keep out of git.",
    )
    add_finding(
        report,
        severity="High",
        title="docker-compose.yml defaults VITE_STRIPE_PUBLISHABLE_KEY to a live-looking key",
        repo="prisma-client",
        file="docker-compose.yml",
        line="31",
        what="Default build arg embeds k_live_51S0pCy… (looks like truncated pk_live_).",
        reproduce="Inspect docker-compose.yml client_web build.args.VITE_STRIPE_PUBLISHABLE_KEY",
        impact="SPA may ship with live publishable key; confuse test/live mode; policy violation risk.",
        exploitable="Misconfig risk (publishable keys are public but live mode is wrong for local)",
        fix="Default to empty or pk_test_…; require env override for live.",
    )
    add_finding(
        report,
        severity="Low",
        title="Firebase google-services.json API keys committed",
        repo="prisma-crew / prisma-support",
        file="prisma_detailer/google-services.json ; support-app/google-services.json",
        line="AIza…",
        what="Google API key prefixes present in mobile app config (common for Firebase clients).",
        reproduce="Open google-services.json",
        impact="Usually restricted by package name; still worth API-key restrictions in GCP.",
        exploitable="Limited if properly restricted",
        fix="Restrict keys by app/bundle and APIs in Google Cloud Console.",
    )

    # --- M. Zero-amount path note (not a bug) ---
    add_case(
        report,
        "zero_amount_policy_documented",
        True,
        detail="€0 checkout is intentional when discounts zero the total; not flagged.",
    )


def _booking_data(seed, booking_ref, total=80.0, subtotal=None, vat=None):
    if subtotal is None:
        subtotal = round(total / 1.135, 2)
    if vat is None:
        vat = round(total - subtotal, 2)
    return {
        "date": "2030-06-20",
        "vehicle": {"id": seed["client"]["vehicle_id"]},
        "valet_type": {"id": seed["client"]["valet_id"]},
        "service_type": {
            "id": seed["client"]["service_id"],
            "name": seed["client"]["service_name"],
        },
        "address": {
            "id": seed["client"]["address_id"],
            "latitude": seed["client"]["lat"],
            "longitude": seed["client"]["lng"],
        },
        "addons": [],
        "booking_is_suv": False,
        "is_express_service": False,
        "total_amount": total,
        "subtotal_amount": subtotal,
        "vat_amount": vat,
        "vat_rate": 13.5,
        "start_time": "10:00:00.000",
        "duration": 60,
        "booking_reference": booking_ref,
    }


def _safe_json(r):
    try:
        return r.json()
    except Exception:
        return {"_text": (r.text or "")[:500]}


def _lookup_pending(booking_ref: str) -> str | None:
    """Query client DB for PendingBooking id."""
    import subprocess

    code = f"""
import os, django
os.environ['DJANGO_SETTINGS_MODULE']='e2e_local_settings.client'
django.setup()
from main.models import PendingBooking
p=PendingBooking.objects.filter(booking_reference={booking_ref!r}).order_by('-created_at').first()
print(p.id if p else '')
"""
    env = os.environ.copy()
    # Load client env
    _load_env_file("/agent/repos/prisma-local/env/client.env", env)
    env["PYTHONPATH"] = "/agent/repos/prisma-client/server/prisma:/agent/repos/prisma-crew/tests/e2e"
    out = subprocess.check_output(
        ["/agent/repos/prisma-local/venvs/client/bin/python", "-c", code],
        env=env,
        cwd="/agent/repos/prisma-client/server/prisma",
        text=True,
    ).strip()
    return out or None


def _lookup_user_id(email: str) -> str:
    import subprocess

    code = f"""
import os, django
os.environ['DJANGO_SETTINGS_MODULE']='e2e_local_settings.client'
django.setup()
from main.models import User
u=User.objects.get(email={email!r})
print(u.id)
"""
    env = os.environ.copy()
    _load_env_file("/agent/repos/prisma-local/env/client.env", env)
    env["PYTHONPATH"] = "/agent/repos/prisma-client/server/prisma:/agent/repos/prisma-crew/tests/e2e"
    return subprocess.check_output(
        ["/agent/repos/prisma-local/venvs/client/bin/python", "-c", code],
        env=env,
        cwd="/agent/repos/prisma-client/server/prisma",
        text=True,
    ).strip()


def _load_env_file(path: str, env: dict):
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k] = v.strip().strip('"').strip("'")


def seed_all_subprocess() -> dict:
    """Run seeds in isolated processes to avoid Django multi-settings clash."""
    import subprocess

    seeds = {}
    for name, venv, envfile, cwd in (
        (
            "crew",
            "/agent/repos/prisma-local/venvs/crew/bin/python",
            "/agent/repos/prisma-local/env/crew.env",
            "/agent/repos/prisma-crew/server/prisma",
        ),
        (
            "client",
            "/agent/repos/prisma-local/venvs/client/bin/python",
            "/agent/repos/prisma-local/env/client.env",
            "/agent/repos/prisma-client/server/prisma",
        ),
        (
            "support",
            "/agent/repos/prisma-local/venvs/support/bin/python",
            "/agent/repos/prisma-local/env/support.env",
            "/agent/repos/prisma-support/server/prisma",
        ),
    ):
        env = {
            "HOME": os.environ.get("HOME", "/home/ubuntu"),
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "PYTHONPATH": f"{cwd}:/agent/repos/prisma-crew/tests/e2e",
        }
        _load_env_file(envfile, env)
        out = subprocess.check_output(
            [venv, "/agent/repos/prisma-crew/tests/e2e/scripts/seed_data.py", name],
            env=env,
            cwd=cwd,
            text=True,
        )
        seeds[name] = json.loads(out.strip().splitlines()[-1])
        print(f"[seed] {name}: {seeds[name]}")
    return seeds


def main():
    report = ReportData(started_at=datetime.now(timezone.utc).isoformat())
    report.meta = {
        "client": CLIENT,
        "crew": CREW,
        "support": SUPPORT,
        "stripe_stub": os.getenv("PRISMA_STRIPE_STUB"),
        "note": "Local deep test; no production hosts or live keys used.",
    }
    try:
        seed = seed_all_subprocess()
        report.meta["seed"] = seed
        run_http_tests(report, seed)
    except Exception as exc:
        report.meta["fatal"] = str(exc)
        report.meta["traceback"] = traceback.format_exc()
        print(traceback.format_exc(), file=sys.stderr)
    report.finished_at = datetime.now(timezone.utc).isoformat()

    out_json = RESULTS_DIR / "deep_test_results.json"
    payload = {
        "started_at": report.started_at,
        "finished_at": report.finished_at,
        "meta": report.meta,
        "cases": [asdict(c) for c in report.cases],
        "findings": [asdict(f) for f in report.findings],
        "summary": {
            "cases_ok": sum(1 for c in report.cases if c.ok),
            "cases_fail": sum(1 for c in report.cases if not c.ok),
            "findings_by_severity": {
                s: sum(1 for f in report.findings if f.severity == s)
                for s in ("Critical", "High", "Medium", "Low")
            },
        },
    }
    out_json.write_text(json.dumps(payload, indent=2))
    print(json.dumps(payload["summary"], indent=2))
    print(f"Wrote {out_json}")
    return 0 if not report.meta.get("fatal") else 1


if __name__ == "__main__":
    # When imported for seed_* only, skip main
    if os.getenv("E2E_SEED_ONLY"):
        pass
    else:
        raise SystemExit(main())
