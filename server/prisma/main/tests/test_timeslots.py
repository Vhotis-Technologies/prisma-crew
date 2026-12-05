"""Core timeslot generation behaviour."""
from datetime import time, timedelta

from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from main.views.availability import AvailabilityView
from main.tests.helpers import (
    SPIRE_AREA_LAT,
    SPIRE_AREA_LNG,
    make_detailer,
)


class TimeSlotGenerationTests(SimpleTestCase):
    def setUp(self):
        self.view = AvailabilityView()

    def test_slots_respect_duration_and_travel_buffer(self):
        # Match production business hours on master (09:00–21:00).
        slots = self.view._generate_time_slots(
            time(9, 0),
            time(21, 0),
            service_duration=60,
            travel_interval=30,
        )
        self.assertGreaterEqual(len(slots), 1)
        self.assertEqual(slots[0]["start_time"], "09:00")
        # 60 min service + 30 min travel => next start 10:30
        self.assertEqual(slots[1]["start_time"], "10:30")
        # Final slot must finish by business end.
        last_end = slots[-1]["end_time"]
        last_h, last_m = map(int, last_end.split(":"))
        self.assertLessEqual(last_h * 60 + last_m, 21 * 60)

    def test_short_window_yields_no_slots(self):
        slots = self.view._generate_time_slots(
            time(20, 30),
            time(21, 0),
            service_duration=60,
            travel_interval=30,
        )
        self.assertEqual(slots, [])


class GetTimeslotsApiTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = AvailabilityView.as_view()
        make_detailer()

    def test_returns_slots_inside_spire_zone(self):
        day = (timezone.localdate() + timedelta(days=3)).isoformat()
        request = self.factory.get(
            "/availability/get_timeslots/",
            {
                "date": day,
                "country": "Ireland",
                "city": "Dublin",
                "latitude": str(SPIRE_AREA_LAT),
                "longitude": str(SPIRE_AREA_LNG),
                "service_duration": "60",
            },
        )
        response = self.view(request, action="get_timeslots")
        self.assertEqual(response.status_code, 200)
        self.assertIn("slots", response.data)
        self.assertGreater(len(response.data["slots"]), 0)
