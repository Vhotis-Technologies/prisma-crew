"""Detailer matching against Spire service area."""
from django.test import TestCase

from main.utils.detailer_matcher import find_detailers_for_location
from main.tests.helpers import (
    OUT_OF_AREA_LAT,
    OUT_OF_AREA_LNG,
    SPIRE_AREA_LAT,
    SPIRE_AREA_LNG,
    SURCHARGE_ZONE_LAT,
    SURCHARGE_ZONE_LNG,
    make_detailer,
)


class FindDetailersForLocationTests(TestCase):
    def setUp(self):
        self.active = make_detailer()
        self.inactive = make_detailer(is_active=False)
        self.unverified = make_detailer(is_verified=False)
        self.unavailable = make_detailer(is_available=False)

    def test_returns_three_tuple(self):
        result = find_detailers_for_location(
            country="Ireland",
            city="Dublin",
            latitude=SPIRE_AREA_LAT,
            longitude=SPIRE_AREA_LNG,
            is_available=True,
        )
        self.assertEqual(len(result), 3)
        qs, method, info = result
        self.assertEqual(method, "spire_zone")
        self.assertEqual(info["zone"], "in_zone")
        self.assertIn(self.active, qs)
        self.assertNotIn(self.inactive, qs)
        self.assertNotIn(self.unverified, qs)
        self.assertNotIn(self.unavailable, qs)

    def test_surcharge_zone_includes_ten_euro_fee(self):
        qs, method, info = find_detailers_for_location(
            country="Ireland",
            city="Dublin",
            latitude=SURCHARGE_ZONE_LAT,
            longitude=SURCHARGE_ZONE_LNG,
            is_available=True,
        )
        self.assertTrue(qs.exists())
        self.assertEqual(method, "spire_zone")
        self.assertEqual(info["zone"], "surcharge")
        self.assertEqual(info["surcharge_eur"], 10.0)

    def test_out_of_area_returns_empty_queryset(self):
        qs, method, info = find_detailers_for_location(
            country="Ireland",
            city="Dublin",
            latitude=OUT_OF_AREA_LAT,
            longitude=OUT_OF_AREA_LNG,
        )
        self.assertFalse(qs.exists())
        self.assertIsNone(method)
        self.assertEqual(info["error"], "out_of_range")

    def test_missing_coordinates_rejected(self):
        qs, method, info = find_detailers_for_location(
            country="Ireland",
            city="Dublin",
            latitude=None,
            longitude=None,
        )
        self.assertFalse(qs.exists())
        self.assertIsNone(method)
        self.assertIn("coordinates", info["error"].lower())
