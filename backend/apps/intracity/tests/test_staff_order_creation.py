from decimal import Decimal
from datetime import time
from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from django.utils import timezone

from apps.users.models import Biker, Branch, City, Customer, Staff, Suburb
from apps.transporters.models import BikerDailySession, WeeklyDriverShift

from ..models import (
    Invoice, Package, PackageAssignment, PackageStatus, Price,
    RoundTripAssignment, RoundTripOrder,
)


class StaffOrderCreationTests(APITestCase):
    def setUp(self):
        self.city = City.objects.create(name="Harare")
        Suburb.objects.create(
            city=self.city, name="CBD", x_coord=0.01, y_coord=0.01, is_active=True
        )
        self.pickup = Suburb.objects.create(
            city=self.city, name="North", x_coord=0, y_coord=0, is_active=True
        )
        self.dropoff = Suburb.objects.create(
            city=self.city, name="South", x_coord=0.02, y_coord=0.02, is_active=True
        )
        Price.objects.create(city=self.city, base_price="5.00", rate_per_km="1.00")
        self.sender_user = User.objects.create_user(
            username="771110001", password="pass", first_name="Sender"
        )
        self.sender = Customer.objects.create(user=self.sender_user)
        self.recipient_user = User.objects.create_user(
            username="771110002", password="pass", first_name="Recipient"
        )
        self.recipient = Customer.objects.create(user=self.recipient_user)

        biker_user = User.objects.create_user(username="driver", password="pass")
        self.biker = Biker.objects.create(user=biker_user)
        today = timezone.localdate()
        WeeklyDriverShift.objects.update_or_create(
            weekday=today.weekday(),
            defaults={"is_open": True, "start_time": time(0, 0), "end_time": time(23, 59, 59)},
        )
        BikerDailySession.objects.create(
            biker=self.biker, date=today, start_time=timezone.now(), is_active=True
        )
        branch = Branch.objects.create(name="Harare branch", address="CBD")
        staff_user = User.objects.create_user(username="staff", password="pass")
        self.staff = Staff.objects.create(
            user=staff_user, branch=branch, position="Dispatcher"
        )
        self.staff_user = staff_user
        self.customer_user = self.sender_user

    def package_payload(self):
        return {
            "sender": {"name": "Sender", "phone": "0771110001"},
            "recipient": {"name": "Recipient", "phone": "0771110002"},
            "pickup_area_id": self.pickup.pk,
            "pickup_location": "1 North Road",
            "dropoff_area_id": self.dropoff.pk,
            "dropoff_location": "2 South Road",
            "amount": "10.00",
        }

    def round_trip_payload(self):
        return {
            "sender": {"name": "Off-app Sender", "phone": "0771110003"},
            "pickup": {"area_id": self.pickup.pk, "address": "1 North Road"},
            "stops": [{
                "area_id": self.dropoff.pk,
                "address": "2 South Road",
                "contact": {"name": "Recipient", "phone": "0771110002"},
            }],
            "parcels": [{"description": "Documents"}],
            "collection": {"amount": "25.00", "currency": "USD"},
            "return_to_sender": True,
        }

    @patch("apps.intracity.services.create_package.send_package_booking_sms")
    @patch("apps.intracity.services.create_package.assign_pending_packages_safely")
    def test_driver_can_create_package_for_customer_with_unpaid_invoice(
        self, assign_packages, send_sms
    ):
        self.client.force_authenticate(self.biker.user)
        with patch("apps.intracity.services.package_assignment.queue_package_assignment_notifications") as assignment_notice:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("intracity_staff_package_create"),
                    self.package_payload(),
                    format="json",
                )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        package = Package.objects.get(pk=response.data["package_id"])
        invoice = Invoice.objects.get(package=package)
        self.assertEqual(package.sender, self.sender)
        self.assertEqual(package.receiver, self.recipient)
        self.assertEqual(package.created_by, self.biker.user)
        self.assertEqual(package.biker, self.biker)
        self.assertIsNotNone(package.assigned_at)
        self.assertEqual(PackageAssignment.objects.filter(package=package, biker=self.biker).count(), 1)
        self.assertEqual(
            list(PackageStatus.objects.filter(package=package).values_list("status", flat=True)),
            ["Pending", "Assigned"],
        )
        self.assertTrue(package.is_sender_initiated)
        self.assertEqual(invoice.amount, Decimal("10.00"))
        self.assertFalse(invoice.is_paid)
        self.assertIsNone(invoice.paid_at)
        self.assertTrue(send_sms.called)
        assignment_notice.assert_called_once_with(package=package, biker=self.biker)
        self.assertTrue(assign_packages.called)

        self.client.force_authenticate(self.staff_user)
        with self.captureOnCommitCallbacks(execute=True):
            staff_response = self.client.post(
                reverse("intracity_staff_package_create"),
                self.package_payload(),
                format="json",
            )
        self.assertEqual(staff_response.status_code, status.HTTP_201_CREATED)
        staff_package = Package.objects.get(pk=staff_response.data["package_id"])
        self.assertEqual(staff_package.created_by, self.staff_user)
        self.assertIsNone(staff_package.biker)
        self.assertEqual(staff_package.status_set.last().status, "Pending")

    @patch("apps.intracity.services.create_package.send_package_booking_sms")
    @patch("apps.intracity.services.create_package.assign_pending_packages_safely")
    def test_staff_package_accepts_null_addresses_and_stores_empty_strings(
        self, _assign_packages, _send_sms
    ):
        self.client.force_authenticate(self.staff_user)
        payload = self.package_payload()
        payload["pickup_location"] = None
        payload["dropoff_location"] = None
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("intracity_staff_package_create"), payload, format="json"
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        package = Package.objects.get(pk=response.data["package_id"])
        self.assertEqual(package.pickup_address, "")
        self.assertEqual(package.dropoff_address, "")

    @patch("apps.intracity.services.round_trip_otp.send_round_trip_sms")
    @patch("apps.intracity.services.round_trip_dispatch.assign_pending_round_trips_safely")
    def test_staff_can_create_round_trip_and_provision_sender(
        self, assign_round_trips, send_sms
    ):
        self.client.force_authenticate(self.staff_user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("intracity_staff_round_trip_create"),
                self.round_trip_payload(),
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        order = RoundTripOrder.objects.get(pk=response.data["round_trip_id"])
        invoice = Invoice.objects.get(round_trip=order)
        self.assertEqual(order.created_by, self.staff_user)
        self.assertIsNone(order.biker)
        self.assertEqual(order.status, "Pending")
        self.assertEqual(order.sender.user.username, "771110003")
        self.assertEqual(order.recipient, self.recipient)
        self.assertFalse(invoice.is_paid)
        self.assertIsNone(invoice.paid_at)
        self.assertTrue(send_sms.called)
        self.assertTrue(assign_round_trips.called)

        self.client.force_authenticate(self.biker.user)
        with patch("apps.intracity.services.round_trip_status.notify_round_trip") as assignment_notice:
            with self.captureOnCommitCallbacks(execute=True):
                driver_response = self.client.post(
                    reverse("intracity_staff_round_trip_create"),
                    self.round_trip_payload(),
                    format="json",
                )
        self.assertEqual(driver_response.status_code, status.HTTP_201_CREATED)
        driver_order = RoundTripOrder.objects.get(pk=driver_response.data["round_trip_id"])
        self.assertEqual(driver_order.created_by, self.biker.user)
        self.assertEqual(driver_order.biker, self.biker)
        self.assertEqual(driver_order.status, "Assigned")
        self.assertEqual(
            RoundTripAssignment.objects.filter(order=driver_order, biker=self.biker).count(), 1
        )
        self.assertEqual(
            list(driver_order.status_history.values_list("status", flat=True)),
            ["Pending", "Assigned"],
        )
        self.assertEqual(assignment_notice.call_args.kwargs["event_type"], "round_trip.assigned")

    @patch("apps.intracity.services.round_trip_otp.send_round_trip_sms")
    @patch("apps.intracity.services.round_trip_dispatch.assign_pending_round_trips_safely")
    def test_staff_round_trip_accepts_null_addresses_and_stores_empty_strings(
        self, _assign_round_trips, _send_sms
    ):
        self.client.force_authenticate(self.staff_user)
        payload = self.round_trip_payload()
        payload["sender"].pop("name")
        payload["pickup"]["address"] = None
        payload["stops"][0]["address"] = None
        payload["stops"][0]["contact"].pop("name")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("intracity_staff_round_trip_create"), payload, format="json"
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        order = RoundTripOrder.objects.get(pk=response.data["round_trip_id"])
        self.assertEqual(list(order.stops.order_by("sequence").values_list("address", flat=True)), ["", "", ""])


    @patch("apps.intracity.services.create_package.send_package_booking_sms")
    @patch("apps.intracity.services.create_package.assign_pending_packages_safely")
    @patch("apps.intracity.services.round_trip_dispatch.assign_pending_round_trips_safely")
    def test_unavailable_driver_gets_conflict_without_provisioning_or_orders(
        self, _dispatch_round_trips, _dispatch_packages, _sms
    ):
        BikerDailySession.objects.filter(biker=self.biker).update(is_active=False)
        package_payload = self.package_payload()
        package_payload["sender"] = {"name": "New Sender", "phone": "0771110004"}
        round_trip_payload = self.round_trip_payload()
        round_trip_payload["sender"] = {"name": "Another Sender", "phone": "0771110005"}

        self.client.force_authenticate(self.biker.user)
        for endpoint, payload in (
            ("intracity_staff_package_create", package_payload),
            ("intracity_staff_round_trip_create", round_trip_payload),
        ):
            response = self.client.post(reverse(endpoint), payload, format="json")
            self.assertEqual(response.status_code, status.HTTP_409_CONFLICT, response.data)
            self.assertIn("Ask staff", response.data["error"])

        self.assertEqual(Package.objects.count(), 0)
        self.assertEqual(RoundTripOrder.objects.count(), 0)
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertFalse(User.objects.filter(username__in=["771110004", "771110005"]).exists())

    def test_customer_and_anonymous_users_cannot_create_staff_orders(self):
        for endpoint, payload in (
            ("intracity_staff_package_create", self.package_payload()),
            ("intracity_staff_round_trip_create", self.round_trip_payload()),
        ):
            self.client.force_authenticate(self.customer_user)
            response = self.client.post(reverse(endpoint), payload, format="json")
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
            self.client.force_authenticate(None)
            response = self.client.post(reverse(endpoint), payload, format="json")
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

        self.assertEqual(Package.objects.count(), 0)
        self.assertEqual(RoundTripOrder.objects.count(), 0)

    @patch("apps.intracity.services.create_package.send_package_booking_sms")
    @patch("apps.intracity.services.create_package.assign_pending_packages_safely")
    def test_invalid_package_area_leaves_no_order_or_invoice(self, _assign, _sms):
        self.client.force_authenticate(self.biker.user)
        payload = self.package_payload()
        payload["dropoff_area_id"] = 999999
        response = self.client.post(
            reverse("intracity_staff_package_create"), payload, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(Package.objects.count(), 0)
        self.assertEqual(Invoice.objects.count(), 0)

    def test_invalid_round_trip_area_leaves_no_order_or_invoice(self):
        self.client.force_authenticate(self.biker.user)
        payload = self.round_trip_payload()
        payload["stops"][0]["area_id"] = 999999
        response = self.client.post(
            reverse("intracity_staff_round_trip_create"), payload, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(RoundTripOrder.objects.count(), 0)
        self.assertEqual(Invoice.objects.count(), 0)

