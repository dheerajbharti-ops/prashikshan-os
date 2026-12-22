"""Spread a week's topics over its working days, in place.

    manage.py spread_topic_days --dry-run                # list what would change, change nothing
    manage.py spread_topic_days                          # apply (one transaction, audited)
    manage.py spread_topic_days --course CODE [--dry-run]

For a week whose topics all sit on day 1 (two or more rows on day 1, none on day 2), the day-1
rows are given days by filling each working day's periods in turn, in their order (the site's
week pattern and closed-day rules). Rows on other days keep them. Rows are updated where they
stand: ids, catalogue links, framework links and teaching assignments stay. Rows moved off day 1
get the line "Day spread automatically" in their detail. A second run changes nothing.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.audit import audit
from courses.models import Course
from courses.spread import apply_moves, plan_course
from org.models import SiteSettings


class Command(BaseCommand):
    help = "Spread topics that all sit on day 1 of their week over the week's working days (in place)."

    def add_arguments(self, parser):
        parser.add_argument("--course", help="Only this course (its code).")
        parser.add_argument("--dry-run", action="store_true", help="Show what would change; change nothing.")

    def handle(self, *args, **options):
        courses = Course.objects.order_by("code")
        if options.get("course"):
            courses = courses.filter(code=options["course"])
            if not courses.exists():
                raise CommandError(f"No course with the code {options['course']}.")
        site = SiteSettings.get()
        dry = options["dry_run"]
        total = 0
        with transaction.atomic():
            for course in courses:
                moves, problems = plan_course(course, site)
                for text in problems:
                    self.stdout.write(f"Skipped: {text}")
                if not moves:
                    continue
                by_version = {}
                for m in moves:
                    by_version.setdefault(m.row.week.version, []).append(m)
                for version, items in by_version.items():
                    weeks = sorted({m.row.week.number for m in items})
                    self.stdout.write(f"{course.code} {version.label}: {len(items)} row(s) in week(s) "
                                      f"{', '.join(map(str, weeks))}")
                    for m in items:
                        self.stdout.write(f"  row {m.row.pk}: week {m.row.week.number} day {m.row.day} "
                                          f"order {m.row.order} -> day {m.day} order {m.order}")
                total += len(moves)
                if dry:
                    continue
                before = {str(m.row.pk): m.before for m in moves}
                after = {str(m.row.pk): m.after for m in moves}
                apply_moves(moves)
                for version, items in by_version.items():
                    audit(None, "topic_days.spread", version,
                          before={k: v for k, v in before.items() if int(k) in {m.row.pk for m in items}},
                          after={k: v for k, v in after.items() if int(k) in {m.row.pk for m in items}},
                          summary=f"{course.code} {version.label}: days given to {len(items)} topic(s)")
        if dry:
            self.stdout.write(f"Dry run: {total} row(s) would change. Nothing was changed.")
        else:
            self.stdout.write(self.style.SUCCESS(f"{total} row(s) given days. Ids, links and assignments kept."))
