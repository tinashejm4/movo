"""Realtime invalidation events for customer and driver round-trip views."""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

from apps.users.models import Biker

from .current_package_updates import current_packages_group_name

logger = logging.getLogger(__name__)


def notify_current_round_trip_changed(*, order, reason, user_ids=None):
    ids = set(user_ids or ())
    ids.update((order.sender.user_id, order.recipient.user_id))
    if order.biker_id:
        ids.add(order.biker.user_id)
    ids.discard(None)
    transaction.on_commit(
        lambda: _publish_current_round_trip_changed(
            round_trip_id=order.pk, reason=reason, user_ids=tuple(ids)
        )
    )


def _publish_current_round_trip_changed(*, round_trip_id, reason, user_ids):
    layer = get_channel_layer()
    if not layer:
        logger.warning("Current-round-trip WebSocket publish skipped: no channel layer configured")
        return

    customer_event = {
        "type": "current_round_trips.changed",
        "payload": {"round_trip_id": round_trip_id, "reason": reason},
    }
    for user_id in user_ids:
        try:
            async_to_sync(layer.group_send)(current_packages_group_name(user_id), customer_event)
        except Exception:
            logger.exception("Could not publish round-trip refresh for user %s", user_id)

    biker_ids = Biker.objects.filter(user_id__in=user_ids).values_list("pk", flat=True)
    for biker_id in biker_ids:
        try:
            async_to_sync(layer.group_send)(
                f"biker_orders_{biker_id}",
                {
                    "type": "round_trip.changed",
                    "payload": {"round_trip_id": round_trip_id, "reason": reason},
                },
            )
        except Exception:
            logger.exception("Could not publish driver round-trip refresh for biker %s", biker_id)
