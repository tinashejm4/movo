import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Announcement, AnnouncementSchedule, DeviceToken, Notification, NotificationOutbox


EVENT_COPY = {
    "package.assigned": ("Driver assigned", "A driver has been assigned to your package."),
    "package.picked_up": ("Package collected", "Your package has been collected and is on its way."),
    "package.delivered": ("Package delivered", "Your package has been delivered."),
    "package.cancelled": ("Package cancelled", "This package has been cancelled."),
    "package.expired": ("Pickup window expired", "Your package was not collected. You can renew it once or cancel it."),
    "package.renewed": ("Package renewed", "Your package is back in the pickup queue for today."),
}

logger = logging.getLogger(__name__)


def _announcement_device_apps(announcement):
    return (
        (DeviceToken.App.CUSTOMER,)
        if announcement.audience == Announcement.Audience.CUSTOMER
        else (DeviceToken.App.BIKER,)
        if announcement.audience == Announcement.Audience.DRIVER
        else (DeviceToken.App.CUSTOMER, DeviceToken.App.BIKER)
    )


def _queue_announcement_occurrence(announcement, *, occurrence_key):
    tokens = DeviceToken.objects.filter(
        is_active=True,
        app__in=_announcement_device_apps(announcement),
    )
    if announcement.platform:
        tokens = tokens.filter(platform=announcement.platform)

    recipients = tokens.values_list("user_id", "app").distinct()
    for user_id, app in recipients:
        key = f"{occurrence_key}:{user_id}:{app}"
        try:
            with transaction.atomic():
                if NotificationOutbox.objects.filter(idempotency_key=key).exists():
                    continue
                notification = Notification.objects.create(
                    user_id=user_id,
                    app_target=app,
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
                outbox = NotificationOutbox.objects.create(
                    notification=notification,
                    idempotency_key=key,
                )
        except IntegrityError:
            continue
        transaction.on_commit(lambda outbox_id=outbox.pk: _enqueue(outbox_id))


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

    _queue_announcement_occurrence(
        announcement,
        occurrence_key=f"announcement.published:{announcement.pk}",
    )
    return announcement


def _process_announcement_schedule(schedule_id):
    with transaction.atomic():
        try:
            schedule = (
                AnnouncementSchedule.objects.select_for_update()
                .select_related("announcement")
                .get(pk=schedule_id)
            )
        except AnnouncementSchedule.DoesNotExist:
            return False
        if schedule.status not in {
            AnnouncementSchedule.Status.SCHEDULED,
            AnnouncementSchedule.Status.ACTIVE,
        }:
            return False

        now = timezone.now()
        if timezone.localdate(now) > schedule.end_date:
            schedule.status = AnnouncementSchedule.Status.COMPLETED
            schedule.save(update_fields=["status", "updated_at"])
            return False
        if schedule.next_send_at > now:
            return False
        if timezone.localdate(schedule.next_send_at) > schedule.end_date:
            schedule.status = AnnouncementSchedule.Status.COMPLETED
            schedule.save(update_fields=["status", "updated_at"])
            return False

        occurrence_at = schedule.next_send_at
        announcement = schedule.announcement
        if announcement.status != Announcement.Status.PUBLISHED:
            announcement.status = Announcement.Status.PUBLISHED
            announcement.published_at = now
            announcement.save(update_fields=["status", "published_at"])

        occurrence_stamp = int(occurrence_at.timestamp())
        _queue_announcement_occurrence(
            announcement,
            occurrence_key=f"announcement.schedule:{schedule.pk}:{occurrence_stamp}",
        )
        schedule.sent_count += 1
        schedule.last_sent_at = now
        next_send_at = occurrence_at + timedelta(days=schedule.interval_days)
        while next_send_at <= now:
            next_send_at += timedelta(days=schedule.interval_days)
        schedule.next_send_at = next_send_at
        if timezone.localdate(next_send_at) > schedule.end_date:
            schedule.status = AnnouncementSchedule.Status.COMPLETED
        else:
            schedule.status = AnnouncementSchedule.Status.ACTIVE
        schedule.save(
            update_fields=(
                "sent_count", "last_sent_at", "next_send_at", "status", "updated_at"
            )
        )
        return True


def process_due_announcement_schedules(*, limit=100):
    """Queue due recurring pushes once and advance each schedule atomically.

    If the worker was offline for multiple intervals, send one current
    occurrence and skip the missed intervals instead of delivering a burst.
    """
    schedule_ids = list(
        AnnouncementSchedule.objects.filter(
            status__in=(
                AnnouncementSchedule.Status.SCHEDULED,
                AnnouncementSchedule.Status.ACTIVE,
            ),
            next_send_at__lte=timezone.now(),
        )
        .order_by("next_send_at", "id")
        .values_list("id", flat=True)[:limit]
    )
    processed = 0
    for schedule_id in schedule_ids:
        try:
            if _process_announcement_schedule(schedule_id):
                processed += 1
        except Exception:
            logger.exception("Could not process announcement schedule=%s", schedule_id)
    return processed


def queue_package_notification(
    *, package, event_type, recipient_user_ids, app_target=Notification.AppTarget.CUSTOMER, title=None, body=None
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
            app_target=app_target,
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
        app_target=Notification.AppTarget.BIKER,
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
                app_target=Notification.AppTarget.BIKER,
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
