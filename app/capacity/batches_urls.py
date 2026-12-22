"""Routes under /batches/ (namespace `batches`). Batches belong to the capacity app."""
from django.urls import path

from . import batch_views as views

app_name = "batches"
urlpatterns = [
    path("", views.batches_index, name="index"),
    path("new/", views.batch_new, name="new"),
    path("<str:code>/", views.batch_detail, name="detail"),
    path("<str:code>/edit/", views.batch_edit, name="edit"),
    path("<str:code>/move/", views.batch_move, name="move"),
    path("<str:code>/students/add/", views.student_add, name="student_add"),
    path("<str:code>/students/<int:pk>/status/", views.student_status, name="student_status"),
    path("<str:code>/course-leads/add/", views.course_lead_add, name="course_lead_add"),
    path("<str:code>/course-leads/<int:pk>/remove/", views.course_lead_remove, name="course_lead_remove"),
    path("<str:code>/onboarding/", views.onboarding, name="onboarding"),
    path("<str:code>/onboarding/<str:kind>.csv", views.onboarding_export, name="onboarding_export"),
    path("<str:code>/onboarding/set-up/", views.onboarding_sync, name="onboarding_sync"),
    path("<str:code>/onboarding/lab/", views.onboarding_lab, name="onboarding_lab"),
    path("<str:code>/students/<int:pk>/lab/", views.student_lab_name, name="student_lab_name"),
]
