from django.urls import path

from . import views

app_name = "capacity"
urlpatterns = [
    path("", views.index, name="index"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("development/", views.development, name="development"),
    path("development/export/", views.development_export, name="development_export"),
    path("development/<int:user_id>/", views.development_person, name="development_person"),
    path("brief/", views.person_brief, name="person_brief"),
    path("assignments/", views.assignments, name="assignments"),
    path("assignments/<str:code>/", views.matrix, name="matrix"),
    path("assignments/<str:code>/row/<int:row_id>/", views.assign_row, name="assign_row"),
    path("assignments/<str:code>/save/", views.assign_all, name="assign_all"),
    path("load/", views.load_board, name="load"),
    path("load/<int:user_id>/", views.load_person, name="load_person"),
    path("coverage/", views.coverage, name="coverage"),
    path("leave/", views.leave_list, name="leave"),
    path("leave/new/", views.leave_new, name="leave_new"),
    path("leave/<int:pk>/", views.leave_edit, name="leave_edit"),
    path("leave/<int:pk>/delete/", views.leave_delete, name="leave_delete"),
    path("instructors/", views.instructor_list, name="instructors"),
    path("instructors/<int:user_id>/", views.instructor_edit, name="instructor_edit"),
]
