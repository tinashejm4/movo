from django.db.models import Q
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.users.permissions import IsStaff

from .models import Announcement, AnnouncementRead, AnnouncementSchedule, DeviceToken, Notification
from .serializers import (
    AnnouncementDraftSerializer,
    AnnouncementScheduleCreateSerializer,
    AnnouncementScheduleSerializer,
    AnnouncementSerializer,
    DeviceTokenDeactivationSerializer,
    DeviceTokenRegistrationSerializer,
)
from .services import publish_announcement


ANNOUNCEMENT_QUERY_PARAMETERS = [
    OpenApiParameter(
        name="app",
        type=str,
        location=OpenApiParameter.QUERY,
        enum=["customer", "driver"],
        required=True,
        description="App audience to return. Announcements for both apps are included.",
    ),
    OpenApiParameter(
        name="platform",
        type=str,
        location=OpenApiParameter.QUERY,
        enum=["android", "ios"],
        required=False,
        description="Optional platform filter. Platform-independent announcements are included.",
    ),
]


class DeviceTokenView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Notifications"],
        request=DeviceTokenRegistrationSerializer,
        responses={
            200: inline_serializer(
                name="DeviceTokenRegistrationResponse",
                fields={"message": serializers.CharField()},
            ),
            400: OpenApiResponse(description="Invalid device token, app, or platform."),
        },
        description="Register or refresh the authenticated user's push token for an app and platform.",
    )
    def post(self, request):
        serializer = DeviceTokenRegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        DeviceToken.objects.update_or_create(
            token=values["token"],
            defaults={
                "user": request.user,
                "app": values["app"],
                "platform": values["platform"],
                "is_active": True,
                "last_seen_at": timezone.now(),
            },
        )
        return Response({"message": "Device registered"})

    @extend_schema(
        tags=["Notifications"],
        request=DeviceTokenDeactivationSerializer,
        responses={
            204: OpenApiResponse(description="Device token deactivated."),
            400: OpenApiResponse(description="Invalid device token."),
        },
        description="Deactivate a push token belonging to the authenticated user.",
    )
    def delete(self, request):
        serializer = DeviceTokenDeactivationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        DeviceToken.objects.filter(
            user=request.user, token=serializer.validated_data["token"]
        ).update(is_active=False, last_seen_at=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)


def _announcement_scope(request, *, staff=False):
    app = request.query_params.get("app")
    platform = request.query_params.get("platform", "")
    if app not in {"customer", "driver"}:
        raise ValidationError({"app": "Use customer or driver."})
    if platform not in {"", "android", "ios"}:
        raise ValidationError({"platform": "Use android, ios, or omit it."})
    audience = [app, Announcement.Audience.BOTH]
    queryset = Announcement.objects.filter(status=Announcement.Status.PUBLISHED, audience__in=audience)
    if platform:
        queryset = queryset.filter(Q(platform="") | Q(platform=platform))
    return queryset


class AnnouncementFeedView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Notifications"],
        parameters=ANNOUNCEMENT_QUERY_PARAMETERS,
        responses={
            200: inline_serializer(
                name="AnnouncementFeedResponse",
                fields={
                    "results": AnnouncementSerializer(many=True),
                    "unread_count": serializers.IntegerField(),
                },
            ),
            400: OpenApiResponse(description="Invalid or missing app/platform query parameter."),
        },
    )
    def get(self, request):
        announcements = list(_announcement_scope(request).select_related("publisher"))
        unread = AnnouncementRead.objects.filter(user=request.user, announcement__in=announcements).values_list("announcement_id", flat=True)
        read_ids = set(unread)
        rows = AnnouncementSerializer(announcements, many=True, context={"request": request}).data
        return Response({"results": rows, "unread_count": sum(1 for item in announcements if item.pk not in read_ids)})


class AnnouncementUnreadCountView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Notifications"],
        parameters=ANNOUNCEMENT_QUERY_PARAMETERS,
        responses={
            200: inline_serializer(
                name="AnnouncementUnreadCountResponse",
                fields={"unread_count": serializers.IntegerField()},
            ),
            400: OpenApiResponse(description="Invalid or missing app/platform query parameter."),
        },
    )
    def get(self, request):
        announcements = _announcement_scope(request)
        total = announcements.count()
        read = AnnouncementRead.objects.filter(user=request.user, announcement__in=announcements).count()
        return Response({"unread_count": total - read})


class AnnouncementReadView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Notifications"],
        parameters=ANNOUNCEMENT_QUERY_PARAMETERS,
        responses={
            200: inline_serializer(
                name="AnnouncementReadResponse",
                fields={"id": serializers.IntegerField(), "is_read": serializers.BooleanField()},
            ),
            400: OpenApiResponse(description="Invalid or missing app/platform query parameter."),
            404: OpenApiResponse(description="No published announcement matches this ID and app/platform."),
        },
        description="Mark a published announcement as read for the authenticated user.",
    )
    def post(self, request, announcement_id):
        announcement = get_object_or_404(_announcement_scope(request), pk=announcement_id)
        AnnouncementRead.objects.get_or_create(announcement=announcement, user=request.user)
        return Response({"id": announcement.pk, "is_read": True})


class NotificationInboxView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Notifications"], parameters=ANNOUNCEMENT_QUERY_PARAMETERS,
        responses={200: inline_serializer(name="NotificationInboxResponse", fields={
            "results": serializers.ListField(child=inline_serializer(
                name="NotificationInboxItem",
                fields={
                    "kind": serializers.ChoiceField(choices=["announcement", "notification"]),
                    "id": serializers.IntegerField(),
                    "title": serializers.CharField(),
                    "body": serializers.CharField(),
                    "created_at": serializers.DateTimeField(),
                    "is_read": serializers.BooleanField(),
                    "data": serializers.DictField(),
                },
            )),
            "unread_count": serializers.IntegerField(),
        })},
        description="Return the authenticated user's unread and read notification inbox for one app. Repeated announcement pushes are represented by one announcement item.",
    )
    def get(self, request):
        announcement_qs = _announcement_scope(request)
        app = request.query_params["app"]
        app_target = DeviceToken.App.CUSTOMER if app == "customer" else DeviceToken.App.BIKER
        events = Notification.objects.filter(
            user=request.user, app_target=app_target
        ).exclude(event_type="announcement.published").order_by("-created_at")
        event_rows = [{
            "kind": "notification", "id": item.pk, "title": item.title,
            "body": item.body, "created_at": item.created_at,
            "is_read": item.read_at is not None, "data": item.payload,
        } for item in events]
        announcements = list(announcement_qs)
        read_ids = set(AnnouncementRead.objects.filter(
            user=request.user, announcement__in=announcements
        ).values_list("announcement_id", flat=True))
        announcement_rows = [{
            "kind": "announcement", "id": item.pk, "title": item.title,
            "body": item.message, "created_at": item.published_at or item.created_at,
            "is_read": item.pk in read_ids,
            "data": {"announcement_id": item.pk, "audience": item.audience},
        } for item in announcements]
        rows = sorted(event_rows + announcement_rows, key=lambda row: row["created_at"], reverse=True)
        unread_count = sum(not row["is_read"] for row in rows)
        return Response({"results": rows, "unread_count": unread_count})


class NotificationInboxReadView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Notifications"], parameters=ANNOUNCEMENT_QUERY_PARAMETERS,
        request=None, responses={200: inline_serializer(name="InboxReadResponse", fields={
            "id": serializers.IntegerField(), "kind": serializers.CharField(), "is_read": serializers.BooleanField(),
        })}, description="Mark one announcement or persistent package/shift notification read.",
    )
    def post(self, request, kind, item_id):
        if kind == "announcement":
            item = get_object_or_404(_announcement_scope(request), pk=item_id)
            AnnouncementRead.objects.get_or_create(announcement=item, user=request.user)
        elif kind == "notification":
            app = request.query_params.get("app")
            if app not in {"customer", "driver"}:
                raise ValidationError({"app": "Use customer or driver."})
            app_target = DeviceToken.App.CUSTOMER if app == "customer" else DeviceToken.App.BIKER
            item = get_object_or_404(Notification, pk=item_id, user=request.user, app_target=app_target)
            if item.event_type == "announcement.published":
                raise ValidationError("Announcement pushes are read through their announcement item.")
            if item.read_at is None:
                item.read_at = timezone.now()
                item.save(update_fields=["read_at"])
        else:
            raise ValidationError({"kind": "Use announcement or notification."})
        return Response({"id": item.pk, "kind": kind, "is_read": True})


class AdminAnnouncementListView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(
        tags=["Admin/Notifications"],
        parameters=[
            OpenApiParameter("audience", str, OpenApiParameter.QUERY, enum=["customer", "driver", "both"]),
            OpenApiParameter("platform", str, OpenApiParameter.QUERY, enum=["android", "ios"]),
        ],
        responses={
            200: AnnouncementSerializer(many=True),
            400: OpenApiResponse(description="Invalid audience or platform filter."),
        },
        description="List announcements for staff, optionally filtered by audience and platform.",
    )
    def get(self, request):
        queryset = Announcement.objects.select_related("publisher", "release")
        audience = request.query_params.get("audience")
        platform = request.query_params.get("platform")
        if audience:
            if audience not in Announcement.Audience.values:
                return Response({"audience": "Invalid value."}, status=status.HTTP_400_BAD_REQUEST)
            queryset = queryset.filter(audience=audience)
        if platform:
            if platform not in {"android", "ios"}:
                return Response({"platform": "Invalid value."}, status=status.HTTP_400_BAD_REQUEST)
            queryset = queryset.filter(platform=platform)
        return Response(AnnouncementSerializer(queryset, many=True, context={"request": request}).data)

    @extend_schema(
        tags=["Admin/Notifications"],
        request=AnnouncementDraftSerializer,
        responses={
            201: AnnouncementSerializer,
            400: OpenApiResponse(description="Invalid announcement data."),
        },
        description="Create an announcement draft. Publishing is a separate explicit action.",
    )
    def post(self, request):
        serializer = AnnouncementDraftSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        announcement = serializer.save()
        return Response(AnnouncementSerializer(announcement, context={"request": request}).data, status=status.HTTP_201_CREATED)


class AdminAnnouncementPublishView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(
        tags=["Admin/Notifications"],
        request=None,
        responses={
            200: AnnouncementSerializer,
            404: OpenApiResponse(description="Announcement not found."),
        },
        description="Publish a draft and queue push notifications for matching active devices. Repeated calls do not duplicate delivery records.",
    )
    def post(self, request, announcement_id):
        announcement = get_object_or_404(Announcement, pk=announcement_id)
        if (
            hasattr(announcement, "recurring_schedule")
            and announcement.recurring_schedule.status
            in {
                AnnouncementSchedule.Status.SCHEDULED,
                AnnouncementSchedule.Status.ACTIVE,
                AnnouncementSchedule.Status.PAUSED,
            }
        ):
            return Response(
                {"detail": "Cancel the recurring schedule before publishing this announcement immediately."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        announcement.publisher = request.user
        return Response(AnnouncementSerializer(publish_announcement(announcement, publisher=request.user), context={"request": request}).data)


class AdminAnnouncementScheduleListView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(
        tags=["Admin/Notifications"],
        responses={200: AnnouncementScheduleSerializer(many=True)},
        description="List recurring announcement schedules, including paused and completed schedules.",
    )
    def get(self, request):
        schedules = AnnouncementSchedule.objects.select_related("announcement").all()
        return Response(AnnouncementScheduleSerializer(schedules, many=True).data)


class AdminAnnouncementScheduleCreateView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(
        tags=["Admin/Notifications"],
        request=AnnouncementScheduleCreateSerializer,
        responses={
            201: AnnouncementScheduleSerializer,
            400: OpenApiResponse(description="Announcement is not a draft, already has a schedule, or schedule values are invalid."),
            404: OpenApiResponse(description="Announcement not found."),
        },
        description="Schedule a draft announcement to publish and push at the configured start time, repeating every N days through the end date.",
    )
    def post(self, request, announcement_id):
        announcement = get_object_or_404(Announcement, pk=announcement_id)
        if announcement.status != Announcement.Status.DRAFT:
            return Response(
                {"detail": "Only draft announcements can be scheduled."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = AnnouncementScheduleCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                if AnnouncementSchedule.objects.filter(announcement=announcement).exists():
                    return Response(
                        {"detail": "This announcement already has a recurring schedule."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                schedule = serializer.save(
                    announcement=announcement,
                    next_send_at=serializer.validated_data["starts_at"],
                )
                announcement.publisher = request.user
                announcement.save(update_fields=["publisher"])
        except IntegrityError:
            return Response(
                {"detail": "This announcement already has a recurring schedule."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(AnnouncementScheduleSerializer(schedule).data, status=status.HTTP_201_CREATED)


def _change_announcement_schedule_status(schedule_id, action):
    with transaction.atomic():
        schedule = get_object_or_404(
            AnnouncementSchedule.objects.select_for_update(), pk=schedule_id
        )
        if action == "pause":
            if schedule.status in {AnnouncementSchedule.Status.SCHEDULED, AnnouncementSchedule.Status.ACTIVE}:
                schedule.status = AnnouncementSchedule.Status.PAUSED
                schedule.save(update_fields=["status", "updated_at"])
            elif schedule.status != AnnouncementSchedule.Status.PAUSED:
                return Response({"detail": "Only a pending or active schedule can be paused."}, status=status.HTTP_400_BAD_REQUEST)
        elif action == "resume":
            if schedule.status != AnnouncementSchedule.Status.PAUSED:
                return Response({"detail": "Only a paused schedule can be resumed."}, status=status.HTTP_400_BAD_REQUEST)
            schedule.status = (
                AnnouncementSchedule.Status.ACTIVE
                if schedule.sent_count
                else AnnouncementSchedule.Status.SCHEDULED
            )
            schedule.save(update_fields=["status", "updated_at"])
        elif action == "cancel":
            if schedule.status != AnnouncementSchedule.Status.CANCELLED:
                schedule.status = AnnouncementSchedule.Status.CANCELLED
                schedule.save(update_fields=["status", "updated_at"])
    return Response(AnnouncementScheduleSerializer(schedule).data)


class AdminAnnouncementSchedulePauseView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(tags=["Admin/Notifications"], request=None, responses={200: AnnouncementScheduleSerializer, 400: OpenApiResponse(description="Schedule cannot be paused."), 404: OpenApiResponse(description="Schedule not found.")})
    def post(self, request, schedule_id):
        return _change_announcement_schedule_status(schedule_id, "pause")


class AdminAnnouncementScheduleResumeView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(tags=["Admin/Notifications"], request=None, responses={200: AnnouncementScheduleSerializer, 400: OpenApiResponse(description="Schedule is not paused."), 404: OpenApiResponse(description="Schedule not found.")})
    def post(self, request, schedule_id):
        return _change_announcement_schedule_status(schedule_id, "resume")


class AdminAnnouncementScheduleCancelView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(tags=["Admin/Notifications"], request=None, responses={200: AnnouncementScheduleSerializer, 404: OpenApiResponse(description="Schedule not found.")})
    def post(self, request, schedule_id):
        return _change_announcement_schedule_status(schedule_id, "cancel")
