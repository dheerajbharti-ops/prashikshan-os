"""Included under the admin console's namespace: ops:directory, ops:directory_step, ops:directory_sync."""
from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="directory"),
    path("<int:n>/", views.step, name="directory_step"),
    path("sync/", views.sync, name="directory_sync"),
]
