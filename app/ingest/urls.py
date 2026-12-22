from django.urls import path

from . import views

app_name = "ingest"
urlpatterns = [
    path("", views.index, name="index"),
    path("pack/", views.pack_page, name="pack"),
    path("pack/export/", views.pack_export, name="pack_export"),
    path("job/<int:job_id>/", views.job_detail, name="job"),
    path("job/<int:job_id>/apply/", views.job_apply, name="job_apply"),
    path("job/<int:job_id>/discard/", views.job_discard, name="job_discard"),
    path("job/<int:job_id>/problems.csv", views.job_errors, name="job_errors"),
    path("<slug:kind>/", views.kind_page, name="kind"),
    path("<slug:kind>/<slug:which>.csv", views.download, name="download"),
]
