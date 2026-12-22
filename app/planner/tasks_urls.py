"""Routes under /tasks/ (namespace `tasks`). Tasks belong to the planner app."""
from django.urls import path

from . import task_views as views

app_name = "tasks"
urlpatterns = [
    path("", views.index, name="index"),
    path("new/", views.task_new, name="new"),
    path("projects/", views.projects, name="projects"),
    path("projects/new/", views.project_form, name="project_new"),
    path("projects/<int:pk>/", views.project_detail, name="project"),
    path("projects/<int:pk>/edit/", views.project_form, name="project_edit"),
    path("approvals/", views.approvals, name="approvals"),
    path("approvals/<int:pk>/decide/", views.transfer_decide, name="transfer_decide"),
    path("stale/", views.stale, name="stale"),
    path("stale/<int:pk>/reassign/", views.stale_reassign, name="stale_reassign"),
    path("subtask/<int:pk>/toggle/", views.subtask_toggle, name="subtask_toggle"),
    path("milestone/<int:pk>/toggle/", views.milestone_toggle, name="milestone_toggle"),
    path("<str:code>/", views.task_detail, name="detail"),
    path("<str:code>/edit/", views.task_edit, name="edit"),
    path("<str:code>/delete/", views.task_delete, name="delete"),
    path("<str:code>/status/", views.task_status, name="status"),
    path("<str:code>/update/", views.task_update, name="update"),
    path("<str:code>/subtask/", views.subtask_add, name="subtask_add"),
    path("<str:code>/milestone/", views.milestone_add, name="milestone_add"),
    path("<str:code>/qualify/", views.mark_qualified, name="mark_qualified"),
]
