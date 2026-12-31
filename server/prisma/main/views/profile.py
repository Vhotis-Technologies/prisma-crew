"""
Detailer profile stats, notification preferences, and live location (Redis GEO).

**Auth:** ``IsAuthenticated``.

**GET actions:** ``get_profile_statistics``, ``get_user_profile``.

**POST/PATCH actions:** ``update_push_notification_token``, ``update_email_notification_token``,
``update_marketing_email_token``, ``update_location``, ``update_home_address``.
"""
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from django.db.models import Sum, Avg, Q
from main.models import Job, Review, Earning, Detailer
from main.util.media_helper import stable_media_url_for_file
from main.utils.redis_geo import update_detailer_location


class ProfileView(APIView):
    """
    Profile tab data: ratings, earnings totals, preference toggles, GPS for dispatch.
    """

    permission_classes = [IsAuthenticated]

    action_handler = {
        "get_profile_statistics": "_get_profile_statistics",
        "update_push_notification_token": "_update_push_notification_token",
        "update_email_notification_token": "_update_email_notification_token",
        "update_marketing_email_token": "_update_marketing_email_token",
        "get_user_profile": "_get_user_profile",
        "update_location": "_update_location",
        "update_home_address": "_update_home_address",
    }

    def get(self, request, *args, **kwargs):
        """
        Route GET ``action`` to handler.

        Returns:
            Handler ``Response`` or 400 for unknown actions.
        """
        action = kwargs.get('action')
        if action not in self.action_handler:
            return Response({"error": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)
        handler = getattr(self, self.action_handler[action])
        return handler(request)

    def post(self, request, *args, **kwargs):
        """
        Route POST ``action`` to handler.

        Returns:
            Handler ``Response`` or 400 for unknown actions.
        """
        action = kwargs.get('action')
        if action not in self.action_handler:
            return Response({"error": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)
        handler = getattr(self, self.action_handler[action])
        return handler(request)

    def patch(self, request, *args, **kwargs):
        """
        Route PATCH ``action`` to handler.

        Returns:
            Handler ``Response`` or 400 for unknown actions.
        """
        action = kwargs.get('action')
        if action not in self.action_handler:
            return Response({"error": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)
        handler = getattr(self, self.action_handler[action])
        return handler(request)

    def _get_profile_statistics(self, request):
        """
        Aggregate bookings, earnings, average rating, and review list.

        Args:
            request: Authenticated DRF request.

        Returns:
            ``avg_rating``, ``total_bookings``, ``total_earnings``, ``reviews`` array.
        """
        try:
            total_bookings = Job.objects.filter(
                Q(primary_detailer__user=request.user) | Q(detailers__user=request.user)
            ).distinct().count()

            total_earnings = Earning.objects.filter(detailer__user=request.user).aggregate(total=Sum('net_amount'))['total'] or 0

            average_rating = Review.objects.filter(detailer__user=request.user).aggregate(avg_rating=Avg('rating'))['avg_rating'] or 0

            reviews = Review.objects.filter(detailer__user=request.user)

            review_data = []
            for review in reviews:
                review_data.append({
                    'id': review.id,
                    'rating': review.rating,
                    'comment': review.comment,
                    'created_at': review.created_at,
                    'created_by': review.job.client_name
                })

            data = {
                'avg_rating': average_rating,
                'total_bookings': total_bookings,
                'total_earnings': total_earnings,
                'reviews': review_data
            }
            return Response(data, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _get_user_profile(self, request):
        """
        Return the authenticated detailer's account + profile (no tokens).

        Shape mirrors the login ``user`` payload so the app can refresh profile state.
        """
        try:
            detailer = Detailer.objects.select_related("user").get(user=request.user)
        except Detailer.DoesNotExist:
            return Response(
                {"error": "Detailer profile not found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        user = request.user
        image_url = None
        if user.image:
            image_url = stable_media_url_for_file(user.image)
        return Response(
            {
                "user": {
                    "id": str(user.id),
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "email": user.email,
                    "phone": user.phone,
                    "image": image_url,
                    "address": detailer.address,
                    "city": detailer.city,
                    "post_code": detailer.post_code,
                    "country": detailer.country,
                    "latitude": detailer.latitude,
                    "longitude": detailer.longitude,
                    "home_address": detailer.home_address,
                    "home_latitude": detailer.home_latitude,
                    "home_longitude": detailer.home_longitude,
                    "allow_push_notifications": user.allow_push_notifications,
                    "allow_email_notifications": user.allow_email_notifications,
                    "allow_marketing_emails": user.allow_marketing_emails,
                    "is_verified": detailer.is_verified,
                    "is_active": detailer.is_active,
                    "is_available": detailer.is_available,
                    "rating": detailer.rating,
                    "detailer_id": str(detailer.id),
                }
            },
            status=status.HTTP_200_OK,
        )

    def _update_push_notification_token(self, request):
        """
        Toggle ``allow_push_notifications`` on the user.

        Args:
            request: Body ``update`` boolean.

        Returns:
            Success payload with new value.
        """
        try:
            update_value = request.data.get('update')

            if update_value is None:
                return Response(
                    {'error': 'Update value is required'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            request.user.allow_push_notifications = update_value
            request.user.save()

            return Response({
                'success': True,
                'message': 'Push notification setting updated successfully',
                'value': update_value
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def _update_email_notification_token(self, request):
        """
        Toggle ``allow_email_notifications`` on the user.

        Args:
            request: Body ``update`` boolean.

        Returns:
            Success payload with new value.
        """
        try:
            update_value = request.data.get('update')

            if update_value is None:
                return Response(
                    {'error': 'Update value is required'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            request.user.allow_email_notifications = update_value
            request.user.save()

            return Response({
                'success': True,
                'message': 'Email notification setting updated successfully',
                'value': update_value
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def _update_marketing_email_token(self, request):
        """
        Toggle ``allow_marketing_emails`` on the user.

        Args:
            request: Body ``update`` boolean.

        Returns:
            Success payload with new value.
        """
        try:
            update_value = request.data.get('update')

            if update_value is None:
                return Response(
                    {'error': 'Update value is required'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            request.user.allow_marketing_emails = update_value
            request.user.save()

            return Response({
                'success': True,
                'message': 'Marketing email setting updated successfully',
                'value': update_value
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def _update_location(self, request):
        """
        Update live GPS latitude/longitude in DB and Redis GEO index.

        Does not change home-base fields. Morning drive time uses home_latitude
        and home_longitude, which this endpoint leaves alone.

        Args:
            request: Body ``latitude``, ``longitude`` floats.

        Returns:
            Success message; Redis failures are logged but do not fail the request.
        """
        try:
            latitude = request.data.get('latitude')
            longitude = request.data.get('longitude')
            if latitude is None or longitude is None:
                return Response(
                    {'error': 'latitude and longitude are required'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                lat_f = float(latitude)
                lng_f = float(longitude)
            except (TypeError, ValueError):
                return Response(
                    {'error': 'latitude and longitude must be valid numbers'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                detailer = Detailer.objects.get(user=request.user)
            except Detailer.DoesNotExist:
                return Response(
                    {'error': 'Detailer profile not found'},
                    status=status.HTTP_404_NOT_FOUND,
                )
            detailer.latitude = lat_f
            detailer.longitude = lng_f
            detailer.save(update_fields=['latitude', 'longitude'])
            try:
                update_detailer_location(detailer.id, lng_f, lat_f)
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(
                    "Redis GEO update failed for detailer %s: %s", detailer.id, e
                )
            return Response(
                {'success': True, 'message': 'Location updated successfully'},
                status=status.HTTP_200_OK,
            )
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _update_home_address(self, request):
        """
        Save the detailer's home base from Places search.

        GPS ``update_location`` must not overwrite these fields. Morning drive
        time for the first job is measured from this pin.
        """
        try:
            data = request.data or {}
            address = (data.get("address") or "").strip()
            city = (data.get("city") or "").strip()
            postcode = (data.get("postcode") or data.get("post_code") or "").strip()
            country = (data.get("country") or "").strip()
            latitude = data.get("latitude")
            longitude = data.get("longitude")
            if not address or latitude is None or longitude is None:
                return Response(
                    {"error": "address, latitude and longitude are required from address search"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                lat_f = float(latitude)
                lng_f = float(longitude)
            except (TypeError, ValueError):
                return Response(
                    {"error": "latitude and longitude must be valid numbers from address search"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                detailer = Detailer.objects.get(user=request.user)
            except Detailer.DoesNotExist:
                return Response(
                    {"error": "Detailer profile not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )
            parts = [address, city, postcode, country]
            home_address = ", ".join(part for part in parts if part)[:255]
            detailer.home_address = home_address
            detailer.home_latitude = lat_f
            detailer.home_longitude = lng_f
            if address:
                detailer.address = address[:120]
            if city:
                detailer.city = city[:55]
            if postcode:
                detailer.post_code = postcode[:10]
            if country:
                detailer.country = country[:55]
            detailer.save(
                update_fields=[
                    "home_address",
                    "home_latitude",
                    "home_longitude",
                    "address",
                    "city",
                    "post_code",
                    "country",
                ]
            )
            return Response(
                {
                    "success": True,
                    "home_address": detailer.home_address,
                    "home_latitude": detailer.home_latitude,
                    "home_longitude": detailer.home_longitude,
                },
                status=status.HTTP_200_OK,
            )
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
