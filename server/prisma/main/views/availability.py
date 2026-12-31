"""
Detailer availability and client-facing slot APIs.

**Auth:** ``AllowAny`` for ``get_timeslots`` and ``check_bulk_capacity`` (client stack via Docker);
``IsAuthenticated`` for detailer calendar CRUD.

**Public GET:** slot list for a city/date; bulk capacity windows (morning/afternoon/fullday).

**Authenticated GET/POST:** load/save unavailability, busy hours for a date.

**Slot generation:** business hours 09:00–21:00; candidate starts every ``SLOT_STEP_MINUTES``.
Drive gaps come from ``main.utils.travel`` (Routes API, home base for the first job).
Same-day requests never offer slots earlier than now plus the drive from home; past dates return no slots.
"""
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from django.db.models import Q
from main.models import Detailer, Availability, Job, ServiceType
from main.utils.detailer_matcher import find_detailers_for_location
from main.utils.travel import (
    bulk_inbound_gap,
    detailer_can_take_slot,
    fallback_gap_minutes,
    jobs_for_detailer,
    prefetch_detailer_day,
    representative_bulk_gap,
    slot_step_minutes,
)
from datetime import datetime, time, timedelta
from django.utils import timezone
import json


def _merge_times_to_ranges(time_strings):
    """
    Convert a sorted list of time strings (e.g. ["06:00","07:00","08:00","10:00"])
    into contiguous (start_time, end_time) ranges as datetime.time.
    E.g. ["06:00","07:00","08:00","10:00"] -> [(06:00, 09:00), (10:00, 11:00)].
    Each slot is treated as one hour; end = start + 1 hour for the last in a run.
    """
    if not time_strings:
        return []
    ranges = []
    try:
        times = [datetime.strptime(t, "%H:%M").time() for t in sorted(time_strings)]
    except (ValueError, TypeError):
        return []
    start = times[0]
    prev = times[0]
    for i in range(1, len(times)):
        prev_minutes = prev.hour * 60 + prev.minute
        curr_minutes = times[i].hour * 60 + times[i].minute
        if curr_minutes != prev_minutes + 60:
            # Not consecutive: close current range at prev + 1 hour
            end_minutes = prev_minutes + 60
            end = time(end_minutes // 60, end_minutes % 60)
            ranges.append((start, end))
            start = times[i]
        prev = times[i]
    end_minutes = prev.hour * 60 + prev.minute + 60
    end = time(end_minutes // 60, end_minutes % 60) if end_minutes < 24 * 60 else time(23, 59)
    ranges.append((start, end))
    return ranges


def _range_to_hour_slots(start_min, end_min):
    """
    Return set of 'HH:00' for business hours 8-20 that overlap [start_min, end_min).
    UI only has whole-hour slots (09:00, 10:00, ...), so a job at 09:30 must block 09:00.
    If end_min <= start_min (e.g. duration 0), still block the hour containing start_min.
    """
    out = set()
    if end_min <= start_min:
        end_min = start_min + 1
    for h in range(8, 21):
        slot_start = h * 60
        slot_end = (h + 1) * 60
        if start_min < slot_end and end_min > slot_start:
            out.add(f"{h:02d}:00")
    return out


def _local_wall(value):
    """Return an aware datetime in the current timezone. Naive values are treated as local."""
    if value is None:
        return None
    tz = timezone.get_current_timezone()
    if timezone.is_naive(value):
        value = timezone.make_aware(value, tz)
    return timezone.localtime(value, tz)


def _valet_windows(detailer, start_date, end_date):
    """Active valet-day windows for this detailer, as local date plus start and end.

    A lookup failure returns no windows so the crew calendar can still open the day.
    """
    try:
        from main.models import ValetDayBlock

        tz = timezone.get_current_timezone()
        window_start = timezone.make_aware(datetime.combine(start_date, time.min), tz)
        window_end = window_start + timedelta(days=(end_date - start_date).days + 1)
        rows = ValetDayBlock.objects.filter(
            detailer=detailer,
            status=ValetDayBlock.STATUS_ACTIVE,
            starts_at__lt=window_end,
            ends_at__gt=window_start,
        ).order_by("starts_at")
        windows = []
        hours_by_date = {}
        for row in rows:
            local_start = _local_wall(row.starts_at)
            local_end = _local_wall(row.ends_at)
            if local_start is None or local_end is None:
                continue
            day = max(local_start.date(), start_date)
            last = min(local_end.date(), end_date)
            while day <= last:
                start_min = 0 if day > local_start.date() else local_start.hour * 60 + local_start.minute
                end_min = 24 * 60 if day < local_end.date() else local_end.hour * 60 + local_end.minute
                key = day.isoformat()
                hours_by_date.setdefault(key, set()).update(_range_to_hour_slots(start_min, end_min))
                if day == local_start.date():
                    windows.append(
                        {
                            "date": key,
                            "start": local_start.strftime("%H:%M"),
                            "end": local_end.strftime("%H:%M"),
                        }
                    )
                day += timedelta(days=1)
        return windows, hours_by_date
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Could not load valet windows")
        return [], {}


class AvailabilityView(APIView):
    """
    Availability router: public slot/capacity for client booking; authenticated calendar for detailers.
    """

    public_actions = ['get_timeslots', 'check_bulk_capacity']

    def get_permissions(self):
        """
        Allow unauthenticated access only for client-stack actions in ``public_actions``.

        Returns:
            List of permission instances for the current action.
        """
        action = self.kwargs.get('action')
        if action in self.public_actions:
            permission_classes = [AllowAny]
        else:
            permission_classes = [IsAuthenticated]
        return [permission() for permission in permission_classes]
    
    
    action_handler = {
        'get_timeslots': 'get_timeslots',
        'check_bulk_capacity': 'check_bulk_capacity',
        'get_availability': 'get_availability',
        'create_availability': 'create_availability',
        'get_busy_times': 'get_busy_times',
    }

    def get(self, request, *args, **kwargs):
        """Route GET ``action`` to handler."""
        action = kwargs.get('action')
        if action not in self.action_handler:
            return Response({"error": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)
        handler = getattr(self, self.action_handler[action])
        return handler(request)

    def post(self, request, *args, **kwargs):
        """Route POST ``action`` to handler."""
        action = kwargs.get('action')
        if action not in self.action_handler:
            return Response({"error": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)
        handler = getattr(self, self.action_handler[action])
        return handler(request)
    
    
    def get_timeslots(self, request):
        """
        Get available time slots for detailers in a specific location
        
        Query Parameters:
        - date: YYYY-MM-DD format
        - service_duration: Duration in minutes
        - country: Country name
        - city: City name
        - latitude: Optional - Client latitude for geographic fallback (30km radius)
        - longitude: Optional - Client longitude for geographic fallback (30km radius)
        - is_express_service: Boolean (optional) - if True, checks for 2 available detailers
        
        Returns:
        - slots: Array of available time slots
        """
        try:
            data = request.query_params
            date_str = data.get('date')
            service_duration = int(data.get('service_duration', 60))
            country = data.get('country').strip() if data.get('country') else None
            city = data.get('city').strip() if data.get('city') else None
            latitude_str = data.get('latitude')
            longitude_str = data.get('longitude')
            is_express_service = data.get('is_express_service', 'false').lower() == 'true'

            # Validate required parameters (lat/lng now required for Spire distance check)
            if not all([date_str, country, city, latitude_str, longitude_str]):
                return Response({
                    "error": "Missing required parameters: date, country, city, latitude, longitude"
                }, status=status.HTTP_400_BAD_REQUEST)

            # Parse lat/lng
            try:
                latitude = float(latitude_str)
                longitude = float(longitude_str)
            except (TypeError, ValueError):
                return Response({
                    "error": "Invalid latitude or longitude"
                }, status=status.HTTP_400_BAD_REQUEST)

            # Parse date
            try:
                target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                return Response({
                    "error": "Invalid date format. Use YYYY-MM-DD"
                }, status=status.HTTP_400_BAD_REQUEST)

            # Get detailers - now returns service_area_info with Spire distance check
            # Client must be within 35km of Spire of Dublin
            detailers, _, service_area_info = find_detailers_for_location(
                country=country,
                city=city,
                latitude=latitude,
                longitude=longitude,
                is_available=True,
            )

            # Check for out of range error
            if service_area_info and service_area_info.get("error") == "out_of_range":
                return Response({
                    "error": service_area_info.get("message"),
                    "slots": []
                }, status=status.HTTP_200_OK)

            if not detailers.exists():
                return Response({
                    "error": "No active detailers found. We are currently working to bring Prisma Car Care closer to you. Please check back another time.",
                    "slots": []
                }, status=status.HTTP_200_OK)

            # Slot generation: business hours 9–21; first slot 9:00
            business_start = time(9, 0)
            first_slot_start = time(9, 0)
            business_end = time(21, 0)
            slot_step = slot_step_minutes()

            # Same-day requests: don't offer slots that have already passed. Per-detailer
            # drive time from home (or the previous job) is applied in the clash check.
            today_local = timezone.localtime(timezone.now()).date()
            if target_date == today_local:
                now_local = timezone.localtime(timezone.now())
                now_minutes = now_local.hour * 60 + now_local.minute
                first_slot_minutes = max(
                    first_slot_start.hour * 60 + first_slot_start.minute,
                    now_minutes,
                )
                # Round up to the next slot step so we don't offer a start already underway.
                if first_slot_minutes % slot_step:
                    first_slot_minutes += slot_step - (first_slot_minutes % slot_step)
                business_end_minutes = business_end.hour * 60 + business_end.minute
                if first_slot_minutes >= business_end_minutes:
                    return Response({
                        "error": "No more slots available today. Business hours have ended for today.",
                        "slots": [],
                    }, status=status.HTTP_200_OK)
                first_slot_start = time(first_slot_minutes // 60, first_slot_minutes % 60)
            elif target_date < today_local:
                return Response({
                    "error": "Cannot book a date in the past.",
                    "slots": [],
                }, status=status.HTTP_200_OK)

            # Candidate starts every slot_step minutes; drive gaps are checked per detailer.
            all_slots = self._generate_time_slots(
                first_slot_start,
                business_end,
                service_duration,
                slot_step,
            )

            # Availability table stores when detailers are NOT available (off work). Subtract those windows.
            detailer_unavailability = Availability.objects.filter(
                detailer__in=detailers,
                date=target_date,
            ).select_related("detailer")

            existing_jobs = Job.objects.filter(
                primary_detailer__in=detailers,
                appointment_date__date=target_date,
                status__in=["accepted", "in_progress", "pending"],
            ).select_related("primary_detailer")

            available_slots = self._calculate_available_slots(
                all_slots,
                existing_jobs,
                service_duration,
                slot_step,
                detailers=list(detailers),
                detailer_unavailability=detailer_unavailability,
                on_date=target_date,
                customer_lat=latitude,
                customer_lng=longitude,
                is_express=is_express_service,
            )

            if not available_slots:
                return Response({
                    "error": "No available slots found",
                    "slots": []
                }, status=status.HTTP_200_OK)
            return Response({
                "slots": available_slots,
            }, status=status.HTTP_200_OK)

        except ValueError as e:
            return Response({
                "error": f"Invalid parameter: {str(e)}"
            }, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({
                "error": f"Server error: {str(e)}"
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


    def check_bulk_capacity(self, request):
        """
        Check if there is enough aggregate detailer capacity for a bulk booking on a given date.
        GET/POST params: date (YYYY-MM-DD), workload_minutes, service_duration (minutes per vehicle),
                        country, city, optional latitude, longitude.
        Returns booking options (morning/afternoon/fullday) with best_start_time, estimated_finish_time,
        suggested_team_size when capacity >= workload_minutes.
        """
        try:
            data = request.query_params if request.method == 'GET' else (request.data or {})
            date_str = data.get('date')
            workload_minutes = data.get('workload_minutes')
            service_duration = data.get('service_duration')
            country = (data.get('country') or '').strip()
            city = (data.get('city') or '').strip()
            latitude_str = data.get('latitude')
            longitude_str = data.get('longitude')

            # Validate required parameters (lat/lng now required for Spire distance check)
            if not date_str or not country or not city or not latitude_str or not longitude_str:
                return Response({
                    "error": "Missing required parameters: date, country, city, latitude, longitude"
                }, status=status.HTTP_400_BAD_REQUEST)

            # Parse lat/lng
            try:
                latitude = float(latitude_str)
                longitude = float(longitude_str)
            except (TypeError, ValueError):
                return Response({
                    "error": "Invalid latitude or longitude"
                }, status=status.HTTP_400_BAD_REQUEST)
            try:
                workload_minutes = int(workload_minutes)
            except (TypeError, ValueError):
                return Response({
                    "error": "workload_minutes must be an integer"
                }, status=status.HTTP_400_BAD_REQUEST)
            try:
                service_duration = int(service_duration) if service_duration is not None else 60
            except (TypeError, ValueError):
                service_duration = 60

            try:
                target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                return Response({
                    "error": "Invalid date format. Use YYYY-MM-DD"
                }, status=status.HTTP_400_BAD_REQUEST)

            # Bulk booking branch: reject same-day bulk if not enough minutes left until 21:00
            business_end = time(21, 0)
            today = timezone.now().date()
            same_day_minutes_left = None
            if target_date == today:
                now_param = data.get('now')
                if now_param:
                    try:
                        now_dt = datetime.fromisoformat(now_param.replace('Z', '+00:00'))
                        if timezone.is_naive(now_dt):
                            now_dt = timezone.make_aware(now_dt, timezone.get_current_timezone())
                        now_dt = timezone.localtime(now_dt)
                        now_minutes = now_dt.hour * 60 + now_dt.minute
                    except (ValueError, TypeError):
                        now_minutes = timezone.now().hour * 60 + timezone.now().minute
                else:
                    now_dt = timezone.now()
                    now_minutes = now_dt.hour * 60 + now_dt.minute
                business_end_min = 21 * 60
                same_day_minutes_left = business_end_min - now_minutes
                # Workload alone cannot fit. Inbound drive is checked after detailers load.
                if same_day_minutes_left < workload_minutes:
                    return Response({
                        "error": "Too late for this volume today. Business closes at 9pm. Try fewer vehicles or another day.",
                        "available": False,
                        "options": [],
                    }, status=status.HTTP_200_OK)

            # Same-location bulk: no travel between jobs; slot = duration only
            slot_length = service_duration

            # Window boundaries (minutes from midnight for comparison)
            business_start = time(9, 0)
            business_end = time(21, 0)
            morning_end = time(12, 0)
            afternoon_end = time(18, 0)

            # Get detailers - now returns service_area_info with Spire distance check
            detailers, _, service_area_info = find_detailers_for_location(
                country=country,
                city=city,
                latitude=latitude,
                longitude=longitude,
                is_available=True,
            )

            # Check for out of range error
            if service_area_info and service_area_info.get("error") == "out_of_range":
                return Response({
                    "error": service_area_info.get("message"),
                    "available": False,
                    "options": [],
                }, status=status.HTTP_200_OK)

            if not detailers.exists():
                return Response({
                    "error": "Not enough capacity on this date. Try another date or fewer vehicles.",
                    "available": False,
                    "options": [],
                }, status=status.HTTP_200_OK)

            # Availability table = when detailers are NOT available. Default = available (business hours).
            detailer_unavailability = Availability.objects.filter(
                detailer__in=detailers,
                date=target_date,
            ).select_related("detailer")

            existing_jobs = Job.objects.filter(
                primary_detailer__in=detailers,
                appointment_date__date=target_date,
                status__in=["accepted", "in_progress", "pending"],
            ).select_related("primary_detailer", "service_type")

            detailer_list = list(detailers)
            inbound_by_detailer = {
                d.id: bulk_inbound_gap(d, latitude, longitude, target_date, business_start)
                for d in detailer_list
            }
            bulk_drive = representative_bulk_gap(
                detailer_list, latitude, longitude, target_date, business_start
            )
            if same_day_minutes_left is not None and same_day_minutes_left < bulk_drive + workload_minutes:
                return Response({
                    "error": "Too late for this volume today. Business closes at 9pm. Try fewer vehicles or another day.",
                    "available": False,
                    "options": [],
                }, status=status.HTTP_200_OK)

            def minutes_since_midnight(t):
                return t.hour * 60 + t.minute

            def free_intervals_in_range(detailer_id, range_start, range_end):
                """
                Return list of (start_min, end_min) for contiguous free segments
                in [range_start, range_end), in minutes from midnight.
                """
                start_min = minutes_since_midnight(range_start)
                end_min = minutes_since_midnight(range_end)
                blocked = []
                unavails = detailer_unavailability.filter(detailer_id=detailer_id)
                for u in unavails:
                    u_start = minutes_since_midnight(u.start_time)
                    u_end = minutes_since_midnight(u.end_time)
                    overlap_start = max(u_start, start_min)
                    overlap_end = min(u_end, end_min)
                    if overlap_end > overlap_start:
                        blocked.append((overlap_start, overlap_end))
                from main.utils.valet_blocks import blocks_by_detailer
                for b_start, b_end in blocks_by_detailer([detailer_id], target_date).get(detailer_id, []):
                    overlap_start = max(b_start, start_min)
                    overlap_end = min(b_end, end_min)
                    if overlap_end > overlap_start:
                        blocked.append((overlap_start, overlap_end))
                inbound = inbound_by_detailer.get(detailer_id, fallback_gap_minutes())
                jobs_here = existing_jobs.filter(primary_detailer_id=detailer_id)
                for job in jobs_here:
                    j_start = minutes_since_midnight(job.appointment_time)
                    j_dur = job.slot_duration_minutes()
                    # Drive in before the job and out after it, using this detailer's inbound gap
                    # as a conservative stand-in when neighbouring pins are unknown.
                    j_block_start = max(0, j_start - inbound)
                    is_bulk = (
                        getattr(job, "booking_reference", "")
                        and "-" in job.booking_reference
                        and job.booking_reference.split("-")[-1].isdigit()
                    )
                    after = 0 if (job.valet_day_id or is_bulk) else inbound
                    j_end = j_start + j_dur + after
                    overlap_start = max(j_block_start, start_min)
                    overlap_end = min(j_end, end_min)
                    if overlap_end > overlap_start:
                        blocked.append((overlap_start, overlap_end))
                if not blocked:
                    return [(start_min, end_min)] if start_min < end_min else []
                blocked.sort(key=lambda x: x[0])
                merged = [blocked[0]]
                for a, b in blocked[1:]:
                    if a <= merged[-1][1]:
                        merged[-1] = (merged[-1][0], max(merged[-1][1], b))
                    else:
                        merged.append((a, b))
                free = []
                cur = start_min
                for a, b in merged:
                    if cur < a and cur < end_min:
                        free.append((cur, min(a, end_min)))
                    cur = max(cur, b)
                if cur < end_min:
                    free.append((cur, end_min))
                return free

            def max_contiguous_free_minutes_in_range(detailer_id, range_start, range_end):
                """Longest contiguous free block for this detailer in the window."""
                intervals = free_intervals_in_range(detailer_id, range_start, range_end)
                return max((e - s for s, e in intervals), default=0)

            # Build list of detailer ids (from queryset)
            detailer_ids = list(detailers.values_list('id', flat=True))

            # Bulk capacity: evaluate morning / afternoon / fullday windows
            windows_config = [
                ('morning', business_start, morning_end),
                ('afternoon', morning_end, afternoon_end),
                ('fullday', business_start, business_end),
            ]
            options = []
            for window_name, w_start, w_end in windows_config:
                w_start_min = minutes_since_midnight(w_start)
                w_end_min = minutes_since_midnight(w_end)
                # For each detailer, get their longest contiguous free block in this window (minutes)
                max_contiguous_per_detailer = [
                    max_contiguous_free_minutes_in_range(did, w_start, w_end) for did in detailer_ids
                ]
                total_contiguous = sum(max_contiguous_per_detailer)
                if total_contiguous < workload_minutes:
                    continue
                # How many job slots we need: one per vehicle (workload_minutes = vehicles * service_duration)
                number_of_slots = (workload_minutes + service_duration - 1) // service_duration
                if number_of_slots <= 0:
                    number_of_slots = 1
                # How many slots each detailer can fit in their longest free block
                slots_per_detailer = [m // slot_length for m in max_contiguous_per_detailer]
                slots_per_detailer.sort(reverse=True)
                # Find minimum team size that can cover all slots (greedy: use busiest detailers first)
                team_size = 0
                slots_covered = 0
                for s in slots_per_detailer:
                    team_size += 1
                    slots_covered += s
                    if slots_covered >= number_of_slots:
                        break
                if slots_covered < number_of_slots:
                    continue
                # Busiest detailer needs: inbound drive + (ceil(number_of_slots/team_size) * service_duration)
                jobs_per_busiest = (number_of_slots + team_size - 1) // team_size
                required_window_minutes = bulk_drive + jobs_per_busiest * service_duration
                if (w_end_min - w_start_min) < required_window_minutes:
                    continue
                # Pick window start and estimated finish so create_bulk_booking gets the same convention:
                # We return WINDOW START (not first job start). create_bulk_booking adds the inbound drive,
                # so first job will be at window_start + drive. So we set best_start_time = segment start.
                busiest_idx = max(range(len(detailer_ids)), key=lambda i: max_contiguous_per_detailer[i])
                busiest_detailer_id = detailer_ids[busiest_idx]
                intervals = free_intervals_in_range(busiest_detailer_id, w_start, w_end)
                window_start_min = None
                for seg_start, seg_end in intervals:
                    if seg_end - seg_start >= required_window_minutes:
                        # Return window start (seg_start); first job will be at seg_start + drive in create_bulk_booking
                        window_start_min = seg_start
                        break
                if window_start_min is None:
                    continue
                # End of work = window start + inbound drive + all jobs for busiest detailer
                end_min = window_start_min + bulk_drive + jobs_per_busiest * service_duration
                end_min = min(end_min, w_end_min)
                best_start_time = time(window_start_min // 60, window_start_min % 60).strftime('%H:%M')
                estimated_finish_time = time(end_min // 60, end_min % 60).strftime('%H:%M')
                # Debug: log what we're promising so it matches create_bulk_booking's effective window
                effective_window_min = end_min - (window_start_min + bulk_drive)
                slots_in_returned_window = effective_window_min // slot_length
                print(
                    f"[check_bulk_capacity] option: window={window_name} best_start_time={best_start_time} "
                    f"estimated_finish_time={estimated_finish_time} team_size={team_size} "
                    f"number_of_slots={number_of_slots} slots_in_returned_window={slots_in_returned_window} "
                    f"required_window_minutes={required_window_minutes}"
                )
                options.append({
                    "window": window_name,
                    "best_start_time": best_start_time,
                    "estimated_finish_time": estimated_finish_time,
                    "suggested_team_size": team_size,
                })

            if not options:
                return Response({
                    "error": "Not enough capacity on this date. Try another date or fewer vehicles.",
                    "available": False,
                    "options": [],
                }, status=status.HTTP_200_OK)

            return Response({
                "available": True,
                "options": options,
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return Response({
                "error": f"Server error: {str(e)}",
                "available": False,
                "options": [],
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _generate_time_slots(self, start_time, end_time, service_duration, slot_step):
        """
        Build candidate slots from start until business end.

        Args:
            start_time: First slot start (``time``).
            end_time: Business end (``time``).
            service_duration: Minutes per service.
            slot_step: Minutes between candidate start times.

        Returns:
            List of ``{start_time, end_time, is_available}`` dicts (HH:MM strings).
        """
        slots = []
        current_time = start_time
        slot_step = max(1, int(slot_step or slot_step_minutes()))

        while current_time < end_time:
            start_minutes = current_time.hour * 60 + current_time.minute
            end_minutes = start_minutes + service_duration

            if end_minutes > (end_time.hour * 60 + end_time.minute):
                break

            end_time_slot = time(end_minutes // 60, end_minutes % 60)

            slots.append({
                "start_time": current_time.strftime("%H:%M"),
                "end_time": end_time_slot.strftime("%H:%M"),
                "is_available": True
            })

            next_start_minutes = start_minutes + slot_step
            if next_start_minutes >= 24 * 60:
                break
            current_time = time(next_start_minutes // 60, next_start_minutes % 60)

        return slots
    

    def _generate_slots_from_availability(self, detailer_availability, service_duration, slot_step):
        """
        Legacy helper: expand per-detailer availability rows into slot dicts (deduped by time range).

        Args:
            detailer_availability: Iterable of ``Availability`` rows.
            service_duration: Minutes per service.
            slot_step: Minutes between candidate slot starts.

        Returns:
            Unique sorted slot dicts with ``detailer_id`` / ``detailer_name``.
        """
        all_slots = []
        
        for availability in detailer_availability:
            # Generate slots for this detailer's availability window
            detailer_slots = self._generate_time_slots(
                availability.start_time,
                availability.end_time,
                service_duration,
                slot_step
            )
            
            # Add detailer info to each slot
            for slot in detailer_slots:
                slot['detailer_id'] = availability.detailer.id
                slot['detailer_name'] = availability.detailer.user.get_full_name()
            
            all_slots.extend(detailer_slots)
        
        # Remove duplicates and sort by start time
        unique_slots = []
        seen_times = set()
        
        for slot in sorted(all_slots, key=lambda x: x['start_time']):
            time_key = f"{slot['start_time']}-{slot['end_time']}"
            if time_key not in seen_times:
                seen_times.add(time_key)
                unique_slots.append(slot)
        
        return unique_slots


    def _calculate_available_slots(
        self,
        all_slots,
        existing_jobs,
        service_duration,
        travel_interval,
        detailers=None,
        detailer_unavailability=None,
        on_date=None,
        customer_lat=None,
        customer_lng=None,
        is_express=False,
    ):
        """
        Keep a slot if enough detailers can drive in, work, and still reach the next job.
        Express needs two free detailers.
        """
        detailers = detailers or []
        detailer_unavailability = list(detailer_unavailability or [])
        unavail_by_detailer = {}
        for u in detailer_unavailability:
            did = u.detailer_id
            if did not in unavail_by_detailer:
                unavail_by_detailer[did] = []
            unavail_by_detailer[did].append((u.start_time, u.end_time))

        from main.utils.valet_blocks import blocks_by_detailer
        valet_blocks = blocks_by_detailer([detailer.pk for detailer in detailers], on_date) if on_date else {}
        jobs_by_detailer = {}
        if on_date:
            for detailer in detailers:
                day_jobs = jobs_for_detailer(detailer, on_date)
                jobs_by_detailer[detailer.pk] = day_jobs
                prefetch_detailer_day(detailer, on_date, (customer_lat, customer_lng), day_jobs)

        needed = 2 if is_express else 1
        available_slots = []
        for slot in all_slots:
            slot_start = datetime.strptime(slot["start_time"], "%H:%M").time()
            slot_end = datetime.strptime(slot["end_time"], "%H:%M").time()
            free_count = 0
            for detailer in detailers:
                did = detailer.pk
                unavail_windows = unavail_by_detailer.get(did, [])
                if detailer_can_take_slot(
                    detailer,
                    on_date,
                    slot_start,
                    slot_end,
                    customer_lat,
                    customer_lng,
                    jobs=jobs_by_detailer.get(did),
                    valet_ranges=valet_blocks.get(did, []),
                    unavail_windows=unavail_windows,
                ):
                    free_count += 1
                    if free_count >= needed:
                        available_slots.append({
                            "start_time": slot["start_time"],
                            "end_time": slot["end_time"],
                            "is_available": True,
                        })
                        break
        return available_slots
    

    def get_availability(self, request):
        """
        GET: Load the detailer's unavailability (when they're not available for work).
        Calendar shows selected = unavailable (self-set or job). isBlockedByJob = job times (read-only).
        """
        try:
            try:
                detailer = Detailer.objects.get(user=request.user)
            except Detailer.DoesNotExist:
                return Response(
                    {"error": "Detailer profile not found"},
                    status=status.HTTP_403_FORBIDDEN,
                )
            today = timezone.now().date()
            end_date = today + timedelta(days=365)
            # All Availability rows for this detailer = when they're NOT available (unavailability)
            rows = Availability.objects.filter(
                detailer=detailer,
                date__gte=today,
                date__lte=end_date,
            ).order_by("date", "start_time")

            all_hours = [f"{h:02d}:00" for h in range(6, 21)]
            date_to_unavailable_hours = {}
            for r in rows:
                d = r.date.isoformat()
                if d not in date_to_unavailable_hours:
                    date_to_unavailable_hours[d] = set()
                start_min = r.start_time.hour * 60 + r.start_time.minute
                end_min = r.end_time.hour * 60 + r.end_time.minute
                for m in range(start_min, end_min, 60):
                    hour_str = f"{m // 60:02d}:{m % 60:02d}"
                    date_to_unavailable_hours[d].add(hour_str)

            date_to_job_hours = {}
            try:
                jobs = Job.objects.filter(
                    Q(primary_detailer=detailer) | Q(detailers=detailer),
                    appointment_date__date__gte=today,
                    appointment_date__date__lte=end_date,
                    status__in=["pending", "accepted", "in_progress"],
                ).distinct().select_related("service_type")
                for job in jobs:
                    if job.appointment_date is None or job.appointment_time is None:
                        continue
                    local_when = _local_wall(job.appointment_date)
                    if local_when is None:
                        continue
                    d = local_when.date().isoformat()
                    start_min = job.appointment_time.hour * 60 + job.appointment_time.minute
                    end_min = start_min + job.slot_duration_minutes()
                    date_to_job_hours.setdefault(d, set()).update(_range_to_hour_slots(start_min, end_min))
            except Exception:
                import logging
                logging.getLogger(__name__).exception("Could not load job hours for availability")
            valet_windows, valet_hours = _valet_windows(detailer, today, end_date)
            for day_key, hours in valet_hours.items():
                date_to_job_hours.setdefault(day_key, set()).update(hours)

            all_dates = sorted(
                set(date_to_unavailable_hours.keys()) | set(date_to_job_hours.keys())
            )
            selected_dates = []
            for d in all_dates:
                unavailable_hours = date_to_unavailable_hours.get(d, set())
                job_hours = date_to_job_hours.get(d, set())
                time_slots = []
                for h in all_hours:
                    hour_num = int(h.split(":")[0])
                    is_blocked_by_job = h in job_hours
                    # Selected = unavailable (either self-set or job)
                    is_selected = h in unavailable_hours or is_blocked_by_job
                    time_slots.append({
                        "id": f"{hour_num}-00",
                        "time": h,
                        "isSelected": is_selected,
                        "isBlockedByJob": is_blocked_by_job,
                    })
                selected_dates.append({
                    "date": d,
                    "timeSlots": time_slots,
                    "isSelected": True,
                })

            now = timezone.now()
            return Response({
                "selectedDates": selected_dates,
                "valetWindows": valet_windows,
                "currentMonth": now.strftime("%Y-%m"),
                "currentYear": now.year,
            }, status=status.HTTP_200_OK)
        except Exception as e:
            return Response(
                {"error": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def get_busy_times(self, request):
        """
        GET: Return hour slots (HH:MM) for a single date when the detailer has a job.
        Query param: date=YYYY-MM-DD.
        Response: { "date": "YYYY-MM-DD", "busySlots": ["09:00", "10:00", ...] }
        Assigned-job hours only (read-only in the crew app). Saved unavailability is not included.
        """
        try:
            try:
                detailer = Detailer.objects.get(user=request.user)
            except Detailer.DoesNotExist:
                return Response(
                    {"error": "Detailer profile not found"},
                    status=status.HTTP_403_FORBIDDEN,
                )
            date_str = request.query_params.get("date")
            if not date_str:
                return Response(
                    {"error": "Missing required parameter: date (YYYY-MM-DD)"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            except ValueError:
                return Response(
                    {"error": "Invalid date format. Use YYYY-MM-DD"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            today = timezone.now().date()
            if target_date < today:
                return Response(
                    {"date": date_str, "busySlots": []},
                    status=status.HTTP_200_OK,
                )
            busy = set()
            try:
                jobs = Job.objects.filter(
                    Q(primary_detailer=detailer) | Q(detailers=detailer),
                    appointment_date__date=target_date,
                    status__in=["pending", "accepted", "in_progress"],
                ).distinct().select_related("service_type")
                for job in jobs:
                    clock = job.appointment_time
                    if clock is None:
                        continue
                    start_min = clock.hour * 60 + clock.minute
                    end_min = start_min + job.slot_duration_minutes()
                    busy |= _range_to_hour_slots(start_min, end_min)
            except Exception:
                import logging
                logging.getLogger(__name__).exception("Could not load job hours for %s", date_str)
            _windows, valet_hours = _valet_windows(detailer, target_date, target_date)
            busy |= valet_hours.get(date_str, set())
            # Jobs only. Saved unavailability stays editable so crew can lift a lockout.
            busy_slots = sorted(busy)
            return Response(
                {"date": date_str, "busySlots": busy_slots},
                status=status.HTTP_200_OK,
            )
        except Exception as e:
            return Response(
                {"error": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def create_availability(self, request):
        """
        POST: Save when the detailer is NOT available (unavailability).
        Body: { "selectedDates": [ { "date": "YYYY-MM-DD", "timeSlots": ["06:00", ...] } ] }
        Selected times = when they're off. Replaces unavailability for the given dates.
        """
        try:
            try:
                detailer = Detailer.objects.get(user=request.user)
            except Detailer.DoesNotExist:
                return Response(
                    {"error": "Detailer profile not found"},
                    status=status.HTTP_403_FORBIDDEN,
                )

            data = request.data or {}
            selected_dates = data.get("selectedDates")
            if selected_dates is None:
                return Response(
                    {"error": "selectedDates is required"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            today = timezone.now().date()
            valid_hours = {f"{h:02d}:00" for h in range(6, 21)}

            if len(selected_dates) == 0:
                Availability.objects.filter(
                    detailer=detailer,
                    date__gte=today,
                ).delete()
                return Response({
                    "selectedDates": [],
                    "currentMonth": today.strftime("%Y-%m"),
                    "currentYear": today.year,
                }, status=status.HTTP_200_OK)

            dates_to_update = []
            for item in selected_dates:
                date_str = item.get("date")
                time_slots = item.get("timeSlots") or []
                if not date_str:
                    continue
                try:
                    d = datetime.strptime(date_str, "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    return Response(
                        {"error": f"Invalid date format: {date_str}. Use YYYY-MM-DD"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if d < today:
                    continue
                times = []
                for ts in time_slots:
                    if isinstance(ts, dict):
                        t = ts.get("time")
                        if ts.get("isSelected") and t and t in valid_hours:
                            times.append(t)
                    elif isinstance(ts, str) and ts in valid_hours:
                        times.append(ts)
                dates_to_update.append((d, times))

            def _job_hours_on_date(detailer_obj, date_obj):
                out = set()
                jobs = Job.objects.filter(
                    Q(primary_detailer=detailer_obj) | Q(detailers=detailer_obj),
                    appointment_date__date=date_obj,
                    status__in=["pending", "accepted", "in_progress"],
                ).distinct().select_related("service_type")
                for job in jobs:
                    start_min = job.appointment_time.hour * 60 + job.appointment_time.minute
                    end_min = start_min + job.slot_duration_minutes()
                    out |= _range_to_hour_slots(start_min, end_min)
                _windows, valet_hours = _valet_windows(detailer_obj, date_obj, date_obj)
                out |= valet_hours.get(date_obj.isoformat(), set())
                return out

            for d, time_strings in dates_to_update:
                job_hours = _job_hours_on_date(detailer, d)
                overlapping = [t for t in time_strings if t in job_hours]
                if overlapping:
                    sample = sorted(overlapping)[:3]
                    sample_str = ", ".join(sample)
                    return Response(
                        {
                            "error": (
                                "Cannot set unavailability for times that have an existing appointment "
                                f"(e.g. {sample_str}). Remove those times and try again."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            for d, _ in dates_to_update:
                Availability.objects.filter(detailer=detailer, date=d).delete()

            for d, time_strings in dates_to_update:
                job_hours = _job_hours_on_date(detailer, d)
                unavail_times = [t for t in time_strings if t not in job_hours]
                for start_t, end_t in _merge_times_to_ranges(unavail_times):
                    Availability.objects.create(
                        detailer=detailer,
                        date=d,
                        start_time=start_t,
                        end_time=end_t,
                        is_available=False,
                    )

            now = timezone.now()
            return Response({
                "selectedDates": [{"date": d.isoformat(), "timeSlots": tlist} for d, tlist in dates_to_update],
                "currentMonth": now.strftime("%Y-%m"),
                "currentYear": now.year,
            }, status=status.HTTP_200_OK)
        except Exception as e:
            return Response(
                {"error": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
