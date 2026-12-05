"""
Redis GEO helpers for detailer location.

Uses the same Redis connection as redis_streams (detailers:geo key shared with
the client server). Member keys are Detailer primary keys stored as strings;
Detailer.id is a UUID, so callers must treat returned ids as UUID values — not
integers.
"""
from __future__ import annotations

import uuid
from typing import List, Optional, Tuple, Union
from uuid import UUID

from main.utils.redis_streams import get_redis

REDIS_KEY_DETAILERS_GEO = "detailers:geo"

DetailerIdLike = Union[UUID, str]


def _member_key(detailer_id: DetailerIdLike) -> str:
    """Normalize a detailer id to the Redis GEO member string."""
    return str(detailer_id)


def _parse_member_id(member) -> Optional[UUID]:
    """Parse a Redis GEO member into a UUID; return None if invalid."""
    try:
        return uuid.UUID(str(member))
    except (ValueError, TypeError, AttributeError):
        return None


def update_detailer_location(
    detailer_id: DetailerIdLike,
    longitude: float,
    latitude: float,
) -> None:
    """
    Add or update a detailer's position in Redis GEO set.

    Redis GEOADD order is (longitude, latitude). Member is ``str(detailer_id)``.
    """
    r = get_redis(decode_responses=True)
    try:
        r.geoadd(REDIS_KEY_DETAILERS_GEO, (longitude, latitude, _member_key(detailer_id)))
    finally:
        r.close()


def get_detailer_location(detailer_id: DetailerIdLike) -> Optional[Tuple[float, float]]:
    """
    Get a detailer's (latitude, longitude) from Redis GEO set.

    Returns None if not found.
    """
    r = get_redis(decode_responses=True)
    try:
        pos = r.geopos(REDIS_KEY_DETAILERS_GEO, _member_key(detailer_id))
        if not pos or pos[0] is None:
            return None
        lon, lat = pos[0]
        return (float(lat), float(lon))
    finally:
        r.close()


def get_nearest_detailer_ids(
    longitude: float,
    latitude: float,
    radius_km: float = 30.0,
    count: int = 10,
) -> List[UUID]:
    """
    Get detailer UUIDs ordered by distance (nearest first) within ``radius_km``.

    Returns an empty list if none are in range or Redis errors. Members that are
    not valid UUIDs are skipped (legacy junk keys must not break ranking).
    """
    r = get_redis(decode_responses=True)
    try:
        results = r.georadius(
            REDIS_KEY_DETAILERS_GEO,
            longitude,
            latitude,
            radius_km,
            unit="km",
            withdist=True,
            sort="ASC",
            count=count,
        )
        if not results:
            return []
        ids: List[UUID] = []
        for member, _ in results:
            parsed = _parse_member_id(member)
            if parsed is not None:
                ids.append(parsed)
        return ids
    except Exception:
        return []
    finally:
        r.close()
