"""Persist round-trip status transitions and publish their customer alerts."""

from django.db import transaction

from ..models import RoundTripStatus
from .round_trip_notifications import notify_round_trip


STATUS_COPY = {
    "Pending": ("Round trip created", "Your round trip is waiting for a driver."),
    "Assigned": ("Driver assigned", "A driver has been assigned to your round trip."),
    "In Transit": ("Round trip in progress", "Your round trip has moved to its next stop."),
    "Exception": ("Round trip needs review", "There is an issue with your round trip."),
    "Completed": ("Round trip completed", "Delivery and cash return are complete."),
    "Expired": ("Round trip expired", "The pickup day ended before the parcel was collected."),
    "Cancelled": ("Round trip cancelled", "Your round trip was cancelled."),
}


@transaction.atomic
def record_initial_round_trip_status(order):
    """Record the initial state without sending a transition notification."""
    return RoundTripStatus.objects.create(order=order, status=order.status)


@transaction.atomic
def transition_round_trip(
    *, order, status, event_type=None, title=None, body=None, comments="",
    notify_biker=False, notify_biker_user_id=None, extra_update_fields=(), suffix="",
):
    """Save one real status change and notify customers after commit."""
    if order.status == status:
        return None

    order.status = status
    order.save(update_fields=list(dict.fromkeys(("status", *extra_update_fields))))
    history = RoundTripStatus.objects.create(order=order, status=status, comments=comments)

    default_title, default_body = STATUS_COPY[status]
    recipients = [order.sender.user_id, order.recipient.user_id]
    app_targets = {}
    biker_user_id = notify_biker_user_id or (order.biker.user_id if order.biker_id else None)
    if notify_biker and biker_user_id:
        recipients.append(biker_user_id)
        from apps.notifications.models import Notification
        app_targets[biker_user_id] = Notification.AppTarget.BIKER

    notify_round_trip(
        order=order,
        user_ids=recipients,
        event_type=event_type or f"round_trip.{status.lower().replace(' ', '_')}",
        title=title or default_title,
        body=body or default_body,
        suffix=suffix or str(history.pk),
        app_targets=app_targets,
    )
    return history


def refresh_round_trip(order, *, reason):
    """Publish a feed refresh when stop progress changes without a status change."""
    from .current_round_trip_updates import notify_current_round_trip_changed

    notify_current_round_trip_changed(order=order, reason=reason)
