from django.urls import reverse

from .round_trip_otp import reveal_stop_otp
from .round_trip_expiration import pickup_date


def stop_payload(stop, *, user):
    return {
        "id": stop.pk,
        "sequence": stop.sequence,
        "kind": stop.kind,
        "area_id": stop.area_id,
        "area_name": stop.area.name,
        "address": stop.address,
        "contact_name": f"{stop.contact.user.first_name} {stop.contact.user.last_name}".strip(),
        "completed_at": stop.completed_at,
        "otp": reveal_stop_otp(stop) if user.id == stop.contact.user_id else None,
        "actions": [
            {"type": action.action, "completed_at": action.completed_at}
            for action in stop.actions.all()
        ],
        "has_pod": hasattr(stop, "pod"),
        "pod_url": (
            reverse("intracity_round_trip_pod", kwargs={"pk": stop.order_id, "stop_id": stop.pk})
            if hasattr(stop, "pod") and stop.completed_at else None
        ),
    }


def order_payload(order, *, user, detail=False):
    stops = list(order.stops.all())
    active_stop = next((stop for stop in stops if stop.completed_at is None), None)
    payload = {
        "round_trip_id": order.pk,
        "slug": order.slug,
        "status": order.status,
        "parcel_description": order.parcel.description,
        "created_at": order.created_at,
        "is_renewed": order.is_renewed,
        "can_renew": (order.status == "Expired" and not order.is_renewed
                      and user.id == order.sender.user_id),
        "pickup_date": pickup_date(order),
        "driver_id": order.biker_id,
        "active_stop": stop_payload(active_stop, user=user) if active_stop and order.status not in {"Cancelled", "Completed"} else None,
        "status_history": [
            {"status": item.status, "comments": item.comments, "updated_at": item.updated_at}
            for item in order.status_history.all()
        ],
    }
    if detail:
        cash = list(order.cash_events.all())
        pickup_stop = next((stop for stop in stops if stop.sequence == 1), None)
        driver_user = order.biker.user if order.biker_id else None
        driver_contact = getattr(driver_user, "contact", None) if driver_user else None
        sender_user = order.sender.user
        recipient_user = order.recipient.user
        sender_contact = getattr(sender_user, "contact", None)
        recipient_contact = getattr(recipient_user, "contact", None)
        payload.update({
            "sender_id": order.sender_id,
            "sender_name": f"{sender_user.first_name} {sender_user.last_name}".strip(),
            "sender_phone": sender_contact.phone_number if sender_contact else None,
            "recipient_id": order.recipient_id,
            "recipient_name": f"{recipient_user.first_name} {recipient_user.last_name}".strip(),
            "recipient_phone": recipient_contact.phone_number if recipient_contact else None,
            "city_id": order.city_id,
            "cash_amount": order.cash_amount,
            "cash_currency": order.cash_currency,
            "cash_collected": sum((e.amount for e in cash if e.kind == "collected"), 0),
            "cash_returned": sum((e.amount for e in cash if e.kind == "returned"), 0),
            "invoice_id": order.invoice.pk,
            "delivery_fee": order.invoice.amount,
            "assigned_at": order.assigned_at,
            "completed_at": order.completed_at,
            "exception_reason": order.exception_reason,
            "comments": order.comments,
            "is_fast_delivery": order.is_fast_delivery,
            "can_cancel": (
                (
                    user.id == order.sender.user_id
                    or order.assignments.filter(
                        biker=order.biker, biker__user=user, ended_at__isnull=True,
                    ).exists()
                )
                and order.status in {"Pending", "Assigned"}
                and (pickup_stop is None or pickup_stop.completed_at is None)
            ),
            "driver_name": (
                f"{driver_user.first_name} {driver_user.last_name}".strip()
                if driver_user else None
            ),
            "driver_number": driver_contact.phone_number if driver_contact else None,
            "stops": [stop_payload(stop, user=user) for stop in stops],
        })
    return payload
