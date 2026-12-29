"""Provider-agnostic metrics collectors.

This module is the single source of truth for the dashboard's live
metrics.  ``main.py``'s legacy HTTP endpoints and the ``/ws/metrics``
WebSocket (and the optional QUIC server) all delegate here, so a
provider failure degrades to ``None`` (or an empty collection, for the
list-shaped collectors in :func:`snapshot`) instead of raising.

Every third-party import (``psutil``, ``gpu``, ``storage``,
``subprocess``) is lazy, inside the function that needs it, so this
module imports cleanly on a machine without those packages installed.
"""

import time

# interface -> (bytes_recv, bytes_sent, monotonic timestamp) of the
# most recent reading, used to diff successive netio samples without
# sleeping between them.
_previous_netio = {}


def _field(obj, name, default=None):
    """Read ``name`` from an attribute-bearing or mapping object."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _format_rate(value):
    """Format a bytes-per-second rate like the legacy ``/netio`` did.

    ``<1024`` -> ``"512B/s"``, below 1 MiB -> ``"2.0KiB/s"``,
    below 1 GiB -> ``"MiB/s"``, otherwise ``"GiB/s"``.
    """
    if value < 1024:
        return f"{int(value)}B/s"
    if value < 1048576:
        return str(round(value / 1024, 2)) + "KiB/s"
    if value < 1073741824:
        return str(round(value / 1048576, 2)) + "MiB/s"
    return str(round(value / 1073741824, 2)) + "GiB/s"


def cpu_util():
    """Return current CPU utilisation percent, or ``None`` on failure."""
    try:
        import psutil

        return psutil.cpu_percent(interval=0)
    except Exception:
        return None


def ram_util():
    """Return RAM utilisation percent, or ``None`` on failure."""
    try:
        import psutil

        vm = psutil.virtual_memory()
    except Exception:
        return None
    # psutil's virtual_memory tuple carries the percent at index 2;
    # fall back to the ``percent`` attribute / dict key for other
    # representations.
    try:
        return vm[2]
    except Exception:
        value = _field(vm, "percent")
        if value is None and isinstance(vm, dict):
            value = vm.get("percent")
        return value


def gpu_metrics():
    """Return GPU metrics as dict-of-lists, or ``None`` on failure.

    Keys are ``util``, ``vram_percent``, ``temp``, ``power`` and
    ``fan``; each value is a list with one entry per GPU reported by
    :func:`gpu.get_gpus`, preserving ``None`` for unavailable metrics
    (callers render those as ``"NaN"``).
    """
    try:
        import gpu

        gpus = gpu.get_gpus()
    except Exception:
        return None
    if gpus is None:
        return None
    return {
        "util": [_field(g, "util") for g in gpus],
        "vram_percent": [_field(g, "vram_percent") for g in gpus],
        "temp": [_field(g, "temp") for g in gpus],
        "power": [_field(g, "power") for g in gpus],
        "fan": [_field(g, "fan") for g in gpus],
    }


def cpu_temp():
    """Return the CPU temperature in whole degrees, or ``None``."""
    try:
        import psutil

        temps = psutil.sensors_temperatures()
        if not temps:
            return None
        entries = _field(temps, "coretemp") if not isinstance(temps, dict) else temps.get("coretemp")
        if not entries:
            return None
        entry = entries[0]
        current = _field(entry, "current")
        if current is None and isinstance(entry, (list, tuple)) and len(entry) > 1:
            current = entry[1]
        if current is None:
            return None
        return int(current)
    except Exception:
        return None


def cpu_power():
    """Return CPU package power (turbostat ``PkgWatt``), or ``None``.

    Keeps the exact shell command and parsing of the legacy
    ``/cpu_pwr`` endpoint: the second line, lower-cased, with spaces
    removed.
    """
    try:
        import subprocess

        raw = subprocess.check_output(
            "turbostat --Summary --quiet --show PkgWatt --interval 1 -n1 | sed -n '2p'",
            shell=True,
            encoding='cp850',
        ).lower().split('\n')[0]
        return "".join(char for char in raw if char != " ")
    except Exception:
        return None


def fans(group="all"):
    """Return the system fan list as a list of tuples, or ``None``.

    ``group == "active"`` keeps only fans whose RPM (index 1) is
    non-zero; any other group (``"all"``) returns every fan.  The
    shape matches the legacy ``/system_fans_speed`` endpoint, which
    flattens ``psutil.sensors_fans()`` the same way.
    """
    try:
        import psutil

        sensors = psutil.sensors_fans()
    except Exception:
        return None
    if not sensors:
        return []
    try:
        fan_list = []
        for key in sensors:
            for fan in sensors[key]:
                fan_list.append(tuple(fan))
    except Exception:
        return None
    if group == "active":
        active = []
        for fan in fan_list:
            try:
                rpm = fan[1]
            except Exception:
                continue
            if rpm != 0:
                active.append(fan)
        return active
    return fan_list


def netio_rate(interface):
    """Return ``[down, up]`` rate strings for ``interface``, or ``None``.

    Successive ``psutil.net_io_counters(pernic=True, nowrap=True)``
    readings are diffed against the module-level cached previous
    reading for this interface; no sleep is performed.  The first
    reading only establishes the baseline and returns
    ``["0B/s", "0B/s"]``.  Rates are divided by the elapsed time,
    clamped to at least one second so closely-spaced samples (and
    tests) report diff-per-second.
    """
    try:
        import psutil

        counters = psutil.net_io_counters(pernic=True, nowrap=True)
        if interface not in counters:
            return None
        counter = counters[interface]
        down_counter = _field(counter, "bytes_recv")
        up_counter = _field(counter, "bytes_sent")
        if down_counter is None or up_counter is None:
            return None
        now = time.monotonic()
    except Exception:
        return None
    previous = _previous_netio.get(interface)
    _previous_netio[interface] = (down_counter, up_counter, now)
    if previous is None:
        return ["0B/s", "0B/s"]
    elapsed = now - previous[2]
    interval = max(elapsed, 1.0)
    return [
        _format_rate((down_counter - previous[0]) / interval),
        _format_rate((up_counter - previous[1]) / interval),
    ]


def storage_usage():
    """Return storage usage by delegating to :func:`storage.get_storage_usage`.

    Returns ``None`` if the provider raises.
    """
    try:
        import storage

        return storage.get_storage_usage()
    except Exception:
        return None


def _safe(func, default):
    """Call ``func``; return ``default`` if it raises."""
    try:
        return func()
    except Exception:
        return default


def _gpus():
    try:
        import gpu

        gpus = gpu.get_gpus()
        if gpus is None:
            return []
        return list(gpus)
    except Exception:
        return []


def _fans_all():
    result = _safe(lambda: fans("all"), [])
    return result if result is not None else []


def _storage():
    result = _safe(storage_usage, [])
    return result if result is not None else []


def snapshot(interface=None, **kwargs):
    """Return one JSON-serializable snapshot dict; never raises.

    Keys: ``cpu``, ``ram``, ``gpus`` (list of dicts, as returned by
    :func:`gpu.get_gpus`), ``cpu_temp``, ``cpu_power``, ``fans_all``
    and ``storage``.  ``netio`` is included only when an interface is
    passed (positionally or as ``interface=`` / ``netio_interface=``).
    Each collector is guarded individually, so a failing provider
    degrades its key to ``None`` (or ``[]`` for list keys) while the
    rest of the snapshot still returns.
    """
    if interface is None and "netio_interface" in kwargs:
        interface = kwargs["netio_interface"]
    result = {
        "cpu": _safe(cpu_util, None),
        "ram": _safe(ram_util, None),
        "gpus": _gpus(),
        "cpu_temp": _safe(cpu_temp, None),
        "cpu_power": _safe(cpu_power, None),
        "fans_all": _fans_all(),
        "storage": _storage(),
    }
    if interface is not None:
        result["netio"] = _safe(lambda: netio_rate(interface), None)
    return result
