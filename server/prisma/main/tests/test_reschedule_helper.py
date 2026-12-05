"""Reschedule path must unpack all three find_detailers_for_location values."""
from datetime import time, timedelta

from django.test import TestCase
from django.utils import timezone

from main.utils.reschedule_helper import get_detailer_for_reschedule
from main.tests.helpers import (
    OUT_OF_AREA_LAT,
    OUT_OF_AREA_LNG,
    future_appointment,
    make_detailer,
    make_job,
)


class RescheduleHelperTests(TestCase):
    def setUp(self):
        self.detailer = make_detailer()
        self.job = make_job(self.detailer)

    def test_prefers_current_primary_when_free(self):
        new_day = timezone.localdate() + timedelta(days=5)
        detailer, target_date, appointment_time, err = get_detailer_for_reschedule(
            self.job,
            new_day.isoformat(),
            "11:00",
        )
        self.assertIsNone(err)
        self.assertEqual(detailer.id, self.detailer.id)
        self.assertEqual(target_date, new_day)
        self.assertEqual(appointment_time, time(11, 0))

    def test_unpacks_three_values_without_crashing_out_of_area(self):
        self.job.latitude = OUT_OF_AREA_LAT
        self.job.longitude = OUT_OF_AREA_LNG
        self.job.save(update_fields=["latitude", "longitude"])

        detailer, target_date, appointment_time, err = get_detailer_for_reschedule(
            self.job,
            (timezone.localdate() + timedelta(days=4)).isoformat(),
            "10:00",
        )
        self.assertIsNone(detailer)
        self.assertIsNone(target_date)
        self.assertIsNone(appointment_time)
        self.assertIsNotNone(err)
        self.assertIn("range", err.lower())

    def test_falls_back_to_another_free_detailer(self):
        other = make_detailer()
        # Occupy primary on the target slot.
        busy_day = timezone.localdate() + timedelta(days=6)
        make_job(
            self.detailer,
            appointment_date=future_appointment(days=6, hour=10),
            status="accepted",
        )

        detailer, target_date, appointment_time, err = get_detailer_for_reschedule(
            self.job,
            busy_day.isoformat(),
            "10:00",
        )
        self.assertIsNone(err)
        self.assertEqual(detailer.id, other.id)
        self.assertEqual(appointment_time, time(10, 0))
