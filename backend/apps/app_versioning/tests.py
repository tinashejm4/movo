from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import AppRelease, AppVersionPolicy, AppVersionPolicyChange


class AppVersioningApiTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="version-admin", email="version-admin@example.com", password="pass"
        )
        self.client.force_authenticate(self.admin)
        self.release_url = reverse("admin_app_release_list_create")
        self.policy_url = reverse("admin_app_version_policy_list")
        self.check_url = reverse("app_version_check")

    def create_release(self, build, *, version=None, status_value=AppRelease.Status.PUBLISHED, **kwargs):
        return AppRelease.objects.create(
            app=AppRelease.App.CUSTOMER,
            platform=AppRelease.Platform.ANDROID,
            version=version or f"1.0.{build}",
            build_number=build,
            status=status_value,
            store_url="https://play.google.com/store/apps/details?id=zw.co.movo.customer",
            **kwargs,
        )

    def configure_policy(self):
        releases = [self.create_release(build) for build in (15, 17, 18)]
        response = self.client.put(self.policy_url, {
            "app": AppRelease.App.CUSTOMER,
            "platform": AppRelease.Platform.ANDROID,
            "minimum_supported_release": str(releases[0].id),
            "recommended_release": str(releases[1].id),
            "latest_release": str(releases[2].id),
            "update_message": "Update MOVO for the latest improvements.",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        return response.data

    def test_public_check_returns_each_policy_outcome(self):
        self.configure_policy()
        cases = ((14, "required_update"), (16, "optional_update"), (17, "supported"), (20, "supported"))
        for build, expected in cases:
            with self.subTest(build=build):
                response = self.client.get(self.check_url, {
                    "app": "customer", "platform": "android", "build": build,
                })
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data["status"], expected)
                self.assertEqual(response.data["latest_build"], 18)
                self.assertEqual(response.data["latest_version"], "1.0.18")
                self.assertTrue(response.data["store_url"])

    def test_public_check_validates_query_and_reports_missing_policy(self):
        invalid = self.client.get(self.check_url, {"app": "customer", "platform": "android", "build": 0})
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)

        missing = self.client.get(self.check_url, {"app": "driver", "platform": "ios", "build": 1})
        self.assertEqual(missing.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(missing.data["code"], "VERSION_POLICY_NOT_CONFIGURED")

    def test_policy_rejects_cross_scope_unpublished_and_misordered_releases(self):
        self.create_release(15)
        other_scope = AppRelease.objects.create(
            app=AppRelease.App.DRIVER,
            platform=AppRelease.Platform.ANDROID,
            version="1.0.16",
            build_number=16,
            status=AppRelease.Status.PUBLISHED,
        )
        response = self.client.put(self.policy_url, {
            "app": "customer", "platform": "android",
            "minimum_supported_release": str(other_scope.id),
            "recommended_release": str(other_scope.id),
            "latest_release": str(other_scope.id),
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(AppVersionPolicy.objects.exists())

        low = AppRelease.objects.get(build_number=15)
        unpublished = self.create_release(17, status_value=AppRelease.Status.DRAFT)
        response = self.client.put(self.policy_url, {
            "app": "customer", "platform": "android",
            "minimum_supported_release": str(low.id),
            "recommended_release": str(unpublished.id),
            "latest_release": str(low.id),
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        middle = self.create_release(16)
        response = self.client.put(self.policy_url, {
            "app": "customer", "platform": "android",
            "minimum_supported_release": str(low.id),
            "recommended_release": str(middle.id),
            "latest_release": str(low.id),
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_release_registration_status_and_policy_audit(self):
        response = self.client.post(self.release_url, {
            "app": "customer", "platform": "android", "version": "1.2.0",
            "build_number": 22, "status": AppRelease.Status.PUBLISHED,
            "store_url": "https://example.com/store", "release_notes": "Release notes",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        release_id = response.data["id"]
        self.assertEqual(response.data["status"], AppRelease.Status.DRAFT)

        status_response = self.client.patch(reverse("admin_app_release_status", args=[release_id]), {
            "status": AppRelease.Status.PUBLISHED,
        }, format="json")
        self.assertEqual(status_response.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(status_response.data["published_at"])

        policy = self.configure_policy()
        self.assertEqual(AppVersionPolicyChange.objects.count(), 1)
        history = self.client.get(reverse("admin_app_version_policy_history", args=[policy["id"]]))
        self.assertEqual(history.status_code, status.HTTP_200_OK)
        self.assertIsNone(history.data[0]["previous_values"])
        self.assertEqual(history.data[0]["changed_by"], self.admin.id)

    def test_policy_release_cannot_be_withdrawn_and_management_requires_staff(self):
        self.configure_policy()
        latest = AppRelease.objects.get(build_number=18)
        response = self.client.patch(reverse("admin_app_release_status", args=[latest.id]), {
            "status": AppRelease.Status.WITHDRAWN,
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

        regular_user = User.objects.create_user(username="ordinary", password="pass")
        self.client.force_authenticate(regular_user)
        self.assertEqual(self.client.get(self.release_url).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get(self.policy_url).status_code, status.HTTP_403_FORBIDDEN)

