"""Stdlib-only tests for zfscheck.py and the zfs_disk_names setting.

Run with:  python3 -m unittest discover -s tests

zpool_status is not installed, so a fake ZPool is stubbed via
sys.modules before importing zfscheck (mirroring test_gpu.py's nvitop
stub). Disk resolution is exercised through an injected fake runner,
and settings validation through the pure settings_dict_is_valid()
helper, so neither a real pool nor a settings file on disk is needed.
"""

import copy
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

UUID_NAME = "12345678-1234-5678-9abc-def012345678"
UUID_SDB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _sample_status():
    return {
        "config": [
            {
                "name": "tank",
                "type": "root",
                "virtual devices": [
                    {
                        "name": "mirror",
                        "type": "mirror",
                        "devices": [
                            {"name": "sda", "type": "device", "state": "ONLINE"},
                            {"name": "sdb", "type": "device", "state": "ONLINE"},
                        ],
                    },
                    {
                        "name": "spare",
                        "type": "spare",
                        "devices": [
                            {"name": "sdc", "type": "device", "state": "ONLINE"},
                        ],
                    },
                ],
            },
            {
                "name": "logs",
                "type": "log",
                "devices": [
                    {"name": "sdd", "type": "device", "state": "ONLINE"},
                ],
            },
            {
                "name": "cache",
                "type": "cache",
                "devices": [
                    {"name": UUID_NAME, "type": "device", "state": "ONLINE"},
                ],
            },
        ],
        "scan": [],
        "errors": "No known data errors",
    }


class _FakeZPool:
    def __init__(self, check_name=True, name=None):
        self.name = name

    def get_status(self):
        return copy.deepcopy(_FAKE_STATUS["status"])


_fake_zpool_module = types.ModuleType("zpool_status")
_fake_zpool_module.ZPool = _FakeZPool
sys.modules["zpool_status"] = _fake_zpool_module

import zfscheck  # noqa: E402
import settings  # noqa: E402

_FAKE_STATUS = {"status": _sample_status()}


class _Result:
    def __init__(self, stdout, returncode=0):
        self.stdout = stdout
        self.returncode = returncode


def _fake_runner(calls=None):
    def runner(argv):
        if calls is not None:
            calls.append(list(argv))
        if argv[0] == "lsblk":
            if argv[-1] == "/dev/sda":
                return _Result("FakeModel FakeSerial\n")
            if argv[-1] == "/dev/sdb":
                return _Result("\n")  # empty: fall through to blkid
            if argv[-1] == "/dev/sdc":
                return _Result("SpareModel\n")
            if argv[-1] == "/dev/sdd":
                raise RuntimeError("lsblk failed")
        if argv[0] == "blkid":
            if argv[-1] == "/dev/sdb":
                return _Result(UUID_SDB + "\n")
            raise RuntimeError("blkid failed")
        raise RuntimeError("unexpected command: %r" % (argv,))
    return runner


def _failing_runner(calls=None):
    def runner(argv):
        if calls is not None:
            calls.append(list(argv))
        raise RuntimeError("command failed")
    return runner


class ZfscheckTestCase(unittest.TestCase):
    def setUp(self):
        zfscheck.clear_disk_label_cache()
        _FAKE_STATUS["status"] = _sample_status()


class ResolveDiskLabelTests(ZfscheckTestCase):
    def test_uuid_name_returned_as_is_without_runner(self):
        calls = []
        self.assertEqual(
            zfscheck.resolve_disk_label(UUID_NAME, runner=_failing_runner(calls)),
            UUID_NAME,
        )
        self.assertEqual(calls, [])

    def test_lsblk_model_serial(self):
        self.assertEqual(
            zfscheck.resolve_disk_label("sda", runner=_fake_runner()),
            "FakeModel FakeSerial",
        )

    def test_lsblk_single_field(self):
        self.assertEqual(
            zfscheck.resolve_disk_label("sdc", runner=_fake_runner()),
            "SpareModel",
        )

    def test_empty_lsblk_falls_through_to_blkid_uuid(self):
        self.assertEqual(
            zfscheck.resolve_disk_label("sdb", runner=_fake_runner()),
            "UUID:" + UUID_SDB,
        )

    def test_runner_failure_falls_back_to_short_name(self):
        calls = []
        with TemporaryDirectory() as tmp:
            # Nonexistent by-uuid root: never consult real /dev/disk.
            by_uuid_root = str(Path(tmp) / "no-such-by-uuid")
            self.assertEqual(
                zfscheck.resolve_disk_label(
                    "sdd", runner=_failing_runner(calls),
                    by_uuid_root=by_uuid_root),
                "sdd",
            )
        self.assertTrue(calls)

    def test_nonzero_returncode_is_a_failure(self):
        runner = lambda argv: _Result("should be ignored\n", returncode=1)
        with TemporaryDirectory() as tmp:
            # Nonexistent by-uuid root: never consult real /dev/disk.
            by_uuid_root = str(Path(tmp) / "no-such-by-uuid")
            self.assertEqual(
                zfscheck.resolve_disk_label("sda", runner=runner,
                                            by_uuid_root=by_uuid_root),
                "sda",
            )

    def test_resolution_is_cached(self):
        calls = []
        self.assertEqual(
            zfscheck.resolve_disk_label("sda", runner=_fake_runner(calls)),
            "FakeModel FakeSerial",
        )
        # A different (failing) runner must not be consulted: cached.
        self.assertEqual(
            zfscheck.resolve_disk_label("sda", runner=_failing_runner(calls)),
            "FakeModel FakeSerial",
        )
        self.assertEqual(len(calls), 1)

    def test_by_uuid_symlink_resolution(self):
        # lsblk/blkid both fail; a by-uuid symlink pointing at sda1
        # should yield UUID:<entry name> instead of the short name.
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "sda1"
            target.write_bytes(b"")
            entry = Path(tmp) / UUID_SDB
            entry.symlink_to(target)
            self.assertEqual(
                zfscheck.resolve_disk_label(
                    "sda", runner=_failing_runner(), by_uuid_root=tmp),
                "UUID:" + UUID_SDB,
            )


class ZfscheckDisplayTests(ZfscheckTestCase):
    def test_short_mode_is_unchanged_and_runner_not_called(self):
        calls = []
        result = zfscheck.zfscheck("tank", display="short",
                                   runner=_failing_runner(calls))
        self.assertEqual(result, _sample_status())
        self.assertEqual(calls, [])

    def test_default_display_is_short(self):
        calls = []
        result = zfscheck.zfscheck("tank", runner=_failing_runner(calls))
        self.assertEqual(result, _sample_status())
        self.assertEqual(calls, [])

    def test_full_mode_rewrites_devices_recursively(self):
        with TemporaryDirectory() as tmp:
            # Nonexistent by-uuid root: the failing "sdd" lookup must
            # not consult the real /dev/disk/by-uuid.
            by_uuid_root = str(Path(tmp) / "no-such-by-uuid")
            result = zfscheck.zfscheck("tank", display="full",
                                       runner=_fake_runner(),
                                       by_uuid_root=by_uuid_root)
        config = result["config"]
        mirror_devices = config[0]["virtual devices"][0]["devices"]
        self.assertEqual(mirror_devices[0]["name"], "FakeModel FakeSerial")
        self.assertEqual(mirror_devices[1]["name"], "UUID:" + UUID_SDB)
        spare_devices = config[0]["virtual devices"][1]["devices"]
        self.assertEqual(spare_devices[0]["name"], "SpareModel")
        # log section: runner failure -> short name kept.
        self.assertEqual(config[1]["devices"][0]["name"], "sdd")
        # cache section: UUID-named device unchanged.
        self.assertEqual(config[2]["devices"][0]["name"], UUID_NAME)
        # Non-device names are not rewritten.
        self.assertEqual(config[0]["virtual devices"][0]["name"], "mirror")
        self.assertEqual(config[0]["name"], "tank")
        self.assertEqual(config[1]["name"], "logs")
        self.assertEqual(config[2]["name"], "cache")


class SettingsZfsDiskNamesTests(unittest.TestCase):
    def test_default_settings_contains_zfs_disk_names(self):
        self.assertEqual(settings.DEFAULT_SETTINGS["zfs_disk_names"], "short")

    def test_pure_helper_accepts_both_values(self):
        for value in ("short", "full"):
            candidate = dict(settings.DEFAULT_SETTINGS)
            candidate["zfs_disk_names"] = value
            self.assertTrue(settings.settings_dict_is_valid(candidate), value)

    def test_pure_helper_rejects_bad_values(self):
        for value in ("bogus", "", None, 1, True):
            candidate = dict(settings.DEFAULT_SETTINGS)
            candidate["zfs_disk_names"] = value
            self.assertFalse(settings.settings_dict_is_valid(candidate), repr(value))

    def test_pure_helper_rejects_missing_or_extra_keys(self):
        missing = dict(settings.DEFAULT_SETTINGS)
        del missing["zfs_disk_names"]
        self.assertFalse(settings.settings_dict_is_valid(missing))
        extra = dict(settings.DEFAULT_SETTINGS)
        extra["unexpected"] = "short"
        self.assertFalse(settings.settings_dict_is_valid(extra))


if __name__ == "__main__":
    unittest.main()
