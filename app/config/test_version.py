"""config/version.py: where the version, build date and edition come from."""
import datetime
import os
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase

from config import version


class VersionTests(SimpleTestCase):
    def test_version_file_is_the_single_source(self):
        root = Path(version.APP_DIR).parent
        self.assertEqual((root / "VERSION").read_text().strip(), "1.0.0")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APP_VERSION", None)
            self.assertEqual(version.read_version(), "1.0.0")
        self.assertEqual(settings.APP_VERSION, version.read_version())

    def test_environment_and_stamp_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            stamp = Path(tmp) / "BUILD_STAMP"
            stamp.write_text("VERSION=2.1.0\nBUILD_DATE=2026-01-02\nBUILD_DATE=2026-03-04\nBUILD_REF=abc123\n")
            with mock.patch.object(version, "_ROOTS", (Path(tmp),)), \
                    mock.patch.dict(os.environ, {}, clear=False):
                for key in ("APP_VERSION", "BUILD_DATE", "BUILD_REF"):
                    os.environ.pop(key, None)
                info = version.build_info("full")
                self.assertEqual((info["version"], info["build_date"], info["build_ref"], info["edition"]),
                                 ("2.1.0", "2026-03-04", "abc123", "full"))
                self.assertFalse(info["development"])
                os.environ["BUILD_DATE"] = "2027-05-06"
                os.environ["APP_VERSION"] = "3.0.0"
                info = version.build_info("standalone")
                self.assertEqual((info["version"], info["build_date"]), ("3.0.0", "2027-05-06"))

    def test_unset_falls_back_to_development_and_today(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(version, "_ROOTS", (Path(tmp),)), \
                mock.patch.dict(os.environ, {}, clear=False):
            for key in ("APP_VERSION", "BUILD_DATE", "BUILD_REF"):
                os.environ.pop(key, None)
            info = version.build_info("standalone")
            self.assertEqual(info["version"], "development")
            self.assertEqual(info["build_date"], datetime.date.today().isoformat())
            self.assertTrue(info["development"])

    def test_edition_comes_from_settings(self):
        self.assertEqual(version.build_info()["edition"], settings.EDITION)

    def test_licence_id_and_notice(self):
        info = version.build_info()
        self.assertEqual(info["licence_id"], "Apache-2.0")
        self.assertNotIn("credit_line", info)
        self.assertIn("created by Dheeraj Bharti", version.notice_text())
        self.assertIn("Apache License", version.licence_text())

    def test_stamp_garbage_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "BUILD_STAMP").write_text("nonsense\n=x\n1bad=1\nBUILD_REF=ok\n")
            with mock.patch.object(version, "_ROOTS", (Path(tmp),)):
                self.assertEqual(version._stamp(), {"BUILD_REF": "ok"})

    def test_standalone_notice_leaves_out_full_edition_components(self):
        self.assertNotIn("Keycloak", version.notice_text("standalone"))
        self.assertIn("PostgreSQL", version.notice_text("standalone"))
        self.assertIn("Python packages used by the application", version.notice_text("standalone"))
        self.assertIn("Keycloak", version.notice_text("full"))
