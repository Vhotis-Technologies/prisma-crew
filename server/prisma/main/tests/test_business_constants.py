"""Regression tests for VAT and travel-fee source of truth."""
from decimal import Decimal

from django.test import SimpleTestCase

from main.utils import business_constants, geo_utils
from main.utils.geo_utils import classify_service_area
from main.tests.helpers import (
    OUT_OF_AREA_LAT,
    OUT_OF_AREA_LNG,
    SPIRE_AREA_LAT,
    SPIRE_AREA_LNG,
    SURCHARGE_ZONE_LAT,
    SURCHARGE_ZONE_LNG,
)


class BusinessConstantsTests(SimpleTestCase):
    def test_vat_is_thirteen_point_five_percent(self):
        self.assertEqual(business_constants.VAT_RATE, Decimal("0.135"))
        self.assertEqual(business_constants.VAT_PERCENT, Decimal("13.5"))

    def test_travel_surcharge_is_ten_euros(self):
        self.assertEqual(business_constants.TRAVEL_SURCHARGE_EUR, Decimal("10.00"))

    def test_geo_utils_uses_shared_travel_surcharge(self):
        self.assertEqual(
            float(geo_utils.TRAVEL_SURCHARGE_EUR),
            float(business_constants.TRAVEL_SURCHARGE_EUR),
        )


class ServiceAreaClassificationTests(SimpleTestCase):
    def test_near_spire_is_in_zone_with_zero_surcharge(self):
        zone, distance, surcharge = classify_service_area(
            SPIRE_AREA_LAT, SPIRE_AREA_LNG
        )
        self.assertEqual(zone, "in_zone")
        self.assertLessEqual(distance, 25.0)
        self.assertEqual(surcharge, 0.0)

    def test_surcharge_zone_uses_ten_euro_fee(self):
        zone, distance, surcharge = classify_service_area(
            SURCHARGE_ZONE_LAT, SURCHARGE_ZONE_LNG
        )
        self.assertEqual(zone, "surcharge")
        self.assertGreater(distance, 25.0)
        self.assertLessEqual(distance, 35.0)
        self.assertEqual(surcharge, 10.0)

    def test_far_away_is_out_of_area(self):
        zone, distance, surcharge = classify_service_area(
            OUT_OF_AREA_LAT, OUT_OF_AREA_LNG
        )
        self.assertEqual(zone, "out_of_area")
        self.assertGreater(distance, 35.0)
        self.assertIsNone(surcharge)
