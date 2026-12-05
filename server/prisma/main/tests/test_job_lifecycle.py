"""Job status lifecycle and earning creation on completion."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from main.models import Earning, JobActivityLog
from main.tests.helpers import make_detailer, make_job, make_service_type


class JobLifecycleTests(TestCase):
    def setUp(self):
        self.detailer = make_detailer()
        self.job = make_job(self.detailer, status="accepted")

    @patch("main.signals.send_job_closing_notification.apply_async")
    def test_accepted_to_in_progress_creates_traveling_then_active_logs(self, _closing):
        self.job.status = "accepted"
        self.job.save()

        # Signal creates traveling log on accept — already accepted in setUp via create.
        # Move to in_progress to end traveling and start active.
        JobActivityLog.objects.filter(job=self.job).delete()
        JobActivityLog.objects.create(
            job=self.job,
            detailer=self.detailer,
            activity_state="traveling",
            start_time=timezone.now() - timedelta(minutes=20),
            rate_applied=Decimal("9.00"),
            is_active=True,
        )

        self.job.status = "in_progress"
        self.job.save()

        active = JobActivityLog.objects.filter(
            job=self.job, detailer=self.detailer, activity_state="active", is_active=True
        )
        self.assertTrue(active.exists())
        traveling = JobActivityLog.objects.filter(
            job=self.job, detailer=self.detailer, activity_state="traveling"
        )
        self.assertTrue(traveling.exists())
        self.assertFalse(traveling.filter(is_active=True).exists())

    def test_complete_job_creates_earning_from_activity_logs(self):
        self.job.status = "in_progress"
        self.job.save()
        JobActivityLog.objects.filter(job=self.job).delete()

        start = timezone.now() - timedelta(hours=1)
        log = JobActivityLog.objects.create(
            job=self.job,
            detailer=self.detailer,
            activity_state="active",
            start_time=start,
            end_time=timezone.now(),
            rate_applied=Decimal("15.00"),
            is_active=False,
        )
        log.calculate_hours_and_amount()
        log.save()

        self.job.status = "completed"
        self.job.save()

        earnings = Earning.objects.filter(job=self.job, detailer=self.detailer)
        self.assertEqual(earnings.count(), 1)
        earning = earnings.get()
        self.assertEqual(earning.payment_status, "pending")
        self.assertGreater(earning.net_amount, Decimal("0"))
        self.assertEqual(earning.gross_amount, self.job.total_amount)

    def test_complete_is_idempotent_for_earnings(self):
        self.job.status = "in_progress"
        self.job.save()
        JobActivityLog.objects.filter(job=self.job).delete()
        JobActivityLog.objects.create(
            job=self.job,
            detailer=self.detailer,
            activity_state="active",
            start_time=timezone.now() - timedelta(minutes=30),
            end_time=timezone.now(),
            rate_applied=Decimal("15.00"),
            is_active=False,
        )

        self.job.status = "completed"
        self.job.save()
        self.job.status = "completed"
        self.job.save()

        self.assertEqual(
            Earning.objects.filter(job=self.job, detailer=self.detailer).count(),
            1,
        )


class EarningCalculationTests(TestCase):
    def test_calculate_from_activity_logs_uses_active_and_inactive_rates(self):
        detailer = make_detailer()
        job = make_job(detailer, status="completed", total_amount=Decimal("80.00"))
        # Avoid auto-earning from save until we control logs.
        Earning.objects.filter(job=job).delete()
        JobActivityLog.objects.filter(job=job).delete()

        now = timezone.now()
        JobActivityLog.objects.create(
            job=job,
            detailer=detailer,
            activity_state="active",
            start_time=now - timedelta(hours=2),
            end_time=now - timedelta(hours=1),
            rate_applied=Decimal("15.00"),
            is_active=False,
        )
        JobActivityLog.objects.create(
            job=job,
            detailer=detailer,
            activity_state="traveling",
            start_time=now - timedelta(hours=1),
            end_time=now,
            rate_applied=Decimal("9.00"),
            is_active=False,
        )

        earning = Earning.objects.create(
            detailer=detailer,
            job=job,
            gross_amount=job.total_amount,
        )
        total = earning.calculate_from_activity_logs()
        earning.save()

        # ~1h active @ 15 + ~1h inactive @ 9
        self.assertAlmostEqual(float(total), 24.0, places=1)
        self.assertEqual(earning.net_amount, earning.hourly_earnings)
        self.assertAlmostEqual(float(earning.total_active_hours), 1.0, places=1)
        self.assertAlmostEqual(float(earning.total_inactive_hours), 1.0, places=1)
