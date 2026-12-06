"""
URL configuration for Movo project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static
from django.urls import path, include
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularSwaggerView,
    SpectacularRedocView,
)


from django.http import JsonResponse
def health(request):
    return JsonResponse({"status": "ok"})

def get_server_version(request):
    # You can replace this with your actual server version retrieval logic
    server_version = "1.0.38"  # Example version
    date = "24-09-2026"  # Example date
    change_log = [
        "Added version endpoint to retrieve server version and date.",
        "Added change log to server version response."
    ]
    return JsonResponse({"server_version": server_version, "date": date, "change_log": change_log})

app_urlpatterns = [
    path("api/notifications/", include("apps.notifications.urls")),
    path("api/users/", include("apps.users.urls")),
    path("api/intracity/", include("apps.intracity.urls")),
    path("api/transporters/", include("apps.transporters.urls")),
    path("api/bookkeeping/", include("apps.bookkeeping.urls")),
    path("api/adminportal/", include("apps.adminportal.urls")),
    path("api/app-version/", include("apps.app_versioning.public_urls")),
    path("api/health/", include("apps.health.urls")),
    path("api/vehicles/", include("apps.vehicles.urls")),
]

app_urlpatterns += [path("api/health/", health), path("api/server-version/", get_server_version)]


third_party_urlpatterns = [
    # ? Swagger and Redoc API documentation
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="swagger-ui",
    ),
    path(
        "api/schema/swagger-ui/",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="schema-swagger-ui",
    ),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include(third_party_urlpatterns)),
    path("", include(app_urlpatterns)),
]

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
