"""Stdlib-only tests for docker_api.py.

Run with:  python3 -m unittest discover -s tests

The Docker Engine is faked by injecting a stub HTTP connection that
records requests and returns canned JSON, so no real daemon (and no
third-party Docker SDK) is needed.
"""

import http.client
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import docker_api


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self):
        return self._body


class FakeConnection:
    """Records requests; serves canned (method, path) -> (status, payload)."""

    def __init__(self, responses=None, raise_on_request=False):
        self.requests = []
        self.responses = responses or {}
        self.raise_on_request = raise_on_request

    def request(self, method, url, body=None, headers=None):
        self.requests.append((method, url))
        if self.raise_on_request:
            raise ConnectionError("no Docker daemon")

    def getresponse(self):
        method, url = self.requests[-1]
        result = self.responses.get((method, url), (404, {"message": "not found"}))
        if isinstance(result, Exception):
            raise result
        status, payload = result
        return FakeResponse(status, payload)

    def close(self):
        pass


def _container_payload():
    return [
        {
            "Id": "a1b2c3d4e5f6" + "0" * 52,
            "Names": ["/web"],
            "Image": "nginx:latest",
            "State": "running",
            "Status": "Up 2 hours",
            "Ports": [{"PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"}],
            "Created": 1700000000,
        },
        {
            "Id": "f" * 64,
            "Names": ["/db"],
            "Image": "postgres:16",
            "State": "exited",
            "Status": "Exited (0) 3 days ago",
            "Ports": [],
            # No Created: must normalize to None.
        },
    ]


class ListContainersTests(unittest.TestCase):
    def test_normalizes_fields_and_strips_leading_slash(self):
        fake = FakeConnection({
            ("GET", "/containers/json?all=1"): (200, _container_payload()),
        })
        result = docker_api.list_containers(connection=fake)

        self.assertEqual(fake.requests, [("GET", "/containers/json?all=1")])
        self.assertEqual(len(result), 2)

        web = result[0]
        self.assertEqual(set(web), {"id", "name", "image", "state", "status", "ports", "created"})
        self.assertEqual(web["id"], "a1b2c3d4e5f6")
        self.assertEqual(len(web["id"]), 12)
        self.assertEqual(web["name"], "web")
        self.assertEqual(web["image"], "nginx:latest")
        self.assertEqual(web["state"], "running")
        self.assertEqual(web["status"], "Up 2 hours")
        self.assertEqual(web["ports"], "8080->80/tcp")
        self.assertEqual(web["created"], "2023-11-14T22:13:20+00:00")

        db = result[1]
        self.assertEqual(db["id"], "f" * 12)
        self.assertEqual(db["name"], "db")
        self.assertEqual(db["state"], "exited")
        self.assertEqual(db["ports"], "")
        self.assertIsNone(db["created"])

    def test_all_false_uses_all_0(self):
        fake = FakeConnection({
            ("GET", "/containers/json?all=0"): (200, []),
        })
        self.assertEqual(docker_api.list_containers(all=False, connection=fake), [])
        self.assertEqual(fake.requests, [("GET", "/containers/json?all=0")])


class ContainerActionTests(unittest.TestCase):
    def test_rejects_non_whitelisted_action_without_calling_connection(self):
        fake = FakeConnection()
        with self.assertRaises(ValueError):
            docker_api.container_action("a1b2c3d4e5f6", "exec", connection=fake)
        self.assertEqual(fake.requests, [])

    def test_actions_map_to_correct_method_and_path(self):
        cases = {
            "start": ("POST", "/containers/abc123/start"),
            "stop": ("POST", "/containers/abc123/stop"),
            "restart": ("POST", "/containers/abc123/restart"),
            "pause": ("POST", "/containers/abc123/pause"),
            "unpause": ("POST", "/containers/abc123/unpause"),
            "remove": ("DELETE", "/containers/abc123?force=0&v=0"),
        }
        for action, expected in cases.items():
            with self.subTest(action=action):
                fake = FakeConnection({expected: (204, "")})
                self.assertTrue(docker_api.container_action("abc123", action, connection=fake))
                self.assertEqual(fake.requests, [expected])


class DockerAvailableTests(unittest.TestCase):
    def test_returns_false_when_connection_raises(self):
        fake = FakeConnection(raise_on_request=True)
        self.assertFalse(docker_api.docker_available(connection=fake))

    def test_returns_true_on_ping_200(self):
        fake = FakeConnection({("GET", "/_ping"): (200, "OK")})
        self.assertTrue(docker_api.docker_available(connection=fake))
        self.assertEqual(fake.requests, [("GET", "/_ping")])


class GetContainerStatsTests(unittest.TestCase):
    def test_stats_percentages_and_tolerates_missing_stats(self):
        stats = {
            "name": "/web",
            "cpu_stats": {
                "cpu_usage": {"total_usage": 200},
                "system_cpu_usage": 1000,
                "online_cpus": 2,
            },
            "precpu_stats": {
                "cpu_usage": {"total_usage": 100},
                "system_cpu_usage": 500,
            },
            "memory_stats": {"usage": 256, "limit": 1024},
        }
        fake = FakeConnection({
            ("GET", "/containers/json?all=1"): (200, _container_payload()),
            ("GET", "/containers/a1b2c3d4e5f6/stats?stream=0"): (200, stats),
            # Second container: no stats endpoint -> 404, must keep None.
            ("GET", "/containers/" + "f" * 12 + "/stats?stream=0"): (404, {}),
        })
        result = docker_api.get_container_stats(connection=fake)

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["name"], "web")
        self.assertAlmostEqual(result[0]["cpu_percent"], 40.0)
        self.assertAlmostEqual(result[0]["mem_percent"], 25.0)
        self.assertIsNone(result[1]["cpu_percent"])
        self.assertIsNone(result[1]["mem_percent"])


class ConnectionClassTests(unittest.TestCase):
    def test_unix_connection_is_http_connection_with_default_socket(self):
        self.assertTrue(issubclass(docker_api.DockerUnixHTTPConnection, http.client.HTTPConnection))
        self.assertEqual(docker_api.DOCKER_SOCKET, "/var/run/docker.sock")


if __name__ == "__main__":
    unittest.main()
