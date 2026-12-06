from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.notifications.models import Announcement, AnnouncementRead, DeviceToken, NotificationOutbox
from apps.notifications.services import publish_announcement
from apps.notifications.tasks import deliver_notification_outbox
from apps.app_versioning.models import AppRelease


class AnnouncementApiTests(APITestCase):
    def setUp(self):
        self.staff = User.objects.create_superuser(username="announcement-admin", email="admin@example.com", password="pass")
        self.customer = User.objects.create_user(username="announcement-customer")
        self.driver = User.objects.create_user(username="announcement-driver")
        self.staff_url = reverse("admin_announcements")
        self.feed_url = reverse("announcement_feed")

    def test_staff_can_draft_and_publish_but_customer_cannot_manage(self):
        self.client.force_authenticate(self.staff)
        response = self.client.post(self.staff_url, {
            "title": "A service update", "message": "The app has new features.",
            "audience": "customer", "platform": "android",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        announcement_id = response.data["id"]
        self.assertEqual(response.data["status"], Announcement.Status.DRAFT)
        published = self.client.post(reverse("admin_announcement_publish", args=[announcement_id]), {}, format="json")
        self.assertEqual(published.status_code, status.HTTP_200_OK)
        self.assertEqual(published.data["status"], Announcement.Status.PUBLISHED)
        announcement = Announcement.objects.get(pk=announcement_id)
        self.assertEqual(announcement.publisher, self.staff)
        self.assertIsNotNone(announcement.published_at)

        self.client.force_authenticate(self.customer)
        denied = self.client.post(self.staff_url, {
            "title": "No", "message": "No", "audience": "customer", "platform": "",
        }, format="json")
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_feed_filters_audience_and_tracks_each_users_read_receipt(self):
        customer_only = Announcement.objects.create(title="Customer", message="C", audience="customer", status="published")
        Announcement.objects.create(title="Driver", message="D", audience="driver", status="published")
        shared = Announcement.objects.create(title="Shared", message="Both", audience="both", status="published")

        self.client.force_authenticate(self.customer)
        response = self.client.get(self.feed_url, {"app": "customer", "platform": "android"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual({row["id"] for row in response.data["results"]}, {customer_only.pk, shared.pk})
        self.assertEqual(response.data["unread_count"], 2)
        read = self.client.post(f"{reverse('announcement_read', args=[customer_only.pk])}?app=customer&platform=android", {}, format="json")
        self.assertEqual(read.status_code, status.HTTP_200_OK)
        self.assertEqual(AnnouncementRead.objects.filter(announcement=customer_only, user=self.customer).count(), 1)
        self.assertEqual(AnnouncementRead.objects.filter(announcement=customer_only, user=self.driver).count(), 0)
        unread = self.client.get(f"{reverse('announcement_unread_count')}?app=customer&platform=android")
        self.assertEqual(unread.data["unread_count"], 1)

        self.client.force_authenticate(self.driver)
        driver_feed = self.client.get(self.feed_url, {"app": "driver", "platform": "ios"})
        self.assertEqual({row["id"] for row in driver_feed.data["results"]}, {shared.pk, Announcement.objects.get(title="Driver").pk})

    def test_publish_is_idempotent_and_push_uses_matching_platform_tokens(self):
        DeviceToken.objects.create(user=self.customer, token="customer-android", app="customer", platform="android")
        DeviceToken.objects.create(user=self.customer, token="customer-ios", app="customer", platform="ios")
        DeviceToken.objects.create(user=self.customer, token="driver-android", app="biker", platform="android")
        announcement = Announcement.objects.create(title="Update", message="Read more", audience="customer", platform="android")
        publish_announcement(announcement, publisher=self.staff)
        publish_announcement(announcement, publisher=self.staff)
        self.assertEqual(NotificationOutbox.objects.filter(idempotency_key__startswith=f"announcement.published:{announcement.pk}:").count(), 1)

        outbox = NotificationOutbox.objects.get()
        with patch("apps.notifications.tasks._firebase_app"), patch("apps.notifications.tasks.messaging.send_each_for_multicast") as send:
            send.return_value.responses = [type("Response", (), {"success": True, "exception": None})()]
            deliver_notification_outbox.run(outbox.pk)
        self.assertEqual(send.call_args.args[0].tokens, ["customer-android"])

        driver_announcement = Announcement.objects.create(title="Driver alert", message="Shift tools updated", audience="driver")
        publish_announcement(driver_announcement, publisher=self.staff)
        driver_outbox = NotificationOutbox.objects.get(notification__payload__announcement_id=str(driver_announcement.pk))
        with patch("apps.notifications.tasks._firebase_app"), patch("apps.notifications.tasks.messaging.send_each_for_multicast") as send:
            send.return_value.responses = [type("Response", (), {"success": True, "exception": None})()]
            deliver_notification_outbox.run(driver_outbox.pk)
        self.assertEqual(send.call_args.args[0].tokens, ["driver-android"])

    def test_published_release_notes_create_one_linked_announcement(self):
        self.client.force_authenticate(self.staff)
        release = AppRelease.objects.create(
            app="customer", platform="android", version="2.1.0", build_number=21,
            release_notes="Added saved addresses and faster checkout.",
        )
        url = reverse("admin_app_release_status", args=[release.pk])
        response = self.client.patch(url, {"status": "published"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        announcement = Announcement.objects.get(release=release)
        self.assertEqual(announcement.status, Announcement.Status.PUBLISHED)
        self.assertEqual(announcement.audience, Announcement.Audience.CUSTOMER)
        self.assertEqual(announcement.platform, "android")
        self.assertEqual(announcement.message, release.release_notes)

        self.client.patch(url, {"status": "published"}, format="json")
        self.assertEqual(Announcement.objects.filter(release=release).count(), 1)

        no_notes = AppRelease.objects.create(
            app="customer", platform="ios", version="2.1.0", build_number=22,
        )
        self.client.patch(reverse("admin_app_release_status", args=[no_notes.pk]), {"status": "published"}, format="json")
        self.assertFalse(Announcement.objects.filter(release=no_notes).exists())
