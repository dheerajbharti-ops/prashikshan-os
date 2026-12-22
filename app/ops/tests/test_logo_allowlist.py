"""One allow-list SVG check for upload and data pack; the stored logo
is served with a policy that stops it running or loading anything."""
import base64
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings

from ingest.datapack import PackProblem, decode_logo
from ops.logo import check_logo, svg_problem

HEAD = b'<svg xmlns="http://www.w3.org/2000/svg"'
REFUSED = {
    "namespaced script": HEAD + b' xmlns:x="http://www.w3.org/1999/xhtml"><x:script>alert(1)</x:script></svg>',
    "handler after a tab": HEAD + b'><circle r="4"\tonload="alert(1)"/></svg>',
    "style sheet": HEAD + b'><style>@import "a.css";</style></svg>',
    "picture": HEAD + b'><image href="a.png"/></svg>',
    "link": HEAD + b'><a href="/logout/"><circle r="4"/></a></svg>',
    "outside use": HEAD + b'><use href="other.svg#x"/></svg>',
    "xlink to outside": HEAD + b' xmlns:xl="http://www.w3.org/1999/xlink"><use xl:href="data:x"/></svg>',
    "style attribute": HEAD + b'><rect style="fill:url(http://x.example/a)"/></svg>',
    "outside paint": HEAD + b'><rect fill="url(other.svg#g)"/></svg>',
    "animation": HEAD + b'><set attributeName="href" to="javascript:x"/></svg>',
    "entity": b'<!DOCTYPE svg [<!ENTITY a "b">]>' + HEAD + b'><title>&a;</title></svg>',
    "foreign object": HEAD + b'><foreignObject><p>x</p></foreignObject></svg>',
    "no namespace": b'<svg><circle r="4"/></svg>',
}


class AllowListTests(SimpleTestCase):
    def test_bundled_logos_pass(self):
        for path in (Path(settings.BASE_DIR) / "static" / "brand").glob("*.svg"):
            self.assertIsNone(svg_problem(path.read_bytes()), path.name)

    def test_both_paths_refuse_the_same_things(self):
        for why, data in REFUSED.items():
            self.assertIsNotNone(svg_problem(data), why)
            with self.assertRaises(ValidationError, msg=why):
                check_logo(SimpleUploadedFile("logo.svg", data))
            with self.assertRaises(PackProblem, msg=why):
                decode_logo("data:image/svg+xml;base64," + base64.b64encode(data).decode())

    def test_internal_references_are_allowed(self):
        data = HEAD + (b'><defs><linearGradient id="g"><stop offset="0" stop-color="#000"/></linearGradient>'
                       b'<symbol id="s"><rect width="2" height="2"/></symbol></defs>'
                       b'<rect fill="url(#g)" width="4" height="4"/><use href="#s"/></svg>')
        self.assertIsNone(svg_problem(data))


class ServedLogoTests(TestCase):
    def test_brand_media_has_a_sandbox_policy(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with override_settings(MEDIA_ROOT=Path(tmp)):
            (Path(tmp) / "brand").mkdir()
            (Path(tmp) / "brand" / "logo.svg").write_bytes(HEAD + b'><circle r="4"/></svg>')
            response = self.client.get("/media/brand/logo.svg")
            self.assertEqual(response.status_code, 200)
            policy = response["Content-Security-Policy"]
            self.assertIn("sandbox", policy)
            self.assertIn("default-src 'none'", policy)
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            b"".join(response.streaming_content)
