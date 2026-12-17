from django.db import transaction
from django.utils import timezone

from ..models import (RoundTripAssignment, RoundTripCashEvent,
                      Invoice, RoundTripOrder, RoundTripStop,
                      RoundTripVerificationAttempt)
from .round_trip_notifications import notify_round_trip
from .round_trip_otp import OTP_MAX_FAILURES, check_stop_otp
from .round_trip_status import refresh_round_trip, transition_round_trip


def _active_stop(order):
    return order.stops.filter(completed_at__isnull=True).order_by("sequence").first()


def _current_assignment(order, user):
    return RoundTripAssignment.objects.filter(
        order=order, biker=order.biker, biker__user=user,
        ended_at__isnull=True,
    ).order_by("-assigned_at").first()


def _advance_order(order, stop, assignment, now):
    stop.otp_used_at = now
    stop.completed_at = now
    stop.save(update_fields=["otp_used_at", "completed_at"])
    stop.actions.filter(completed_at__isnull=True).update(completed_at=now)
    if stop.kind == "recipient":
        notify_round_trip(
            order=order, user_ids=[order.sender.user_id],
            event_type="round_trip.pod_ready", title="Delivery proof available",
            body="The recipient handoff proof is available in your round-trip order.",
            suffix=str(stop.pk),
        )
    next_stop = _active_stop(order)
    if next_stop is None:
        order.completed_at = now
        transition_round_trip(
            order=order, status="Completed", extra_update_fields=("completed_at",),
            event_type="round_trip.completed", title="Round trip completed",
            body="Delivery and cash return are complete.", suffix=str(stop.pk),
        )
        assignment.ended_at = now
        assignment.save(update_fields=["ended_at"])
        from .package_assignment import assign_pending_packages_safely
        transaction.on_commit(assign_pending_packages_safely)
    else:
        history = transition_round_trip(
            order=order, status="In Transit", event_type="round_trip.in_transit",
            title="Round trip in progress", body="Your round trip has moved to its next stop.",
            suffix=str(stop.pk),
        )
        if history is None:
            refresh_round_trip(order, reason="round_trip.progressed")


@transaction.atomic
def verify_round_trip_stop(*, order_id, stop_id, user, data):
    order = RoundTripOrder.objects.select_for_update().filter(pk=order_id).first()
    if order is None:
        return None, "Order not found", 404
    assignment = order.assignments.filter(
        biker=order.biker, biker__user=user, ended_at__isnull=True,
    ).order_by("-assigned_at").first()
    if assignment is None:
        return None, "Active assignment required", 403
    stop = RoundTripStop.objects.select_for_update().filter(pk=stop_id, order=order).first()
    if stop is None:
        return None, "Stop not found", 404
    if order.status not in {"Assigned", "In Transit"}:
        return None, "Order is not ready for verification", 409
    if _active_stop(order).pk != stop.pk:
        return None, "Only the active stop can be verified", 409
    if stop.kind == "sender_return":
        invoice = Invoice.objects.select_for_update().filter(round_trip=order).first()
        if invoice is None or not invoice.is_paid:
            return None, "Invoice must be paid before completing the sender return", 409
    reason = check_stop_otp(stop, data["otp"])
    if reason:
        RoundTripVerificationAttempt.objects.create(
            stop=stop, assignment=assignment, biker=assignment.biker,
            reason=reason,
        )
        if reason == "invalid_code" and stop.otp_failures >= OTP_MAX_FAILURES:
            order.exception_reason = "otp_attempt_limit"
            transition_round_trip(
                order=order, status="Exception", extra_update_fields=("exception_reason",),
                event_type="round_trip.exception", title="Round trip needs review",
                body="Too many incorrect stop code attempts. Staff review is required.",
                comments="Too many incorrect stop code attempts.",
                suffix=f"{stop.pk}:otp-lockout",
            )
        return None, reason, 400
    if stop.kind == "recipient" and not hasattr(stop, "pod"):
        return None, "Recipient POD is required", 400

    if stop.kind in {"recipient", "sender_return"}:
        amount = data.get("cash_amount")
        currency = data.get("cash_currency")
        if amount is None or currency is None:
            return None, "cash_amount and cash_currency are required", 400
        expected = order.cash_amount
        if stop.kind == "sender_return":
            collected = order.cash_events.filter(kind="collected").first()
            if collected is None:
                return None, "Cash collection has not been recorded", 409
            expected = collected.amount
        RoundTripCashEvent.objects.create(
            order=order, stop=stop, assignment=assignment,
            kind="collected" if stop.kind == "recipient" else "returned",
            amount=amount, currency=currency, recorded_by=user,
        )
        if amount != expected or currency != order.cash_currency:
            stop.otp_used_at = timezone.now()
            stop.save(update_fields=["otp_used_at"])
            order.exception_reason = "cash_mismatch"
            transition_round_trip(
                order=order, status="Exception", extra_update_fields=("exception_reason",),
                event_type="round_trip.exception", title="Round trip needs review",
                body="A cash amount needs staff review.", comments="Cash amount mismatch.",
                suffix=f"{stop.pk}:cash",
            )
            RoundTripVerificationAttempt.objects.create(
                stop=stop, assignment=assignment, biker=assignment.biker,
                accepted=False, reason="cash_mismatch",
            )
            return None, "Cash amount differs from the expected amount; staff review required", 409

    now = timezone.now()
    RoundTripVerificationAttempt.objects.create(
        stop=stop, assignment=assignment, biker=assignment.biker, accepted=True,
    )
    _advance_order(order, stop, assignment, now)
    return order, None, 200
