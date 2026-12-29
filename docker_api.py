"""Stdlib-only Docker Engine client over the Unix socket.

Talks to the Docker Engine directly over ``/var/run/docker.sock`` using
``http.client`` with a custom ``HTTPConnection`` subclass that connects
via ``socket.AF_UNIX``. No third-party Docker SDK is required.

The socket path and the HTTP connection are injectable (module constants
and function parameters) so tests can fake the daemon without a real
Docker installation.
"""

import http.client
import json
import socket
from datetime import datetime, timezone

DOCKER_SOCKET = "/var/run/docker.sock"
SOCKET_PATH = DOCKER_SOCKET
DEFAULT_SOCKET_PATH = DOCKER_SOCKET

ALLOWED_ACTIONS = ("start", "stop", "restart", "pause", "unpause", "remove")
ACTIONS = ALLOWED_ACTIONS


class DockerUnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that connects over a Unix domain socket."""

    def __init__(self, socket_path=DOCKER_SOCKET, timeout=10, **kwargs):
        super().__init__("localhost", timeout=timeout, **kwargs)
        self.socket_path = socket_path or DOCKER_SOCKET

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


# Alias with a more generic name.
UnixSocketHTTPConnection = DockerUnixHTTPConnection


def _resolve_connection(conn_factory=None, socket_path=None, connection=None, **kwargs):
    """Return ``(connection, owned)``.

    ``connection`` is used as-is (injectable stub). ``conn_factory`` is
    called with the socket path, falling back to a no-argument call.
    Otherwise a real :class:`DockerUnixHTTPConnection` is created and
    flagged as owned so callers can close it.
    """
    # Accept a few alias spellings for the factory / connection.
    if connection is None:
        connection = kwargs.pop("conn", None) or kwargs.pop("http_connection", None)
    if conn_factory is None:
        conn_factory = (
            kwargs.pop("connection_factory", None)
            or kwargs.pop("factory", None)
            or kwargs.pop("make_connection", None)
            or kwargs.pop("client", None)
        )
    if connection is not None:
        return connection, False
    path = socket_path or DOCKER_SOCKET
    if conn_factory is not None:
        try:
            return conn_factory(path), False
        except TypeError:
            return conn_factory(), False
    return DockerUnixHTTPConnection(path), True


def _request(method, path, conn_factory=None, socket_path=None, connection=None,
             _connection=None, **kwargs):
    """Perform one request and return ``(status, body_bytes)``.

    When ``_connection`` is given it is reused (used by
    :func:`get_container_stats` across many requests); otherwise a
    connection is resolved per request and closed if we created it.
    """
    if _connection is not None:
        conn, owned = _connection, False
    else:
        conn, owned = _resolve_connection(
            conn_factory=conn_factory, socket_path=socket_path,
            connection=connection, **kwargs,
        )
    try:
        conn.request(method, path)
        response = conn.getresponse()
        body = response.read()
        status = getattr(response, "status", None)
        if status is None and hasattr(response, "getcode"):
            status = response.getcode()
        return status, body
    finally:
        if owned:
            try:
                conn.close()
            except Exception:
                pass


def _request_json(method, path, **kwargs):
    """Perform a request and return ``(status, parsed_json_or_None)``."""
    status, body = _request(method, path, **kwargs)
    if not body:
        return status, None
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    try:
        return status, json.loads(body)
    except (ValueError, TypeError):
        return status, None


def docker_available(conn_factory=None, socket_path=None, connection=None, **kwargs):
    """Ping the Docker Engine; return False on any error."""
    try:
        status, _ = _request("GET", "/_ping", conn_factory=conn_factory,
                             socket_path=socket_path, connection=connection, **kwargs)
        return status is not None and 200 <= status < 300
    except Exception:
        return False


def _format_ports(ports):
    """Render a Docker ``Ports`` value as a human-readable string."""
    if not ports:
        return ""
    if isinstance(ports, str):
        return ports
    parts = []
    for entry in ports:
        if isinstance(entry, str):
            parts.append(entry)
            continue
        if not isinstance(entry, dict):
            continue
        private = entry.get("PrivatePort")
        public = entry.get("PublicPort")
        ptype = entry.get("Type", "")
        if public:
            text = f"{public}->{private}/{ptype}" if ptype else f"{public}->{private}"
        elif private:
            text = f"{private}/{ptype}" if ptype else str(private)
        else:
            continue
        parts.append(text)
    return ", ".join(parts)


def _format_created(created):
    """Convert an epoch ``Created`` value to an ISO string, else None."""
    if created is None or created == 0:
        return None
    if isinstance(created, (int, float)):
        try:
            return datetime.fromtimestamp(created, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(created, str):
        return created or None
    return None


def _normalize_container(raw):
    if not isinstance(raw, dict):
        return None
    names = raw.get("Names") or []
    if isinstance(names, list) and names:
        name = names[0]
    else:
        name = raw.get("Name") or ""
    if isinstance(name, str) and name.startswith("/"):
        name = name[1:]
    return {
        "id": (raw.get("Id") or "")[:12],
        "name": name,
        "image": raw.get("Image") or "",
        "state": raw.get("State") or "",
        "status": raw.get("Status") or "",
        "ports": _format_ports(raw.get("Ports")),
        "created": _format_created(raw.get("Created")),
    }


def list_containers(all=True, conn_factory=None, socket_path=None, connection=None, **kwargs):
    """Return normalized container dicts from ``GET /containers/json``."""
    query = "all=1" if all else "all=0"
    status, data = _request_json("GET", f"/containers/json?{query}",
                                 conn_factory=conn_factory,
                                 socket_path=socket_path, connection=connection, **kwargs)
    if status is None or not (200 <= status < 300):
        raise RuntimeError(f"Docker list containers failed with status {status}")
    if not isinstance(data, list):
        return []
    result = []
    for raw in data:
        normalized = _normalize_container(raw)
        if normalized is not None:
            result.append(normalized)
    return result


def _stats_percentages(payload):
    """Extract ``(cpu_percent, mem_percent)`` from a stats payload."""
    cpu_percent = None
    mem_percent = None
    if isinstance(payload, dict):
        try:
            cpu_stats = payload.get("cpu_stats") or {}
            precpu_stats = payload.get("precpu_stats") or {}
            cpu_delta = ((cpu_stats.get("cpu_usage") or {}).get("total_usage", 0)
                         - (precpu_stats.get("cpu_usage") or {}).get("total_usage", 0))
            system_delta = (cpu_stats.get("system_cpu_usage", 0)
                            - precpu_stats.get("system_cpu_usage", 0))
            online_cpus = cpu_stats.get("online_cpus") or 1
            if cpu_delta and system_delta:
                cpu_percent = (cpu_delta / system_delta) * online_cpus * 100
        except Exception:
            cpu_percent = None
        try:
            memory_stats = payload.get("memory_stats") or {}
            usage = memory_stats.get("usage")
            limit = memory_stats.get("limit")
            if usage is not None and limit:
                mem_percent = (usage / limit) * 100
        except Exception:
            mem_percent = None
    return cpu_percent, mem_percent


def get_container_stats(conn_factory=None, socket_path=None, connection=None, **kwargs):
    """Return normalized containers with ``cpu_percent``/``mem_percent``.

    Lists containers (``all=1``) then fetches per-container stats with
    ``stream=0``. Containers whose stats are unavailable keep
    ``cpu_percent`` and ``mem_percent`` as ``None``.
    """
    # Resolve once so an injected connection / factory is reused.
    conn, owned = _resolve_connection(conn_factory=conn_factory,
                                      socket_path=socket_path,
                                      connection=connection, **kwargs)
    try:
        # Do the list request directly on the resolved connection.
        status, data = _request_json("GET", "/containers/json?all=1", _connection=conn)
        if status is None or not (200 <= status < 300):
            raise RuntimeError(f"Docker list containers failed with status {status}")
        normalized_list = []
        if isinstance(data, list):
            for raw in data:
                normalized = _normalize_container(raw)
                if normalized is not None:
                    normalized_list.append(normalized)

        results = []
        for container in normalized_list:
            entry = dict(container)
            entry["cpu_percent"] = None
            entry["mem_percent"] = None
            try:
                s_status, payload = _request_json(
                    "GET", f"/containers/{container['id']}/stats?stream=0",
                    _connection=conn,
                )
                if s_status is not None and 200 <= s_status < 300 and isinstance(payload, dict):
                    cpu_percent, mem_percent = _stats_percentages(payload)
                    entry["cpu_percent"] = cpu_percent
                    entry["mem_percent"] = mem_percent
            except Exception:
                pass
            results.append(entry)
        return results
    finally:
        if owned:
            try:
                conn.close()
            except Exception:
                pass


def container_action(container_id, action, conn_factory=None, socket_path=None,
                     connection=None, **kwargs):
    """Run a whitelisted action against a container.

    Raises :class:`ValueError` for any non-whitelisted action before
    any network call. Returns ``True`` on a 2xx response and raises
    :class:`RuntimeError` on a daemon error.
    """
    if action not in ALLOWED_ACTIONS:
        raise ValueError(f"Invalid container action: {action!r}")
    if action == "remove":
        method = "DELETE"
        path = f"/containers/{container_id}?force=0&v=0"
    else:
        method = "POST"
        path = f"/containers/{container_id}/{action}"
    status, body = _request(method, path, conn_factory=conn_factory,
                            socket_path=socket_path, connection=connection, **kwargs)
    if status is None or not (200 <= status < 300):
        detail = ""
        if body:
            try:
                detail = body.decode("utf-8", errors="replace")[:200]
            except Exception:
                detail = ""
        raise RuntimeError(
            f"Docker action '{action}' failed with status {status}"
            + (f": {detail}" if detail else "")
        )
    return True
