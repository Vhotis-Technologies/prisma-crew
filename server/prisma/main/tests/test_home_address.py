"""Home-base fields stay separate from live GPS."""
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from main.models import Detailer
from main.tests.helpers import SPIRE_AREA_LAT, SPIRE_AREA_LNG, make_detailer, make_user
from main.views.authentication import AuthenticationView
from main.views.profile import ProfileView


class SignupHomeAddressTests(TestCase):
    def test_signup_stores_home_pin_from_places(self):
        factory = APIRequestFactory()
        view = AuthenticationView.as_view()
        request = factory.post(
            "/api/v1/onboard/create_new_user/",
            {
                "credentials": {
                    "email": "new-crew@example.com",
                    "password": "Secret123",
                    "first_name": "New",
                    "last_name": "Crew",
                    "phone": "0851112233",
                    "address": "1 Home Street",
                    "city": "Dublin",
                    "postcode": "D01",
                    "country": "Ireland",
                    "latitude": SPIRE_AREA_LAT,
                    "longitude": SPIRE_AREA_LNG,
                }
            },
            format="json",
        )
        response = view(request, action="create_new_user")
        self.assertEqual(response.status_code, 201)
        detailer = Detailer.objects.get(user__email="new-crew@example.com")
        self.assertEqual(detailer.home_latitude, SPIRE_AREA_LAT)
        self.assertEqual(detailer.home_longitude, SPIRE_AREA_LNG)
        self.assertIn("1 Home Street", detailer.home_address)


class HomeAddressProfileTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = ProfileView.as_view()
        self.detailer = make_detailer(
            home_address="Old home",
            home_latitude=SPIRE_AREA_LAT,
            home_longitude=SPIRE_AREA_LNG,
            latitude=SPIRE_AREA_LAT,
            longitude=SPIRE_AREA_LNG,
        )
        self.user = self.detailer.user

    def test_gps_update_does_not_change_home(self):
        request = self.factory.post(
            "/api/v1/profile/update_location/",
            {"latitude": 53.4, "longitude": -6.3},
            format="json",
        )
        force_authenticate(request, user=self.user)
        response = self.view(request, action="update_location")
        self.assertEqual(response.status_code, 200)
        self.detailer.refresh_from_db()
        self.assertEqual(self.detailer.latitude, 53.4)
        self.assertEqual(self.detailer.longitude, -6.3)
        self.assertEqual(self.detailer.home_latitude, SPIRE_AREA_LAT)
        self.assertEqual(self.detailer.home_longitude, SPIRE_AREA_LNG)
        self.assertEqual(self.detailer.home_address, "Old home")

    def test_update_home_address_sets_home_fields(self):
        request = self.factory.post(
            "/api/v1/profile/update_home_address/",
            {
                "address": "9 New Road",
                "city": "Dublin",
                "postcode": "D02",
                "country": "Ireland",
                "latitude": 53.34,
                "longitude": -6.26,
            },
            format="json",
        )
        force_authenticate(request, user=self.user)
        response = self.view(request, action="update_home_address")
        self.assertEqual(response.status_code, 200)
        self.detailer.refresh_from_db()
        self.assertEqual(self.detailer.home_latitude, 53.34)
        self.assertEqual(self.detailer.home_longitude, -6.26)
        self.assertIn("9 New Road", self.detailer.home_address)
        # Live GPS is unchanged.
        self.assertEqual(self.detailer.latitude, SPIRE_AREA_LAT)
