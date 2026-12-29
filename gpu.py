"""Vendor-neutral GPU discovery and metrics.

Discovery is lazy: importing this module never touches ``nvitop`` or
``/sys``.  NVIDIA devices are only probed when :func:`get_gpus` is
called, inside a guarded ``import nvitop`` so a missing package (or no
NVIDIA GPU) simply yields no NVIDIA devices instead of crashing.

AMD and Intel devices are discovered through sysfs under
``/sys/class/drm/card*/device`` by PCI vendor id:

* AMD:   ``0x1002``
* Intel: ``0x8086``

Every metric is optional.  When the corresponding sysfs/hwmon file does
not exist (common for Intel utilisation/power and for integrated
graphics VRAM), the value is ``None`` rather than an exception; callers
render ``None`` as ``"NaN"``.

Units returned by :func:`get_gpus`:

* ``util``: percent (``int``)
* ``vram_percent``: percent (``float``)
* ``temp``: degrees Celsius (``int``)
* ``power``: watts (``float``) -- converted from NVIDIA milliwatts
  and from hwmon microwatts (``power1_average``)
* ``fan``: ``int`` -- NVIDIA percent, or the raw ``fan1_input`` value
  (RPM) exposed by AMD/Intel hwmon

Only device *discovery* (which cards exist, their vendor/name) is
cached, for :data:`CACHE_TTL` seconds, keyed by the sysfs root.  Metric
values are re-read on every :func:`get_gpus` call so the dashboard
sees live data without rescanning ``/sys`` for new devices every time.
"""

import threading
import time
from pathlib import Path

DEFAULT_SYSFS_ROOT = "/sys/class/drm"
CACHE_TTL = 5.0

_AMD_VENDOR = "0x1002"
_INTEL_VENDOR = "0x8086"
_VENDOR_NAMES = {
    _AMD_VENDOR: "amd",
    _INTEL_VENDOR: "intel",
}

# (used, total) sysfs file pairs, tried in order.  The first pair with
# both files present and a non-zero total defines VRAM usage.
_MEMORY_FILE_PAIRS = (
    ("mem_info_vram_used", "mem_info_vram_total"),
    ("mem_info_local_used", "mem_info_local_total"),
    ("mem_info_used", "mem_info_total"),
    ("memory_used", "memory_total"),
    ("vram_used", "vram_total"),
)

_cache = {}
_cache_lock = threading.Lock()


def clear_cache():
    """Drop all cached device discovery (used by tests)."""
    with _cache_lock:
        _cache.clear()


# Backwards-friendly alias.
_clear_cache = clear_cache


def _read_text(path):
    try:
        return Path(path).read_text().strip()
    except (OSError, UnicodeError):
        return None


def _read_int(path):
    text = _read_text(path)
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except ValueError:
            return None


def _read_float(path):
    text = _read_text(path)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _find_hwmon_dir(device_path):
    """Return the first ``device/hwmon/hwmon*`` directory, or None."""
    hwmon_root = Path(device_path) / "hwmon"
    if not hwmon_root.is_dir():
        return None
    try:
        candidates = sorted(
            entry for entry in hwmon_root.iterdir()
            if entry.name.startswith("hwmon") and entry.is_dir()
        )
    except OSError:
        return None
    return candidates[0] if candidates else None


def _hwmon_int(device_path, filename):
    hwmon_dir = _find_hwmon_dir(device_path)
    if hwmon_dir is None:
        return None
    return _read_int(hwmon_dir / filename)


def _vram_percent(device_path):
    device_path = Path(device_path)
    for used_name, total_name in _MEMORY_FILE_PAIRS:
        used = _read_int(device_path / used_name)
        total = _read_int(device_path / total_name)
        if used is not None and total:
            return used / total * 100.0
    return None


def _sysfs_metrics(device_path):
    """Read all metrics for one sysfs-discovered device.

    Every missing/unreadable file yields ``None`` for that metric only.
    """
    device_path = Path(device_path)
    temp_millidegrees = _hwmon_int(device_path, "temp1_input")
    power_microwatts = _hwmon_int(device_path, "power1_average")
    return {
        "util": _read_int(device_path / "gpu_busy_percent"),
        "vram_percent": _vram_percent(device_path),
        "temp": (temp_millidegrees // 1000
                 if temp_millidegrees is not None else None),
        "power": (power_microwatts / 1_000_000
                  if power_microwatts is not None else None),
        "fan": _hwmon_int(device_path, "fan1_input"),
    }


def _discover_sysfs(sysfs_root):
    """Return discovery descriptors for AMD/Intel cards under a root."""
    root = Path(sysfs_root)
    if not root.is_dir():
        return []
    try:
        cards = sorted(
            entry for entry in root.iterdir()
            if entry.name.startswith("card") and entry.is_dir()
        )
    except OSError:
        return []

    descriptors = []
    for card in cards:
        device_path = card / "device"
        if not device_path.is_dir():
            continue
        vendor = _read_text(device_path / "vendor")
        if vendor is None:
            continue
        vendor = vendor.lower()
        if vendor not in _VENDOR_NAMES:
            continue
        name = _read_text(device_path / "product_name")
        if not name:
            name = "%s GPU %s" % (_VENDOR_NAMES[vendor].capitalize(),
                                  card.name)
        descriptors.append({
            "vendor": _VENDOR_NAMES[vendor],
            "name": name,
            "device_path": str(device_path),
        })
    return descriptors


def _nvidia_name(device, index):
    for attr in ("name", "product_name", "device_name"):
        if hasattr(device, attr):
            value = getattr(device, attr)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    continue
            if value:
                return str(value)
    return "NVIDIA GPU %d" % index


def _safe_number(callable_):
    """Call a zero-arg method; return a number or None on any failure."""
    try:
        value = callable_()
    except Exception:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _nvidia_metrics(device):
    # nvitop reports milliwatts; the dashboard uses watts.
    power_mw = _safe_number(device.power_usage)
    return {
        "util": _safe_number(device.gpu_utilization),
        "vram_percent": _safe_number(device.memory_percent),
        "temp": _safe_number(device.temperature),
        "power": power_mw / 1000 if power_mw is not None else None,
        "fan": _safe_number(device.fan_speed),
    }


def _discover_nvidia():
    """Return NVIDIA descriptors, or [] if nvitop is unavailable."""
    try:
        import nvitop
    except Exception:
        return []
    try:
        devices = nvitop.Device.all()
    except Exception:
        return []
    if not devices:
        return []
    return [
        {
            "vendor": "nvidia",
            "name": _nvidia_name(device, index),
            "_device": device,
        }
        for index, device in enumerate(devices)
    ]


def _discover_devices(sysfs_root, include_nvidia=True):
    if include_nvidia:
        return _discover_nvidia() + _discover_sysfs(sysfs_root)
    return _discover_sysfs(sysfs_root)


def _cached_devices(sysfs_root, use_cache, cache_ttl, include_nvidia=True):
    key = (str(sysfs_root), include_nvidia)
    if not use_cache:
        return _discover_devices(sysfs_root, include_nvidia=include_nvidia)
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry is not None and now - entry[0] < cache_ttl:
            return entry[1]
    descriptors = _discover_devices(sysfs_root, include_nvidia=include_nvidia)
    with _cache_lock:
        _cache[key] = (time.monotonic(), descriptors)
    return descriptors


def _descriptor_to_gpu(descriptor):
    gpu = {
        "vendor": descriptor["vendor"],
        "name": descriptor["name"],
        "util": None,
        "vram_percent": None,
        "temp": None,
        "power": None,
        "fan": None,
    }
    if descriptor["vendor"] == "nvidia":
        gpu.update(_nvidia_metrics(descriptor["_device"]))
    else:
        gpu.update(_sysfs_metrics(descriptor["device_path"]))
    return gpu


def get_gpus(sysfs_root=DEFAULT_SYSFS_ROOT, use_cache=True,
             cache_ttl=CACHE_TTL, include_nvidia=True):
    """Return a list of plain dicts, one per discovered GPU.

    Each dict has keys ``vendor``, ``name``, ``util``,
    ``vram_percent``, ``temp``, ``power`` and ``fan``; unavailable
    metrics are ``None``.  ``sysfs_root`` is injectable so tests can
    point at a fake ``/sys/class/drm`` tree.  Pass
    ``use_cache=False`` (or call :func:`clear_cache`) to force a fresh
    discovery scan.  Pass ``include_nvidia=False`` to skip NVIDIA
    discovery entirely (e.g. tests using a fake sysfs root).
    """
    descriptors = _cached_devices(sysfs_root, use_cache, cache_ttl,
                                  include_nvidia=include_nvidia)
    return [_descriptor_to_gpu(descriptor) for descriptor in descriptors]


def discover_gpus(sysfs_root=DEFAULT_SYSFS_ROOT, use_cache=True,
                  cache_ttl=CACHE_TTL, include_nvidia=True):
    """Return cached discovery descriptors (vendor, name, path).

    This is the discovery half of :func:`get_gpus`; metric values are
    intentionally not included.  NVIDIA descriptors carry the raw
    ``nvitop`` device object under the ``_device`` key.  Pass
    ``include_nvidia=False`` to skip NVIDIA discovery entirely.
    """
    return _cached_devices(sysfs_root, use_cache, cache_ttl,
                           include_nvidia=include_nvidia)
