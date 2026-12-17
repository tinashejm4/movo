from io import BytesIO
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.contrib.auth.models import User
from django.contrib.auth.hashers import make_password
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from rest_framework.test import APIClient
from PIL import Image

from apps.users.models import Biker, City, Customer, Suburb
from apps.bookkeeping.models import Account, IntracitySale
from apps.transporters.models import BikerDailySession
from apps.notifications.models import Notification, NotificationOutbox

from ..models import (Invoice, Package, PackageStatus, Price, RoundTripAssignment, RoundTripCashEvent, RoundTripOrder,
                      PaynowPayment, RefundReview, RoundTripPOD,
                      RoundTripVerificationAttempt)
from ..services.round_trip_dispatch import assign_pending_round_trips, _publish_assignments
from ..services.round_trip_expiration import expire_uncollected_round_trips
from ..services.package_assignment import assign_pending_packages, is_biker_busy
from ..services.round_trip_status import transition_round_trip

TEST_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def pod_image():
    output = BytesIO()
    Image.new("RGB", (2, 2), color="white").save(output, format="PNG")
    return SimpleUploadedFile("pod.png", output.getvalue(), content_type="image/png")


@override_settings(STORAGES=TEST_STORAGES)
class RoundTripBackendTests(TestCase):
    def setUp(self):
        self.city = City.objects.create(name="Harare")
        self.cbd = Suburb.objects.create(city=self.city, name="CBD", x_coord=0, y_coord=0)
        self.pickup = Suburb.objects.create(city=self.city, name="North", x_coord=0.01, y_coord=0.01, is_active=True)
        self.recipient_area = Suburb.objects.create(city=self.city, name="South", x_coord=0.02, y_coord=0.02, is_active=True)
        Price.objects.create(city=self.city, base_price=Decimal("5.00"), rate_per_km=Decimal("1.00"))
        self.sender_user = User.objects.create_user(username="771111111", password="x")
        self.sender = Customer.objects.create(user=self.sender_user)
        self.recipient_user = User.objects.create_user(username="772222222", password="x")
        self.recipient = Customer.objects.create(user=self.recipient_user)
        self.biker_user = User.objects.create_user(username="773333333", password="x")
        self.biker = Biker.objects.create(user=self.biker_user)
        self.stranger = User.objects.create_user(username="774444444", password="x")
        self.staff = User.objects.create_user(username="775555555", password="x", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(self.sender_user)

    def request_data(self):
        return {
            "pickup": {"area_id": self.pickup.pk, "address": "1 Sender Road"},
            "stops": [{
                "area_id": self.recipient_area.pk, "address": "2 Recipient Road",
                "contact": {"name": "Recipient", "phone": self.recipient_user.username},
                "actions": ["DROP_OFF_ITEM", "COLLECT_CASH", "VERIFY_HANDOFF"],
            }],
            "parcels": [{"description": "One sealed parcel"}],
            "collection": {"amount": "25.00", "currency": "USD"},
            "return_to_sender": True,
        }

    def create_order(self):
        with patch("apps.intracity.services.round_trip_otp.secrets.randbelow",
                   side_effect=[123456, 234567, 345678]):
            response = self.client.post(
                reverse("intracity_round_trip_collection"), self.request_data(), format="json",
            )
        self.assertEqual(response.status_code, 201, response.data)
        return RoundTripOrder.objects.get(pk=response.data["round_trip_id"])

    def assign(self, order):
        with patch("apps.intracity.services.round_trip_dispatch.is_biker_busy", return_value=False), \
             patch("apps.intracity.services.round_trip_otp.secrets.randbelow", return_value=123456):
            result = assign_pending_round_trips()
        self.assertEqual(result["assigned_count"], 1)
        order.refresh_from_db()
        return order.assignments.get(ended_at__isnull=True)

    def verify(self, order, stop, assignment, **cash):
        self.client.force_authenticate(self.biker_user)
        otp = {1: "123456", 2: "234567", 3: "345678"}[stop.sequence]
        return self.client.post(
            reverse("intracity_round_trip_verify", kwargs={"pk": order.pk, "stop_id": stop.pk}),
            {"otp": otp, **cash}, format="json",
        )

    def test_create_quote_and_separate_paginated_list(self):
        quote = self.client.post(reverse("intracity_round_trip_price"), {
            "pickup_area_id": self.pickup.pk, "recipient_area_id": self.recipient_area.pk,
        }, format="json")
        self.assertEqual(quote.status_code, 200, quote.data)
        self.assertEqual(Decimal(quote.data["amount"]), Decimal(quote.data["one_way_amount"]) * Decimal("1.5"))
        order = self.create_order()
        self.assertEqual(list(order.status_history.values_list("status", flat=True)), ["Pending"])
        self.assertEqual(order.invoice.amount, Decimal(quote.data["amount"]))
        self.assertIsNone(order.invoice.package_id)
        self.assertEqual(list(order.stops.values_list("sequence", "kind")), [
            (1, "sender_pickup"), (2, "recipient"), (3, "sender_return"),
        ])
        self.assertEqual(order.stops.get(sequence=1).address, order.stops.get(sequence=3).address)
        page = self.client.get(reverse("intracity_round_trip_collection"))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.data["count"], 1)
        self.assertEqual(page.data["results"][0]["round_trip_id"], order.pk)
        self.assertEqual(page.data["results"][0]["active_stop"]["kind"], "sender_pickup")
        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.get(reverse("intracity_round_trip_detail", kwargs={"pk": order.pk})).status_code, 404)

    def test_list_filters_round_trips_by_created_date(self):
        order = self.create_order()
        created_date = timezone.localdate(order.created_at)
        matching = self.client.get(reverse("intracity_round_trip_collection"), {
            "start_date": created_date.isoformat(), "end_date": created_date.isoformat(),
        })
        self.assertEqual(matching.status_code, 200, matching.data)
        self.assertEqual(matching.data["count"], 1)

        outside = self.client.get(reverse("intracity_round_trip_collection"), {
            "start_date": "2000-01-01", "end_date": "2000-01-02",
        })
        self.assertEqual(outside.status_code, 200, outside.data)
        self.assertEqual(outside.data["count"], 0)

        invalid = self.client.get(reverse("intracity_round_trip_collection"), {
            "start_date": "not-a-date",
        })
        self.assertEqual(invalid.status_code, 400)

    def test_create_accepts_null_parcel_description(self):
        data = self.request_data()
        data["parcels"][0]["description"] = None
        with patch("apps.intracity.services.round_trip_otp.secrets.randbelow",
                   side_effect=[123456, 234567, 345678]), \
             patch("apps.intracity.services.round_trip_dispatch.assign_pending_round_trips_safely"):
            response = self.client.post(
                reverse("intracity_round_trip_collection"), data, format="json",
            )

        self.assertEqual(response.status_code, 201, response.data)
        order = RoundTripOrder.objects.get(pk=response.data["round_trip_id"])
        self.assertEqual(order.parcel.description, "")

    def test_active_feed_is_visible_to_sender_and_recipient_and_excludes_terminal(self):
        active = self.create_order()
        self.client.force_authenticate(self.recipient_user)
        response = self.client.get(reverse("intracity_round_trip_active"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["round_trip_id"] for item in response.data["round_trips"]], [active.pk])

        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.get(reverse("intracity_round_trip_active")).data["round_trips"], [])

        self.client.force_authenticate(self.sender_user)
        for active_status in ("Assigned", "In Transit", "Exception"):
            active.status = active_status
            active.save(update_fields=["status"])
            response = self.client.get(reverse("intracity_round_trip_active"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["round_trips"][0]["status"], active_status)

        for terminal_status in ("Completed", "Expired", "Cancelled"):
            active.status = terminal_status
            active.save(update_fields=["status"])
            self.assertEqual(self.client.get(reverse("intracity_round_trip_active")).data["round_trips"], [])

    def test_active_feed_empty_and_requires_authentication(self):
        response = self.client.get(reverse("intracity_round_trip_active"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"round_trips": []})
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(reverse("intracity_round_trip_active")).status_code, 401)

    def test_create_limits_and_same_city(self):
        data = self.request_data()
        data["parcels"].append({"description": "Second parcel"})
        self.assertEqual(self.client.post(reverse("intracity_round_trip_collection"), data, format="json").status_code, 400)
        data = self.request_data()
        data["return_to_sender"] = False
        self.assertEqual(self.client.post(reverse("intracity_round_trip_collection"), data, format="json").status_code, 400)
        other_city = City.objects.create(name="Bulawayo")
        other_area = Suburb.objects.create(city=other_city, name="Other", x_coord=0, y_coord=0)
        data = self.request_data()
        data["stops"][0]["area_id"] = other_area.pk
        self.assertEqual(self.client.post(reverse("intracity_round_trip_collection"), data, format="json").status_code, 400)

    def test_stop_verification_pod_cash_and_completion(self):
        order = self.create_order()
        assignment = self.assign(order)
        pickup, recipient, sender_return = list(order.stops.all())
        self.assertEqual(self.verify(order, recipient, assignment).status_code, 409)
        self.client.force_authenticate(self.biker_user)
        wrong = self.client.post(
            reverse("intracity_round_trip_verify", kwargs={"pk": order.pk, "stop_id": pickup.pk}),
            {"otp": "000000"}, format="json",
        )
        self.assertEqual(wrong.status_code, 400)
        self.assertTrue(RoundTripVerificationAttempt.objects.filter(stop=pickup, reason="invalid_code").exists())
        with patch("apps.intracity.services.round_trip_otp.secrets.randbelow", return_value=123456):
            self.assertEqual(self.verify(order, pickup, assignment).status_code, 200)
        self.assertEqual(self.verify(order, pickup, assignment).status_code, 409)
        self.assertEqual(self.verify(order, recipient, assignment, cash_amount="25.00", cash_currency="USD").status_code, 400)
        image = pod_image()
        pod_url = reverse("intracity_round_trip_pod", kwargs={"pk": order.pk, "stop_id": recipient.pk})
        uploaded = self.client.post(pod_url, {
            "upload_id": "77777777-7777-4777-8777-777777777777",
            "image": image,
        }, format="multipart")
        self.assertEqual(uploaded.status_code, 201, uploaded.data)
        self.client.force_authenticate(self.sender_user)
        self.assertEqual(self.client.get(pod_url).status_code, 409)
        self.client.force_authenticate(self.biker_user)
        with patch("apps.intracity.services.round_trip_otp.secrets.randbelow", return_value=123456):
            self.assertEqual(self.verify(order, recipient, assignment, cash_amount="25.00", cash_currency="USD").status_code, 200)
        self.client.force_authenticate(self.sender_user)
        self.assertEqual(self.client.get(pod_url).status_code, 200)
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.get(pod_url).status_code, 200)
        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.get(pod_url).status_code, 403)
        self.client.force_authenticate(self.biker_user)
        unpaid_return = self.verify(
            order,
            sender_return,
            assignment,
            cash_amount="25.00",
            cash_currency="USD",
        )
        self.assertEqual(unpaid_return.status_code, 409)
        self.assertIn("Invoice must be paid", unpaid_return.data["error"])
        order.invoice.is_paid = True
        order.invoice.save(update_fields=["is_paid"])
        self.assertEqual(
            self.verify(
                order,
                sender_return,
                assignment,
                cash_amount="25.00",
                cash_currency="USD",
            ).status_code,
            200,
        )
        order.refresh_from_db()
        self.assertEqual(order.status, "Completed")
        self.assertEqual(RoundTripCashEvent.objects.filter(order=order).count(), 2)

    def test_round_trip_assignment_blocks_legacy_dispatch_until_completion(self):
        order = self.create_order()
        self.assign(order)
        BikerDailySession.objects.create(
            biker=self.biker, date=timezone.localdate(), start_time=timezone.now(), is_active=True,
        )
        package = Package.objects.create(
            sender=self.sender, receiver=self.recipient, city=self.city,
            pickup_address="Pickup", dropoff_address="Dropoff",
            sender_code="111111", receiver_code="222222",
        )
        PackageStatus.objects.create(package=package, status="Pending")
        with patch("apps.intracity.services.package_assignment.shift_allows_work", return_value=True):
            self.assertTrue(is_biker_busy(self.biker))
            result = assign_pending_packages()
        self.assertEqual(result["assigned_count"], 0)
        package.refresh_from_db()
        self.assertIsNone(package.biker_id)

    def test_cash_overrides_complete_collection_and_return_and_cancel_rules(self):
        order = self.create_order()
        assignment = self.assign(order)
        pickup, recipient, _ = list(order.stops.all())
        self.client.force_authenticate(self.sender_user)
        cancel_url = reverse("intracity_round_trip_cancel", kwargs={"pk": order.pk})
        self.assertEqual(self.client.post(cancel_url, {}, format="json").status_code, 200)
        self.assertEqual(order.invoice.package_id, None)
        order = self.create_order()
        assignment = self.assign(order)
        pickup, recipient, _ = list(order.stops.all())
        with patch("apps.intracity.services.round_trip_otp.secrets.randbelow", return_value=123456):
            self.assertEqual(self.verify(order, pickup, assignment).status_code, 200)
        self.client.force_authenticate(self.sender_user)
        self.assertEqual(self.client.post(reverse("intracity_round_trip_cancel", kwargs={"pk": order.pk}), {}, format="json").status_code, 409)
        self.client.force_authenticate(self.biker_user)
        image = pod_image()
        self.assertEqual(self.client.post(
            reverse("intracity_round_trip_pod", kwargs={"pk": order.pk, "stop_id": recipient.pk}),
            {"upload_id": "88888888-8888-4888-8888-888888888888", "image": image},
            format="multipart",
        ).status_code, 201)
        collected = self.verify(
            order, recipient, assignment, cash_amount="20.00", cash_currency="USD",
        )
        self.assertEqual(collected.status_code, 200, collected.data)
        collected_event = RoundTripCashEvent.objects.get(stop=recipient)
        self.assertEqual(collected_event.amount, Decimal("20.00"))
        order.refresh_from_db()
        self.assertEqual(order.status, "In Transit")
        self.assertEqual(order.cash_events.get(kind="collected").amount, Decimal("20.00"))
        order.invoice.is_paid = True
        order.invoice.save(update_fields=["is_paid"])
        returned = self.verify(
            order, order.stops.get(sequence=3), assignment,
            cash_amount="18.00", cash_currency="USD",
        )
        self.assertEqual(returned.status_code, 200, returned.data)
        self.assertEqual(
            RoundTripCashEvent.objects.get(order=order, kind="returned").amount,
            Decimal("18.00"),
        )
        order.refresh_from_db()
        self.assertEqual(order.status, "Completed")

    def test_assigned_driver_can_cancel_only_before_pickup(self):
        order = self.create_order()
        self.assign(order)
        detail_url = reverse("intracity_round_trip_detail", kwargs={"pk": order.pk})
        self.client.force_authenticate(self.biker_user)
        self.assertTrue(self.client.get(detail_url).data["can_cancel"])
        cancel_url = reverse("intracity_round_trip_cancel", kwargs={"pk": order.pk})
        response = self.client.post(cancel_url, {"reason": "Vehicle issue"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        order.refresh_from_db()
        self.assertEqual(order.status, "Cancelled")

        self.client.force_authenticate(self.sender_user)
        order = self.create_order()
        assignment = self.assign(order)
        pickup = order.stops.get(sequence=1)
        self.assertEqual(self.verify(order, pickup, assignment).status_code, 200)
        cancel_url = reverse("intracity_round_trip_cancel", kwargs={"pk": order.pk})
        detail_url = reverse("intracity_round_trip_detail", kwargs={"pk": order.pk})
        self.assertFalse(self.client.get(detail_url).data["can_cancel"])
        response = self.client.post(cancel_url, {}, format="json")
        self.assertEqual(response.status_code, 409, response.data)

    def test_round_trip_invoice_details_use_sender_as_payer(self):
        order = self.create_order()
        response = self.client.get(reverse("intracity_invoice_details"), {"invoice_id": order.invoice.pk})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["round_trip_id"], order.pk)
        self.assertIsNone(response.data["package_id"])
        self.assertTrue(response.data["is_payer"])
        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.get(reverse("intracity_invoice_details"), {"invoice_id": order.invoice.pk}).status_code, 403)

    @patch("apps.intracity.services.round_trip_otp.send_round_trip_sms")
    def test_stop_codes_are_created_once_at_order_creation(self, send_sms):
        with patch("apps.intracity.services.round_trip_dispatch.assign_pending_round_trips_safely"):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                order = self.create_order()
        self.assertEqual(len(callbacks), 5)  # three SMS sends, feed refresh, and dispatch
        self.assertEqual(send_sms.call_count, 3)
        self.assertEqual(send_sms.call_args_list[0].args[0], self.sender_user.username)
        self.assertEqual(send_sms.call_args_list[1].args[0], self.recipient_user.username)
        self.assertEqual(send_sms.call_args_list[2].args[0], self.sender_user.username)
        self.assign(order)
        order.refresh_from_db()
        pickup = order.stops.get(sequence=1)
        verify_url = reverse("intracity_round_trip_verify", kwargs={"pk": order.pk, "stop_id": pickup.pk})
        original_hash = pickup.otp_hash
        self.assertTrue(original_hash)
        self.assertTrue(pickup.otp_issued_at)
        self.assertEqual(order.stops.get(sequence=2).otp_hash != pickup.otp_hash, True)
        self.client.force_authenticate(self.biker_user)
        self.assertEqual(self.client.post(verify_url, {"otp": "123456"}, format="json").status_code, 200)
        pickup.refresh_from_db()
        self.assertEqual(pickup.otp_hash, original_hash)

    def test_stop_response_reveals_code_only_to_that_stops_contact(self):
        order = self.create_order()
        detail_url = reverse("intracity_round_trip_detail", kwargs={"pk": order.pk})
        sender_response = self.client.get(detail_url)
        self.assertEqual([stop["otp"] for stop in sender_response.data["stops"]],
                         ["123456", None, "345678"])
        self.client.force_authenticate(self.recipient_user)
        recipient_response = self.client.get(detail_url)
        self.assertEqual([stop["otp"] for stop in recipient_response.data["stops"]],
                         [None, "234567", None])
        self.assign(order)
        self.assertEqual(
            list(order.status_history.values_list("status", flat=True)),
            ["Pending", "Assigned"],
        )
        self.client.force_authenticate(self.biker_user)
        biker_response = self.client.get(detail_url)
        self.assertEqual([stop["otp"] for stop in biker_response.data["stops"]],
                         [None, None, None])
        self.assertEqual(
            [item["status"] for item in biker_response.data["status_history"]],
            ["Pending", "Assigned"],
        )

    def test_status_transition_records_history_and_routes_driver_alert_to_biker_app(self):
        order = self.create_order()
        order.biker = self.biker
        order.save(update_fields=["biker"])

        with patch("apps.intracity.services.round_trip_notifications._enqueue") as enqueue:
            with patch("apps.intracity.services.current_round_trip_updates._publish_current_round_trip_changed") as publish:
                with self.captureOnCommitCallbacks(execute=True):
                    transition_round_trip(
                        order=order,
                        status="Assigned",
                        event_type="round_trip.assigned",
                        notify_biker=True,
                    )

        self.assertEqual(list(order.status_history.values_list("status", flat=True)), ["Pending", "Assigned"])
        self.assertEqual(Notification.objects.filter(event_type="round_trip.assigned").count(), 3)
        biker_notification = Notification.objects.get(user=self.biker_user, event_type="round_trip.assigned")
        self.assertEqual(biker_notification.app_target, Notification.AppTarget.BIKER)
        self.assertEqual(Notification.objects.filter(
            event_type="round_trip.assigned", app_target=Notification.AppTarget.CUSTOMER,
        ).count(), 2)
        self.assertEqual(NotificationOutbox.objects.filter(
            notification__event_type="round_trip.assigned",
        ).count(), 3)
        self.assertEqual(enqueue.call_count, 3)
        publish.assert_called_once()

        self.assertIsNone(transition_round_trip(order=order, status="Assigned"))
        self.assertEqual(order.status_history.count(), 2)

    def test_round_trip_assignment_publishes_on_driver_orders_group(self):
        layer = type("Layer", (), {"group_send": AsyncMock()})()
        with patch("apps.intracity.services.round_trip_dispatch.get_channel_layer", return_value=layer):
            _publish_assignments([{
                "round_trip_id": 91,
                "slug": "rt-test",
                "biker_id": self.biker.pk,
                "active_stop_id": 7,
            }])

        sent = layer.group_send.await_args_list
        self.assertEqual([call.args[0] for call in sent], ["round_trip_91", f"biker_orders_{self.biker.pk}"])
        self.assertEqual(sent[1].args[1]["type"], "round_trip.assigned")
        self.assertEqual(sent[1].args[1]["payload"]["round_trip_id"], 91)

    def test_fixed_code_lockout_requires_staff_resume_without_reissuing(self):
        order = self.create_order()
        self.assign(order)
        pickup = order.stops.get(sequence=1)
        verify_url = reverse("intracity_round_trip_verify", kwargs={"pk": order.pk, "stop_id": pickup.pk})
        self.client.force_authenticate(self.biker_user)
        for _ in range(5):
            response = self.client.post(verify_url, {"otp": "000000"}, format="json")
            self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.status, "Exception")
        original_hash = pickup.otp_hash
        self.client.force_authenticate(self.staff)
        resolution = self.client.post(reverse("intracity_round_trip_resolve", kwargs={"pk": order.pk}), {
            "outcome": "resume", "reason": "Confirmed sender still has the original code",
        }, format="json")
        self.assertEqual(resolution.status_code, 200, resolution.data)
        pickup.refresh_from_db()
        self.assertEqual(pickup.otp_hash, original_hash)
        self.assertEqual(pickup.otp_failures, 0)
        self.client.force_authenticate(self.biker_user)
        self.assertEqual(self.client.post(verify_url, {"otp": "123456"}, format="json").status_code, 200)

    @patch("apps.intracity.views.payments_views.requests.post")
    def test_round_trip_ecocash_uses_sender_and_order_reference(self, post):
        order = self.create_order()
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"clientCorrelator": "provider-reference"}
        response = self.client.post(reverse("intracity_ecocash_payment"), {
            "invoice_id": order.invoice.pk, "phone_number": "0771234567",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn(order.slug, post.call_args.kwargs["json"]["clientCorrelator"])
        self.assertEqual(order.invoice.ecocashpayment_set.get().customer, self.sender)

    @patch("apps.intracity.views.payments_views.paynow.send_mobile")
    def test_round_trip_paynow_uses_sender_and_order_reference(self, send_mobile):
        order = self.create_order()
        send_mobile.return_value = SimpleNamespace(success=True, poll_url="https://example.com/poll")
        response = self.client.post(reverse("intracity_paynow_payment"), {
            "invoice_id": order.invoice.pk, "phone_number": "0771234567",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        attempt = PaynowPayment.objects.get(invoice=order.invoice)
        self.assertEqual(attempt.customer, self.sender)
        self.assertIn(order.slug, attempt.reference)

    @patch("apps.intracity.views.payments_views.paynow.check_transaction_status")
    def test_late_paynow_payment_after_round_trip_cancel_creates_refund_review(self, check_status):
        order = self.create_order()
        self.client.post(reverse("intracity_round_trip_cancel", kwargs={"pk": order.pk}), {}, format="json")
        Account.objects.create(name="FBC", currency="USD")
        PaynowPayment.objects.create(
            customer=self.sender, invoice=order.invoice, phone_number="263771234567",
            reference="REF-ROUND-TRIP-LATE", poll_url="https://example.com/poll",
        )
        check_status.return_value = SimpleNamespace(status="paid")
        first = self.client.get(reverse("intracity_paynow_notify"), {"invoice_id": order.invoice.pk})
        second = self.client.get(reverse("intracity_paynow_notify"), {"invoice_id": order.invoice.pk})
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(second.status_code, 200, second.data)
        self.assertTrue(RefundReview.objects.filter(invoice=order.invoice, recipient=self.sender).exists())
        self.assertEqual(IntracitySale.objects.filter(invoice=order.invoice).count(), 1)

    def test_round_trip_expiry_and_renewal_lifecycle(self):
        order = self.create_order()
        old_pickup = timezone.now() - timedelta(days=1)
        RoundTripOrder.objects.filter(pk=order.pk).update(created_at=old_pickup)
        order.refresh_from_db()
        self.assertEqual(expire_uncollected_round_trips(today=timezone.localdate()), {"expired": 1, "cancelled": 0})
        order.refresh_from_db()
        self.assertEqual(order.status, "Expired")
        self.assertEqual(order.assignments.filter(ended_at__isnull=True).count(), 0)
        expired_users = set(Notification.objects.filter(
            event_type="round_trip.expired", payload__round_trip_id=order.pk,
        ).values_list("user_id", flat=True))
        self.assertEqual(expired_users, {self.sender_user.pk, self.recipient_user.pk})
        self.assertEqual(expire_uncollected_round_trips(today=timezone.localdate()), {"expired": 0, "cancelled": 0})

        renew_url = reverse("intracity_round_trip_renew", kwargs={"pk": order.pk})
        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.post(renew_url).status_code, 403)
        self.client.force_authenticate(self.sender_user)
        with patch("apps.intracity.services.round_trip_renewal.assign_pending_round_trips_safely"):
            response = self.client.post(renew_url)
        self.assertEqual(response.status_code, 200, response.data)
        order.refresh_from_db()
        self.assertEqual(order.status, "Pending")
        self.assertTrue(order.is_renewed)
        self.assertEqual(response.data["pickup_date"], timezone.localdate())
        with patch("apps.intracity.services.round_trip_renewal.assign_pending_round_trips_safely"):
            self.assertEqual(self.client.post(renew_url).status_code, 409)

        order.invoice.is_paid = True
        order.invoice.save(update_fields=["is_paid"])
        RoundTripOrder.objects.filter(pk=order.pk).update(renewed_at=old_pickup)
        self.assertEqual(expire_uncollected_round_trips(today=timezone.localdate()), {"expired": 0, "cancelled": 1})
        order.refresh_from_db()
        self.assertEqual(order.status, "Cancelled")
        self.assertTrue(RefundReview.objects.filter(invoice=order.invoice, recipient=self.sender).exists())

    def test_missed_renewal_does_not_create_refund_for_unpaid_invoice(self):
        order = self.create_order()
        old_pickup = timezone.now() - timedelta(days=1)
        RoundTripOrder.objects.filter(pk=order.pk).update(created_at=old_pickup)
        expire_uncollected_round_trips(today=timezone.localdate())
        self.client.force_authenticate(self.sender_user)
        with patch("apps.intracity.services.round_trip_renewal.assign_pending_round_trips_safely"):
            self.assertEqual(self.client.post(reverse("intracity_round_trip_renew", kwargs={"pk": order.pk})).status_code, 200)
        RoundTripOrder.objects.filter(pk=order.pk).update(renewed_at=old_pickup)
        self.assertEqual(expire_uncollected_round_trips(today=timezone.localdate()), {"expired": 0, "cancelled": 1})
        self.assertFalse(RefundReview.objects.filter(invoice=order.invoice).exists())

    def test_round_trip_expiry_does_not_cancel_unpaid_or_in_transit_orders(self):
        order = self.create_order()
        old_pickup = timezone.now() - timedelta(days=1)
        RoundTripOrder.objects.filter(pk=order.pk).update(created_at=old_pickup, status="In Transit")
        self.assertEqual(expire_uncollected_round_trips(today=timezone.localdate()), {"expired": 0, "cancelled": 0})
        order.refresh_from_db()
        self.assertEqual(order.status, "In Transit")
        self.assertFalse(RefundReview.objects.exists())

    def test_assigned_round_trip_expiry_releases_biker_and_closes_assignment(self):
        order = self.create_order()
        assignment = RoundTripAssignment.objects.create(order=order, biker=self.biker)
        RoundTripOrder.objects.filter(pk=order.pk).update(
            created_at=timezone.now() - timedelta(days=1), status="Assigned",
            biker=self.biker, assigned_at=timezone.now() - timedelta(days=1),
        )
        self.assertEqual(expire_uncollected_round_trips(today=timezone.localdate()), {"expired": 1, "cancelled": 0})
        order.refresh_from_db()
        assignment.refresh_from_db()
        self.assertEqual(order.status, "Expired")
        self.assertIsNone(order.biker_id)
        self.assertIsNone(order.assigned_at)
        self.assertIsNotNone(assignment.ended_at)

    def test_dispatch_skips_stale_round_trip(self):
        order = self.create_order()
        RoundTripOrder.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(days=1))
        with patch("apps.intracity.services.round_trip_dispatch.is_biker_busy", return_value=False):
            result = assign_pending_round_trips()
        self.assertEqual(result["assigned_count"], 0)
        order.refresh_from_db()
        self.assertEqual(order.status, "Pending")
