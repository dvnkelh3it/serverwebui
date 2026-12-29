import os
import re
from glob import glob
from subprocess import run, check_output, STDOUT, PIPE
from zpool_status import ZPool

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

_disk_label_cache = {}


def clear_disk_label_cache():
    """Drop every cached disk label (mainly useful for tests)."""
    _disk_label_cache.clear()


def _default_runner(argv):
    return run(argv, capture_output=True, text=True, check=False)


def _runner_stdout(runner, argv):
    """Run ``runner(argv)`` and return its stdout as str, or None on failure.

    The runner is a subprocess.run-compatible callable taking a single
    argv list and returning either a str/bytes payload or an object with
    ``stdout``/``returncode`` attributes. Any exception, a non-zero
    return code or a missing stdout is treated as a failure.
    """
    try:
        result = runner(argv)
    except Exception:
        return None
    if result is None:
        return None
    if isinstance(result, (str, bytes)):
        return result.decode(errors="ignore") if isinstance(result, bytes) else result
    if getattr(result, "returncode", 0) not in (0, None):
        return None
    stdout = getattr(result, "stdout", "")
    if isinstance(stdout, bytes):
        return stdout.decode(errors="ignore")
    return stdout if isinstance(stdout, str) else None


def _first_line(output):
    for line in output.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _by_uuid_label(name, by_uuid_root="/dev/disk/by-uuid"):
    try:
        entries = sorted(glob(os.path.join(by_uuid_root, "*")))
    except Exception:
        return None
    for entry in entries:
        try:
            target = os.path.basename(os.path.realpath(entry))
        except Exception:
            continue
        if target == name or (target.startswith(name) and target[len(name):].isdigit()):
            return "UUID:" + os.path.basename(entry)
    return None


def resolve_disk_label(name, runner=None, by_uuid_root="/dev/disk/by-uuid"):
    """Resolve a short device name (e.g. ``sda``) to a full label.

    UUID-like names are returned as-is. Otherwise ``lsblk`` MODEL/SERIAL
    is tried first, then ``blkid`` UUID, then ``<by_uuid_root>/*``
    symlink resolution. Any failure or empty result falls back to the
    short name. Results are cached in a module-level dict.
    """
    if not isinstance(name, str) or not name:
        return name
    if name in _disk_label_cache:
        return _disk_label_cache[name]
    if _UUID_RE.match(name):
        _disk_label_cache[name] = name
        return name

    if runner is None:
        runner = _default_runner
    device = "/dev/" + name

    output = _runner_stdout(runner, ["lsblk", "-dn", "-o", "MODEL,SERIAL", device])
    if output:
        label = " ".join(_first_line(output).split())
        if label:
            _disk_label_cache[name] = label
            return label

    output = _runner_stdout(runner, ["blkid", "-s", "UUID", "-o", "value", device])
    if output:
        uuid = _first_line(output).split()[0] if _first_line(output).split() else ""
        if uuid:
            label = "UUID:" + uuid
            _disk_label_cache[name] = label
            return label

    label = _by_uuid_label(name, by_uuid_root=by_uuid_root)
    if label:
        _disk_label_cache[name] = label
        return label

    _disk_label_cache[name] = name
    return name


def rewrite_disk_names(node, runner=None, by_uuid_root="/dev/disk/by-uuid"):
    """Recursively rewrite ``name`` of every ``type == "device"`` dict.

    In place; returns ``node`` for convenience. Dicts/lists without a
    device entry are left untouched.
    """
    if isinstance(node, dict):
        if node.get("type") == "device" and isinstance(node.get("name"), str):
            node["name"] = resolve_disk_label(node["name"], runner=runner,
                                              by_uuid_root=by_uuid_root)
        for value in list(node.values()):
            rewrite_disk_names(value, runner=runner,
                               by_uuid_root=by_uuid_root)
    elif isinstance(node, (list, tuple)):
        for item in node:
            rewrite_disk_names(item, runner=runner,
                               by_uuid_root=by_uuid_root)
    return node


def zfscheck(pool: str, display: str = "short", runner=None,
             by_uuid_root="/dev/disk/by-uuid"):
    status = ZPool(check_name=True, name=pool).get_status()
    if display == "full":
        rewrite_disk_names(status, runner=runner,
                           by_uuid_root=by_uuid_root)
    return status

def getpoolinfo(pool: str):
    return check_output(f'zpool list {pool} -H', shell=True, universal_newlines=True).split()

def poolname():
    command = run('zpool list -Ho name', shell=True, encoding='cp850', stdout=PIPE, stderr=STDOUT)

    if command.returncode == 0:
        pools = command.stdout.strip().split('\n')
    else:
        pools = command.returncode

    return pools
#by Riccardo Luongo, 06/06/2025
