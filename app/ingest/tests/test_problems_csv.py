"""The "rows with problems" download cannot start a spreadsheet formula."""
import csv
import io

from django.test import TestCase
from django.urls import reverse

from accounts.testing import make_user
from ingest.models import ImportJob


class ProblemsCsvTests(TestCase):
    def test_formula_cells_are_neutralised(self):
        admin = make_user("root.admin", tier="super_admin")
        self.client.force_login(admin)
        payload = '=HYPERLINK("file://///host/share","open")'
        job = ImportJob.objects.create(kind="students", filename="students.csv", uploaded_by=admin, result={
            "raw": {"2": {"username": payload, "display_name": "@SUM(1)", "batch_code": "B1"}},
            "parse_errors": [{"line": 2, "column": "batch", "found": "", "expected": "a batch code"}]})
        response = self.client.get(reverse("ingest:job_errors", args=[job.pk]))
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        cells = rows[1]
        self.assertIn("'" + payload, cells)
        self.assertIn("'@SUM(1)", cells)
        self.assertIn("B1", cells)
        self.assertFalse(any(c[:1] in "=+-@" for c in cells if c))
