"""
Active valet-day blocks as busy intervals on a local calendar date.

Home jobs keep their own drive buffer from ``main.utils.travel``. The block
itself is only the valet window: drive at the start is already inside ``starts_at``.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.utils import timezone

from main.models import Job, ValetDayBlock
from main.utils.travel import fallback_gap_minutes, is_bulk_sub


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def blocks_by_detailer(detailer_ids, on_date) -> dict:
    """Map detailer id to local-minute ranges ``[(start, end), ...]`` on ``on_date``."""
    if isinstance(on_date, datetime):
        on_date = on_date.date()
    if not isinstance(on_date, date) or not detailer_ids:
        return {}
    tz = timezone.get_current_timezone()
    day_start = timezone.make_aware(datetime.combine(on_date, time.min), tz)
    day_end = day_start + timedelta(days=1)
    rows = ValetDayBlock.objects.filter(
        detailer_id__in=list(detailer_ids),
        status=ValetDayBlock.STATUS_ACTIVE,
        starts_at__lt=day_end,
        ends_at__gt=day_start,
    )
    grouped: dict = {}
    for row in rows:
        local_start = timezone.localtime(row.starts_at, tz)
        local_end = timezone.localtime(row.ends_at, tz)
        start_min = 0 if local_start.date() < on_date else _minutes(local_start.time())
        end_min = 24 * 60 if local_end.date() > on_date else _minutes(local_end.time())
        if end_min > start_min:
            grouped.setdefault(row.detailer_id, []).append((start_min, end_min))
    return grouped


def proposed_slot_hits_block(block_start: int, block_end: int, slot_start: time, slot_end: time, travel_buffer: int) -> bool:
    """True when a home slot, including its drive buffer, overlaps a valet block."""
    start_min = max(0, _minutes(slot_start) - travel_buffer)
    end_min = _minutes(slot_end) + travel_buffer
    return start_min < block_end and end_min > block_start


def detailer_ids_blocked(detailer_ids, on_date, slot_start: time, slot_end: time, travel_buffer: int | None = None) -> set:
    """Detailers whose active valet block overlaps this home slot."""
    if travel_buffer is None:
        travel_buffer = fallback_gap_minutes()
    blocked = set()
    for detailer_id, ranges in blocks_by_detailer(detailer_ids, on_date).items():
        if any(proposed_slot_hits_block(start, end, slot_start, slot_end, travel_buffer) for start, end in ranges):
            blocked.add(detailer_id)
    return blocked


def job_occupied_minutes(job: Job, travel_buffer: int | None = None) -> tuple[int, int]:
    """Local minutes a home or bulk job occupies, including drive time for a normal job."""
    if travel_buffer is None:
        travel_buffer = fallback_gap_minutes()
    start = _minutes(job.appointment_time)
    duration = job.slot_duration_minutes()
    # The valet block already covers the window, including the opening drive.
    if job.valet_day_id or is_bulk_sub(job.booking_reference):
        return start, start + duration
    return max(0, start - travel_buffer), start + duration + travel_buffer


def describe_open_conflict(detailer, starts_at, ends_at, *, exclude_valet_day_id=None) -> str | None:
    """Name the job or block that already occupies this window, or None when it is free."""
    tz = timezone.get_current_timezone()
    local_start = timezone.localtime(starts_at, tz)
    local_end = timezone.localtime(ends_at, tz)
    on_date = local_start.date()
    block_start = _minutes(local_start.time())
    block_end = _minutes(local_end.time())
    jobs = Job.objects.filter(
        primary_detailer=detailer,
        appointment_date__date=on_date,
        status__in=["pending", "accepted", "in_progress"],
    ).select_related("service_type")
    for job in jobs:
        job_start, job_end = job_occupied_minutes(job)
        if block_start < job_end and block_end > job_start:
            when = job.appointment_time.strftime("%H:%M")
            return f"Conflicts with job {job.booking_reference} at {when}."
    others = ValetDayBlock.objects.filter(
        detailer=detailer,
        status=ValetDayBlock.STATUS_ACTIVE,
        starts_at__lt=ends_at,
        ends_at__gt=starts_at,
    )
    if exclude_valet_day_id is not None:
        others = others.exclude(valet_day_id=exclude_valet_day_id)
    other = others.first()
    if other is not None:
        other_start = timezone.localtime(other.starts_at, tz).strftime("%H:%M")
        other_end = timezone.localtime(other.ends_at, tz).strftime("%H:%M")
        return f"Conflicts with another valet day from {other_start} to {other_end}."
    return None
