from rest_framework import serializers

from .models import AppRelease, AppVersionPolicy


class AppReleaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = AppRelease
        fields = (
            "id", "app", "platform", "version", "build_number", "status",
            "store_url", "release_notes", "created_at", "published_at",
        )
        read_only_fields = ("id", "status", "created_at", "published_at")

    def validate_build_number(self, value):
        if value <= 0:
            raise serializers.ValidationError("Build number must be positive.")
        return value


class AppReleaseStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = AppRelease
        fields = ("status",)


class AppVersionPolicySerializer(serializers.ModelSerializer):
    latest_build = serializers.IntegerField(source="latest_release.build_number", read_only=True)
    recommended_build = serializers.IntegerField(source="recommended_release.build_number", read_only=True)
    minimum_supported_build = serializers.IntegerField(source="minimum_supported_release.build_number", read_only=True)
    latest_version = serializers.CharField(source="latest_release.version", read_only=True)
    store_url = serializers.URLField(source="latest_release.store_url", read_only=True, allow_blank=True)
    latest_release = serializers.PrimaryKeyRelatedField(queryset=AppRelease.objects.all())
    recommended_release = serializers.PrimaryKeyRelatedField(queryset=AppRelease.objects.all())
    minimum_supported_release = serializers.PrimaryKeyRelatedField(queryset=AppRelease.objects.all())

    class Meta:
        model = AppVersionPolicy
        fields = (
            "id", "app", "platform", "latest_release", "recommended_release",
            "minimum_supported_release", "latest_build", "recommended_build",
            "minimum_supported_build", "latest_version", "store_url", "update_message",
            "updated_at", "updated_by",
        )
        read_only_fields = ("id", "updated_at", "updated_by")

    def validate(self, attrs):
        app = attrs.get("app", getattr(self.instance, "app", None))
        platform = attrs.get("platform", getattr(self.instance, "platform", None))
        chosen = {
            field: attrs.get(field, getattr(self.instance, field, None))
            for field in ("latest_release", "recommended_release", "minimum_supported_release")
        }
        for field, release in chosen.items():
            if release is None:
                raise serializers.ValidationError({field: "This release is required."})
            if release.app != app or release.platform != platform:
                raise serializers.ValidationError({field: "Release must match the policy app and platform."})
            if release.status != AppRelease.Status.PUBLISHED:
                raise serializers.ValidationError({field: "Release must be published."})
        if not (
            chosen["minimum_supported_release"].build_number
            <= chosen["recommended_release"].build_number
            <= chosen["latest_release"].build_number
        ):
            raise serializers.ValidationError("Build thresholds must satisfy minimum <= recommended <= latest.")
        return attrs


class AppVersionCheckQuerySerializer(serializers.Serializer):
    app = serializers.ChoiceField(choices=AppRelease.App.choices)
    platform = serializers.ChoiceField(choices=AppRelease.Platform.choices)
    build = serializers.IntegerField(min_value=1)
