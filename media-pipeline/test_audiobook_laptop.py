#!/usr/bin/env python3
"""Deterministic tests for laptop executor detection and the local scaffold.

Run without a GPU, network access, TTS models, or third-party packages:
    python3 -m unittest test_audiobook_laptop.py -v
"""
import json
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import audiobook_laptop as laptop


class ExecutorDetectionTests(unittest.TestCase):
    def test_no_configured_executor_reports_scaffold_not_running(self):
        result = laptop.detect_laptop_executor({})
        self.assertEqual(result["status"], "not_configured")
        self.assertFalse(result["available"])
        self.assertTrue(result["scaffold"])
        self.assertEqual(result["endpoint"], laptop.DEFAULT_ENDPOINT)
        self.assertEqual(result["tts_location"], "laptop")
        self.assertTrue(result["deployment_required"])

    def test_configured_laptop_executor_is_detected_by_health(self):
        calls = []

        def health(endpoint, timeout):
            calls.append((endpoint, timeout))
            return {
                "service": laptop.SERVICE_NAME,
                "tts_location": "laptop",
                "status": "ok",
            }

        result = laptop.detect_laptop_executor(
            {"AUDIOBOOK_EXECUTOR_URL": "http://192.168.1.50:8197/",
             "AUDIOBOOK_EXECUTOR_TIMEOUT_S": "2"},
            health_fetcher=health)
        self.assertEqual(result["status"], "detected")
        self.assertTrue(result["available"])
        self.assertFalse(result["scaffold"])
        self.assertEqual(calls, [("http://192.168.1.50:8197", 2.0)])

    def test_matrix_and_public_endpoints_are_rejected(self):
        for url in ("http://matrix:8189", "http://matrix.local:9000",
                    "http://8.8.8.8:8197", "https://user:secret@localhost:8197"):
            with self.subTest(url=url), self.assertRaises(laptop.LaptopExecutorError):
                laptop.validate_executor_url(url)
        result = laptop.detect_laptop_executor(
            {"AUDIOBOOK_EXECUTOR_URL": "http://matrix:8189"})
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["available"])
        self.assertIn("Matrix", result["error"])

    def test_matrix_ip_and_dns_aliases_are_rejected(self):
        for url in ("http://192.168.4.55:8197", "http://matrix.local:9000"):
            with self.subTest(url=url), self.assertRaises(laptop.LaptopExecutorError):
                laptop.validate_executor_url(url)
        matrix_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                       ("192.168.4.55", 8197))]
        with patch.object(laptop.socket, "getaddrinfo", return_value=matrix_dns):
            with self.assertRaisesRegex(laptop.LaptopExecutorError, "Matrix"):
                laptop.validate_executor_url("http://laptop.example:8197")
        laptop_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                       ("192.168.1.50", 8197))]
        with patch.object(laptop.socket, "getaddrinfo", return_value=laptop_dns):
            self.assertEqual(laptop.validate_executor_url("http://laptop.example:8197"),
                             "http://laptop.example:8197")

    def test_nonfinite_executor_timeouts_are_unavailable(self):
        for value in ("nan", "inf", "-1"):
            with self.subTest(value=value):
                result = laptop.detect_laptop_executor({
                    "AUDIOBOOK_EXECUTOR_URL": "http://192.168.1.50:8197",
                    "AUDIOBOOK_EXECUTOR_TIMEOUT_S": value,
                })
                self.assertEqual(result["status"], "unavailable")
                self.assertFalse(result["available"])

    def test_unhealthy_configured_executor_does_not_claim_fallback(self):
        def unavailable(_endpoint, _timeout):
            raise laptop.LaptopExecutorError("connection refused")

        result = laptop.detect_laptop_executor(
            {"AUDIOBOOK_EXECUTOR_URL": "http://127.0.0.1:8197"},
            health_fetcher=unavailable)
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["available"])
        self.assertFalse(result["scaffold"])
        self.assertIn("connection refused", result["error"])


class LaptopWorkerScaffoldTests(unittest.TestCase):
    def setUp(self):
        self.server = laptop.create_server(port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint + path, data=data,
            headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_health_and_provider_catalog_declare_local_xtts_boundary(self):
        status, health = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["service"], laptop.SERVICE_NAME)
        self.assertEqual(health["tts_location"], "laptop")
        self.assertTrue(health["scaffold"])
        self.assertFalse(health["tts_executed"])
        status, catalog = self.request("/audiobook/providers")
        self.assertEqual(status, 200)
        xtts = next(p for p in catalog["providers"] if p["id"] == "xtts-v2")
        self.assertFalse(xtts["supports_style_prompt"])
        self.assertIsNone(xtts["style_parameter"])

    def test_narration_plan_never_sends_xtts_style_text(self):
        status, plan = self.request("/audiobook/narration-plan", {
            "provider": "xtts-v2",
            "style_prompt": "Whisper every word",
            "text": "Source text only.",
        })
        self.assertEqual(status, 200)
        self.assertEqual(plan["text"], "Source text only.")
        self.assertIsNone(plan["style_prompt"])
        self.assertIsNone(plan["style_parameter"])
        self.assertEqual(plan["narration_input"], "text")
        self.assertEqual(plan["style_application"]["status"], "unsupported")
        self.assertFalse(plan["style_application"]["applied"])
        self.assertFalse(plan["tts_executed"])
        self.assertEqual(plan["tts_location"], "laptop")

    def test_invalid_plan_and_unknown_routes_fail_cleanly(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/audiobook/narration-plan", {"text": "", "style_prompt": "calm"})
        self.assertEqual(caught.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/audiobook/narration-plan", {
                "provider": "cloud-tts", "text": "Must stay local."})
        self.assertEqual(caught.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/not-a-route")
        self.assertEqual(caught.exception.code, 404)

    def test_non_loopback_listener_is_refused(self):
        for host in ("0.0.0.0", "192.168.1.50", "example.invalid"):
            with self.subTest(host=host), self.assertRaises(laptop.LaptopExecutorError):
                laptop.create_server(host=host, port=0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
