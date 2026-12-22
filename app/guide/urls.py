from django.urls import path

from . import about, views

app_name = "guide"
urlpatterns = [
    path("", views.index, name="index"),
    path("licence/", about.licence, name="licence"),
    path("about/", about.about, name="about"),
    path("tour/ack/", views.tour_ack, name="tour_ack"),
    path("edit/", views.edit, name="edit"),
    path("edit/new/", views.edit_topic, name="edit_new"),
    path("edit/standard/", views.seed, name="seed"),
    path("edit/<int:pk>/", views.edit_topic, name="edit_topic"),
    path("edit/<int:pk>/delete/", views.edit_delete, name="edit_delete"),
    path("<slug:slug>/", views.topic, name="topic"),
]
