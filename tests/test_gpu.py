"""Stdlib-only tests for gpu.py.

Run with:  python3 -m unittest discover -s tests

No Flask, nvitop or /sys/class/drm is required: sysfs is faked in a
temp dir and nvitop is stubbed via sys.modules.
"""

import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

# Make `import gpu` work regardless of how unittest was invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gpu


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _make_amd_card(root, card="card0"):
    device = Path(root) / card / "device"
    _write(device / "vendor", "0x1002\n")
    _write(device / "product_name", "AMD Fake GPU\n")
    _write(device / "gpu_busy_percent", "42\n")
    _write(device / "mem_info_vram_used", "1073741824\n")   # 1 GiB
    _write(device / "mem_info_vram_total", "4294967296\n")  # 4 GiB
    hwmon = device / "hwmon" / "hwmon0"
    _write(hwmon / "temp1_input", "55000\n")       # 55 C
    _write(hwmon / "power1_average", "75000000\n")  # 75 W (microwatts)
    _write(hwmon / "fan1_input", "2400\n")          # RPM
    return device


def _make_intel_card(root, card="card1"):
    # No gpu_busy_percent, no memory files and no power file: only a
    # hwmon temperature is available, everything else must be None.
    device = Path(root) / card / "device"
    _write(device / "vendor", "0x8086\n")
    _write(device / "product_name", "Intel Fake GPU\n")
    _write(device / "hwmon" / "hwmon0" / "temp1_input", "46000\n")
    return device


class _FakeNvidiaDevice:
    def __init__(self, util=18, vram=33.5, temp=61, power_mw=45000,
                 fan=35, name="Fake RTX"):
        self.name = name
        self._util, self._vram = util, vram
        self._temp, self._power_mw, self._fan = temp, power_mw, fan

    def gpu_utilization(self):
        return self._util

    def memory_percent(self):
        return self._vram

    def temperature(self):
        return self._temp

    def power_usage(self):
        return self._power_mw  # milliwatts, as nvitop reports

    def fan_speed(self):
        return self._fan


class _BrokenNvidiaDevice(_FakeNvidiaDevice):
    def temperature(self):
        raise RuntimeError("no temperature sensor")


class _BlockNvitopFinder:
    """sys.meta_path finder that makes ``import nvitop`` fail.

    Installed only for the missing-package test, so the real package
    (if installed) is genuinely unreachable even though merely popping
    it from ``sys.modules`` would let the import system re-import it.
    """

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "nvitop" or fullname.startswith("nvitop."):
            raise ImportError("nvitop is blocked for this test")
        return None


def _install_fake_nvitop(devices):
    module = types.ModuleType("nvitop")
    module.Device = type(
        "FakeDevice",
        (),
        {"all": classmethod(lambda cls: list(devices))},
    )
    sys.modules["nvitop"] = module
    return module


class GpuTestCase(unittest.TestCase):
    def setUp(self):
        gpu.clear_cache()
        self._saved_nvitop = sys.modules.pop("nvitop", None)

    def tearDown(self):
        gpu.clear_cache()
        sys.modules.pop("nvitop", None)
        if self._saved_nvitop is not None:
            sys.modules["nvitop"] = self._saved_nvitop


class SysfsDiscoveryTests(GpuTestCase):
    def test_amd_discovery_and_values(self):
        with TemporaryDirectory() as tmp:
            _make_amd_card(tmp)
            gpus = gpu.get_gpus(sysfs_root=tmp, include_nvidia=False)
        self.assertEqual(len(gpus), 1)
        amd = gpus[0]
        self.assertEqual(amd["vendor"], "amd")
        self.assertEqual(amd["name"], "AMD Fake GPU")
        self.assertEqual(amd["util"], 42)
        self.assertEqual(amd["vram_percent"], 25.0)
        self.assertEqual(amd["temp"], 55)
        self.assertEqual(amd["power"], 75.0)
        self.assertEqual(amd["fan"], 2400)

    def test_intel_missing_files_return_none(self):
        with TemporaryDirectory() as tmp:
            _make_intel_card(tmp)
            gpus = gpu.get_gpus(sysfs_root=tmp, include_nvidia=False)
        self.assertEqual(len(gpus), 1)
        intel = gpus[0]
        self.assertEqual(intel["vendor"], "intel")
        self.assertEqual(intel["name"], "Intel Fake GPU")
        self.assertEqual(intel["temp"], 46)  # hwmon file exists
        self.assertIsNone(intel["util"])        # no gpu_busy_percent
        self.assertIsNone(intel["vram_percent"])  # no memory file
        self.assertIsNone(intel["power"])        # no power1_average
        self.assertIsNone(intel["fan"])          # no fan1_input

    def test_amd_and_intel_together_and_unknown_vendor_ignored(self):
        with TemporaryDirectory() as tmp:
            _make_amd_card(tmp)
            _make_intel_card(tmp)
            _write(Path(tmp) / "card2" / "device" / "vendor", "0x1234\n")
            gpus = gpu.get_gpus(sysfs_root=tmp, include_nvidia=False)
        self.assertEqual(sorted(g["vendor"] for g in gpus),
                         ["amd", "intel"])

    def test_missing_sysfs_root_returns_empty_without_crashing(self):
        self.assertEqual(
            gpu.get_gpus(sysfs_root="/nonexistent-drm",
                         include_nvidia=False),
            [],
        )

    def test_discovery_is_cached_until_cache_is_cleared(self):
        with TemporaryDirectory() as tmp:
            _make_amd_card(tmp)
            self.assertEqual(
                len(gpu.get_gpus(sysfs_root=tmp, include_nvidia=False)), 1)
            _make_intel_card(tmp)
            # Still cached: the new card is not rescanned yet.
            self.assertEqual(
                len(gpu.get_gpus(sysfs_root=tmp, include_nvidia=False)), 1)
            gpu.clear_cache()
            self.assertEqual(
                len(gpu.get_gpus(sysfs_root=tmp, include_nvidia=False)), 2)


class NvidiaTests(GpuTestCase):
    def test_nvidia_stubbed_via_sys_modules(self):
        _install_fake_nvitop([_FakeNvidiaDevice()])
        with TemporaryDirectory() as tmp:
            gpus = gpu.get_gpus(sysfs_root=tmp)
        self.assertEqual(len(gpus), 1)
        nvidia = gpus[0]
        self.assertEqual(nvidia["vendor"], "nvidia")
        self.assertEqual(nvidia["name"], "Fake RTX")
        self.assertEqual(nvidia["util"], 18)
        self.assertEqual(nvidia["vram_percent"], 33.5)
        self.assertEqual(nvidia["temp"], 61)
        self.assertEqual(nvidia["power"], 45.0)  # 45000 mW -> W
        self.assertEqual(nvidia["fan"], 35)

    def test_nvidia_and_sysfs_both_reported(self):
        _install_fake_nvitop([_FakeNvidiaDevice()])
        with TemporaryDirectory() as tmp:
            _make_amd_card(tmp)
            gpus = gpu.get_gpus(sysfs_root=tmp)
        self.assertEqual(sorted(g["vendor"] for g in gpus),
                         ["amd", "nvidia"])

    def test_missing_nvitop_does_not_crash(self):
        # Genuinely simulate a missing nvitop on any machine: block the
        # import via sys.meta_path (popping sys.modules alone would let
        # a real installed package be re-imported) and use the default
        # real sysfs root. A real AMD/Intel card may exist, so only
        # assert no NVIDIA devices are reported, not an exact length.
        sys.modules.pop("nvitop", None)
        blocker = _BlockNvitopFinder()
        sys.meta_path.insert(0, blocker)
        try:
            gpus = gpu.get_gpus()
        finally:
            sys.meta_path.remove(blocker)
        self.assertNotIn("nvidia", [g["vendor"] for g in gpus])

    def test_broken_nvidia_metric_becomes_none(self):
        _install_fake_nvitop([_BrokenNvidiaDevice()])
        with TemporaryDirectory() as tmp:
            gpus = gpu.get_gpus(sysfs_root=tmp)
        self.assertEqual(len(gpus), 1)
        self.assertIsNone(gpus[0]["temp"])
        self.assertEqual(gpus[0]["util"], 18)


if __name__ == "__main__":
    unittest.main()
