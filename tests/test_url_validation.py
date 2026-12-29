"""Stdlib-only source-level guards for client-side bookmark URL validation.

Run with:  python3 -m unittest discover -s tests

No Flask or other dependencies are required: main.py is never imported,
only its (and the template / JS) source text is inspected.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(relative_path):
    return (ROOT / relative_path).read_text(encoding="utf-8")


class UrlValidationTests(unittest.TestCase):
    def test_main_py_has_no_server_side_url_validation(self):
        source = _read("main.py")
        self.assertNotIn("url_pattern", source)
        self.assertNotIn("is_valid", source)
        self.assertNotIn("import re", source)

    def test_edit_links_html_link_url_input_is_type_url(self):
        html = _read("templates/edit_links.html")
        input_tags = re.findall(r"<input[^>]*>", html)
        link_url_inputs = [tag for tag in input_tags if 'name="link-url"' in tag]
        self.assertEqual(len(link_url_inputs), 1)
        tag = link_url_inputs[0]
        self.assertIn('type="url"', tag)
        self.assertIn("required", tag)
        self.assertIn('inputmode="url"', tag)
        self.assertIn('placeholder="https://example.com"', tag)
        # Hint that the URL must start with http:// or https://.
        self.assertIn("http://", html)
        self.assertIn("https://", html)

    def test_editlinks_js_uses_url_constructor_and_http_protocols(self):
        js = _read("static/editlinks.js")
        self.assertIn("new URL(", js)
        self.assertIn(".protocol", js)
        self.assertRegex(js, r"""['"]http:['"]""")
        self.assertRegex(js, r"""['"]https:['"]""")
        self.assertIn("Couldn't modify link: URL not valid.", js)

    def test_editlinks_js_url_input_is_type_url_and_required(self):
        js = _read("static/editlinks.js")
        match = re.search(
            r"urlInput.*?setAttributes\(urlInput, \{([^}]*)\}\)",
            js,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        attrs = match.group(1)
        self.assertRegex(attrs, r"""['"]type['"]\s*:\s*['"]url['"]""")
        self.assertIn("required", attrs)

    def test_editlinks_js_validates_before_fetching(self):
        js = _read("static/editlinks.js")
        fetch_index = js.index('fetch("/edit_link"')
        self.assertLess(js.index("new URL("), fetch_index)
        self.assertLess(js.index("Couldn't modify link: URL not valid."),
                        fetch_index)


if __name__ == "__main__":
    unittest.main()
