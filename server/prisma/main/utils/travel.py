"""
Drive-time gaps between home jobs.

One place decides how many minutes a detailer needs between leaving one
location and starting work at the next. Callers must not hard-code 30.

Gap = traffic-aware drive time + set-up cushion, rounded up, then clamped.
Valet-day cars and bulk jobs at the same address use a 0 gap.

When ``DRIVE_TIME_GAPS_ENABLED`` is false the gap is the old fixed 30 minutes
(except same-site 0), so the feature can be rolled back without rewriting
slot logic.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta
from typing import Iterable, Optional, Sequence
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from main.utils.geo_utils import haversine_distance_km

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = ("pending", "accepted", "in_progress")
LOCAL_TZ = ZoneInfo("Europe/London")

ROUTES_MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
ROUTES_COMPUTE_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
ROUTES_FIELD_MASK_MATRIX = "originIndex,destinationIndex,duration,status,condition"
ROUTES_FIELD_MASK_ROUTE = "routes.duration"

# Same-site threshold: ~50 m. Valet/bulk cars at one address sit inside this.
SAME_PLACE_KM = 0.05


def _setting(name: str, default):
    return getattr(settings, name, default)


def gaps_enabled() -> bool:
    return bool(_setting("DRIVE_TIME_GAPS_ENABLED", True))


def fallback_gap_minutes() -> int:
    """Old fixed drive gap, used when coords or routing cannot produce a number."""
    return int(_setting("DRIVE_TIME_FALLBACK_MINUTES", 30))


def slot_step_minutes() -> int:
    """Candidate slot start spacing. Independent of drive time."""
    return int(_setting("SLOT_STEP_MINUTES", 15))


def cushion_minutes() -> int:
    return int(_setting("DRIVE_TIME_CUSHION_MINUTES", 5))


def round_to_minutes() -> int:
    return max(1, int(_setting("DRIVE_TIME_ROUND_TO_MINUTES", 5)))


def min_gap_minutes() -> int:
    return int(_setting("DRIVE_TIME_MIN_MINUTES", 15))


def max_gap_minutes() -> int:
    return int(_setting("DRIVE_TIME_MAX_MINUTES", 120))


def request_timeout_seconds() -> float:
    return float(_setting("DRIVE_TIME_TIMEOUT_SECONDS", 4))


def cache_ttl_seconds() -> int:
    return int(_setting("DRIVE_TIME_CACHE_TTL_SECONDS", 3600))


def coord_round_decimals() -> int:
    return int(_setting("DRIVE_TIME_COORD_DECIMALS", 3))


def haversine_road_factor() -> float:
    return float(_setting("DRIVE_TIME_HAVERSINE_ROAD_FACTOR", 1.4))


def haversine_speed_kmh() -> float:
    return float(_setting("DRIVE_TIME_URBAN_SPEED_KMH", 25))


def routes_api_key() -> str:
    """Server-side Routes key. Never log the return value."""
    dedicated = (getattr(settings, "GOOGLE_ROUTES_API_KEY", "") or "").strip()
    if dedicated:
        return dedicated
    return (getattr(settings, "GOOGLE_PLACES_API_KEY", "") or "").strip()


def minutes_of(value: time) -> int:
    return value.hour * 60 + value.minute


def time_from_minutes(total: int) -> time:
    total = max(0, min(int(total), 23 * 60 + 59))
    return time(total // 60, total % 60)


def is_bulk_sub(reference: str | None) -> bool:
    ref = reference or ""
    return bool(ref) and "-" in ref and ref.split("-")[-1].isdigit()


def parse_latlng(lat, lng) -> Optional[tuple[float, float]]:
    if lat is None or lng is None or lat == "" or lng == "":
        return None
    try:
        lat_f = float(lat)
        lng_f = float(lng)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lat_f) or not math.isfinite(lng_f):
        return None
    if abs(lat_f) > 90 or abs(lng_f) > 180:
        return None
    return lat_f, lng_f


def as_latlng(value) -> Optional[tuple[float, float]]:
    if value is None:
        return None
    if isinstance(value, tuple) and len(value) == 2:
        return parse_latlng(value[0], value[1])
    return None


def job_latlng(job) -> Optional[tuple[float, float]]:
    return parse_latlng(getattr(job, "latitude", None), getattr(job, "longitude", None))


def home_latlng(detailer) -> Optional[tuple[float, float]]:
    """Home-base coordinates. GPS ``latitude``/``longitude`` are not used."""
    return parse_latlng(
        getattr(detailer, "home_latitude", None),
        getattr(detailer, "home_longitude", None),
    )


def same_place(origin: Optional[tuple[float, float]], dest: Optional[tuple[float, float]]) -> bool:
    if origin is None or dest is None:
        return False
    return haversine_distance_km(origin[0], origin[1], dest[0], dest[1]) <= SAME_PLACE_KM


def _round_coord(value: float) -> float:
    return round(float(value), coord_round_decimals())


def _as_local(depart_at: Optional[datetime]) -> datetime:
    if depart_at is None:
        return timezone.localtime(timezone.now())
    if timezone.is_naive(depart_at):
        depart_at = timezone.make_aware(depart_at, LOCAL_TZ)
    return timezone.localtime(depart_at)


def cache_key(origin: tuple[float, float], dest: tuple[float, float], depart_at: Optional[datetime]) -> str:
    local = _as_local(depart_at)
    return (
        "drive:"
        f"{_round_coord(origin[0])}:{_round_coord(origin[1])}:"
        f"{_round_coord(dest[0])}:{_round_coord(dest[1])}:"
        f"{local.strftime('%Y-%m-%dT%H')}"
    )


def apply_gap_policy(drive_minutes: float) -> int:
    """Add cushion, round up, then clamp. ``drive_minutes`` is raw driving time."""
    raw = float(drive_minutes) + cushion_minutes()
    step = round_to_minutes()
    rounded = int(math.ceil(raw / step) * step)
    return max(min_gap_minutes(), min(max_gap_minutes(), rounded))


def haversine_drive_minutes(origin: tuple[float, float], dest: tuple[float, float]) -> float:
    km = haversine_distance_km(origin[0], origin[1], dest[0], dest[1]) * haversine_road_factor()
    speed = haversine_speed_kmh()
    if speed <= 0:
        raise ValueError("urban speed must be positive")
    return (km / speed) * 60.0


def _parse_duration_seconds(raw) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    if text.endswith("s"):
        text = text[:-1]
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _rfc3339(depart_at: Optional[datetime]) -> str:
    when = _as_local(depart_at)
    now = timezone.now()
    if when < now:
        when = now + timedelta(minutes=1)
    utc = when.astimezone(ZoneInfo("UTC"))
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _waypoint(latlng: tuple[float, float]) -> dict:
    return {
        "waypoint": {
            "location": {"latLng": {"latitude": latlng[0], "longitude": latlng[1]}}
        }
    }


def _google_headers(field_mask: str) -> dict:
    return {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": routes_api_key(),
        "X-Goog-FieldMask": field_mask,
    }


def _fetch_compute_route(origin, dest, depart_at) -> Optional[float]:
    """Single origin-destination drive minutes from computeRoutes, or None."""
    if not routes_api_key():
        return None
    body = {
        "origin": _waypoint(origin)["waypoint"],
        "destination": _waypoint(dest)["waypoint"],
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
        "departureTime": _rfc3339(depart_at),
    }
    try:
        response = requests.post(
            ROUTES_COMPUTE_URL,
            json=body,
            headers=_google_headers(ROUTES_FIELD_MASK_ROUTE),
            timeout=request_timeout_seconds(),
        )
        if response.status_code >= 400:
            logger.warning("Routes computeRoutes HTTP %s", response.status_code)
            return None
        payload = response.json()
        routes = payload.get("routes") or []
        if not routes:
            return None
        seconds = _parse_duration_seconds(routes[0].get("duration"))
        if seconds is None:
            return None
        return seconds / 60.0
    except Exception as exc:
        logger.warning("Routes computeRoutes failed: %s", exc.__class__.__name__)
        return None


def _fetch_route_matrix(
    origins: Sequence[tuple[float, float]],
    destinations: Sequence[tuple[float, float]],
    depart_at,
) -> dict:
    """Return ``{(origin_idx, dest_idx): drive_minutes}``. Empty dict on failure."""
    if not routes_api_key() or not origins or not destinations:
        return {}
    body = {
        "origins": [_waypoint(o) for o in origins],
        "destinations": [_waypoint(d) for d in destinations],
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
        "departureTime": _rfc3339(depart_at),
    }
    try:
        response = requests.post(
            ROUTES_MATRIX_URL,
            json=body,
            headers=_google_headers(ROUTES_FIELD_MASK_MATRIX),
            timeout=request_timeout_seconds(),
        )
        if response.status_code >= 400:
            logger.warning("Routes computeRouteMatrix HTTP %s", response.status_code)
            return {}
        payload = response.json()
        rows = payload if isinstance(payload, list) else payload.get("rows") or []
        if not isinstance(rows, list):
            return {}
        out = {}
        for cell in rows:
            if not isinstance(cell, dict):
                continue
            condition = (cell.get("condition") or "").upper()
            status = cell.get("status") or {}
            status_code = status.get("code") if isinstance(status, dict) else None
            if condition and condition not in ("ROUTE_EXISTS",):
                continue
            if status_code not in (None, 0):
                continue
            seconds = _parse_duration_seconds(cell.get("duration"))
            if seconds is None:
                continue
            oi = int(cell.get("originIndex") or 0)
            di = int(cell.get("destinationIndex") or 0)
            out[(oi, di)] = seconds / 60.0
        return out
    except Exception as exc:
        logger.warning("Routes computeRouteMatrix failed: %s", exc.__class__.__name__)
        return {}


def drive_minutes(origin, dest, depart_at=None) -> Optional[float]:
    """
    Raw drive minutes between two pins, using cache, Google, then haversine.

    Returns None only when coordinates are missing.
    """
    origin_ll = as_latlng(origin)
    dest_ll = as_latlng(dest)
    if origin_ll is None or dest_ll is None:
        return None
    if same_place(origin_ll, dest_ll):
        return 0.0

    key = cache_key(origin_ll, dest_ll, depart_at)
    cached = cache.get(key)
    if cached is not None:
        try:
            return float(cached)
        except (TypeError, ValueError):
            pass

    google = _fetch_compute_route(origin_ll, dest_ll, depart_at)
    if google is not None:
        cache.set(key, google, cache_ttl_seconds())
        return google

    try:
        estimate = haversine_drive_minutes(origin_ll, dest_ll)
    except Exception:
        return None
    cache.set(key, estimate, cache_ttl_seconds())
    return estimate


def gap_minutes(origin_latlng, destination_latlng, depart_at=None, *, same_site: bool = False) -> int:
    """
    Minutes a detailer needs between leaving ``origin`` and starting at ``destination``.

    ``origin_latlng`` / ``destination_latlng`` are ``(lat, lng)`` or None.
    Same-site legs (valet cars, bulk at one address) return 0.
    """
    if same_site:
        return 0
    origin = as_latlng(origin_latlng)
    dest = as_latlng(destination_latlng)
    if origin and dest and same_place(origin, dest):
        return 0
    if not gaps_enabled():
        return fallback_gap_minutes()
    if origin is None or dest is None:
        return fallback_gap_minutes()
    raw = drive_minutes(origin, dest, depart_at)
    if raw is None:
        return fallback_gap_minutes()
    if raw <= 0:
        return 0
    return apply_gap_policy(raw)


def prefetch_route_matrix(
    origins: Sequence[tuple[float, float]],
    destinations: Sequence[tuple[float, float]],
    depart_at=None,
) -> None:
    """Fill the cache for neighbouring legs with one matrix call when possible."""
    if not gaps_enabled() or not routes_api_key():
        return

    def _unique(points):
        out = []
        seen = set()
        for item in points:
            parsed = as_latlng(item)
            if not parsed:
                continue
            key = (_round_coord(parsed[0]), _round_coord(parsed[1]))
            if key in seen:
                continue
            seen.add(key)
            out.append(parsed)
        return out

    uniq_origins = _unique(origins)
    uniq_dests = _unique(destinations)
    if not uniq_origins or not uniq_dests:
        return

    missing_pairs = []
    for origin in uniq_origins:
        for dest in uniq_dests:
            if same_place(origin, dest):
                continue
            if cache.get(cache_key(origin, dest, depart_at)) is None:
                missing_pairs.append((origin, dest))
    if not missing_pairs:
        return

    # A 1x1 pair is a single computeRoutes call; matrix wants several cells.
    if len(uniq_origins) * len(uniq_dests) == 1:
        drive_minutes(uniq_origins[0], uniq_dests[0], depart_at)
        return

    matrix = _fetch_route_matrix(uniq_origins, uniq_dests, depart_at)
    if not matrix:
        for origin, dest in missing_pairs:
            drive_minutes(origin, dest, depart_at)
        return
    for (oi, di), minutes in matrix.items():
        if oi >= len(uniq_origins) or di >= len(uniq_dests):
            continue
        origin = uniq_origins[oi]
        dest = uniq_dests[di]
        cache.set(cache_key(origin, dest, depart_at), minutes, cache_ttl_seconds())


def jobs_for_detailer(detailer, on_date, exclude_job_id=None) -> list:
    """Jobs this detailer is on that day, as primary or as the express second."""
    from main.models import Job

    if isinstance(on_date, datetime):
        on_date = on_date.date()
    qs = (
        Job.objects.filter(
            Q(primary_detailer=detailer) | Q(detailers=detailer),
            appointment_date__date=on_date,
            status__in=ACTIVE_JOB_STATUSES,
        )
        .distinct()
        .select_related("service_type")
        .order_by("appointment_time", "id")
    )
    if exclude_job_id is not None:
        qs = qs.exclude(id=exclude_job_id)
    return list(qs)


def _job_end_minutes(job) -> int:
    return minutes_of(job.appointment_time) + job.slot_duration_minutes()


def _depart_at(on_date: date, minutes: int) -> datetime:
    clock = time_from_minutes(minutes)
    naive = datetime.combine(on_date, clock)
    return timezone.make_aware(naive, LOCAL_TZ)


def prefetch_detailer_day(detailer, on_date, customer_latlng, jobs=None) -> None:
    """Cache home/job pins against the candidate customer, both directions."""
    customer = as_latlng(customer_latlng)
    if customer is None:
        return
    if isinstance(on_date, datetime):
        on_date = on_date.date()
    jobs = jobs if jobs is not None else jobs_for_detailer(detailer, on_date)
    pins = []
    home = home_latlng(detailer)
    if home:
        pins.append(home)
    for job in jobs:
        loc = job_latlng(job)
        if loc:
            pins.append(loc)
    morning = _depart_at(on_date, 9 * 60)
    midday = _depart_at(on_date, 12 * 60)
    prefetch_route_matrix(pins, [customer], morning)
    prefetch_route_matrix([customer], pins, midday)


def _previous_and_next(jobs: Sequence, slot_start_min: int, slot_end_min: int):
    previous = None
    next_job = None
    ordered = sorted(jobs, key=lambda job: (minutes_of(job.appointment_time), str(job.id)))
    for job in ordered:
        start = minutes_of(job.appointment_time)
        end = _job_end_minutes(job)
        if end <= slot_start_min:
            previous = job
        elif start >= slot_end_min and next_job is None:
            next_job = job
    return previous, next_job


def _overlaps_job(jobs: Sequence, slot_start_min: int, slot_end_min: int) -> bool:
    for job in jobs:
        start = minutes_of(job.appointment_time)
        end = _job_end_minutes(job)
        if slot_start_min < end and slot_end_min > start:
            return True
    return False


def _zero_gap_leg(job, customer) -> bool:
    """Valet cars and bulk cars at the same pin need no drive gap."""
    loc = job_latlng(job)
    if not (customer and loc and same_place(loc, customer)):
        return False
    return bool(getattr(job, "valet_day_id", None) or is_bulk_sub(getattr(job, "booking_reference", None)))


def detailer_can_take_slot(
    detailer,
    on_date,
    slot_start: time,
    slot_end: time,
    customer_lat=None,
    customer_lng=None,
    *,
    exclude_job_id=None,
    now=None,
    jobs=None,
    valet_ranges=None,
    unavail_windows=None,
    measure_from_home=True,
) -> bool:
    """
    True when this detailer can drive in, do the job, and still reach the next one.

    Checks both sides of the candidate: previous location (previous job, or home
    for the first job) and the next job that day if any.

    ``measure_from_home`` is false for valet cars: the valet block already
    includes the opening drive, so the first car of the day is not remeasured
    from the home pin.
    """
    if isinstance(on_date, datetime):
        on_date = on_date.date()
    slot_start_min = minutes_of(slot_start)
    slot_end_min = minutes_of(slot_end)
    customer = parse_latlng(customer_lat, customer_lng)
    jobs = jobs if jobs is not None else jobs_for_detailer(detailer, on_date, exclude_job_id)

    if _overlaps_job(jobs, slot_start_min, slot_end_min):
        return False

    if unavail_windows:
        for u_start, u_end in unavail_windows:
            if slot_start < u_end and slot_end > u_start:
                return False

    previous, next_job = _previous_and_next(jobs, slot_start_min, slot_end_min)
    now_local = timezone.localtime(now or timezone.now())
    today = now_local.date()

    inbound_buf = fallback_gap_minutes()
    if previous is not None:
        depart_min = _job_end_minutes(previous)
        if _zero_gap_leg(previous, customer):
            inbound_buf = 0
        else:
            inbound_buf = gap_minutes(
                job_latlng(previous),
                customer,
                _depart_at(on_date, depart_min),
            )
        if slot_start_min < depart_min + inbound_buf:
            return False
    elif not measure_from_home:
        inbound_buf = 0
    else:
        # First job of the day starts from the stored home base only.
        # Detailer.latitude/longitude stay as live GPS from login and are not used here.
        home = home_latlng(detailer)
        if on_date == today:
            now_min = now_local.hour * 60 + now_local.minute
            if home and customer:
                inbound_buf = gap_minutes(home, customer, now_local)
            else:
                # FALLBACK: no home address yet. Keep the old 30-minute lead so
                # same-day booking still has a reachability cushion.
                inbound_buf = fallback_gap_minutes()
            if slot_start_min < now_min + inbound_buf:
                return False
        elif home and customer:
            # Future first job: measured from home. They may leave before 09:00.
            inbound_buf = gap_minutes(home, customer, _depart_at(on_date, slot_start_min))
        else:
            # FALLBACK: detailer has no home address yet. GPS is not a home base
            # (login overwrites latitude/longitude). No extra drive constraint
            # before the first job of a future day.
            inbound_buf = 0

    if next_job is not None:
        next_start = minutes_of(next_job.appointment_time)
        next_loc = job_latlng(next_job)
        if _zero_gap_leg(next_job, customer) or (
            customer and next_loc and same_place(customer, next_loc)
        ):
            outbound = 0
        else:
            outbound = gap_minutes(customer, next_loc, _depart_at(on_date, slot_end_min))
        if slot_end_min + outbound > next_start:
            return False
    else:
        outbound = inbound_buf

    if valet_ranges:
        for block_start, block_end in valet_ranges:
            start_min = max(0, slot_start_min - inbound_buf)
            end_min = slot_end_min + outbound
            if start_min < block_end and end_min > block_start:
                return False

    return True


def bulk_inbound_gap(detailer, customer_lat, customer_lng, on_date, window_start: time, jobs=None) -> int:
    """Drive minutes from home or previous job to the bulk site at window start."""
    customer = parse_latlng(customer_lat, customer_lng)
    jobs = jobs if jobs is not None else jobs_for_detailer(detailer, on_date)
    window_min = minutes_of(window_start)
    previous, _ = _previous_and_next(jobs, window_min, window_min)
    if previous is not None:
        if _zero_gap_leg(previous, customer):
            return 0
        return gap_minutes(
            job_latlng(previous),
            customer,
            _depart_at(on_date, _job_end_minutes(previous)),
        )
    home = home_latlng(detailer)
    if home and customer:
        return gap_minutes(home, customer, _depart_at(on_date, window_min))
    # FALLBACK: no home address stored. Use the old fixed drive so bulk windows
    # still reserve a morning lead without crashing.
    return fallback_gap_minutes()


def representative_bulk_gap(detailers: Iterable, customer_lat, customer_lng, on_date, window_start: time) -> int:
    """Largest inbound gap among candidate detailers, so the window stays honest."""
    gaps = [
        bulk_inbound_gap(detailer, customer_lat, customer_lng, on_date, window_start)
        for detailer in detailers
    ]
    if not gaps:
        return fallback_gap_minutes()
    return max(gaps)


def job_occupied_with_gaps(job, travel_buffer_before: int, travel_buffer_after: int) -> tuple[int, int]:
    """Local minutes a job occupies, including explicit drive buffers."""
    start = minutes_of(job.appointment_time)
    duration = job.slot_duration_minutes()
    if job.valet_day_id or is_bulk_sub(job.booking_reference):
        return start, start + duration
    return max(0, start - travel_buffer_before), start + duration + travel_buffer_after
