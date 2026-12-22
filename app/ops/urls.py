from django.urls import path

from . import views, views_supervisors

app_name = "ops"
urlpatterns = [
    path("", views.index, name="index"),
    path("setup/", views.setup, name="setup"),
    path("setup/close/", views.setup_dismiss, name="setup_dismiss"),
    path("setup/<int:n>/", views.setup, name="setup_step"),
    path("settings/", views.settings_page, name="settings"),
    path("settings/holiday/<int:pk>/delete/", views.holiday_delete, name="holiday_delete"),
    path("settings/<slug:section>/", views.settings_page, name="settings_section"),
    path("users/", views.users, name="users"),
    path("users/new/", views.user_new, name="user_new"),
    path("users/<int:pk>/", views.user_edit, name="user"),
    path("users/slips/", views.slips, name="slips"),
    path("users/<int:pk>/reset-password/", views.user_reset_password, name="user_reset_password"),
    path("users/<int:pk>/unlock/", views.user_unlock, name="user_unlock"),
    path("users/requests/<int:pk>/dismiss/", views.password_request_dismiss, name="password_request_dismiss"),
    path("supervisors/", views_supervisors.page, name="supervisors"),
    path("supervisors/add/", views_supervisors.add, name="supervisor_add"),
    path("supervisors/<int:pk>/remove/", views_supervisors.remove, name="supervisor_remove"),
    path("supervisors/<int:pk>/approves/", views_supervisors.approves, name="supervisor_approves"),
    path("groups/", views.groups, name="groups"),
    path("groups/<int:pk>/delete/", views.group_delete, name="group_delete"),
    path("audit/", views.audit_list, name="audit"),
    path("audit/export.csv", views.audit_export, name="audit_export"),
    path("audit/<int:pk>/", views.audit_detail, name="audit_detail"),
    path("health/", views.health, name="health"),
    path("backup/", views.backup_page, name="backup"),
    path("backup/<int:pk>/download/", views.backup_download, name="backup_download"),
    path("backup/<int:pk>/restore/", views.backup_restore, name="backup_restore"),
    path("directory/", ("directory.urls", None, None)),  # directory sign-on wizard, in the ops namespace
    path("certificate/", ("ops.certificate_urls", None, None)),  # Admin -> Certificate, in the ops namespace
    path("updates/", ("ops.urls_updates", None, None)),  # = include("ops.urls_updates"), in the ops namespace
]
