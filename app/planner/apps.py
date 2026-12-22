from django.apps import AppConfig


class PlannerConfig(AppConfig):
    name = "planner"

    def ready(self):
        from config.home import register_home_section

        from . import home

        register_home_section("tasks.due_soon", ["instructor"], home.tasks_due_soon, order=20)
        register_home_section("tasks.approvals", ["instructor"], home.needs_approval, order=25)
        register_home_section("tasks.stale", ["instructor"], home.stale_queue, order=27)
        register_home_section("planner.today", ["instructor"], home.today_and_tomorrow, order=30)
