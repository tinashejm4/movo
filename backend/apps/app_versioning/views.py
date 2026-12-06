from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.users.permissions import IsStaff
from apps.notifications.models import Announcement
from apps.notifications.services import publish_announcement

from .models import AppRelease, AppVersionPolicy
from .serializers import (
    AppReleaseSerializer,
    AppReleaseStatusSerializer,
    AppVersionCheckQuerySerializer,
    AppVersionPolicySerializer,
)
from .services import save_policy


class AppVersionCheckView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["App Versioning"],
        summary="Check app build compatibility",
        parameters=[
            OpenApiParameter("app", str, OpenApiParameter.QUERY, required=True),
            OpenApiParameter("platform", str, OpenApiParameter.QUERY, required=True),
            OpenApiParameter("build", int, OpenApiParameter.QUERY, required=True),
        ],
        responses={200: OpenApiResponse(description="Compatibility status and latest published release."),
                   400: OpenApiResponse(description="Invalid app, platform, or build."),
                   503: OpenApiResponse(description="No version policy is configured.")},
    )
    def get(self, request):
        query = AppVersionCheckQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        values = query.validated_data
        policy = AppVersionPolicy.objects.select_related(
            "latest_release", "recommended_release", "minimum_supported_release"
        ).filter(app=values["app"], platform=values["platform"]).first()
        if policy is None:
            return Response(
                {"code": "VERSION_POLICY_NOT_CONFIGURED", "detail": "No version policy is configured for this app and platform."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        build = values["build"]
        if build < policy.minimum_supported_build:
            result = "required_update"
        elif build < policy.recommended_build:
            result = "optional_update"
        else:
            result = "supported"
        return Response({
            "status": result,
            "latest_version": policy.latest_release.version,
            "latest_build": policy.latest_build,
            "recommended_build": policy.recommended_build,
            "minimum_supported_build": policy.minimum_supported_build,
            "store_url": policy.latest_release.store_url,
            "message": policy.update_message,
        })


class AppReleaseListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(tags=["Admin/App Versioning"], responses={200: AppReleaseSerializer(many=True)})
    def get(self, request):
        releases = AppRelease.objects.all()
        for field, choices in (("app", AppRelease.App.values), ("platform", AppRelease.Platform.values), ("status", AppRelease.Status.values)):
            value = request.query_params.get(field)
            if value:
                if value not in choices:
                    return Response({field: "Invalid value."}, status=status.HTTP_400_BAD_REQUEST)
                releases = releases.filter(**{field: value})
        return Response(AppReleaseSerializer(releases, many=True).data)

    @extend_schema(tags=["Admin/App Versioning"], request=AppReleaseSerializer, responses={201: AppReleaseSerializer})
    def post(self, request):
        serializer = AppReleaseSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        release = serializer.save()
        return Response(AppReleaseSerializer(release).data, status=status.HTTP_201_CREATED)


class AppReleaseStatusView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(tags=["Admin/App Versioning"], request=AppReleaseStatusSerializer, responses={200: AppReleaseSerializer})
    @transaction.atomic
    def patch(self, request, release_id):
        release = get_object_or_404(AppRelease.objects.select_for_update(), pk=release_id)
        serializer = AppReleaseStatusSerializer(release, data=request.data)
        serializer.is_valid(raise_exception=True)
        if serializer.validated_data.get("status") == AppRelease.Status.WITHDRAWN and AppVersionPolicy.objects.filter(
            Q(latest_release=release)
            | Q(recommended_release=release)
            | Q(minimum_supported_release=release)
        ).exists():
            return Response(
                {"status": "A release selected by a version policy cannot be withdrawn. Update the policy first."},
                status=status.HTTP_409_CONFLICT,
            )
        was_published = release.status == AppRelease.Status.PUBLISHED
        serializer.save()
        if not was_published and release.status == AppRelease.Status.PUBLISHED and release.release_notes.strip():
            announcement, _ = Announcement.objects.get_or_create(
                release=release,
                defaults={
                    "title": f"What's new in {release.version}",
                    "message": release.release_notes,
                    "audience": release.app,
                    "platform": release.platform,
                    "status": Announcement.Status.DRAFT,
                },
            )
            publish_announcement(announcement, publisher=request.user)
        return Response(AppReleaseSerializer(release).data)


class AppVersionPolicyListView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    @extend_schema(tags=["Admin/App Versioning"], responses={200: AppVersionPolicySerializer(many=True)})
    def get(self, request):
        policies = AppVersionPolicy.objects.select_related(
            "latest_release", "recommended_release", "minimum_supported_release", "updated_by"
        )
        app = request.query_params.get("app")
        platform = request.query_params.get("platform")
        if app:
            if app not in AppRelease.App.values:
                return Response({"app": "Invalid value."}, status=status.HTTP_400_BAD_REQUEST)
            policies = policies.filter(app=app)
        if platform:
            if platform not in AppRelease.Platform.values:
                return Response({"platform": "Invalid value."}, status=status.HTTP_400_BAD_REQUEST)
            policies = policies.filter(platform=platform)
        return Response(AppVersionPolicySerializer(policies, many=True).data)

    @extend_schema(tags=["Admin/App Versioning"], request=AppVersionPolicySerializer, responses={200: AppVersionPolicySerializer, 201: AppVersionPolicySerializer})
    def put(self, request):
        serializer = AppVersionPolicySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        policy, created = save_policy(values=serializer.validated_data, user=request.user)
        return Response(
            AppVersionPolicySerializer(policy).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class AppVersionPolicyHistoryView(APIView):
    permission_classes = [IsAuthenticated, IsStaff]

    def get(self, request, policy_id):
        policy = get_object_or_404(AppVersionPolicy, pk=policy_id)
        return Response([{
            "changed_at": change.changed_at,
            "changed_by": change.changed_by_id,
            "previous_values": change.previous_values,
            "new_values": change.new_values,
        } for change in policy.history.select_related("changed_by")])
