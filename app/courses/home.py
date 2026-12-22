"""Home section for students: what is on this week in their batch."""
import datetime

from django.template.loader import render_to_string
from django.utils import timezone


def student_week(request):
    from .services import timetable
    from .views import _student_batches, default_batch, student_awaiting

    today = timezone.localdate()
    batch = default_batch(list(_student_batches(request.user)), today)
    if batch is None:
        waiting = student_awaiting(request.user).first()
        if waiting is None:
            return ""
        return render_to_string("courses/_home_week.html", {"waiting": waiting}, request)
    tt = timetable(batch)
    monday = today - datetime.timedelta(days=today.weekday())
    week = [d for d in tt.days if monday <= d.date < monday + datetime.timedelta(days=7)]
    upcoming = [d for d in tt.days if d.date >= today][:5] if not week else week
    return render_to_string("courses/_home_week.html", {"batch": batch, "days": upcoming, "today": today,
                                                        "this_week": bool(week)}, request)
