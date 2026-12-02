from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.transporters.models import WeeklyDriverShift


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class OperationalHoursSerializer(serializers.Serializer):
    start_time = serializers.TimeField(allow_null=True)
    end_time = serializers.TimeField(allow_null=True)


class OperationalDaySerializer(serializers.Serializer):
    day = serializers.CharField()
    is_operational = serializers.BooleanField()
    operational_hours = OperationalHoursSerializer()


class OperationalDateSerializer(OperationalDaySerializer):
    date = serializers.DateField()


class OperationalDateQuerySerializer(serializers.Serializer):
    date = serializers.DateField(required=True)


def operational_day_payload(weekday, is_open, start_time, end_time):
    return {
        "day": WEEKDAYS[weekday],
        "is_operational": is_open,
        "operational_hours": {
            "start_time": start_time.strftime("%H:%M") if is_open and start_time else None,
            "end_time": end_time.strftime("%H:%M") if is_open and end_time else None,
        },
    }


class OperationalDaysView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Customer/Operating Hours"],
        summary="List weekly operating days and hours",
        responses={200: OperationalDaySerializer(many=True)},
    )
    def get(self, request):
        shifts = WeeklyDriverShift.objects.order_by("weekday")
        return Response([
            operational_day_payload(
                shift.weekday, shift.is_open, shift.start_time, shift.end_time
            )
            for shift in shifts
        ])


class OperationalDateView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["Customer/Operating Hours"],
        summary="Get operating status and hours for a date",
        parameters=[OpenApiParameter(
            name="date",
            type=str,
            location=OpenApiParameter.QUERY,
            required=True,
            description="Date to check in YYYY-MM-DD format.",
        )],
        responses={
            200: OperationalDateSerializer,
            400: OpenApiResponse(description="A valid date query parameter is required."),
        },
    )
    def get(self, request):
        query = OperationalDateQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        day = query.validated_data["date"]
        shift = get_object_or_404(WeeklyDriverShift, weekday=day.weekday())
        return Response({
            "date": day,
            **operational_day_payload(
                shift.weekday, shift.is_open, shift.start_time, shift.end_time
            ),
        })
