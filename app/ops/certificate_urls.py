"""Admin -> Certificate. Included from ops/urls.py under certificate/, in the ops namespace."""
from django.urls import path

from . import certificate_views as views

urlpatterns = [
    path("", views.page, name="certificate"),
    path("organisation/", views.organisation, name="certificate_organisation"),
    path("builtin/", views.builtin, name="certificate_builtin"),
    path("plain-http/", views.plain_http, name="certificate_plain_http"),
    path("cancel/", views.cancel, name="certificate_cancel"),
    path("seen/", views.mark_seen, name="certificate_seen"),
    path("root.crt", views.root_download, name="certificate_root"),
    path("trust/", views.trust_guide, name="certificate_trust"),
    path("it-note.txt", views.it_note, name="certificate_it_note"),
]
