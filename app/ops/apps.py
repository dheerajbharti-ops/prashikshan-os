from django.apps import AppConfig


class OpsConfig(AppConfig):
    name = "ops"

    def ready(self):
        from config.home import register_home_section

        from .home import next_steps, password_requests, setup_strip

        register_home_section("ops.setup", ["super_admin"], setup_strip, order=1)
        register_home_section("ops.next_steps", ["super_admin"], next_steps, order=2)
        register_home_section("ops.password_requests", ["super_admin"], password_requests, order=3)
