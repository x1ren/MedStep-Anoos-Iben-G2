"""MedStep URL configuration."""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.generic import TemplateView

from . import views

urlpatterns = [
    path('', TemplateView.as_view(template_name='home.html'), name='home'),
    path('accounts/', include('accounts.urls')),
    path('dashboard/', include('dashboard.urls')),
    path('simulator/', include('simulator.urls')),
    path('admin/', admin.site.urls),
]

# Serve user-uploaded media (profile photos) through an authenticated,
# path-traversal-safe view so photos still load when DEBUG=False (PD2 ISS-03).
media_prefix = settings.MEDIA_URL.lstrip('/')
urlpatterns += [
    re_path(rf'^{media_prefix}(?P<path>.+)$', views.serve_media, name='serve_media'),
]
