"""Support-driven crew reassignment for jobs (single appointments and bulk orders).

**Auth:** :class:`SupportPermissionAccess` — support server proxies with
``X-Support-Internal-Key``; detailer mobile clients do not call these routes.

**Actions:**
- ``GET get_available_detailers`` — replacement detailers free for the slot (``booking_reference``,
  optional ``bulk=true``)
- ``POST reassign`` — atomic crew swap with audit, notifications, and Redis publish
- ``GET get_reassignment_history`` — last 50 :class:`JobReassignmentAudit` rows for a reference

Jobs in ``in_progress``, ``completed``, or ``cancelled`` cannot be reassigned.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, time
from typing import List, Tuple

from django.db import transaction
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from main.models import Availability, Detailer, Job, JobReassignmentAudit
from main.tasks import (
    create_notification,
    publish_job_reassigned,
    send_booking_confirmation_email,
    send_push_notification,
)
from main.util.media_helper import stable_media_url_for_file
from main.utils.detailer_matcher import find_detailers_for_location
from main.utils.travel import (
    detailer_can_take_slot,
    is_bulk_sub,
    minutes_of,
    time_from_minutes,
)
from main.views.support.support_permission_access import SupportPermissionAccess

logger = logging.getLogger(__name__)

BLOCKED_JOB_STATUSES = ('in_progress', 'completed', 'cancelled')


def _detailer_image_url(detailer: Detailer):
    """Absolute URL for the detailer's profile image, or None."""
    user = detailer.user
    if user and user.image:
        try:
            return stable_media_url_for_file(user.image)
        except Exception:
            return None
    return None


def _serialize_detailer(detailer: Detailer) -> dict:
    """Candidate detailer card for reassignment picker UI."""
    user = detailer.user
    return {
        'id': str(detailer.id),
        'name': user.get_full_name() if user else 'Detailer',
        'phone': (user.phone if user else '') or '',
        'email': (user.email if user else '') or '',
        'rating': float(detailer.rating or 0),
        'image': _detailer_image_url(detailer),
    }


def _minutes(t: time) -> int:
    """Convert a ``datetime.time`` to minutes since midnight."""
    return minutes_of(t)


def _is_bulk_sub(ref: str) -> bool:
    """True when ``booking_reference`` ends with ``-N`` (bulk child job)."""
    return is_bulk_sub(ref)


def _job_window_minutes(job: Job) -> Tuple[int, int]:
    """Occupied (start_min, end_min) for the job. Drive gaps are checked separately."""
    start_min = _minutes(job.appointment_time)
    duration = job.slot_duration_minutes()
    return start_min, start_min + duration


def _detailer_has_conflict(
    detailer: Detailer,
    appointment_date,
    start_min: int,
    end_min: int,
    customer_lat=None,
    customer_lng=None,
    exclude_job_id=None,
) -> bool:
    """True if the detailer cannot take this slot, including drive time both sides."""
    from main.utils.valet_blocks import blocks_by_detailer

    slot_start = time_from_minutes(start_min)
    slot_end = time_from_minutes(end_min)
    unavail = [
        (row.start_time, row.end_time)
        for row in Availability.objects.filter(detailer=detailer, date=appointment_date)
    ]
    valet_ranges = blocks_by_detailer([detailer.id], appointment_date).get(detailer.id, [])
    return not detailer_can_take_slot(
        detailer,
        appointment_date,
        slot_start,
        slot_end,
        customer_lat,
        customer_lng,
        exclude_job_id=exclude_job_id,
        valet_ranges=valet_ranges,
        unavail_windows=unavail,
    )


def _bulk_jobs_for_reference(booking_reference: str) -> List[Job]:
    """Load all child jobs whose reference starts with ``{base}-``."""
    base = booking_reference.rstrip('-')
    return list(
        Job.objects.filter(booking_reference__startswith=f"{base}-")
        .select_related('primary_detailer', 'service_type')
        .prefetch_related('detailers__user')
        .order_by('appointment_date', 'appointment_time', 'booking_reference')
    )


def _format_appointment_email_strings(job: Job):
    """Return (formatted_date, formatted_time) strings for assignment emails."""
    appointment_dt = job.appointment_date
    appt_time = job.appointment_time
    formatted_date = appointment_dt.strftime('%b. %d, %Y, %I %p').replace(' 0', ' ').lower()
    formatted_time = appt_time.strftime('%I %p').replace(' 0', ' ').lower()
    return formatted_date, formatted_time


def _notify_new_assignee(job: Job, detailer: Detailer):
    """Mirror the assign-time notifications sent from BookingView._create_booking."""
    user = detailer.user
    if not user:
        return
    formatted_date, formatted_time = _format_appointment_email_strings(job)
    if user.allow_email_notifications and user.email:
        send_booking_confirmation_email.delay(
            user.email,
            job.booking_reference,
            formatted_date,
            formatted_time,
            job.address,
            job.service_type.name,
            job.owner_note,
            f"{(job.total_amount or 0):.2f}",
        )
    create_notification.delay(
        user.id,
        'New Appointment',
        'assigned',
        'success',
        'You have been assigned an appointment.',
    )
    if user.allow_push_notifications and user.notification_token:
        send_push_notification.delay(
            user.id,
            'New Appointment',
            f"You have been assigned an appointment: {job.appointment_time.strftime('%H:%M')} at {job.post_code}",
            'booking_created',
        )


def _detailer_payload_from(detailer: Detailer) -> dict:
    """Assigned-crew payload shape for Redis / client sync after reassignment."""
    user = detailer.user
    return {
        'id': str(detailer.id),
        'name': user.get_full_name() if user else '',
        'phone': (user.phone if user else '') or '',
        'rating': float(detailer.rating or 0),
        'image': _detailer_image_url(detailer),
    }


def _candidates_for_single_job(job: Job) -> List[dict]:
    """Detailers free for the job's date and slot, excluding the current crew."""
    excluded = {d.id for d in job.detailers.all()}
    if job.primary_detailer_id:
        excluded.add(job.primary_detailer_id)
    available, _, _ = find_detailers_for_location(
        country=job.country or '',
        city=job.city or '',
        latitude=job.latitude,
        longitude=job.longitude,
        is_available=True,
    )
    candidates = []
    appointment_date = job.appointment_date.date() if hasattr(job.appointment_date, 'date') else job.appointment_date
    start_min, end_min = _job_window_minutes(job)
    for detailer in available:
        if detailer.id in excluded:
            continue
        if _detailer_has_conflict(
            detailer,
            appointment_date,
            start_min,
            end_min,
            customer_lat=job.latitude,
            customer_lng=job.longitude,
            exclude_job_id=job.id,
        ):
            continue
        candidates.append(_serialize_detailer(detailer))
    candidates.sort(key=lambda d: (-d['rating'], d['name']))
    return candidates


def _bulk_envelope_minutes(jobs: List[Job]) -> Tuple[int, int, int]:
    """Returns (envelope_start_min, envelope_end_min, total_slot_minutes) across all bulk jobs."""
    starts = []
    ends = []
    total = 0
    for j in jobs:
        s, e = _job_window_minutes(j)
        starts.append(s)
        ends.append(e)
        total += int(getattr(j.service_type, 'duration', 60) or 60)
    if not starts:
        return 0, 0, 0
    return min(starts), max(ends), total


def _candidates_for_bulk(jobs: List[Job]) -> List[dict]:
    """Detailers with no overlapping job/unavailability inside the bulk envelope, excluding current crew."""
    if not jobs:
        return []
    head = jobs[0]
    excluded = set()
    for j in jobs:
        if j.primary_detailer_id:
            excluded.add(j.primary_detailer_id)
        for d in j.detailers.all():
            excluded.add(d.id)
    available, _, _ = find_detailers_for_location(
        country=head.country or '',
        city=head.city or '',
        latitude=head.latitude,
        longitude=head.longitude,
        is_available=True,
    )
    appointment_date = head.appointment_date.date() if hasattr(head.appointment_date, 'date') else head.appointment_date
    env_start, env_end, _total = _bulk_envelope_minutes(jobs)
    candidates = []
    for detailer in available:
        if detailer.id in excluded:
            continue
        if _detailer_has_conflict(
            detailer,
            appointment_date,
            env_start,
            env_end,
            customer_lat=head.latitude,
            customer_lng=head.longitude,
        ):
            continue
        candidates.append(_serialize_detailer(detailer))
    candidates.sort(key=lambda d: (-d['rating'], d['name']))
    return candidates


def _validate_new_team_for_single(
    job: Job,
    new_detailers: List[Detailer],
    required: int,
) -> Tuple[bool, str]:
    """Reassignment validation: team size, active/available flags, and slot conflicts."""
    if len(new_detailers) != required:
        label = 'two detailers' if required == 2 else 'one detailer'
        return False, f"Express jobs require exactly {label}." if required == 2 else f"Standard jobs require {label}."
    appointment_date = job.appointment_date.date() if hasattr(job.appointment_date, 'date') else job.appointment_date
    start_min, end_min = _job_window_minutes(job)
    for detailer in new_detailers:
        if not detailer.is_active or not detailer.is_available:
            return False, f"{detailer.user.get_full_name() if detailer.user else 'Detailer'} is not available."
        if _detailer_has_conflict(
            detailer,
            appointment_date,
            start_min,
            end_min,
            customer_lat=job.latitude,
            customer_lng=job.longitude,
            exclude_job_id=job.id,
        ):
            return False, f"{detailer.user.get_full_name() if detailer.user else 'Detailer'} is no longer free for this slot."
    return True, ''


def _validate_new_team_for_bulk(
    jobs: List[Job],
    new_detailers: List[Detailer],
) -> Tuple[bool, str]:
    """Reassignment validation: bulk envelope free, then per-job non-overlap within the new team."""
    if len(new_detailers) < 1:
        return False, 'Pick at least one replacement detailer.'
    appointment_date = jobs[0].appointment_date.date() if hasattr(jobs[0].appointment_date, 'date') else jobs[0].appointment_date
    env_start, env_end, _ = _bulk_envelope_minutes(jobs)
    for detailer in new_detailers:
        if not detailer.is_active or not detailer.is_available:
            return False, f"{detailer.user.get_full_name() if detailer.user else 'Detailer'} is not available."
        if _detailer_has_conflict(
            detailer,
            appointment_date,
            env_start,
            env_end,
            customer_lat=jobs[0].latitude,
            customer_lng=jobs[0].longitude,
        ):
            return False, f"{detailer.user.get_full_name() if detailer.user else 'Detailer'} is busy during the bulk window."
    by_index = [list(new_detailers) for _ in jobs]
    used_per_detailer: dict = {d.id: [] for d in new_detailers}
    for idx, job in enumerate(jobs):
        s, e = _job_window_minutes(job)
        chosen = None
        for detailer in by_index[idx]:
            overlap = False
            for prev_s, prev_e in used_per_detailer[detailer.id]:
                if s < prev_e and e > prev_s:
                    overlap = True
                    break
            if not overlap:
                chosen = detailer
                break
        if not chosen:
            return False, 'Selected team cannot cover all bulk vehicles without overlap. Pick more detailers or different ones.'
        used_per_detailer[chosen.id].append((s, e))
    return True, ''


def _assign_team_to_bulk(jobs: List[Job], new_detailers: List[Detailer]):
    """Distribute bulk jobs across new team in time order, never giving a detailer overlapping work."""
    used_per_detailer: dict = {d.id: [] for d in new_detailers}
    for job in jobs:
        s, e = _job_window_minutes(job)
        chosen = None
        for detailer in new_detailers:
            overlap = False
            for prev_s, prev_e in used_per_detailer[detailer.id]:
                if s < prev_e and e > prev_s:
                    overlap = True
                    break
            if not overlap:
                chosen = detailer
                break
        if chosen is None:
            chosen = new_detailers[0]
        used_per_detailer[chosen.id].append((s, e))
        job.primary_detailer = chosen
        job.save(update_fields=['primary_detailer'])
        job.detailers.set([chosen])


def _parse_uuid_list(raw) -> Tuple[List[uuid.UUID], str]:
    """Parse ``new_detailer_ids`` from POST body; return (ids, error_message)."""
    if not isinstance(raw, list) or not raw:
        return [], 'new_detailer_ids is required.'
    out = []
    for item in raw:
        try:
            out.append(uuid.UUID(str(item)))
        except (ValueError, TypeError):
            return [], f"Invalid detailer id: {item}"
    return out, ''


class SupportJobsView(APIView):
    """Read-only candidate queries (GET) and reassignment mutations (POST) for support staff.

    Detailer JWT authentication is disabled; only :class:`SupportPermissionAccess` applies.
    """

    authentication_classes = ()
    permission_classes = [SupportPermissionAccess]

    get_action_handler = {
        'get_available_detailers': '_get_available_detailers',
        'get_reassignment_history': '_get_reassignment_history',
    }
    post_action_handler = {
        'reassign': '_post_reassign',
    }

    def get(self, request, *args, **kwargs):
        """Dispatch GET ``action`` to available-detailers or history handler."""
        action = kwargs.get('action')
        if action not in self.get_action_handler:
            return Response({'error': 'Invalid action'}, status=status.HTTP_400_BAD_REQUEST)
        return getattr(self, self.get_action_handler[action])(request)

    def post(self, request, *args, **kwargs):
        """Dispatch POST ``action`` (currently ``reassign`` only)."""
        action = kwargs.get('action')
        if action not in self.post_action_handler:
            return Response({'error': 'Invalid action'}, status=status.HTTP_400_BAD_REQUEST)
        return getattr(self, self.post_action_handler[action])(request)

    def _get_available_detailers(self, request):
        """List replacement detailers for a single job or bulk reference."""
        booking_reference = (request.query_params.get('booking_reference') or '').strip()
        is_bulk = (request.query_params.get('bulk') or '').strip().lower() == 'true'
        if not booking_reference:
            return Response({'error': 'booking_reference is required'}, status=status.HTTP_400_BAD_REQUEST)

        if is_bulk:
            jobs = _bulk_jobs_for_reference(booking_reference)
            if not jobs:
                return Response({'error': 'No jobs found for this bulk reference'}, status=status.HTTP_404_NOT_FOUND)
            # Reassignment validation: bulk jobs must not be in progress, completed, or cancelled.
            blocked = [j for j in jobs if j.status in BLOCKED_JOB_STATUSES]
            if blocked:
                return Response(
                    {'error': 'One or more jobs in this bulk are already in progress, completed, or cancelled.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            current = []
            for j in jobs:
                if j.primary_detailer_id:
                    current.append(str(j.primary_detailer_id))
            current = list(dict.fromkeys(current))
            candidates = _candidates_for_bulk(jobs)
            return Response(
                {
                    'data': {
                        'booking_reference': booking_reference,
                        'is_bulk': True,
                        'is_express': False,
                        'job_count': len(jobs),
                        'required_count': max(1, len(current)),
                        'current_detailer_ids': current,
                        'candidates': candidates,
                    }
                },
                status=status.HTTP_200_OK,
            )

        try:
            job = (
                Job.objects.select_related('service_type', 'primary_detailer__user')
                .prefetch_related('detailers__user')
                .get(booking_reference=booking_reference)
            )
        except Job.DoesNotExist:
            return Response({'error': 'Job not found'}, status=status.HTTP_404_NOT_FOUND)

        # Reassignment validation: terminal job statuses cannot be reassigned.
        if job.status in BLOCKED_JOB_STATUSES:
            return Response(
                {'error': f"Job is {job.status} and cannot be reassigned."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        is_express = job.detailers.count() >= 2
        required = 2 if is_express else 1
        current = [str(d.id) for d in job.detailers.all()]
        if not current and job.primary_detailer_id:
            current = [str(job.primary_detailer_id)]
        candidates = _candidates_for_single_job(job)
        return Response(
            {
                'data': {
                    'booking_reference': booking_reference,
                    'is_bulk': False,
                    'is_express': is_express,
                    'job_count': 1,
                    'required_count': required,
                    'current_detailer_ids': current,
                    'candidates': candidates,
                }
            },
            status=status.HTTP_200_OK,
        )

    def _post_reassign(self, request):
        """Route reassignment to single-job or bulk handler based on ``is_bulk``.

        Body: ``booking_reference``, ``new_detailer_ids`` (list of UUIDs), ``is_bulk``,
        ``reason_code`` (from :class:`JobReassignmentAudit.REASON_CHOICES`),
        ``reason_notes``, ``support_user_id``, ``support_user_email``.
        """
        data = request.data if hasattr(request.data, 'get') else {}
        booking_reference = (data.get('booking_reference') or '').strip()
        is_bulk = bool(data.get('is_bulk'))
        new_ids_raw = data.get('new_detailer_ids') or []
        reason_code = (data.get('reason_code') or 'other').strip().lower()
        valid_reasons = {choice[0] for choice in JobReassignmentAudit.REASON_CHOICES}
        if reason_code not in valid_reasons:
            reason_code = 'other'
        reason_notes = (data.get('reason_notes') or '').strip()
        support_user_id = (data.get('support_user_id') or '').strip()
        support_user_email = (data.get('support_user_email') or '').strip()

        if not booking_reference:
            return Response({'error': 'booking_reference is required'}, status=status.HTTP_400_BAD_REQUEST)

        new_ids, err = _parse_uuid_list(new_ids_raw)
        if err:
            return Response({'error': err}, status=status.HTTP_400_BAD_REQUEST)

        if is_bulk:
            return self._reassign_bulk(
                booking_reference, new_ids, reason_code, reason_notes,
                support_user_id, support_user_email,
            )
        return self._reassign_single(
            booking_reference, new_ids, reason_code, reason_notes,
            support_user_id, support_user_email,
        )

    def _reassign_single(self, booking_reference, new_ids, reason_code, reason_notes,
                         support_user_id, support_user_email):
        """Atomically replace crew on one job after validation and audit."""
        try:
            with transaction.atomic():
                job = (
                    Job.objects.select_for_update()
                    .select_related('service_type', 'primary_detailer__user')
                    .prefetch_related('detailers__user')
                    .get(booking_reference=booking_reference)
                )

                # Reassignment validation: refuse in_progress, completed, or cancelled jobs.
                if job.status in BLOCKED_JOB_STATUSES:
                    return Response(
                        {'error': f"Job is {job.status} and cannot be reassigned."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                old_detailer_ids = [str(d.id) for d in job.detailers.all()]
                if not old_detailer_ids and job.primary_detailer_id:
                    old_detailer_ids = [str(job.primary_detailer_id)]
                is_express = len(old_detailer_ids) >= 2 if old_detailer_ids else False
                required = 2 if is_express else 1

                if any(str(uid) in old_detailer_ids for uid in new_ids):
                    return Response(
                        {'error': 'Replacement crew cannot include detailers already on this job.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                new_detailers = list(
                    Detailer.objects.select_related('user').filter(id__in=new_ids)
                )
                if len(new_detailers) != len(new_ids):
                    return Response({'error': 'One or more selected detailers not found.'}, status=status.HTTP_400_BAD_REQUEST)
                ordered = []
                ids_seen = set()
                by_id = {d.id: d for d in new_detailers}
                for uid in new_ids:
                    if uid in by_id and uid not in ids_seen:
                        ordered.append(by_id[uid])
                        ids_seen.add(uid)
                new_detailers = ordered

                # Reassignment validation: team size, availability, and slot conflicts.
                ok, err = _validate_new_team_for_single(job, new_detailers, required)
                if not ok:
                    return Response({'error': err}, status=status.HTTP_400_BAD_REQUEST)

                previous_status = job.status
                job.primary_detailer = new_detailers[0]
                job.save(update_fields=['primary_detailer'])
                job.detailers.set(new_detailers)

                assigned_payload = [_detailer_payload_from(d) for d in new_detailers]

                JobReassignmentAudit.objects.create(
                    booking_reference=booking_reference,
                    is_bulk=False,
                    is_express=is_express,
                    job_count=1,
                    old_detailer_ids=old_detailer_ids,
                    new_detailer_ids=[str(d.id) for d in new_detailers],
                    reason_code=reason_code,
                    reason_notes=reason_notes,
                    support_user_id=support_user_id,
                    support_user_email=support_user_email,
                    previous_status=previous_status,
                )
        except Job.DoesNotExist:
            return Response({'error': 'Job not found'}, status=status.HTTP_404_NOT_FOUND)
        except Exception as exc:
            logger.exception('Single reassignment failed for %s', booking_reference)
            return Response({'error': str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        for detailer in new_detailers:
            try:
                _notify_new_assignee(job, detailer)
            except Exception as exc:
                logger.warning('Notify new assignee failed for %s: %s', detailer.id, exc)

        try:
            publish_job_reassigned.delay(job.booking_reference, old_detailer_ids, assigned_payload, False)
        except Exception as exc:
            logger.warning('publish_job_reassigned failed: %s', exc)

        return Response(
            {
                'data': {
                    'booking_reference': booking_reference,
                    'is_bulk': False,
                    'is_express': is_express,
                    'old_detailer_ids': old_detailer_ids,
                    'assigned_detailers': assigned_payload,
                }
            },
            status=status.HTTP_200_OK,
        )

    def _reassign_bulk(self, booking_reference, new_ids, reason_code, reason_notes,
                       support_user_id, support_user_email):
        """Atomically replace crew across all bulk child jobs after validation and audit."""
        try:
            with transaction.atomic():
                jobs = list(
                    Job.objects.select_for_update()
                    .filter(booking_reference__startswith=f"{booking_reference.rstrip('-')}-")
                    .select_related('service_type', 'primary_detailer__user')
                    .prefetch_related('detailers__user')
                    .order_by('appointment_date', 'appointment_time', 'booking_reference')
                )
                if not jobs:
                    return Response({'error': 'No jobs found for this bulk reference'}, status=status.HTTP_404_NOT_FOUND)
                # Reassignment validation: every bulk child must be reassignable.
                blocked = [j for j in jobs if j.status in BLOCKED_JOB_STATUSES]
                if blocked:
                    return Response(
                        {'error': 'One or more jobs in this bulk are already in progress, completed, or cancelled.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                old_detailer_ids = []
                for j in jobs:
                    if j.primary_detailer_id:
                        old_detailer_ids.append(str(j.primary_detailer_id))
                    for d in j.detailers.all():
                        old_detailer_ids.append(str(d.id))
                old_detailer_ids = list(dict.fromkeys(old_detailer_ids))

                if any(str(uid) in old_detailer_ids for uid in new_ids):
                    return Response(
                        {'error': 'Replacement team cannot include detailers already assigned to this bulk order.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                new_detailers_qs = list(
                    Detailer.objects.select_related('user').filter(id__in=new_ids)
                )
                if len(new_detailers_qs) != len(new_ids):
                    return Response({'error': 'One or more selected detailers not found.'}, status=status.HTTP_400_BAD_REQUEST)
                by_id = {d.id: d for d in new_detailers_qs}
                ordered_team = []
                seen = set()
                for uid in new_ids:
                    if uid in by_id and uid not in seen:
                        ordered_team.append(by_id[uid])
                        seen.add(uid)
                new_team = ordered_team

                # Reassignment validation: bulk window free and per-job team coverage.
                ok, err = _validate_new_team_for_bulk(jobs, new_team)
                if not ok:
                    return Response({'error': err}, status=status.HTTP_400_BAD_REQUEST)

                previous_status = jobs[0].status
                _assign_team_to_bulk(jobs, new_team)

                assigned_payload = [_detailer_payload_from(d) for d in new_team]

                JobReassignmentAudit.objects.create(
                    booking_reference=booking_reference,
                    is_bulk=True,
                    is_express=False,
                    job_count=len(jobs),
                    old_detailer_ids=old_detailer_ids,
                    new_detailer_ids=[str(d.id) for d in new_team],
                    reason_code=reason_code,
                    reason_notes=reason_notes,
                    support_user_id=support_user_id,
                    support_user_email=support_user_email,
                    previous_status=previous_status,
                )
        except Exception as exc:
            logger.exception('Bulk reassignment failed for %s', booking_reference)
            return Response({'error': str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        for job in jobs:
            assignee = job.primary_detailer
            if not assignee:
                continue
            try:
                _notify_new_assignee(job, assignee)
            except Exception as exc:
                logger.warning('Bulk notify new assignee failed: %s', exc)
        try:
            publish_job_reassigned.delay(booking_reference, old_detailer_ids, assigned_payload, True)
        except Exception as exc:
            logger.warning('Bulk publish_job_reassigned failed: %s', exc)

        return Response(
            {
                'data': {
                    'booking_reference': booking_reference,
                    'is_bulk': True,
                    'is_express': False,
                    'old_detailer_ids': old_detailer_ids,
                    'assigned_detailers': assigned_payload,
                    'job_count': len(jobs),
                }
            },
            status=status.HTTP_200_OK,
        )

    def _get_reassignment_history(self, request):
        """Return up to 50 audit rows for ``booking_reference``, newest first."""
        booking_reference = (request.query_params.get('booking_reference') or '').strip()
        if not booking_reference:
            return Response({'error': 'booking_reference is required'}, status=status.HTTP_400_BAD_REQUEST)
        rows = JobReassignmentAudit.objects.filter(
            booking_reference=booking_reference
        ).order_by('-created_at')[:50]
        history = [
            {
                'id': str(row.id),
                'booking_reference': row.booking_reference,
                'is_bulk': row.is_bulk,
                'is_express': row.is_express,
                'job_count': row.job_count,
                'old_detailer_ids': row.old_detailer_ids or [],
                'new_detailer_ids': row.new_detailer_ids or [],
                'reason_code': row.reason_code,
                'reason_notes': row.reason_notes,
                'support_user_id': row.support_user_id,
                'support_user_email': row.support_user_email,
                'previous_status': row.previous_status,
                'created_at': row.created_at.isoformat() if row.created_at else '',
            }
            for row in rows
        ]
        return Response({'data': {'history': history}}, status=status.HTTP_200_OK)
