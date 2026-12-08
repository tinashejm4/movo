from rest_framework import serializers
from django.utils import timezone

from .models import Announcement, AnnouncementRead, AnnouncementSchedule, DeviceToken


class DeviceTokenRegistrationSerializer(serializers.Serializer):
    token = serializers.CharField(trim_whitespace=True, max_length=4096)
    app = serializers.ChoiceField(choices=DeviceToken.App.choices)
    platform = serializers.ChoiceField(choices=DeviceToken.Platform.choices)


class DeviceTokenDeactivationSerializer(serializers.Serializer):
    token = serializers.CharField(trim_whitespace=True, max_length=4096)


class AnnouncementSerializer(serializers.ModelSerializer):
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Announcement
        fields = ("id", "title", "message", "audience", "platform", "status", "publisher", "created_at", "published_at", "release", "is_read")
        read_only_fields = ("id", "status", "publisher", "created_at", "published_at", "release", "is_read")

    def get_is_read(self, announcement):
        user = self.context.get("request").user if self.context.get("request") else None
        if not user or not user.is_authenticated:
            return False
        return AnnouncementRead.objects.filter(announcement=announcement, user=user).exists()


class AnnouncementDraftSerializer(serializers.ModelSerializer):
    class Meta:
        model = Announcement
        fields = ("id", "title", "message", "audience", "platform", "status", "created_at", "published_at")
        read_only_fields = ("id", "status", "created_at", "published_at")

    def validate(self, attrs):
        if attrs.get("status", Announcement.Status.DRAFT) != Announcement.Status.DRAFT:
            raise serializers.ValidationError({"status": "Create announcements as drafts, then publish explicitly."})
        return attrs


class AnnouncementScheduleCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnnouncementSchedule
        fields = ("interval_days", "starts_at", "end_date")

    def validate_interval_days(self, value):
        if not 1 <= value <= 365:
            raise serializers.ValidationError("Use an interval from 1 to 365 days.")
        return value

    def validate(self, attrs):
        start_date = timezone.localdate(attrs["starts_at"])
        if attrs["end_date"] < start_date:
            raise serializers.ValidationError({"end_date": "End date must be on or after the start date."})
        if attrs["starts_at"] < timezone.now():
            raise serializers.ValidationError({"starts_at": "Start time must be in the future."})
        return attrs


class AnnouncementScheduleSerializer(serializers.ModelSerializer):
    announcement_id = serializers.IntegerField(read_only=True)
    announcement_title = serializers.CharField(source="announcement.title", read_only=True)
    audience = serializers.CharField(source="announcement.audience", read_only=True)
    platform = serializers.CharField(source="announcement.platform", read_only=True)

    class Meta:
        model = AnnouncementSchedule
        fields = (
            "id", "announcement_id", "announcement_title", "audience", "platform",
            "interval_days", "starts_at", "end_date", "next_send_at", "status",
            "sent_count", "last_sent_at", "created_at", "updated_at",
        )
        read_only_fields = fields
