"""The generated stylesheet that carries the site's accent."""
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse
from django.views.decorators.http import require_GET

from .appearance import stylesheet, stylesheet_version
from .models import SiteSettings


@login_not_required
@require_GET
def appearance_css(request):
    """Plain CSS, no markup and nothing personal, so the sign-in page can use it too. Pages ask
    for it as /appearance.css?v=<version>; that address changes whenever the settings do, so
    it can be cached for a long time. Any other address is answered fresh every time."""
    site = SiteSettings.get()
    version = stylesheet_version(site)
    etag = f'"{version}"'
    if request.headers.get("If-None-Match") == etag:
        response = HttpResponse(status=304)
    else:
        response = HttpResponse(stylesheet(site), content_type="text/css; charset=utf-8")
    response["ETag"] = etag
    response["X-Content-Type-Options"] = "nosniff"
    if request.GET.get("v") == version:
        response["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response["Cache-Control"] = "no-cache"
    return response
