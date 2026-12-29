"""Stdlib-only tests for metrics.py (and source guards for task 7).

Run with:  python3 -m unittest discover -s tests

``psutil``, ``gpu``, ``storage`` and ``fastfetch_parse`` are stubbed
in ``sys.modules`` before importing ``metrics``; its lazy imports
then pick up the stubs.  No Flask, psutil, nvitop or aioquic is
required.  ``subprocess.check_output`` (used by cpu_power) is patched
for the duration of each test and restored afterwards.
"""

import importlib
import json
import subprocess
import sys
import types
import unittest
from collections import namedtuple
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]

VM = namedtuple("VM", ["total", "available", "percent", "used", "free"])
Temp = namedtuple("Temp", ["label", "current", "high", "critical"])
Fan = namedtuple("Fan", ["label", "rpm"])
NetIO = namedtuple("NetIO", ["bytes_sent", "bytes_recv"])

STORAGE_RESULT = [
    {
        "file_system": "/dev/sda1",
        "total": "10.0 GiB",
        "used": "4.0 GiB",
        "available": "6.0 GiB",
        "used_percent": "40%",
        "mounted": "/",
    }
]


def _gpu_dict(util=42, vram=25.0, temp=55, power=75.0, fan=2400):
    return {
        "vendor": "amd",
        "name": "Fake GPU",
        "util": util,
        "vram_percent": vram,
        "temp": temp,
        "power": power,
        "fan": fan,
    }


def _install_stubs():
    psutil = types.ModuleType("psutil")
    psutil.cpu_percent = lambda interval=0: 42.5
    psutil.virtual_memory = lambda: VM(100, 58, 42.0, 42, 58)
    psutil.sensors_temperatures = lambda: {
        "coretemp": [Temp("Core 0", 55.0, 80.0, 100.0)]
    }
    psutil.sensors_fans = lambda: {
        "fan": [Fan("CPU", 1200), Fan("", 0), Fan("Case", 800)]
    }

    netio_state = {"readings": []}

    def net_io_counters(pernic=False, nowrap=False):
        if netio_state["readings"]:
            return netio_state["readings"].pop(0)
        return {"eth0": NetIO(bytes_sent=0, bytes_recv=0)}

    psutil.net_io_counters = net_io_counters
    psutil._netio_state = netio_state

    gpu = types.ModuleType("gpu")
    gpu.get_gpus = lambda *args, **kwargs: [
        _gpu_dict(),
        _gpu_dict(util=None, vram=None, temp=None, power=None, fan=None),
    ]

    storage = types.ModuleType("storage")
    storage.get_storage_usage = lambda: list(STORAGE_RESULT)

    fastfetch_parse = types.ModuleType("fastfetch_parse")
    fastfetch_parse.parseOutput = lambda: {}

    sys.modules["psutil"] = psutil
    sys.modules["gpu"] = gpu
    sys.modules["storage"] = storage
    sys.modules["fastfetch_parse"] = fastfetch_parse
    return psutil


class MetricsTestCase(unittest.TestCase):
    def setUp(self):
        self._saved_modules = {
            name: sys.modules.get(name)
            for name in ("psutil", "gpu", "storage", "fastfetch_parse", "metrics")
        }
        self._saved_check_output = subprocess.check_output

        def fake_check_output(*args, **kwargs):
            self.assertIn("turbostat", args[0])
            return " 12.34\nsecond line\n"

        subprocess.check_output = fake_check_output
        self.psutil = _install_stubs()
        # Reload so module-level state (_previous_netio) starts empty
        # and lazy imports resolve against the fresh stubs.
        if "metrics" in sys.modules:
            self.metrics = importlib.reload(sys.modules["metrics"])
        else:
            self.metrics = importlib.import_module("metrics")

    def tearDown(self):
        subprocess.check_output = self._saved_check_output
        for name, module in self._saved_modules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


class CollectorTests(MetricsTestCase):
    def test_individual_collectors(self):
        self.assertEqual(self.metrics.cpu_util(), 42.5)
        self.assertEqual(self.metrics.ram_util(), 42.0)
        self.assertEqual(self.metrics.cpu_temp(), 55)
        self.assertEqual(self.metrics.cpu_power(), "12.34")
        self.assertEqual(self.metrics.storage_usage(), STORAGE_RESULT)

    def test_gpu_metrics_preserves_none(self):
        result = self.metrics.gpu_metrics()
        self.assertEqual(result["util"], [42, None])
        self.assertEqual(result["vram_percent"], [25.0, None])
        self.assertEqual(result["temp"], [55, None])
        self.assertEqual(result["power"], [75.0, None])
        self.assertEqual(result["fan"], [2400, None])

    def test_fans_all_and_active_filters_zero_rpm(self):
        self.assertEqual(
            self.metrics.fans("all"),
            [("CPU", 1200), ("", 0), ("Case", 800)],
        )
        self.assertEqual(
            self.metrics.fans("active"),
            [("CPU", 1200), ("Case", 800)],
        )

    def test_snapshot_shape_and_values(self):
        snapshot = self.metrics.snapshot()
        self.assertEqual(
            set(snapshot),
            {"cpu", "ram", "gpus", "cpu_temp", "cpu_power", "fans_all", "storage"},
        )
        self.assertEqual(snapshot["cpu"], 42.5)
        self.assertEqual(snapshot["ram"], 42.0)
        self.assertEqual(snapshot["cpu_temp"], 55)
        self.assertEqual(snapshot["cpu_power"], "12.34")
        self.assertEqual(snapshot["gpus"][0]["util"], 42)
        self.assertIsNone(snapshot["gpus"][1]["util"])
        self.assertEqual(snapshot["fans_all"], [("CPU", 1200), ("", 0), ("Case", 800)])
        self.assertEqual(snapshot["storage"], STORAGE_RESULT)
        self.assertNotIn("netio", snapshot)
        # Must be JSON-serializable.
        json.dumps(snapshot)

    def test_snapshot_with_interface_includes_netio_only_then(self):
        snapshot = self.metrics.snapshot(interface="eth0")
        self.assertIn("netio", snapshot)
        self.assertEqual(snapshot["netio"], ["0B/s", "0B/s"])


class NetioRateTests(MetricsTestCase):
    def test_rate_from_two_readings_without_sleeping(self):
        self.psutil._netio_state["readings"] = [
            {"eth0": NetIO(bytes_sent=500, bytes_recv=1000)},
            {"eth0": NetIO(bytes_sent=2548, bytes_recv=3048)},
        ]
        self.assertEqual(self.metrics.netio_rate("eth0"), ["0B/s", "0B/s"])
        # Diff is 2048 bytes each way over the clamped >=1s interval.
        # Formatting matches the legacy /netio exactly (no space).
        self.assertEqual(self.metrics.netio_rate("eth0"), ["2.0KiB/s", "2.0KiB/s"])

    def test_unknown_interface_returns_none(self):
        self.assertIsNone(self.metrics.netio_rate("no-such-iface"))


class DegradationTests(MetricsTestCase):
    def test_provider_exception_degrades_to_none(self):
        def boom(*args, **kwargs):
            raise RuntimeError("provider down")

        self.psutil.cpu_percent = boom
        self.psutil.sensors_temperatures = boom
        self.psutil.sensors_fans = boom
        sys.modules["gpu"].get_gpus = boom

        self.assertIsNone(self.metrics.cpu_util())
        self.assertIsNone(self.metrics.cpu_temp())
        self.assertIsNone(self.metrics.fans("all"))
        self.assertIsNone(self.metrics.gpu_metrics())

        snapshot = self.metrics.snapshot()
        self.assertIsNone(snapshot["cpu"])
        self.assertIsNone(snapshot["cpu_temp"])
        self.assertEqual(snapshot["gpus"], [])
        self.assertEqual(snapshot["fans_all"], [])
        self.assertEqual(snapshot["ram"], 42.0)  # other providers unaffected
        json.dumps(snapshot)


class SourceGuardTests(unittest.TestCase):
    def test_main_imports_flask_sock_and_defines_ws_metrics(self):
        text = (ROOT / "main.py").read_text()
        self.assertIn("from flask_sock import Sock", text)
        self.assertIn("Sock(app)", text)
        self.assertIn('@sock.route("/ws/metrics")', text)
        self.assertIn("metrics.snapshot()", text)

    def test_quic_server_references_aioquic_and_metrics_route(self):
        text = (ROOT / "quic_server.py").read_text()
        self.assertIn("aioquic", text)
        self.assertIn("/metrics", text)
        self.assertIn("/health", text)
        self.assertIn('default="127.0.0.1"', text)
        self.assertIn("default=8443", text)

    def test_update_js_websocket_with_polling_fallback(self):
        text = (ROOT / "static" / "update.js").read_text()
        self.assertIn("WebSocket", text)
        self.assertIn("applySnapshot", text)
        self.assertIn("/ws/metrics", text)
        self.assertIn("setRefreshRate", text)
        self.assertIn("connectMetricsWebSocket", text)

    def test_requirements_lists_flask_sock_and_optional_aioquic(self):
        text = (ROOT / "requirements.txt").read_text()
        self.assertIn("flask-sock", text)
        self.assertIn("aioquic", text)


if __name__ == "__main__":
    unittest.main()
