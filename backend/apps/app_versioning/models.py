import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


class AppRelease(models.Model):
    class App(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        DRIVER = "driver", "Driver"

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iOS"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        IN_REVIEW = "in_review", "In review"
        ROLLING_OUT = "rolling_out", "Rolling out"
        PUBLISHED = "published", "Published"
        WITHDRAWN = "withdrawn", "Withdrawn"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    app = models.CharField(max_length=16, choices=App.choices)
    platform = models.CharField(max_length=16, choices=Platform.choices)
    version = models.CharField(max_length=32)
    build_number = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    store_url = models.URLField(max_length=2048, blank=True)
    release_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("app", "platform", "-build_number")
        constraints = [
            models.UniqueConstraint(
                fields=("app", "platform", "build_number"),
                name="app_release_scope_build_uniq",
            ),
            models.CheckConstraint(condition=Q(build_number__gt=0), name="app_release_build_positive"),
        ]
        indexes = [models.Index(fields=("app", "platform", "status"), name="app_release_lookup_idx")]

    def save(self, *args, **kwargs):
        if self.status == self.Status.PUBLISHED and self.published_at is None:
            self.published_at = timezone.now()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.app} {self.platform} {self.version}+{self.build_number} ({self.status})"


class AppVersionPolicy(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    app = models.CharField(max_length=16, choices=AppRelease.App.choices)
    platform = models.CharField(max_length=16, choices=AppRelease.Platform.choices)
    latest_release = models.ForeignKey(AppRelease, on_delete=models.PROTECT, related_name="latest_for_policies")
    recommended_release = models.ForeignKey(AppRelease, on_delete=models.PROTECT, related_name="recommended_for_policies")
    minimum_supported_release = models.ForeignKey(AppRelease, on_delete=models.PROTECT, related_name="minimum_for_policies")
    update_message = models.CharField(max_length=500, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="updated_app_version_policies",
    )

    class Meta:
        constraints = [models.UniqueConstraint(fields=("app", "platform"), name="app_version_policy_scope_uniq")]
        ordering = ("app", "platform")

    def clean(self):
        errors = {}
        releases = (
            ("latest_release", self.latest_release),
            ("recommended_release", self.recommended_release),
            ("minimum_supported_release", self.minimum_supported_release),
        )
        for field, release in releases:
            if getattr(self, f"{field}_id", None):
                if release.app != self.app or release.platform != self.platform:
                    errors[field] = "Selected release must match this policy's app and platform."
                if release.status != AppRelease.Status.PUBLISHED:
                    errors[field] = "Selected release must be published."
        if all(getattr(self, f"{field}_id", None) for field, _ in releases):
            if not (
                self.minimum_supported_release.build_number
                <= self.recommended_release.build_number
                <= self.latest_release.build_number
            ):
                errors["recommended_release"] = "Build thresholds must satisfy minimum <= recommended <= latest."
        if errors:
            raise ValidationError(errors)

    @property
    def latest_build(self):
        return self.latest_release.build_number

    @property
    def recommended_build(self):
        return self.recommended_release.build_number

    @property
    def minimum_supported_build(self):
        return self.minimum_supported_release.build_number


class AppVersionPolicyChange(models.Model):
    policy = models.ForeignKey(AppVersionPolicy, on_delete=models.CASCADE, related_name="history")
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="app_version_policy_changes",
    )
    changed_at = models.DateTimeField(auto_now_add=True)
    previous_values = models.JSONField(null=True, blank=True)
    new_values = models.JSONField()

    class Meta:
        ordering = ("-changed_at", "-id")
import uuid

