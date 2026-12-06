from django.urls import path

from .views import (
    AnnouncementFeedView,
    AnnouncementReadView,
    AnnouncementUnreadCountView,
    DeviceTokenView,
)

urlpatterns = [
    path("devices/", DeviceTokenView.as_view(), name="notification_devices"),
    path("announcements/", AnnouncementFeedView.as_view(), name="announcement_feed"),
    path("announcements/unread-count/", AnnouncementUnreadCountView.as_view(), name="announcement_unread_count"),
    path("announcements/<int:announcement_id>/read/", AnnouncementReadView.as_view(), name="announcement_read"),
]
