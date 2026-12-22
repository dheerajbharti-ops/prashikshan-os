"""The licence page (formerly About): product, version, release date, licence, developer credit,
authorised use, how to find the latest version, and third-party notices. Open without signing in:
it holds no private data. Everything on it comes from code, the VERSION, BUILD_STAMP, LICENSE and
NOTICE files and requirements.txt, plus the organisation name from Identity settings: no setting,
data pack or terminology can change the credit, the version or the licence."""
from django.contrib.auth.decorators import login_not_required
from django.shortcuts import redirect, render

from config import version


@login_not_required
def licence(request):
    admin = request.user.is_authenticated and request.user.is_super_admin
    return render(request, "about.html", {
        "layout": "base.html" if request.user.is_authenticated else "bare.html",
        "build": version.build_info(),
        "notice": version.notice_text(),
        "licence_text": version.licence_text(),
        "licence_url": version.LICENCE_URL,
        "installed_on": version.installed_on(),
        "third_party": version.third_party(),
        "project_url": version.project_url(),
        "is_super_admin": admin,
        "last_update": version.last_update() if admin else None,
    })


@login_not_required
def about(request):
    """The old About address keeps working."""
    return redirect("guide:licence", permanent=True)
