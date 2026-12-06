import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Announcement, DeviceToken, Notification, NotificationOutbox


EVENT_COPY = {
    "package.assigned": ("Driver assigned", "A driver has been assigned to your package."),
    "package.picked_up": ("Package collected", "Your package has been collected and is on its way."),
    "package.delivered": ("Package delivered", "Your package has been delivered."),
    "package.cancelled": ("Package cancelled", "This package has been cancelled."),
    "package.expired": ("Pickup window expired", "Your package was not collected. You can renew it once or cancel it."),
    "package.renewed": ("Package renewed", "Your package is back in the pickup queue for today."),
}

logger = logging.getLogger(__name__)


@transaction.atomic
def publish_announcement(announcement, *, publisher=None):
    """Publish once, persisting audience-matched push outboxes for active devices."""
    announcement = Announcement.objects.select_for_update().get(pk=announcement.pk)
    if announcement.status == Announcement.Status.PUBLISHED:
        return announcement
    announcement.status = Announcement.Status.PUBLISHED
    announcement.published_at = announcement.published_at or timezone.now()
    announcement.publisher = publisher or announcement.publisher
    announcement.save(update_fields=["status", "published_at", "publisher"])

    app_values = (
        (DeviceToken.App.CUSTOMER,)
        if announcement.audience == Announcement.Audience.CUSTOMER
        else (DeviceToken.App.BIKER,)
        if announcement.audience == Announcement.Audience.DRIVER
        else (DeviceToken.App.CUSTOMER, DeviceToken.App.BIKER)
    )
    tokens = DeviceToken.objects.filter(is_active=True, app__in=app_values)
    if announcement.platform:
        tokens = tokens.filter(platform=announcement.platform)
    for user_id in tokens.values_list("user_id", flat=True).distinct():
        key = f"announcement.published:{announcement.pk}:{user_id}"
        try:
            with transaction.atomic():
                if NotificationOutbox.objects.filter(idempotency_key=key).exists():
                    continue
                notification = Notification.objects.create(
                    user_id=user_id,
                    event_type="announcement.published",
                    title=announcement.title[:120],
                    body=announcement.message[:255],
                    payload={
                        "type": "announcement.published",
                        "announcement_id": str(announcement.pk),
                        "audience": announcement.audience,
                        "platform": announcement.platform,
                    },
                )
                outbox = NotificationOutbox.objects.create(notification=notification, idempotency_key=key)
        except IntegrityError:
            continue
        transaction.on_commit(lambda outbox_id=outbox.pk: _enqueue(outbox_id))
    return announcement


def queue_package_notification(
    *, package, event_type, recipient_user_ids, title=None, body=None
):
    """Persist recipient notifications and enqueue FCM only after commit."""
    try:
        default_title, default_body = EVENT_COPY[event_type]
    except KeyError as exc:
        raise ValueError(f"Unsupported package notification: {event_type}") from exc

    title = title or default_title
    body = body or default_body
    payload = {
        "type": event_type,
        "package_id": str(package.id),
        "package_slug": package.slug,
    }
    for user_id in set(recipient_user_ids):
        if not user_id:
            continue
        notification = Notification.objects.create(
            user_id=user_id,
            package=package,
            event_type=event_type,
            title=title,
            body=body,
            payload=payload,
        )
        outbox = NotificationOutbox.objects.create(
            notification=notification,
            idempotency_key=f"{event_type}:{package.id}:{user_id}:{notification.id}",
        )
        transaction.on_commit(lambda outbox_id=outbox.id: _enqueue(outbox_id))


def queue_package_assignment_notifications(*, package, biker):
    """Biker receives a job alert; sender and receiver get a driver update."""
    queue_package_notification(
        package=package,
        event_type="package.assigned",
        recipient_user_ids=[package.sender.user_id, package.receiver.user_id],
    )
    queue_package_notification(
        package=package,
        event_type="package.assigned",
        recipient_user_ids=[biker.user_id],
        title="New delivery assigned",
        body="A package has been assigned to you.",
    )


def queue_package_customer_notification(*, package, event_type):
    queue_package_notification(
        package=package,
        event_type=event_type,
        recipient_user_ids=[package.sender.user_id, package.receiver.user_id],
    )


def queue_driver_shift_notification(*, biker, interval, cutoff, event_type):
    """Persist one shift alert per clock-in interval and effective cutoff."""
    if event_type not in {"shift.closing_soon", "shift.closed"}:
        raise ValueError("Unsupported driver shift notification")
    interval_key = str(interval.pk) if interval is not None else f"biker-{biker.pk}"
    key = f"{event_type}:{interval_key}:{cutoff.isoformat()}"
    clock_time = cutoff.strftime("%H:%M")
    title, body = (
        ("Shift ending soon", f"Your shift closes at {clock_time}.")
        if event_type == "shift.closing_soon"
        else (
            "Shift ended",
            "Your shift has closed. If you have a bike assigned, enter its finish mileage.",
        )
    )
    try:
        with transaction.atomic():
            if NotificationOutbox.objects.filter(idempotency_key=key).exists():
                return None
            notification = Notification.objects.create(
                user_id=biker.user_id,
                event_type=event_type,
                title=title,
                body=body,
                payload={"type": event_type, "shift_date": cutoff.date().isoformat()},
            )
            outbox = NotificationOutbox.objects.create(
                notification=notification, idempotency_key=key,
            )
    except IntegrityError:
        return None
    transaction.on_commit(lambda outbox_id=outbox.pk: _enqueue(outbox_id))
    return notification


def _enqueue(outbox_id):
    from .tasks import deliver_notification_outbox

    try:
        deliver_notification_outbox.delay(outbox_id)
    except Exception:
        # The committed outbox row remains pending and can be replayed; never
        # turn a completed package transition into an HTTP failure.
        logger.exception("Could not enqueue notification outbox=%s", outbox_id)


def enqueue_pending_notification_outboxes(*, limit=None):
    """Replay committed outbox records that were created while no worker ran."""
    queryset = NotificationOutbox.objects.filter(
        status=NotificationOutbox.Status.PENDING
    ).order_by("id")
    if limit is not None:
        queryset = queryset[:limit]

    outbox_ids = list(queryset.values_list("id", flat=True))
    for outbox_id in outbox_ids:
        _enqueue(outbox_id)
    return len(outbox_ids)
