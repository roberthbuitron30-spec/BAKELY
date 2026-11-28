from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "BAKELY · Maestros del ERP UPEC"
admin.site.site_title = "BAKELY"

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("api/", include("core.api_urls")),
    path("", include("core.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
