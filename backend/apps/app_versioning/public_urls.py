from django.urls import path

from .views import AppVersionCheckView

urlpatterns = [path("check/", AppVersionCheckView.as_view(), name="app_version_check")]
