"""Admin -> Updates. Included from ops/urls.py under updates/, in the ops namespace."""
from django.urls import path

from . import views_updates as views

urlpatterns = [
    path("", views.page, name="updates"),
    path("upload/", views.upload, name="updates_upload"),
    path("check/", views.check, name="updates_check"),
    path("apply/", views.apply, name="updates_apply"),
    path("rollback/", views.rollback, name="updates_rollback"),
    path("cancel/", views.cancel, name="updates_cancel"),
    path("remove/", views.remove, name="updates_remove"),
    path("archive/<str:name>/", views.download, name="updates_download"),
    path("system-report.json", views.report, name="updates_report"),
]
