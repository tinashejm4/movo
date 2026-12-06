from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from rest_framework.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from apps.users.permissions import IsStaff

from .models import Announcement, AnnouncementRead, DeviceToken
from .serializers import AnnouncementDraftSerializer, AnnouncementSerializer, DeviceTokenDeactivationSerializer, DeviceTokenRegistrationSerializer
from .services import publish_announcement


class DeviceTokenView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["Notifications"], request=DeviceTokenRegistrationSerializer)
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

    @extend_schema(tags=["Notifications"], request=DeviceTokenDeactivationSerializer)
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

    def get(self, request):
        announcements = list(_announcement_scope(request).select_related("publisher"))
        unread = AnnouncementRead.objects.filter(user=request.user, announcement__in=announcements).values_list("announcement_id", flat=True)
        read_ids = set(unread)
        rows = AnnouncementSerializer(announcements, many=True, context={"request": request}).data
        return Response({"results": rows, "unread_count": sum(1 for item in announcements if item.pk not in read_ids)})


class AnnouncementUnreadCountView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        announcements = _announcement_scope(request)
        total = announcements.count()
        read = AnnouncementRead.objects.filter(user=request.user, announcement__in=announcements).count()
        return Response({"unread_count": total - read})


class AnnouncementReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, announcement_id):
        announcement = get_object_or_404(_announcement_scope(request), pk=announcement_id)
        AnnouncementRead.objects.get_or_create(announcement=announcement, user=request.user)
        return Response({"id": announcement.pk, "is_read": True})


class AdminAnnouncementListView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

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

    def post(self, request):
        serializer = AnnouncementDraftSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        announcement = serializer.save()
        return Response(AnnouncementSerializer(announcement, context={"request": request}).data, status=status.HTTP_201_CREATED)


class AdminAnnouncementPublishView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    def post(self, request, announcement_id):
        announcement = get_object_or_404(Announcement, pk=announcement_id)
        announcement.publisher = request.user
        return Response(AnnouncementSerializer(publish_announcement(announcement, publisher=request.user), context={"request": request}).data)
