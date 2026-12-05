"""Support reassignment candidates must unpack the 3-tuple from the matcher."""
from django.test import TestCase

from main.views.support.support_jobs import (
    _candidates_for_bulk,
    _candidates_for_single_job,
)
from main.tests.helpers import make_detailer, make_job


class SupportJobsUnpackTests(TestCase):
    def test_single_job_candidates_does_not_crash_on_unpack(self):
        current = make_detailer()
        replacement = make_detailer(rating=4.9)
        job = make_job(current, status="accepted")

        candidates = _candidates_for_single_job(job)
        ids = {c["id"] for c in candidates}
        self.assertIn(str(replacement.id), ids)
        self.assertNotIn(str(current.id), ids)

    def test_bulk_candidates_does_not_crash_on_unpack(self):
        current = make_detailer()
        other = make_detailer()
        job_a = make_job(current, status="accepted", booking_reference="BULK-1-1")
        job_b = make_job(current, status="accepted", booking_reference="BULK-1-2")

        candidates = _candidates_for_bulk([job_a, job_b])
        ids = {c["id"] for c in candidates}
        self.assertIn(str(other.id), ids)
        self.assertNotIn(str(current.id), ids)
