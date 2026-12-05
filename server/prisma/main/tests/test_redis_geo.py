"""Redis GEO ranking must use UUID detailer ids (not int())."""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase

from main.utils.redis_geo import (
    get_nearest_detailer_ids,
    update_detailer_location,
)
from main.tests.helpers import make_detailer


class FakeGeoRedis:
    """Minimal in-memory stand-in for Redis GEO commands used by redis_geo."""

    def __init__(self):
        self.members = {}  # member_str -> (lon, lat)

    def geoadd(self, key, values):
        lon, lat, member = values
        self.members[str(member)] = (float(lon), float(lat))
        return 1

    def geopos(self, key, *members):
        out = []
        for member in members:
            pos = self.members.get(str(member))
            out.append(pos if pos is not None else None)
        return out

    def georadius(self, key, longitude, latitude, radius_km, **kwargs):
        # Cheap Euclidean-ish ranking in degrees is enough for unit tests;
        # order by squared distance from query point.
        scored = []
        for member, (lon, lat) in self.members.items():
            dist = ((lon - longitude) ** 2 + (lat - latitude) ** 2) ** 0.5 * 111.0
            if dist <= radius_km:
                scored.append((member, dist))
        scored.sort(key=lambda item: item[1])
        count = kwargs.get("count")
        if count is not None:
            scored = scored[:count]
        return scored

    def close(self):
        return None


class RedisGeoUuidTests(SimpleTestCase):
    def setUp(self):
        self.fake = FakeGeoRedis()
        self.patcher = patch(
            "main.utils.redis_geo.get_redis",
            return_value=self.fake,
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_nearest_ids_return_uuids_not_ints(self):
        near_id = uuid.uuid4()
        far_id = uuid.uuid4()
        update_detailer_location(near_id, -6.2603, 53.3500)
        update_detailer_location(far_id, -6.3000, 53.4000)

        nearest = get_nearest_detailer_ids(-6.2603, 53.3498, radius_km=50.0, count=10)

        self.assertEqual(nearest[0], near_id)
        self.assertTrue(all(isinstance(item, uuid.UUID) for item in nearest))
        self.assertEqual(nearest, [near_id, far_id])

    def test_legacy_integer_members_are_skipped_not_crash(self):
        # Old buggy writers may have stored ints; UUID parser must ignore them.
        self.fake.members["42"] = (-6.2603, 53.3498)
        valid = uuid.uuid4()
        update_detailer_location(valid, -6.2610, 53.3505)

        nearest = get_nearest_detailer_ids(-6.2603, 53.3498, radius_km=50.0, count=10)

        self.assertEqual(nearest, [valid])

    def test_redis_error_returns_empty_list(self):
        broken = MagicMock()
        broken.georadius.side_effect = RuntimeError("redis down")
        broken.close = MagicMock()
        with patch("main.utils.redis_geo.get_redis", return_value=broken):
            self.assertEqual(
                get_nearest_detailer_ids(-6.26, 53.35, radius_km=30.0),
                [],
            )


class BookingRankingIntegrationTests(TestCase):
    """Nearest UUID ids must intersect Detailer queryset ids for assignment."""

    def test_uuid_ids_match_detailer_primary_keys(self):
        near = make_detailer(latitude=53.3500, longitude=-6.2600)
        far = make_detailer(latitude=53.4000, longitude=-6.3000)
        available_ids = {near.id, far.id}

        fake = FakeGeoRedis()
        with patch("main.utils.redis_geo.get_redis", return_value=fake):
            update_detailer_location(near.id, near.longitude, near.latitude)
            update_detailer_location(far.id, far.longitude, far.latitude)
            nearest = get_nearest_detailer_ids(
                -6.2603, 53.3498, radius_km=50.0, count=10
            )

        ordered = [did for did in nearest if did in available_ids]
        self.assertEqual(ordered[0], near.id)
        self.assertEqual(set(ordered), available_ids)
