import json
import logging
import os

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from firebase_admin import credentials, initialize_app, messaging

from .models import Announcement, AnnouncementRead, DeviceToken, Notification, NotificationOutbox
from .services import process_due_announcement_schedules

logger = logging.getLogger(__name__)
FCM_MULTICAST_LIMIT = 500


@shared_task
def process_due_announcement_schedules_task():
    return process_due_announcement_schedules()


def _firebase_app():
    """Initialize Firebase Admin once from a secret or ambient cloud identity."""
    from firebase_admin import get_app

    try:
        return get_app()
    except ValueError:
        credentials_path = os.environ.get("FIREBASE_CREDENTIALS_PATH", "").strip()
        credentials_json = os.environ.get("FIREBASE_CREDENTIALS_JSON", "").strip()
        if credentials_path:
            credential = credentials.Certificate(credentials_path)
        elif credentials_json:
            credential = credentials.Certificate(json.loads(credentials_json))
        else:
            # Cloud Run supplies Application Default Credentials through the
            # attached service account, so no exported JSON key is needed.
            credential = credentials.ApplicationDefault()
        return initialize_app(credential)


def _unread_count(user_id, app_target, platform):
    events = Notification.objects.filter(
        user_id=user_id, app_target=app_target, read_at__isnull=True
    ).exclude(event_type="announcement.published").count()
    audience = (
        [Announcement.Audience.CUSTOMER, Announcement.Audience.BOTH]
        if app_target == DeviceToken.App.CUSTOMER
        else [Announcement.Audience.DRIVER, Announcement.Audience.BOTH]
    )
    announcements = Announcement.objects.filter(
        status=Announcement.Status.PUBLISHED, audience__in=audience
    ).filter(Q(platform="") | Q(platform=platform))
    read = AnnouncementRead.objects.filter(
        user_id=user_id, announcement__in=announcements
    ).count()
    return events + announcements.count() - read


@shared_task(bind=True, max_retries=5)
def deliver_notification_outbox(self, outbox_id):
    try:
        # Retries/replays can result in multiple Celery messages for one
        # durable outbox row. Only one worker may deliver it at a time.
        with transaction.atomic():
            try:
                outbox = (
                    NotificationOutbox.objects.select_for_update()
                    .select_related("notification")
                    .get(pk=outbox_id)
                )
            except NotificationOutbox.DoesNotExist:
                return
            if outbox.status in {
                NotificationOutbox.Status.DELIVERED,
                NotificationOutbox.Status.DELIVERING,
            }:
                return
            outbox.status = NotificationOutbox.Status.DELIVERING
            outbox.attempts += 1
            outbox.save(update_fields=["status", "attempts"])

        notification = outbox.notification
        token_query = DeviceToken.objects.filter(user=notification.user, is_active=True)
        token_query = token_query.filter(app=notification.app_target)
        if notification.event_type == "announcement.published":
            platform = notification.payload.get("platform")
            if platform:
                token_query = token_query.filter(platform=platform)
        delivered_token_ids = set(outbox.delivered_device_token_ids or [])
        pending_tokens = list(
            token_query.exclude(pk__in=delivered_token_ids)
            .values_list("pk", "token", "platform")
        )
        if pending_tokens:
            _firebase_app()
            for offset in range(0, len(pending_tokens), FCM_MULTICAST_LIMIT):
                batch = pending_tokens[offset : offset + FCM_MULTICAST_LIMIT]
                # Badge counts can differ by platform because announcements may target one platform.
                platform_groups = {}
                for item in batch:
                    platform_groups.setdefault(item[2], []).append(item)
                for platform, platform_batch in platform_groups.items():
                    token_ids = [token_id for token_id, _, _ in platform_batch]
                    tokens = [token for _, token, _ in platform_batch]
                    badge_count = _unread_count(notification.user_id, notification.app_target, platform)
                    data = {key: str(value) for key, value in notification.payload.items()}
                    data["unread_count"] = str(badge_count)
                    response = messaging.send_each_for_multicast(
                        messaging.MulticastMessage(
                            tokens=tokens,
                            notification=messaging.Notification(title=notification.title, body=notification.body),
                            data=data,
                            android=messaging.AndroidConfig(notification=messaging.AndroidNotification(notification_count=badge_count)),
                            apns=messaging.APNSConfig(payload=messaging.APNSPayload(aps=messaging.Aps(badge=badge_count))),
                        )
                    )
                    if len(response.responses) != len(platform_batch):
                        raise RuntimeError("FCM returned an incomplete multicast response.")

                    successful_ids = []
                    stale_tokens = []
                    retryable_failure_count = 0
                    for index, send_response in enumerate(response.responses):
                        if send_response.success:
                            successful_ids.append(token_ids[index])
                        elif isinstance(send_response.exception, (messaging.UnregisteredError, messaging.SenderIdMismatchError)):
                            stale_tokens.append(tokens[index])
                        else:
                            retryable_failure_count += 1

                    if successful_ids:
                        with transaction.atomic():
                            locked_outbox = NotificationOutbox.objects.select_for_update().get(pk=outbox.pk)
                            already_delivered = set(locked_outbox.delivered_device_token_ids or [])
                            locked_outbox.delivered_device_token_ids = list(already_delivered.union(successful_ids))
                            locked_outbox.save(update_fields=["delivered_device_token_ids"])
                            outbox.delivered_device_token_ids = locked_outbox.delivered_device_token_ids
                    if stale_tokens:
                        DeviceToken.objects.filter(token__in=stale_tokens).update(is_active=False)
                    if retryable_failure_count:
                        raise RuntimeError(f"FCM rejected {retryable_failure_count} of {len(platform_batch)} device sends.")

        outbox.status = NotificationOutbox.Status.DELIVERED
        outbox.last_error = ""
        outbox.delivered_at = timezone.now()
        outbox.save(update_fields=["status", "last_error", "delivered_at"])
    except Exception as exc:
        outbox.last_error = str(exc)[:2000]
        if self.request.retries >= self.max_retries:
            outbox.status = NotificationOutbox.Status.FAILED
            outbox.save(update_fields=["status", "last_error"])
            logger.exception("FCM delivery permanently failed for outbox=%s", outbox_id)
            return
        outbox.status = NotificationOutbox.Status.PENDING
        outbox.save(update_fields=["status", "last_error"])
        raise self.retry(exc=exc, countdown=min(2 ** self.request.retries * 30, 900))
