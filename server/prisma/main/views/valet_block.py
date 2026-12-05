"""
Client-server API for valet-day blocks.

**Auth:** ``ClientInternalPermission`` (``X-Client-Internal-Key``).

**POST:** ``open_block``, ``release_block``, ``reassign_block``.

Opening checks jobs and other active blocks first. If that check fails, no row is written.
"""
from __future__ import annotations

import logging

from django.db import IntegrityError, transaction
from django.utils.dateparse import parse_datetime
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from main.models import Detailer, Job, ValetDayBlock
from main.permissions import ClientInternalPermission
from main.utils.uuid_helpers import parse_uuid
from main.utils.valet_blocks import describe_open_conflict

logger = logging.getLogger(__name__)


def _aware(raw):
    parsed = parse_datetime(str(raw or "").strip())
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


class ValetBlockView(APIView):
    """Create, release, or move the single active block for a valet day."""

    authentication_classes = []
    permission_classes = [ClientInternalPermission]

    action_handler = {
        "open_block": "_open_block",
        "release_block": "_release_block",
        "reassign_block": "_reassign_block",
    }

    def post(self, request, *args, **kwargs):
        action = kwargs.get("action")
        handler_name = self.action_handler.get(action)
        if handler_name is None:
            return Response({"error": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)
        return getattr(self, handler_name)(request)

    def _open_block(self, request):
        valet_day_id = str(request.data.get("valet_day_id") or "").strip()
        detailer_raw = request.data.get("detailer_id")
        starts_at = _aware(request.data.get("starts_at"))
        ends_at = _aware(request.data.get("ends_at"))
        if not valet_day_id or detailer_raw in (None, "") or starts_at is None or ends_at is None or ends_at <= starts_at:
            return Response(
                {"error": "valet_day_id, detailer_id, starts_at, and ends_at are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        detailer_id = parse_uuid(detailer_raw)
        if detailer_id is None:
            logger.warning("valet_block.invalid_detailer_id action=open_block")
            return Response(
                {"error": "Invalid detailer_id.", "code": "invalid_uuid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                detailer = Detailer.objects.select_for_update().filter(pk=detailer_id, is_active=True).first()
                if detailer is None:
                    return Response({"error": "Detailer is not available."}, status=status.HTTP_404_NOT_FOUND)
                existing = (
                    ValetDayBlock.objects.select_for_update()
                    .filter(valet_day_id=valet_day_id, status=ValetDayBlock.STATUS_ACTIVE)
                    .first()
                )
                if existing is not None:
                    logger.warning(
                        "valet_block_conflict action=open_block valet_day=%s detailer=%s",
                        valet_day_id,
                        detailer_id,
                    )
                    return Response(
                        {"error": "This valet day already has an active block."},
                        status=status.HTTP_409_CONFLICT,
                    )
                conflict = describe_open_conflict(detailer, starts_at, ends_at)
                if conflict:
                    logger.warning(
                        "valet_block_conflict action=open_block valet_day=%s detailer=%s reason=schedule",
                        valet_day_id,
                        detailer_id,
                    )
                    return Response({"error": conflict}, status=status.HTTP_409_CONFLICT)
                block = ValetDayBlock.objects.create(
                    valet_day_id=valet_day_id,
                    detailer=detailer,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    status=ValetDayBlock.STATUS_ACTIVE,
                )
        except IntegrityError:
            logger.warning(
                "valet_block_conflict action=open_block valet_day=%s detailer=%s reason=integrity",
                valet_day_id,
                detailer_id,
            )
            return Response({"error": "This valet day already has an active block."}, status=status.HTTP_409_CONFLICT)
        logger.info(
            "valet_block_opened valet_day=%s detailer=%s block=%s starts=%s ends=%s",
            valet_day_id,
            detailer_id,
            block.id,
            starts_at.isoformat(),
            ends_at.isoformat(),
        )
        return Response({"data": {"blockId": str(block.id)}}, status=status.HTTP_201_CREATED)

    def _release_block(self, request):
        valet_day_id = str(request.data.get("valet_day_id") or "").strip()
        if not valet_day_id:
            return Response({"error": "valet_day_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        updated = ValetDayBlock.objects.filter(
            valet_day_id=valet_day_id,
            status=ValetDayBlock.STATUS_ACTIVE,
        ).update(status=ValetDayBlock.STATUS_RELEASED)
        logger.info("valet_block_released valet_day=%s released=%s", valet_day_id, updated)
        return Response({"data": {"released": updated}})

    def _reassign_block(self, request):
        valet_day_id = str(request.data.get("valet_day_id") or "").strip()
        detailer_raw = request.data.get("detailer_id")
        if not valet_day_id or detailer_raw in (None, ""):
            return Response(
                {"error": "valet_day_id and detailer_id are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        detailer_id = parse_uuid(detailer_raw)
        if detailer_id is None:
            logger.warning("valet_block.invalid_detailer_id action=reassign_block")
            return Response(
                {"error": "Invalid detailer_id.", "code": "invalid_uuid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                block = (
                    ValetDayBlock.objects.select_for_update()
                    .filter(valet_day_id=valet_day_id, status=ValetDayBlock.STATUS_ACTIVE)
                    .first()
                )
                if block is None:
                    return Response({"error": "This valet day has no active block."}, status=status.HTTP_404_NOT_FOUND)
                detailer = Detailer.objects.select_for_update().filter(pk=detailer_id, is_active=True).first()
                if detailer is None:
                    return Response({"error": "Detailer is not available."}, status=status.HTTP_404_NOT_FOUND)
                jobs = []
                if block.detailer_id != detailer.id:
                    conflict = describe_open_conflict(
                        detailer,
                        block.starts_at,
                        block.ends_at,
                        exclude_valet_day_id=block.valet_day_id,
                    )
                    if conflict:
                        logger.warning(
                            "valet_block_conflict action=reassign_block valet_day=%s detailer=%s",
                            valet_day_id,
                            detailer_id,
                        )
                        return Response({"error": conflict}, status=status.HTTP_409_CONFLICT)
                    block.detailer = detailer
                    block.save(update_fields=["detailer"])
                jobs = list(
                    Job.objects.select_for_update()
                    .filter(valet_day_id=valet_day_id)
                    .exclude(status__in=["completed", "cancelled"])
                )
                for job in jobs:
                    job.primary_detailer = detailer
                    job.save(update_fields=["primary_detailer", "updated_at"])
                    job.detailers.set([detailer])
        except IntegrityError:
            logger.warning(
                "valet_block_conflict action=reassign_block valet_day=%s detailer=%s reason=integrity",
                valet_day_id,
                detailer_id,
            )
            return Response({"error": "Could not move the block."}, status=status.HTTP_409_CONFLICT)
        logger.info(
            "valet_block_reassigned valet_day=%s detailer=%s jobs_updated=%s",
            valet_day_id,
            detailer_id,
            len(jobs),
        )
        return Response({"data": {"detailerId": str(detailer_id), "jobsUpdated": len(jobs)}})
