from unittest.mock import patch
from datetime import time, timedelta

from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone
from decimal import Decimal
from rest_framework import status
from rest_framework.test import APITestCase

from apps.bookkeeping.models import Account, IntracitySale
from apps.intracity.models import (
    Invoice,
    Package,
    PackageStatus,
    RoundTripAssignment,
    RoundTripOrder,
    RoundTripStop,
)
from apps.users.models import Biker, City, Customer, Suburb

from .models import BikerDailySession, WeeklyDriverShift
from .services import free_drivers_and_close_packages


class TestAssignPendingPackagesEndpointTests(APITestCase):
    @patch("apps.transporters.views.assign_pending_packages")
    def test_triggers_assignment_without_authentication(self, assign_packages):
        assign_packages.return_value = {
            "message": "Pending packages assigned successfully",
            "assigned_count": 1,
            "unassigned_count": 0,
            "assigned_packages": [],
        }

        response = self.client.post(reverse("test_assign_pending_packages"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, assign_packages.return_value)
        assign_packages.assert_called_once_with()


class FreeDriversTestEndpointTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="reset-admin",
            password="Pass@123",
            is_staff=True,
        )
        self.biker_user = User.objects.create_user(username="reset-driver")
        self.biker = Biker.objects.create(user=self.biker_user)
        sender_user = User.objects.create_user(username="reset-sender")
        receiver_user = User.objects.create_user(username="reset-receiver")
        self.sender = Customer.objects.create(user=sender_user)
        self.receiver = Customer.objects.create(user=receiver_user)
        self.city = City.objects.create(name="Reset City")

    def create_assigned_package(self, current_status):
        package = Package.objects.create(
            sender=self.sender,
            receiver=self.receiver,
            city=self.city,
            biker=self.biker,
            pickup_address="Pickup",
            dropoff_address="Dropoff",
            sender_code="111111",
            receiver_code="222222",
            assigned_at=timezone.now(),
        )
        PackageStatus.objects.create(package=package, status=current_status)
        return package

    def test_requires_staff_authentication(self):
        url = reverse("test_free_drivers")

        self.assertEqual(
            self.client.post(url).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.client.force_authenticate(user=self.biker_user)
        self.assertEqual(
            self.client.post(url).status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_frees_all_bikers_and_closes_active_packages(self):
        pending = self.create_assigned_package("Pending")
        in_transit = self.create_assigned_package("In Transit")
        delivered = self.create_assigned_package("Delivered")
        self.client.force_authenticate(user=self.admin)

        response = self.client.post(reverse("test_free_drivers"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data,
            {
                "message": "Drivers freed and assigned packages closed",
                "freed_driver_assignments": 3,
                "delivered_packages": 1,
                "cancelled_packages": 1,
            },
        )
        for package in (pending, in_transit, delivered):
            package.refresh_from_db()
            self.assertIsNone(package.biker_id)
            self.assertIsNone(package.assigned_at)
        self.assertIsNotNone(in_transit.delivered_at)
        self.assertEqual(
            PackageStatus.objects.filter(package=pending)
            .order_by("-updated_at", "-pk")
            .first()
            .status,
            "Cancelled",
        )
        self.assertEqual(
            PackageStatus.objects.filter(package=in_transit)
            .order_by("-updated_at", "-pk")
            .first()
            .status,
            "Delivered",
        )
        self.assertEqual(
            PackageStatus.objects.filter(package=delivered).count(),
            1,
        )

    def test_service_is_idempotent_after_assignments_are_freed(self):
        package = self.create_assigned_package("Assigned")

        first_result = free_drivers_and_close_packages()
        second_result = free_drivers_and_close_packages()

        self.assertEqual(first_result["cancelled_packages"], 1)
        self.assertEqual(second_result["freed_driver_assignments"], 0)
        self.assertEqual(
            PackageStatus.objects.filter(package=package, status="Cancelled").count(),
            1,
        )


class BikerDailySessionEndpointTests(APITestCase):
    def setUp(self):
        WeeklyDriverShift.objects.update(start_time=time.min, end_time=time.max)
        self.user = User.objects.create_user(
            username="session-driver",
            password="Pass@123",
        )
        self.biker = Biker.objects.create(user=self.user)
        self.url = reverse("activate_deactivate")

    def test_get_requires_authentication(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_get_returns_inactive_when_driver_has_no_session_today(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"is_biker_activated": False})
        self.assertFalse(BikerDailySession.objects.filter(biker=self.biker).exists())

    def test_get_returns_current_driver_session_state(self):
        BikerDailySession.objects.create(
            biker=self.biker,
            date=timezone.localdate(),
            start_time=timezone.now(),
            is_active=True,
        )
        self.client.force_authenticate(user=self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"is_biker_activated": True})

    def test_get_returns_inactive_when_only_yesterdays_session_is_active(self):
        BikerDailySession.objects.create(
            biker=self.biker,
            date=timezone.localdate() - timedelta(days=1),
            start_time=timezone.now() - timedelta(days=1),
            is_active=True,
        )
        self.client.force_authenticate(user=self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"is_biker_activated": False})

    def test_patch_creates_driver_session_with_requested_state(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.patch(
            self.url,
            {"is_biker_activated": True},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"is_biker_activated": True})
        self.assertTrue(
            BikerDailySession.objects.get(
                biker=self.biker,
                date=timezone.localdate(),
            ).is_active
        )

    @patch("apps.intracity.services.package_assignment._publish_assignments")
    def test_activation_assigns_same_day_package_waiting_for_a_driver(
        self,
        publish_assignments,
    ):
        sender = Customer.objects.create(
            user=User.objects.create_user(username="queued-sender")
        )
        receiver = Customer.objects.create(
            user=User.objects.create_user(username="queued-receiver")
        )
        package = Package.objects.create(
            sender=sender,
            receiver=receiver,
            city=City.objects.create(name="Queued City"),
            pickup_address="Pickup",
            dropoff_address="Dropoff",
            sender_code="111111",
            receiver_code="222222",
        )
        PackageStatus.objects.create(package=package, status="Pending")
        self.client.force_authenticate(user=self.user)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                self.url,
                {"is_biker_activated": True},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"is_biker_activated": True})
        package.refresh_from_db()
        self.assertEqual(package.biker_id, self.biker.id)
        self.assertEqual(
            PackageStatus.objects.filter(package=package)
            .order_by("-updated_at", "-pk")
            .first()
            .status,
            "Assigned",
        )
        publish_assignments.assert_called_once()

    def test_patch_updates_session_idempotently(self):
        session = BikerDailySession.objects.create(
            biker=self.biker,
            date=timezone.localdate(),
            start_time=timezone.now(),
            is_active=True,
        )
        self.client.force_authenticate(user=self.user)

        for _ in range(2):
            response = self.client.patch(
                self.url,
                {"is_biker_activated": False},
                format="json",
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assertEqual(response.data, {"is_biker_activated": False})

        session.refresh_from_db()
        self.assertFalse(session.is_active)
        self.assertEqual(
            BikerDailySession.objects.filter(
                biker=self.biker,
                date=timezone.localdate(),
            ).count(),
            1,
        )

    def test_post_is_not_allowed(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            self.url,
            {"is_biker_activated": True},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)


class CurrentAssignmentEndpointTests(APITestCase):
    def setUp(self):
        self.biker_user = User.objects.create_user(
            username="current-driver",
            password="Pass@123",
        )
        self.biker = Biker.objects.create(user=self.biker_user)
        self.sender_user = User.objects.create_user(
            username="current-sender",
            first_name="Sender",
            last_name="One",
        )
        self.receiver_user = User.objects.create_user(
            username="current-receiver",
            first_name="Receiver",
            last_name="One",
        )
        self.sender = Customer.objects.create(user=self.sender_user)
        self.receiver = Customer.objects.create(user=self.receiver_user)
        self.city = City.objects.create(name="Current City")
        self.package = Package.objects.create(
            sender=self.sender,
            receiver=self.receiver,
            city=self.city,
            biker=self.biker,
            pickup_address="Pickup Street",
            dropoff_address="Dropoff Street",
            sender_code="111111",
            receiver_code="222222",
            assigned_at=timezone.now(),
        )
        PackageStatus.objects.create(package=self.package, status="Assigned")
        self.url = reverse("current_assignment")

    def test_get_requires_authentication(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_get_returns_current_active_assignment_for_authenticated_biker(self):
        self.client.force_authenticate(user=self.biker_user)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(response.data["assignment"])
        self.assertEqual(response.data["assignment"]["package_id"], self.package.id)
        self.assertEqual(response.data["assignment"]["biker_id"], self.biker.id)
        self.assertEqual(response.data["assignment"]["sender_name"], "Sender One")
        self.assertEqual(response.data["assignment"]["receiver_name"], "Receiver One")
        self.assertEqual(
            response.data["assignment"]["package_dropoff_address"], "Dropoff Street"
        )

    def test_get_returns_no_assignment_when_biker_has_no_active_package(self):
        PackageStatus.objects.create(package=self.package, status="Delivered")
        self.package.biker = None
        self.package.assigned_at = None
        self.package.save(update_fields=["biker", "assigned_at"])
        self.client.force_authenticate(user=self.biker_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["assignment"])

    def test_get_uses_creation_day_even_if_assigned_at_is_previous_day(self):
        self.package.assigned_at = timezone.now() - timedelta(days=1)
        self.package.save(update_fields=["assigned_at"])
        self.client.force_authenticate(user=self.biker_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["assignment"]["package_id"], self.package.pk)

    def test_get_excludes_previous_day_package_assigned_today(self):
        Package.objects.filter(pk=self.package.pk).update(
            added_at=timezone.now() - timedelta(days=1)
        )
        self.client.force_authenticate(user=self.biker_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["assignment"])


class ConfirmCashReceivedEndpointTests(APITestCase):
    def setUp(self):
        self.biker_user = User.objects.create_user(username="cash-driver")
        self.other_biker_user = User.objects.create_user(username="other-cash-driver")
        self.biker = Biker.objects.create(user=self.biker_user)
        Account.objects.create(name="Cash account", owner=self.biker_user)
        sender_user = User.objects.create_user(username="cash-sender")
        receiver_user = User.objects.create_user(username="cash-receiver")
        self.sender = Customer.objects.create(user=sender_user)
        self.receiver = Customer.objects.create(user=receiver_user)
        self.city = City.objects.create(name="Cash City")
        self.package = Package.objects.create(
            sender=self.sender,
            receiver=self.receiver,
            city=self.city,
            biker=self.biker,
            pickup_address="Pickup",
            dropoff_address="Dropoff",
            sender_code="111111",
            receiver_code="222222",
        )
        PackageStatus.objects.create(package=self.package, status="Pending")
        self.invoice = Invoice.objects.create(
            package=self.package,
            amount=Decimal("18.75"),
            payment_method="Cash",
            is_pay_forward=False,
        )
        self.url = reverse("confirm_cash_received")
        self.client.force_authenticate(user=self.biker_user)

    def test_driver_confirmation_marks_cash_invoice_paid_and_records_invoice_amount(self):
        response = self.client.post(self.url, {"package_id": self.package.id}, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["amount"], Decimal("18.75"))
        self.invoice.refresh_from_db()
        self.assertTrue(self.invoice.is_paid)
        self.assertEqual(self.invoice.payment_method, "Cash")
        sale = IntracitySale.objects.get(invoice=self.invoice)
        self.assertEqual(sale.amount, 18.75)
        self.assertEqual(sale.account.owner, self.biker_user)

    def test_driver_confirmation_accepts_assigned_package(self):
        PackageStatus.objects.create(package=self.package, status="Assigned")

        response = self.client.post(self.url, {"package_id": self.package.id}, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.invoice.refresh_from_db()
        self.assertTrue(self.invoice.is_paid)

    def test_confirmation_is_idempotent_and_does_not_duplicate_sales(self):
        first = self.client.post(self.url, {"package_id": self.package.id}, format="json")
        PackageStatus.objects.create(package=self.package, status="In Transit")
        second = self.client.post(self.url, {"package_id": self.package.id}, format="json")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(IntracitySale.objects.filter(invoice=self.invoice).count(), 1)
        self.assertEqual(first.data["sale_id"], second.data["sale_id"])

    def test_only_assigned_driver_can_confirm_cash(self):
        self.client.force_authenticate(user=self.other_biker_user)

        response = self.client.post(self.url, {"package_id": self.package.id}, format="json")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self.invoice.is_paid)
        self.assertFalse(IntracitySale.objects.filter(invoice=self.invoice).exists())

    def test_pay_forward_cash_can_only_be_confirmed_in_transit(self):
        self.invoice.is_pay_forward = True
        self.invoice.save(update_fields=["is_pay_forward"])

        pending_response = self.client.post(
            self.url, {"package_id": self.package.id}, format="json"
        )
        PackageStatus.objects.create(package=self.package, status="In Transit")
        in_transit_response = self.client.post(
            self.url, {"package_id": self.package.id}, format="json"
        )

        self.assertEqual(pending_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(in_transit_response.status_code, status.HTTP_200_OK)

    def _create_round_trip(self, active_stop_kind="sender_pickup"):
        area = Suburb.objects.create(
            city=self.city, name=f"Round trip area {active_stop_kind}",
            x_coord=0, y_coord=0,
        )
        order = RoundTripOrder.objects.create(
            sender=self.sender,
            recipient=self.receiver,
            city=self.city,
            biker=self.biker,
            status="Assigned",
            cash_amount=Decimal("5.00"),
            cash_currency="USD",
        )
        RoundTripAssignment.objects.create(order=order, biker=self.biker)
        Invoice.objects.create(
            round_trip=order,
            amount=Decimal("18.75"),
            payment_method="Cash",
            is_pay_forward=False,
        )
        kinds = ["sender_pickup", "recipient", "sender_return"]
        for sequence, kind in enumerate(kinds, 1):
            RoundTripStop.objects.create(
                order=order,
                sequence=sequence,
                kind=kind,
                area=area,
                address="Stop address",
                contact=self.sender if kind != "recipient" else self.receiver,
                completed_at=(timezone.now() if kind != active_stop_kind else None),
            )
        return order

    def test_round_trip_cash_receipt_marks_invoice_paid_and_records_sale(self):
        order = self._create_round_trip()

        response = self.client.post(
            self.url, {"round_trip_id": order.id}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data["round_trip_id"], order.id)
        self.assertNotIn("package_id", response.data)
        invoice = Invoice.objects.get(round_trip=order)
        self.assertTrue(invoice.is_paid)
        self.assertEqual(invoice.payment_method, "Cash")
        sale = IntracitySale.objects.get(invoice=invoice)
        self.assertEqual(sale.amount, 18.75)
        self.assertEqual(sale.account.owner, self.biker_user)

    def test_round_trip_cash_receipt_is_idempotent(self):
        order = self._create_round_trip()
        first = self.client.post(
            self.url, {"round_trip_id": order.id}, format="json"
        )
        second = self.client.post(
            self.url, {"round_trip_id": order.id}, format="json"
        )

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data["sale_id"], second.data["sale_id"])
        self.assertEqual(
            IntracitySale.objects.filter(invoice__round_trip=order).count(), 1
        )

    def test_round_trip_cash_receipt_is_allowed_at_sender_return(self):
        order = self._create_round_trip(active_stop_kind="sender_return")

        response = self.client.post(
            self.url, {"round_trip_id": order.id}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(Invoice.objects.get(round_trip=order).is_paid)

    def test_only_assigned_round_trip_driver_can_confirm_cash(self):
        order = self._create_round_trip()
        self.client.force_authenticate(user=self.other_biker_user)

        response = self.client.post(
            self.url, {"round_trip_id": order.id}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Invoice.objects.get(round_trip=order).is_paid)

    def test_round_trip_cash_receipt_is_limited_to_pickup_or_return(self):
        order = self._create_round_trip(active_stop_kind="recipient")

        response = self.client.post(
            self.url, {"round_trip_id": order.id}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Invoice.objects.get(round_trip=order).is_paid)
        self.assertFalse(
            IntracitySale.objects.filter(invoice__round_trip=order).exists()
        )

    def test_cash_receipt_request_requires_exactly_one_order_id(self):
        no_id = self.client.post(self.url, {}, format="json")
        multiple_ids = self.client.post(
            self.url,
            {"package_id": self.package.id, "round_trip_id": 999},
            format="json",
        )

        self.assertEqual(no_id.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(multiple_ids.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pickup_requires_explicit_cash_confirmation(self):
        pickup_url = reverse("pickup_package")
        PackageStatus.objects.create(package=self.package, status="Assigned")

        unpaid_response = self.client.post(
            pickup_url,
            {"package_id": self.package.id, "sender_code": "111111"},
            format="json",
        )
        confirmation_response = self.client.post(
            self.url, {"package_id": self.package.id}, format="json"
        )
        paid_response = self.client.post(
            pickup_url,
            {"package_id": self.package.id, "sender_code": "111111"},
            format="json",
        )

        self.assertEqual(unpaid_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(confirmation_response.status_code, status.HTTP_200_OK)
        self.assertEqual(paid_response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            PackageStatus.objects.filter(package=self.package, status="In Transit").count(),
            1,
        )


class CurrentPackageLifecycleUpdateTests(APITestCase):
    def setUp(self):
        self.biker_user = User.objects.create_user(username="updates-driver")
        self.biker = Biker.objects.create(user=self.biker_user)
        self.sender = Customer.objects.create(
            user=User.objects.create_user(username="updates-sender")
        )
        self.receiver = Customer.objects.create(
            user=User.objects.create_user(username="updates-receiver")
        )
        self.package = Package.objects.create(
            sender=self.sender,
            receiver=self.receiver,
            city=City.objects.create(name="Lifecycle City"),
            biker=self.biker,
            pickup_address="Pickup",
            dropoff_address="Dropoff",
            sender_code="111111",
            receiver_code="222222",
        )
        self.invoice = Invoice.objects.create(
            package=self.package,
            amount=Decimal("10.00"),
            payment_method="Cash",
            is_paid=True,
        )
        self.client.force_authenticate(user=self.biker_user)

    @patch("apps.transporters.handover_service.notify_current_packages_changed")
    def test_pickup_notifies_current_packages(self, notify):
        PackageStatus.objects.create(package=self.package, status="Assigned")

        response = self.client.post(
            reverse("pickup_package"),
            {"package_id": self.package.id, "sender_code": "111111"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        notify.assert_called_once_with(package=self.package, reason="picked_up")

    @patch("apps.transporters.handover_service.notify_current_packages_changed")
    @patch("apps.transporters.handover_service.assign_pending_packages_safely")
    def test_delivery_notifies_current_packages(self, assign_packages, notify):
        assign_packages.return_value = {
            "message": "No pending packages available for assignment",
            "assigned_count": 0,
            "unassigned_count": 0,
            "assigned_packages": [],
        }
        PackageStatus.objects.create(package=self.package, status="In Transit")

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("dropoff_package"),
                {"package_id": self.package.id, "receiver_code": "222222"},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        notify.assert_called_once_with(package=self.package, reason="delivered")

    @patch("apps.transporters.views.notify_current_packages_changed")
    def test_cancellation_notifies_current_packages(self, notify):
        PackageStatus.objects.create(package=self.package, status="Pending")

        response = self.client.post(
            reverse("cancel_package"),
            {"package_id": self.package.id, "reason": "Unable to collect"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        notify.assert_called_once_with(package=self.package, reason="cancelled")


class BikerSalesAndOrdersEndpointTests(APITestCase):
    def setUp(self):
        self.biker_user = User.objects.create_user(
            username="sales-driver",
            password="Pass@123",
        )
        self.biker = Biker.objects.create(user=self.biker_user)
        self.account = Account.objects.create(
            name="Sales driver cash",
            owner=self.biker_user,
            currency="USD",
        )
        sender_user = User.objects.create_user(
            username="sales-sender",
            first_name="Tariro",
            last_name="Moyo",
        )
        receiver_user = User.objects.create_user(
            username="sales-receiver",
            first_name="Nyasha",
            last_name="Kamba",
        )
        self.sender = Customer.objects.create(user=sender_user)
        self.receiver = Customer.objects.create(user=receiver_user)
        self.city = City.objects.create(name="Harare")
        self.pickup_area = Suburb.objects.create(
            city=self.city,
            name="Avondale",
            x_pos=Decimal("1.000"),
            y_pos=Decimal("1.000"),
        )
        self.dropoff_area = Suburb.objects.create(
            city=self.city,
            name="Borrowdale",
            x_pos=Decimal("2.000"),
            y_pos=Decimal("2.000"),
        )
        self.client.force_authenticate(user=self.biker_user)

    def create_order(
        self,
        amount,
        payment_method="Cash",
        delivered=False,
        package_status=None,
    ):
        package = Package.objects.create(
            sender=self.sender,
            receiver=self.receiver,
            city=self.city,
            biker=self.biker,
            pickup_area=self.pickup_area,
            pickup_address="1 Pickup Road",
            dropoff_area=self.dropoff_area,
            dropoff_address="2 Dropoff Road",
            sender_code="111111",
            receiver_code="222222",
            delivered_at=timezone.now() if delivered else None,
        )
        PackageStatus.objects.create(
            package=package,
            status=package_status or ("Delivered" if delivered else "In Transit"),
        )
        invoice = Invoice.objects.create(
            package=package,
            amount=amount,
            payment_method=payment_method,
            is_paid=delivered,
        )
        return package, invoice

    def test_order_summary_includes_slug_and_first_collection_time(self):
        package, _ = self.create_order(
            Decimal("12.50"),
            package_status="Pending",
        )
        first_collection = PackageStatus.objects.create(
            package=package,
            status="In Transit",
        )
        second_collection = PackageStatus.objects.create(
            package=package,
            status="In Transit",
        )
        first_collected_at = timezone.now() - timedelta(hours=2)
        second_collected_at = timezone.now() - timedelta(hours=1)
        PackageStatus.objects.filter(pk=first_collection.pk).update(
            updated_at=first_collected_at
        )
        PackageStatus.objects.filter(pk=second_collection.pk).update(
            updated_at=second_collected_at
        )

        response = self.client.get(reverse("get_orders"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        order = response.data["orders"][0]
        self.assertEqual(order["slug"], package.slug)
        self.assertEqual(order["collected_from"], "Tariro Moyo")
        self.assertEqual(order["delivered_to"], "Nyasha Kamba")
        self.assertEqual(order["collected_at"], first_collected_at)

    def test_order_summary_returns_null_when_package_was_not_collected(self):
        self.create_order(Decimal("10.00"), package_status="Assigned")

        response = self.client.get(reverse("get_orders"))

        self.assertIsNone(response.data["orders"][0]["collected_at"])

    def test_order_summary_returns_latest_orders_first(self):
        older_package, _ = self.create_order(Decimal("10.00"))
        newer_package, _ = self.create_order(Decimal("20.00"))
        now = timezone.now()
        Package.objects.filter(pk=older_package.pk).update(
            added_at=now - timedelta(hours=1)
        )
        Package.objects.filter(pk=newer_package.pk).update(added_at=now)

        response = self.client.get(reverse("get_orders"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [order["package_id"] for order in response.data["orders"]],
            [newer_package.id, older_package.id],
        )

    def test_order_summary_normalizes_payment_methods(self):
        payment_methods = [
            ("Cash", "cash"),
            ("Ecocash", "card"),
            ("PaynowEcocash", "card"),
            (None, "card"),
            ("BankTransfer", "card"),
        ]
        expected_by_package_id = {}
        for index, (stored_method, expected_method) in enumerate(payment_methods):
            package, _ = self.create_order(
                Decimal("10.00") + index,
                payment_method=stored_method,
            )
            expected_by_package_id[package.id] = expected_method

        response = self.client.get(reverse("get_orders"))

        actual_by_package_id = {
            order["package_id"]: order["payment_method"]
            for order in response.data["orders"]
        }
        self.assertEqual(actual_by_package_id, expected_by_package_id)

    def test_order_summary_normalizes_all_driver_statuses(self):
        status_values = {
            "Pending": "pending",
            "Assigned": "assigned",
            "In Transit": "in_transit",
            "Delivered": "delivered",
            "Cancelled": "cancelled",
        }
        expected_by_package_id = {}
        for index, (stored_status, expected_status) in enumerate(status_values.items()):
            package, _ = self.create_order(
                Decimal("20.00") + index,
                package_status=stored_status,
            )
            expected_by_package_id[package.id] = expected_status

        response = self.client.get(reverse("get_orders"))

        actual_by_package_id = {
            order["package_id"]: order["latest_status"]
            for order in response.data["orders"]
        }
        self.assertEqual(actual_by_package_id, expected_by_package_id)

    def test_daily_sales_returns_recorded_cash_collections(self):
        _, cash_invoice = self.create_order(Decimal("12.50"))
        self.create_order(Decimal("30.00"), payment_method="PaynowEcocash")
        IntracitySale.objects.create(
            account=self.account,
            invoice=cash_invoice,
            amount=12.50,
        )

        response = self.client.get(reverse("get_sales"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["total_sales"], Decimal("12.50"))
        self.assertEqual(len(response.data["sales"]), 1)
        self.assertEqual(response.data["sales"][0]["payment_method"], "Cash")
        self.assertEqual(
            response.data["sales"][0]["collected_at"], timezone.localdate()
        )

    def test_order_cash_collected_uses_sale_records_not_delivery_state(self):
        _, collected_invoice = self.create_order(Decimal("12.50"))
        self.create_order(Decimal("20.00"), delivered=True)
        IntracitySale.objects.create(
            account=self.account,
            invoice=collected_invoice,
            amount=12.50,
        )

        response = self.client.get(reverse("get_orders"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["total_orders"], 2)
        self.assertEqual(response.data["cash_collected"], Decimal("12.50"))
        cash_by_amount = {
            order["amount"]: order["cash_collected"]
            for order in response.data["orders"]
        }
        self.assertEqual(cash_by_amount[Decimal("12.50")], Decimal("12.50"))
        self.assertEqual(cash_by_amount[Decimal("20.00")], Decimal("0.00"))

    def test_endpoints_default_to_today_and_accept_an_inclusive_date_range(self):
        _, today_invoice = self.create_order(Decimal("10.00"))
        IntracitySale.objects.create(
            account=self.account,
            invoice=today_invoice,
            amount=10.00,
        )
        historical_package, historical_invoice = self.create_order(Decimal("25.00"))
        historical_sale = IntracitySale.objects.create(
            account=self.account,
            invoice=historical_invoice,
            amount=25.00,
        )
        historical_date = timezone.localdate() - timedelta(days=7)
        Package.objects.filter(pk=historical_package.pk).update(
            added_at=timezone.now() - timedelta(days=7)
        )
        IntracitySale.objects.filter(pk=historical_sale.pk).update(
            added_at=historical_date
        )

        default_sales = self.client.get(reverse("get_sales"))
        default_orders = self.client.get(reverse("get_orders"))

        self.assertEqual(default_sales.data["total_sales"], Decimal("10.00"))
        self.assertEqual(default_orders.data["total_orders"], 1)
        self.assertEqual(default_orders.data["cash_collected"], Decimal("10.00"))

        params = {
            "start_date": historical_date.isoformat(),
            "end_date": historical_date.isoformat(),
        }
        ranged_sales = self.client.get(reverse("get_sales"), params)
        ranged_orders = self.client.get(reverse("get_orders"), params)

        self.assertEqual(ranged_sales.status_code, status.HTTP_200_OK)
        self.assertEqual(ranged_sales.data["total_sales"], Decimal("25.00"))
        self.assertEqual(ranged_orders.status_code, status.HTTP_200_OK)
        self.assertEqual(ranged_orders.data["total_orders"], 1)
        self.assertEqual(ranged_orders.data["cash_collected"], Decimal("25.00"))

    def test_endpoints_reject_invalid_or_reversed_date_ranges(self):
        for endpoint_name in ("get_sales", "get_orders"):
            with self.subTest(endpoint=endpoint_name, case="invalid"):
                response = self.client.get(
                    reverse(endpoint_name),
                    {"start_date": "not-a-date"},
                )
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

            with self.subTest(endpoint=endpoint_name, case="reversed"):
                response = self.client.get(
                    reverse(endpoint_name),
                    {"start_date": "2026-08-10", "end_date": "2026-08-01"},
                )
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class TransporterPackageDetailEndpointTests(APITestCase):
    def setUp(self):
        self.biker_user = User.objects.create_user(username="detail-driver")
        self.other_biker_user = User.objects.create_user(username="other-driver")
        self.biker = Biker.objects.create(user=self.biker_user)
        self.other_biker = Biker.objects.create(user=self.other_biker_user)
        sender_user = User.objects.create_user(
            username="detail-sender", first_name="Tariro", last_name="Moyo"
        )
        receiver_user = User.objects.create_user(
            username="detail-receiver", first_name="Nyasha", last_name="Kamba"
        )
        self.sender = Customer.objects.create(user=sender_user)
        self.receiver = Customer.objects.create(user=receiver_user)
        self.city = City.objects.create(name="Detail City")
        self.package = Package.objects.create(
            sender=self.sender,
            receiver=self.receiver,
            city=self.city,
            biker=self.biker,
            pickup_address="1 Pickup Road",
            dropoff_address="2 Dropoff Road",
            comments="Ring the bell",
            sender_code="111111",
            receiver_code="222222",
            assigned_at=timezone.now(),
        )
        PackageStatus.objects.create(package=self.package, status="Assigned")
        self.collected_status = PackageStatus.objects.create(
            package=self.package, status="In Transit", comments="Collected"
        )
        self.invoice = Invoice.objects.create(
            package=self.package,
            amount=Decimal("12.50"),
            payment_method="Cash",
            is_paid=True,
            paid_at=timezone.now(),
        )
        self.url = reverse("transporter_package_detail")

    def test_returns_full_detail_for_the_authenticated_bikers_package(self):
        self.client.force_authenticate(user=self.biker_user)

        response = self.client.get(self.url, {"id": self.package.id})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["package_id"], self.package.id)
        self.assertEqual(response.data["sender_name"], "Tariro Moyo")
        self.assertEqual(response.data["receiver_name"], "Nyasha Kamba")
        self.assertEqual(response.data["current_status"], "in_transit")
        self.assertEqual(response.data["invoice_amount"], Decimal("12.50"))
        self.assertEqual(response.data["collected_at"], self.collected_status.updated_at)
        self.assertEqual(
            [item["status"] for item in response.data["status_history"]],
            ["in_transit", "assigned"],
        )
        self.assertNotIn("sender_code", response.data)
        self.assertNotIn("receiver_code", response.data)

    def test_rejects_missing_or_unassigned_package_ids(self):
        self.client.force_authenticate(user=self.biker_user)

        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_400_BAD_REQUEST)

        self.package.biker = self.other_biker
        self.package.save(update_fields=["biker"])
        response = self.client.get(self.url, {"id": self.package.id})

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_cancelled_package_detail_includes_cancellation_reason(self):
        PackageStatus.objects.create(
            package=self.package,
            status="Cancelled",
            comments="Customer cancelled the order",
        )
        self.client.force_authenticate(user=self.biker_user)

        response = self.client.get(self.url, {"id": self.package.id})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["current_status"], "cancelled")
        self.assertEqual(
            response.data["cancellation_reason"],
            "Customer cancelled the order",
        )
