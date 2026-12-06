from rest_framework import serializers

from .models import Announcement, AnnouncementRead, DeviceToken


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
