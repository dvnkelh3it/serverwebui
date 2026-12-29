"""Stdlib-only tests for smartcheck.smartcheck health reporting.

Run with:  python3 -m unittest discover -s tests

``main`` (Flask app, only used for logging in smartcheck) is stubbed in
``sys.modules`` before importing ``smartcheck``, and ``smartcheck.run``
is monkeypatched with a fake returning a ``SimpleNamespace`` carrying
``returncode`` and ``stdout`` (a JSON string).  No Flask, smartctl or
real hardware is required.

Also includes a source-level guard for the ``smart-health`` badge in
static/update.js.
"""

import importlib
import json
import re
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "static" / "update.js").read_text()
CSS = (ROOT / "static" / "style.css").read_text()

ATA_ATTRIBUTES = {"table": [{"id": 1, "name": "Raw_Read_Error_Rate"}]}
NVME_HEALTH_LOG = {"percentage_used": 5, "data_units_read": 12345}


def _install_main_stub():
    logger = SimpleNamespace(error=lambda *a, **k: None,
                             warning=lambda *a, **k: None)
    main = types.ModuleType("main")
    main.app = SimpleNamespace(logger=logger)
    sys.modules["main"] = main
    return main


def _js_function(name):
    """Return the source of ``function name(...) { ... }`` up to the next
    top-level function declaration, or None if not found."""
    start = JS.find("function " + name + "(")
    if start == -1:
        return None
    next_fn = re.search(r"\n(?:async\s+)?function\s", JS[start + 1:])
    end = start + 1 + next_fn.start() if next_fn else len(JS)
    return JS[start:end]


class SmartcheckHealthTests(unittest.TestCase):
    def setUp(self):
        self._saved_modules = {
            name: sys.modules.get(name) for name in ("main", "smartcheck")
        }
        _install_main_stub()
        if "smartcheck" in sys.modules:
            self.smartcheck = importlib.reload(sys.modules["smartcheck"])
        else:
            self.smartcheck = importlib.import_module("smartcheck")
        self._orig_run = self.smartcheck.run

    def tearDown(self):
        self.smartcheck.run = self._orig_run
        for name, module in self._saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def _patch_run(self, returncode, payload):
        def fake_run(*args, **kwargs):
            return SimpleNamespace(returncode=returncode,
                                   stdout=json.dumps(payload))

        self.smartcheck.run = fake_run

    def test_ata_passed_true_rc0_is_healthy(self):
        self._patch_run(0, {"smart_status": {"passed": True},
                            "ata_smart_attributes": ATA_ATTRIBUTES})
        result = self.smartcheck.smartcheck("sda")
        self.assertEqual(len(result), 4)
        self.assertEqual(result[0], "ata")
        self.assertEqual(result[1], ATA_ATTRIBUTES)
        self.assertEqual(result[2], 0)
        self.assertEqual(result[3], "healthy")

    def test_ata_passed_false_rc0_is_critical(self):
        self._patch_run(0, {"smart_status": {"passed": False},
                            "ata_smart_attributes": ATA_ATTRIBUTES})
        result = self.smartcheck.smartcheck("sda")
        self.assertEqual(result[0], "ata")
        self.assertEqual(result[1], ATA_ATTRIBUTES)
        self.assertEqual(result[2], 0)
        self.assertEqual(result[3], "critical")

    def test_nonzero_returncode_is_warning(self):
        self._patch_run(2, {"smart_status": {"passed": True},
                            "ata_smart_attributes": ATA_ATTRIBUTES})
        result = self.smartcheck.smartcheck("sda")
        self.assertEqual(result[2], 2)
        self.assertEqual(result[3], "warning")

    def test_missing_smart_status_is_unknown(self):
        self._patch_run(0, {"ata_smart_attributes": ATA_ATTRIBUTES})
        result = self.smartcheck.smartcheck("sda")
        self.assertEqual(result[0], "ata")
        self.assertEqual(result[2], 0)
        self.assertEqual(result[3], "unknown")

    def test_nvme_branch_returns_health(self):
        self._patch_run(0, {"smart_status": {"passed": True},
                            "nvme_smart_health_information_log": NVME_HEALTH_LOG})
        result = self.smartcheck.smartcheck("nvme0n1")
        self.assertEqual(len(result), 4)
        self.assertEqual(result[0], "nvme")
        self.assertEqual(result[1], NVME_HEALTH_LOG)
        self.assertEqual(result[2], 0)
        self.assertEqual(result[3], "healthy")

    def test_nvme_passed_false_is_critical(self):
        self._patch_run(0, {"smart_status": {"passed": False},
                            "nvme_smart_health_information_log": NVME_HEALTH_LOG})
        result = self.smartcheck.smartcheck("nvme0n1")
        self.assertEqual(result[0], "nvme")
        self.assertEqual(result[3], "critical")

    def test_returncode_1_returns_none(self):
        self._patch_run(1, {"smart_status": {"passed": True},
                            "ata_smart_attributes": ATA_ATTRIBUTES})
        self.assertIsNone(self.smartcheck.smartcheck("sda"))


class SmartHealthBadgeSourceTests(unittest.TestCase):
    def test_update_disk_selector_creates_badge_after_select(self):
        body = _js_function("updateDiskSelector")
        self.assertIsNotNone(body, "updateDiskSelector missing")
        self.assertIn('createElement("span")', body)
        self.assertIn('id: "smart-health"', body)
        self.assertIn('class: "smart-health"', body)
        self.assertIn('smartHealth.innerText = "Health: unknown"', body)
        # Badge must be appended after the select and before the
        # warning wrapper, i.e. to the right of the selector.
        self.assertLess(body.index('createElement("select")'),
                        body.index('createElement("span")'))
        self.assertLess(body.index('createElement("span")'),
                        body.index('id = "warning-wrapper"')
                        if 'id = "warning-wrapper"' in body else
                        body.index('createElement("div")',
                                   body.index('createElement("span")')))

    def test_update_smart_div_maps_all_four_states(self):
        body = _js_function("updateSmartDiv")
        self.assertIsNotNone(body, "updateSmartDiv missing")
        self.assertIn("data[3]", body)
        self.assertIn('document.getElementById("smart-health")', body)
        for state in ("healthy", "warning", "critical", "unknown"):
            self.assertIn("Health: " + state, body)
            self.assertIn("smart-health-" + state, body)
            self.assertIn('smart-health smart-health-' + state, body)

    def test_update_smart_div_resets_badge_on_non_ok(self):
        body = _js_function("updateSmartDiv")
        self.assertIsNotNone(body)
        non_ok = body.index("if (!response.ok)")
        self.assertLess(non_ok, body.index('"Health: unknown"',
                                            non_ok))

    def test_css_defines_badge_and_state_colours(self):
        self.assertIn(".smart-health", CSS)
        self.assertRegex(CSS, r"\.smart-health\s*\{[^}]*display:\s*inline-block")
        self.assertRegex(CSS, r"\.smart-health\s*\{[^}]*margin-left:")
        self.assertRegex(CSS, r"\.smart-health\s*\{[^}]*border-radius:")
        for state in ("healthy", "warning", "critical", "unknown"):
            self.assertIn(".smart-health-" + state, CSS)


if __name__ == "__main__":
    unittest.main()
