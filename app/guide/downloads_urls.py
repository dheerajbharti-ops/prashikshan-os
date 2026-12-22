"""Routes under /downloads/ (namespace `downloads`): the offline client kit."""
from django.urls import path

from . import downloads as views

app_name = "downloads"
urlpatterns = [
    path("", views.index, name="index"),
    path("files/<str:name>", views.download, name="file"),
    path("edge-update.xml", views.edge_update, name="edge_update"),
    path("it-pack/<str:name>", views.it_file, name="it_file"),
]
