from django.apps import AppConfig


class CoursesConfig(AppConfig):
    name = "courses"

    def ready(self):
        from config.home import register_home_section

        from .home import student_week

        register_home_section("courses.student_week", ["student"], student_week, order=20)
