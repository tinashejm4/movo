from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.users.models import Biker, Branch, City, Customer, Staff, Suburb

from ..models import Invoice, Package, Price, RoundTripOrder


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
        self.assertTrue(package.is_sender_initiated)
        self.assertEqual(invoice.amount, Decimal("10.00"))
        self.assertFalse(invoice.is_paid)
        self.assertIsNone(invoice.paid_at)
        self.assertTrue(send_sms.called)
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
        self.assertEqual(order.sender.user.username, "771110003")
        self.assertEqual(order.recipient, self.recipient)
        self.assertFalse(invoice.is_paid)
        self.assertIsNone(invoice.paid_at)
        self.assertTrue(send_sms.called)
        self.assertTrue(assign_round_trips.called)

        self.client.force_authenticate(self.biker.user)
        with self.captureOnCommitCallbacks(execute=True):
            driver_response = self.client.post(
                reverse("intracity_staff_round_trip_create"),
                self.round_trip_payload(),
                format="json",
            )
        self.assertEqual(driver_response.status_code, status.HTTP_201_CREATED)
        driver_order = RoundTripOrder.objects.get(pk=driver_response.data["round_trip_id"])
        self.assertEqual(driver_order.created_by, self.biker.user)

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

