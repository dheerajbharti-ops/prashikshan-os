from django.apps import AppConfig


class CapacityConfig(AppConfig):
    name = "capacity"

    def ready(self):
        from config.home import register_home_section

        from . import home, signals  # noqa: F401  (signals: dated history of qualified domains)

        register_home_section("batches.decisions", ["instructor", "super_admin"], home.decisions, order=12)
        register_home_section("capacity.today", ["instructor", "super_admin"], home.today, order=14)
        register_home_section("capacity.attention", ["instructor", "super_admin"], home.attention, order=15)
        register_home_section("capacity.my_week", ["instructor"], home.my_week, order=30)
        register_home_section("batches.student", ["student"], home.student, order=10)
