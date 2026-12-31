"""Drive-time gap calculation, fallbacks, cache, and both-sides slot checks."""
from datetime import datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from main.tests.helpers import (
    SPIRE_AREA_LAT,
    SPIRE_AREA_LNG,
    future_appointment,
    make_detailer,
    make_job,
)
from main.utils.travel import (
    apply_gap_policy,
    detailer_can_take_slot,
    gap_minutes,
    home_latlng,
)


NEAR = (SPIRE_AREA_LAT, SPIRE_AREA_LNG)
# Roughly 8-10 km south of the Spire.
FAR = (53.2700, -6.2603)


def _route_response(seconds: int):
    class Fake:
        status_code = 200

        def json(self):
            return {"routes": [{"duration": f"{seconds}s"}]}

    return Fake()


class GapPolicyTests(TestCase):
    def test_cushion_round_and_clamp(self):
        # 8 min drive + 5 cushion = 13, round up to 15, min clamp 15.
        self.assertEqual(apply_gap_policy(8), 15)
        # 12 + 5 = 17, round up to 20.
        self.assertEqual(apply_gap_policy(12), 20)
        # Very long drive clamps at 120.
        self.assertEqual(apply_gap_policy(200), 120)

    def test_same_place_is_zero(self):
        self.assertEqual(gap_minutes(NEAR, NEAR), 0)

    def test_missing_coords_use_fallback(self):
        self.assertEqual(gap_minutes(None, NEAR), 30)
        self.assertEqual(gap_minutes(NEAR, None), 30)

    @override_settings(DRIVE_TIME_GAPS_ENABLED=False)
    def test_flag_off_returns_thirty(self):
        self.assertEqual(gap_minutes(NEAR, FAR), 30)
        self.assertEqual(gap_minutes(NEAR, NEAR), 0)

    @override_settings(GOOGLE_ROUTES_API_KEY="test-routes-key")
    def test_google_drive_plus_cushion(self):
        cache.clear()
        with patch("main.utils.travel.requests.post", return_value=_route_response(12 * 60)) as mocked:
            gap = gap_minutes(NEAR, FAR, timezone.now() + timedelta(hours=2))
        self.assertEqual(gap, 20)
        self.assertEqual(mocked.call_count, 1)
        headers = mocked.call_args.kwargs["headers"]
        self.assertEqual(headers["X-Goog-Api-Key"], "test-routes-key")

    @override_settings(GOOGLE_ROUTES_API_KEY="test-routes-key")
    def test_cache_hit_skips_second_google_call(self):
        cache.clear()
        depart = timezone.now() + timedelta(hours=3)
        with patch("main.utils.travel.requests.post", return_value=_route_response(10 * 60)) as mocked:
            first = gap_minutes(NEAR, FAR, depart)
            second = gap_minutes(NEAR, FAR, depart)
        self.assertEqual(first, second)
        self.assertEqual(mocked.call_count, 1)

    @override_settings(GOOGLE_ROUTES_API_KEY="test-routes-key")
    def test_google_error_falls_back_to_haversine(self):
        cache.clear()

        class Boom:
            status_code = 500

            def json(self):
                return {}

        with patch("main.utils.travel.requests.post", return_value=Boom()):
            gap = gap_minutes(NEAR, FAR, timezone.now() + timedelta(hours=1))
        self.assertGreaterEqual(gap, 15)
        self.assertLessEqual(gap, 120)
        self.assertNotEqual(gap, 0)


class SlotFitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.day = timezone.localdate() + timedelta(days=4)
        self.detailer = make_detailer(
            home_address="Home base",
            home_latitude=SPIRE_AREA_LAT + 0.02,
            home_longitude=SPIRE_AREA_LNG,
            latitude=53.4,
            longitude=-6.3,
        )

    def test_home_fields_are_not_gps(self):
        self.assertEqual(
            home_latlng(self.detailer),
            (SPIRE_AREA_LAT + 0.02, SPIRE_AREA_LNG),
        )
        self.assertNotEqual(self.detailer.latitude, self.detailer.home_latitude)

    def test_first_job_uses_home_not_gps(self):
        # Future first job is allowed; GPS pin is ignored as a home base.
        ok = detailer_can_take_slot(
            self.detailer,
            self.day,
            time(9, 0),
            time(10, 0),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertTrue(ok)

    def test_no_home_future_first_job_does_not_crash(self):
        bare = make_detailer(home_latitude=None, home_longitude=None)
        ok = detailer_can_take_slot(
            bare,
            self.day,
            time(9, 0),
            time(10, 0),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertTrue(ok)

    @override_settings(DRIVE_TIME_GAPS_ENABLED=False)
    def test_both_sides_with_fixed_gap(self):
        job = make_job(
            self.detailer,
            appointment_date=future_appointment(days=4, hour=10),
            appointment_time=time(10, 0),
            duration=60,
            latitude=FAR[0],
            longitude=FAR[1],
        )
        # Previous job ends 11:00; 30 min gap means 11:15 is too soon.
        too_soon = detailer_can_take_slot(
            self.detailer,
            job.appointment_date.date(),
            time(11, 15),
            time(12, 15),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertFalse(too_soon)
        fits_after = detailer_can_take_slot(
            self.detailer,
            job.appointment_date.date(),
            time(11, 30),
            time(12, 30),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertTrue(fits_after)

        later = make_job(
            self.detailer,
            appointment_date=future_appointment(days=4, hour=14),
            appointment_time=time(14, 0),
            duration=60,
            latitude=FAR[0],
            longitude=FAR[1],
        )
        # Candidate 12:45-13:45 plus 30 min cannot reach the 14:00 job.
        hits_next = detailer_can_take_slot(
            self.detailer,
            later.appointment_date.date(),
            time(12, 45),
            time(13, 45),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertFalse(hits_next)

    def test_valet_same_day_zero_gap(self):
        from uuid import uuid4

        valet_id = uuid4()
        first = make_job(
            self.detailer,
            appointment_date=future_appointment(days=4, hour=10),
            appointment_time=time(10, 0),
            duration=30,
            valet_day_id=valet_id,
            latitude=SPIRE_AREA_LAT,
            longitude=SPIRE_AREA_LNG,
        )
        ok = detailer_can_take_slot(
            self.detailer,
            first.appointment_date.date(),
            time(10, 30),
            time(11, 0),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertTrue(ok)

    def test_bulk_same_address_zero_gap(self):
        first = make_job(
            self.detailer,
            booking_reference="BULK-1",
            appointment_date=future_appointment(days=4, hour=10),
            appointment_time=time(10, 0),
            duration=30,
            latitude=SPIRE_AREA_LAT,
            longitude=SPIRE_AREA_LNG,
        )
        ok = detailer_can_take_slot(
            self.detailer,
            first.appointment_date.date(),
            time(10, 30),
            time(11, 0),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertTrue(ok)

    def test_express_second_detailer_job_blocks_slot(self):
        other = make_detailer()
        job = make_job(
            other,
            appointment_date=future_appointment(days=4, hour=10),
            appointment_time=time(10, 0),
            duration=60,
        )
        job.detailers.add(self.detailer)
        blocked = detailer_can_take_slot(
            self.detailer,
            job.appointment_date.date(),
            time(10, 0),
            time(11, 0),
            SPIRE_AREA_LAT,
            SPIRE_AREA_LNG,
        )
        self.assertFalse(blocked)
