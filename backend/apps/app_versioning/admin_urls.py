from django.urls import path

from .views import (
    AppReleaseListCreateView,
    AppReleaseStatusView,
    AppVersionPolicyHistoryView,
    AppVersionPolicyListView,
)

urlpatterns = [
    path("app-releases/", AppReleaseListCreateView.as_view(), name="admin_app_release_list_create"),
    path("app-releases/<uuid:release_id>/status/", AppReleaseStatusView.as_view(), name="admin_app_release_status"),
    path("app-version-policies/", AppVersionPolicyListView.as_view(), name="admin_app_version_policy_list"),
    path("app-version-policies/<uuid:policy_id>/history/", AppVersionPolicyHistoryView.as_view(), name="admin_app_version_policy_history"),
]
