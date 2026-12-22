from django.apps import AppConfig


class GuideConfig(AppConfig):
    name = "guide"

    def ready(self):
        from django.contrib.auth.signals import user_logged_in

        user_logged_in.connect(_offer_tour, dispatch_uid="guide.offer_tour")


def _offer_tour(sender, request, user, **kwargs):
    """Every sign-in offers the walkthrough once (until the person says not to)."""
    if request is not None and hasattr(request, "session"):
        request.session["tour_offer"] = True
