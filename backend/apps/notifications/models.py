from django.conf import settings
from django.db import models


class DeviceToken(models.Model):
    """An FCM registration token owned by one authenticated app session."""

    class App(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        BIKER = "biker", "Biker"

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iOS"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_device_tokens",
    )
    token = models.TextField(unique=True)
    app = models.CharField(max_length=20, choices=App.choices)
    platform = models.CharField(max_length=20, choices=Platform.choices)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["user", "app", "is_active"])]

    def __str__(self):
        return f"{self.app}/{self.platform} device for user {self.user_id}"


class Notification(models.Model):
    """Persistent in-app record; FCM is only one delivery channel."""

    class AppTarget(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        BIKER = "biker", "Biker"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    package = models.ForeignKey(
        "intracity.Package",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    event_type = models.CharField(max_length=64)
    app_target = models.CharField(max_length=20, choices=AppTarget.choices, default=AppTarget.CUSTOMER)
    title = models.CharField(max_length=120)
    body = models.CharField(max_length=255)
    payload = models.JSONField(default=dict)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "app_target", "read_at"], name="notif_user_app_read_idx")]


class NotificationOutbox(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DELIVERING = "delivering", "Delivering"
        DELIVERED = "delivered", "Delivered"
        FAILED = "failed", "Failed"

    notification = models.OneToOneField(
        Notification,
        on_delete=models.CASCADE,
        related_name="outbox",
    )
    idempotency_key = models.CharField(max_length=160, unique=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    delivered_device_token_ids = models.JSONField(default=list, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Announcement(models.Model):
    class Audience(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        DRIVER = "driver", "Driver"
        BOTH = "both", "Both apps"

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iOS"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"

    title = models.CharField(max_length=120)
    message = models.TextField()
    audience = models.CharField(max_length=16, choices=Audience.choices)
    platform = models.CharField(max_length=16, choices=Platform.choices, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    publisher = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="published_announcements")
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)
    release = models.OneToOneField("app_versioning.AppRelease", null=True, blank=True, on_delete=models.SET_NULL, related_name="announcement")

    class Meta:
        ordering = ("-published_at", "-id")


class AnnouncementSchedule(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    announcement = models.OneToOneField(
        Announcement,
        on_delete=models.CASCADE,
        related_name="recurring_schedule",
    )
    interval_days = models.PositiveSmallIntegerField()
    starts_at = models.DateTimeField()
    end_date = models.DateField()
    next_send_at = models.DateTimeField()
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.SCHEDULED,
    )
    sent_count = models.PositiveIntegerField(default=0)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("next_send_at", "id")
        indexes = [models.Index(fields=("status", "next_send_at"), name="notif_sched_status_next_idx")]

    def __str__(self):
        return f"Recurring schedule for announcement {self.announcement_id}"


class AnnouncementRead(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.CASCADE, related_name="read_receipts")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="announcement_reads")
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("announcement", "user"), name="announcement_user_read_uniq")]
