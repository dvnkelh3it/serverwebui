"""Stdlib-only tests for storage.py.

Run with:  python3 -m unittest discover -s tests

No psutil is required: partitions and disk_usage results are faked
and injected into storage.get_storage_usage().
"""

import sys
import unittest
from collections import namedtuple
from pathlib import Path

# Make `import storage` work regardless of how unittest was invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import storage

Partition = namedtuple("Partition", ["device", "mountpoint", "fstype"])
Usage = namedtuple("Usage", ["total", "used", "free", "percent"])

GiB = 1024 ** 3
MiB = 1024 ** 2


def _usage_by_mountpoint():
    return {
        "/": Usage(total=10 * GiB, used=4 * GiB, free=6 * GiB, percent=40.0),
        # A real-device bind under /dev: /dev/loop0, real fstype.
        "/dev/loop": Usage(total=512 * MiB, used=256 * MiB,
                           free=256 * MiB, percent=50.0),
    }


def _fake_partitions():
    return [
        Partition("tmpfs", "/dev/shm", "tmpfs"),
        Partition("proc", "/proc", "proc"),
        Partition("overlay", "/var/lib/docker/overlay2", "overlay"),
        Partition("devtmpfs", "/dev", "devtmpfs"),
        Partition("sysfs", "/sys", "sysfs"),
        # Empty fstype: excluded even though the device looks real.
        Partition("/dev/sdb1", "/data", ""),
        Partition("/dev/sda1", "/", "ext4"),
        Partition("/dev/loop0", "/dev/loop", "ext4"),
        # Duplicate mountpoint: first occurrence ("/" above) wins.
        Partition("/dev/sda1", "/", "ext4"),
        # Usage errors: skipped, not fatal.
        Partition("/dev/sdc1", "/broken", "ext4"),
        Partition("/dev/sdd1", "/unreadable", "ext4"),
    ]


def _fake_usage(mapping, calls, errors):
    def usage_fn(mountpoint):
        calls.append(mountpoint)
        if mountpoint in errors:
            raise errors[mountpoint]
        return mapping[mountpoint]
    return usage_fn


class StorageUsageTests(unittest.TestCase):
    def _run(self):
        calls = []
        errors = {
            "/broken": PermissionError("permission denied"),
            "/unreadable": OSError("I/O error"),
        }
        result = storage.get_storage_usage(
            partitions=_fake_partitions(),
            usage_fn=_fake_usage(_usage_by_mountpoint(), calls, errors),
        )
        return result, calls

    def test_pseudo_filesystems_excluded_real_ones_kept(self):
        result, _ = self._run()
        self.assertEqual([entry["mounted"] for entry in result],
                         ["/", "/dev/loop"])
        self.assertEqual([entry["file_system"] for entry in result],
                         ["/dev/sda1", "/dev/loop0"])

    def test_response_shape_and_formatting(self):
        result, _ = self._run()
        self.assertEqual(len(result), 2)
        root = result[0]
        self.assertEqual(set(root), {"file_system", "total", "used",
                                     "available", "used_percent",
                                     "mounted"})
        self.assertEqual(root["total"], "10.0 GiB")
        self.assertEqual(root["used"], "4.0 GiB")
        self.assertEqual(root["available"], "6.0 GiB")
        self.assertEqual(root["used_percent"], "40%")
        loop = result[1]
        self.assertEqual(loop["total"], "512.0 MiB")
        self.assertEqual(loop["used"], "256.0 MiB")
        self.assertEqual(loop["available"], "256.0 MiB")
        self.assertEqual(loop["used_percent"], "50%")
        for entry in result:
            self.assertTrue(entry["used_percent"].endswith("%"))

    def test_duplicate_mountpoint_kept_once_first_wins(self):
        _, calls = self._run()
        self.assertEqual(calls.count("/"), 1)

    def test_usage_errors_are_skipped(self):
        result, calls = self._run()
        self.assertNotIn("/broken", [e["mounted"] for e in result])
        self.assertNotIn("/unreadable", [e["mounted"] for e in result])
        self.assertIn("/broken", calls)
        self.assertIn("/unreadable", calls)

    def test_fuse_namespaced_pseudo_excluded_bare_fuse_kept(self):
        calls = []
        partitions = [
            Partition("lxcfs", "/var/lib/lxcfs", "fuse.lxcfs"),
            Partition("pve", "/etc/pve", "fuse"),
        ]
        mapping = {
            "/etc/pve": Usage(total=10 * GiB, used=4 * GiB,
                              free=6 * GiB, percent=40.0),
        }
        result = storage.get_storage_usage(
            partitions=partitions,
            usage_fn=_fake_usage(mapping, calls, {}),
        )
        self.assertEqual([entry["mounted"] for entry in result],
                         ["/etc/pve"])
        self.assertEqual([entry["file_system"] for entry in result],
                         ["pve"])
        self.assertNotIn("/var/lib/lxcfs", calls)

    def test_pseudo_fstypes_set(self):
        expected = {
            "tmpfs", "devtmpfs", "proc", "sysfs", "devpts", "cgroup",
            "cgroup2", "overlay", "squashfs", "efivarfs", "debugfs",
            "tracefs", "pstore", "securityfs", "fusectl", "mqueue",
            "autofs", "rpc_pipefs", "binfmt_misc", "bpf", "ramfs",
            "hugetlbfs", "pipefs", "resctrl", "kvm", "configfs", "bdev",
            "lxcfs", "fuse.lxcfs", "nsfs",
        }
        self.assertTrue(expected.issubset(storage.PSEUDO_FSTYPES))

    def test_empty_partition_list(self):
        self.assertEqual(
            storage.get_storage_usage(partitions=[], usage_fn=lambda p: None),
            [],
        )


if __name__ == "__main__":
    unittest.main()
