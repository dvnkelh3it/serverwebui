"""Stdlib-only, source-level tests for the high-usage storage bars.

Run with:  python3 -m unittest discover -s tests

These tests read static/style.css and static/update.js as text. They do
not execute JavaScript; they guard that:
  (a) both high-usage classes exist and their pseudo-element rules use
      a red fill (overriding the blue progress fill),
  (b) update.js references the high classes and applies a
      strictly-greater-than-80 comparison via parseFloat, and
  (c) both UpdatePoolInfoDiv (ZFS pool bar) and updateStorageInfo
      (per-disk bars) apply the class logic.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "static" / "style.css").read_text()
JS = (ROOT / "static" / "update.js").read_text()

RED = ("rgb(220, 38, 38)",)


def _css_block(selector):
    """Return the declaration block for an exact selector, or None."""
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    return match.group(1) if match else None


def _is_red(block):
    if block is None:
        return False
    normalised = re.sub(r"\s+", "", block).lower()
    if "rgb(220,38,38)" in normalised:
        return True
    if "#dc2626" in normalised:
        return True
    return re.search(r"\bred\b", block, re.IGNORECASE) is not None


def _js_function(name):
    """Return the source of `function name(...) { ... }` up to the next
    top-level function declaration, or None if not found."""
    start = JS.find("function " + name + "(")
    if start == -1:
        return None
    next_fn = re.search(r"\n(?:async\s+)?function\s", JS[start + 1:])
    end = start + 1 + next_fn.start() if next_fn else len(JS)
    return JS[start:end]


class StorageBarCssTests(unittest.TestCase):
    def test_original_blue_rules_intact(self):
        self.assertIn(".storage-bar", CSS)
        self.assertIn(".storage-info-bar", CSS)
        for selector in ("progress::-webkit-progress-value",
                         "progress::-moz-progress-bar"):
            block = _css_block(selector)
            self.assertIsNotNone(block, selector)
            self.assertIn("rgb(54, 73, 247)", block)

    def test_high_classes_have_red_pseudo_element_fills(self):
        for base in ("storage-bar-high", "storage-info-bar-high"):
            for pseudo in ("::-webkit-progress-value", "::-moz-progress-bar"):
                selector = "progress.%s%s" % (base, pseudo)
                block = _css_block(selector)
                self.assertIsNotNone(block, "missing rule: %s" % selector)
                self.assertTrue(
                    _is_red(block),
                    "%s should use a red fill, got: %r" % (selector, block),
                )

    def test_high_rules_are_compound_progress_selectors(self):
        # The fill colour lives on the pseudo-elements, so the high
        # variants must target progress.<class>::<pseudo>, not a plain
        # class rule, to override the generic blue fill.
        for base in ("storage-bar-high", "storage-info-bar-high"):
            self.assertIn("progress.%s::-webkit-progress-value" % base, CSS)
            self.assertIn("progress.%s::-moz-progress-bar" % base, CSS)


class StorageBarJsTests(unittest.TestCase):
    def test_js_references_both_high_classes(self):
        self.assertIn("storage-bar-high", JS)
        self.assertIn("storage-info-bar-high", JS)

    def test_helper_compares_strictly_greater_than_80(self):
        helper = _js_function("setStorageBarClass")
        self.assertIsNotNone(helper, "setStorageBarClass helper missing")
        self.assertIn("parseFloat", helper)
        self.assertRegex(helper, r">\s*80\b")
        self.assertNotIn(">= 80", helper)
        self.assertNotIn(">=80", helper)
        self.assertIn("classList.add", helper)
        self.assertIn("classList.remove", helper)
        # NaN (unparseable percent) must not be treated as high.
        self.assertTrue("isNaN" in helper or "Number.isNaN" in helper)

    def test_pool_bar_applies_high_class(self):
        body = _js_function("UpdatePoolInfoDiv")
        self.assertIsNotNone(body)
        self.assertIn('document.getElementById("storage-bar")', body)
        self.assertIn("setStorageBarClass", body)
        self.assertIn("storage-bar-high", body)

    def test_per_disk_bars_apply_high_class(self):
        body = _js_function("updateStorageInfo")
        self.assertIsNotNone(body)
        self.assertIn("storage-info-bar", body)
        self.assertIn("used_percent", body)
        self.assertIn("setStorageBarClass", body)
        self.assertIn("storage-info-bar-high", body)


if __name__ == "__main__":
    unittest.main()
