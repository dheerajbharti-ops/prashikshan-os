from django.urls import path

from . import catalogue_views, plan_views, views

app_name = "courses"
urlpatterns = [
    path("", views.index, name="index"),
    path("pathway/", views.pathway, name="pathway"),
    path("frameworks/", views.frameworks, name="frameworks"),
    path("timetable/", views.timetable, name="timetable"),
    path("catalogue/", catalogue_views.index, name="catalogue"),
    path("catalogue/link/", catalogue_views.relink, name="catalogue_link"),
    path("catalogue/mapping.csv", catalogue_views.mapping_sheet, name="catalogue_mapping"),
    path("catalogue/topics.csv", catalogue_views.topic_list, name="catalogue_topics"),
    path("catalogue/topic/new/", catalogue_views.topic_new, name="catalogue_topic_new"),
    path("catalogue/topic/<int:pk>/edit/", catalogue_views.topic_edit, name="catalogue_topic_edit"),
    path("catalogue/topic/<int:pk>/delete/", catalogue_views.topic_delete, name="catalogue_topic_delete"),
    path("catalogue/group/new/", catalogue_views.group_new, name="catalogue_group_new"),
    path("catalogue/group/<int:pk>/edit/", catalogue_views.group_edit, name="catalogue_group_edit"),
    path("catalogue/group/<int:pk>/delete/", catalogue_views.group_delete, name="catalogue_group_delete"),
    path("new/", views.course_new, name="course_new"),
    path("plan-changes/start/<str:code>/", plan_views.start, name="plan_start"),
    path("plan-changes/<int:pk>/<slug:action>/", plan_views.step, name="plan_step"),
    path("week/<int:week_id>/edit/", views.week_edit, name="week_edit"),
    path("week/<int:week_id>/add-topic/", views.row_new, name="row_new"),
    path("topic/<int:row_id>/edit/", views.row_edit, name="row_edit"),
    path("topic/<int:row_id>/delete/", views.row_delete, name="row_delete"),
    path("<str:code>/", views.course_detail, name="detail"),
    path("<str:code>/edit/", views.course_edit, name="course_edit"),
    path("<str:code>/compare/", views.course_compare, name="compare"),
    path("<str:code>/domains/", views.course_domains, name="domains"),
    path("<str:code>/versions/new/", views.version_new, name="version_new"),
    path("<str:code>/versions/<str:label>/make-current/", views.version_make_current, name="version_make_current"),
    path("<str:code>/versions/<str:label>/add-week/", views.week_new, name="week_new"),
]
