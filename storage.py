"""Storage usage reporting.

Pure-Python replacement for the former ``df -h | grep | jq`` pipeline
used by ``main.py``'s ``/get_storage_usage`` endpoint. Uses
``psutil.disk_partitions(all=True)`` + ``psutil.disk_usage()`` and
explicitly filters pseudo filesystems.

``psutil`` is imported lazily inside :func:`get_storage_usage` so this
module (and its tests) can be imported without ``psutil`` installed
when partitions / usage data are injected.
"""

# Filesystems that never represent real storage: virtual / pseudo
# filesystems. Compared case-insensitively against a partition's fstype.
PSEUDO_FSTYPES = {
    "tmpfs",
    "devtmpfs",
    "proc",
    "sysfs",
    "devpts",
    "cgroup",
    "cgroup2",
    "overlay",
    "squashfs",
    "efivarfs",
    "debugfs",
    "tracefs",
    "pstore",
    "securityfs",
    "fusectl",
    "mqueue",
    "autofs",
    "rpc_pipefs",
    "binfmt_misc",
    "bpf",
    "ramfs",
    "hugetlbfs",
    "pipefs",
    "resctrl",
    "kvm",
    "configfs",
    "bdev",
    "lxcfs",
    "fuse.lxcfs",
    "nsfs",
}

# Special mountpoints under /dev that are not real block devices.
_PSEUDO_DEV_MOUNTS = ("/dev/pts", "/dev/shm", "/dev/mqueue")

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def _field(obj, name, default=None):
    """Read ``name`` from an attribute-bearing or mapping object."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _human_readable(size):
    """Format a byte count like ``df -h``: binary units, one decimal.

    Examples: ``512.0 MiB``, ``10.0 GiB``. Sub-KiB values are plain
    byte counts (``512 B``).
    """
    size = int(size)
    if size < 1024:
        return f"{size} B"
    value = float(size)
    unit = "B"
    for unit in _UNITS[1:]:
        value /= 1024.0
        if value < 1024.0:
            break
    return f"{value:.1f} {unit}"


def _is_real_device(device):
    """True for real block devices such as ``/dev/sda1`` / ``/dev/loop0``."""
    if not isinstance(device, str) or not device.startswith("/dev/"):
        return False
    return not any(
        device == prefix or device.startswith(prefix + "/")
        for prefix in _PSEUDO_DEV_MOUNTS
    )


def _is_pseudo(partition):
    """True if ``partition`` is a pseudo filesystem, not real storage."""
    fstype = _field(partition, "fstype") or ""
    if not fstype:
        return True
    if fstype.lower() in PSEUDO_FSTYPES:
        return True
    # Namespaced FUSE mounts (e.g. fuse.lxcfs) are pseudo; bare
    # "fuse" (e.g. Proxmox /etc/pve) is a real entry.
    if fstype.lower().startswith("fuse."):
        return True
    mountpoint = _field(partition, "mountpoint") or ""
    # /proc and /sys are always pseudo, whatever the fstype claims.
    for prefix in ("/proc", "/sys"):
        if mountpoint == prefix or mountpoint.startswith(prefix + "/"):
            return True
    # Mounts under /dev are pseudo unless the source is a real device
    # (e.g. a /dev/loop0 bind mount with a real fstype).
    if mountpoint == "/dev" or mountpoint.startswith("/dev/"):
        if not _is_real_device(_field(partition, "device")):
            return True
    return False


def get_storage_usage(partitions=None, usage_fn=None):
    """Return real mounted filesystems as a list of dicts.

    Each dict has exactly the keys ``file_system``, ``total``, ``used``,
    ``available``, ``used_percent`` (e.g. ``"42%"``) and ``mounted``,
    matching the shape previously produced by the ``df``/``jq`` pipeline.

    ``partitions`` defaults to ``psutil.disk_partitions(all=True)`` and
    ``usage_fn`` defaults to ``psutil.disk_usage``; both are injectable
    for testing. Partitions are deduplicated by mountpoint (first
    occurrence wins) and partitions whose usage query raises
    ``PermissionError``/``OSError`` are skipped.
    """
    if partitions is None:
        import psutil

        partitions = psutil.disk_partitions(all=True)
    if usage_fn is None:
        import psutil

        usage_fn = psutil.disk_usage

    results = []
    seen_mountpoints = set()
    for partition in partitions:
        mountpoint = _field(partition, "mountpoint")
        if not mountpoint or mountpoint in seen_mountpoints:
            continue
        seen_mountpoints.add(mountpoint)
        if _is_pseudo(partition):
            continue
        try:
            usage = usage_fn(mountpoint)
        except (PermissionError, OSError):
            continue
        results.append({
            "file_system": _field(partition, "device"),
            "total": _human_readable(_field(usage, "total")),
            "used": _human_readable(_field(usage, "used")),
            "available": _human_readable(_field(usage, "free")),
            "used_percent": f"{_field(usage, 'percent'):.0f}%",
            "mounted": mountpoint,
        })
    return results
