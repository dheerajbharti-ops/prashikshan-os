from django.urls import path

from . import views

app_name = "planner"
urlpatterns = [
    path("", views.index, name="index"),
    path("month/", views.month, name="month"),
    path("overview/", views.overview, name="overview"),
    path("print/", views.agenda_print, name="print"),
    path("activity/new/", views.activity_new, name="activity_new"),
    path("activity/<int:pk>/", views.activity_detail, name="activity"),
    path("activity/<int:pk>/edit/", views.activity_edit, name="activity_edit"),
    path("activity/<int:pk>/delete/", views.activity_delete, name="activity_delete"),
    path("activity/<int:pk>/print/", views.activity_print, name="activity_print"),
    path("activity/<int:pk>/checklist/add/", views.checklist_add, name="checklist_add"),
    path("activity/<int:pk>/checklist/template/", views.checklist_template, name="checklist_template"),
    path("checklist/<int:pk>/toggle/", views.checklist_toggle, name="checklist_toggle"),
    path("checklist/<int:pk>/edit/", views.checklist_edit, name="checklist_edit"),
    path("checklist/<int:pk>/delete/", views.checklist_delete, name="checklist_delete"),
]
