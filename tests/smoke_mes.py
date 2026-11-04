"""Run against an already started MES: python3 tests/smoke_mes.py."""

import json
import os
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


class MesSmokeTest(unittest.TestCase):
    opener = build_opener(ProxyHandler({}))  # Local checks never need an egress proxy.

    def request(self, path, method="GET"):
        request = Request("http://127.0.0.1:8081" + path, method=method, headers={"Authorization": "Bearer " + os.environ.get("MES_SERVICE_TOKEN", "")})
        try:
            return self.opener.open(request, timeout=5)
        except HTTPError as response:
            return response

    def test_health(self):
        with self.request("/health") as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "application/json")
            self.assertEqual(json.load(response), {"service": "mes", "status": "up"})

    def test_unknown_paths(self):
        for path in ("/", "/missing", "/health/extra"):
            with self.subTest(path=path), self.request(path) as response:
                self.assertEqual(response.status, 404)
                self.assertEqual(json.load(response)["error"], "not_found")

    def test_unsupported_method(self):
        with self.request("/health", "POST") as response:
            self.assertEqual(response.status, 405)
            self.assertEqual(response.headers["Allow"], "GET")
            self.assertEqual(json.load(response)["error"], "method_not_allowed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
