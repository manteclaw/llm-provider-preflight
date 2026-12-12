#!/usr/bin/env python3
"""Tests for preflight.py against a local mock provider.

The mock is a real HTTP server on an ephemeral localhost port, so the
tests exercise the real transport: the probe POSTs /chat/completions and
the mock answers by model name —
  "good-model"  -> 200 with choices
  "nocap-model" -> 503 {"error": {"code": "no_capacity"}}
  "auth-model"  -> 401 unless Authorization is "Bearer test-key-123"
  anything else -> 404
"""
import importlib.util
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "preflight", os.path.join(HERE, "..", "preflight.py")
)
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)


class MockProvider(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        model = payload.get("model")
        if model == "good-model":
            body, code = {"choices": [{"message": {"content": "pong"}}]}, 200
        elif model == "nocap-model":
            body, code = {"error": {"code": "no_capacity"}}, 503
        elif model == "auth-model":
            if self.headers.get("Authorization") == "Bearer test-key-123":
                body, code = {"choices": [{"message": {"content": "pong"}}]}, 200
            else:
                body, code = {"error": {"message": "invalid key"}}, 401
        else:
            body, code = {"error": {"message": "model not found"}}, 404
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TestPreflightAgainstMock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), MockProvider)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def provider(self, model, **extra):
        return {"name": model, "base_url": self.base, "model": model, **extra}

    def test_good_provider_passes(self):
        result = preflight.probe_provider(self.provider("good-model"), environ={})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["class"], "ok")

    def test_no_capacity_is_its_own_class(self):
        result = preflight.probe_provider(self.provider("nocap-model"), environ={})
        self.assertFalse(result["ok"])
        self.assertEqual(result["class"], "no_capacity")

    def test_unknown_model_is_not_found(self):
        result = preflight.probe_provider(self.provider("ghost-model"), environ={})
        self.assertEqual(result["class"], "not_found")

    def test_key_comes_from_environment_only(self):
        provider = self.provider("auth-model", api_key_env="TEST_PROVIDER_KEY")
        missing = preflight.probe_provider(provider, environ={})
        self.assertEqual(missing["class"], "missing_key")
        present = preflight.probe_provider(
            provider, environ={"TEST_PROVIDER_KEY": "test-key-123"})
        self.assertTrue(present["ok"], present)
        wrong = preflight.probe_provider(
            provider, environ={"TEST_PROVIDER_KEY": "nope"})
        self.assertEqual(wrong["class"], "auth")

    def test_require_mode_blocks_on_required_failure(self):
        config = {"providers": [
            self.provider("good-model"),
            self.provider("nocap-model"),
        ]}
        _results, code = preflight.run_preflight(config, environ={})
        self.assertEqual(code, 1)

    def test_require_mode_ignores_optional_failure(self):
        config = {"providers": [
            self.provider("good-model"),
            self.provider("nocap-model", required=False),
        ]}
        _results, code = preflight.run_preflight(config, environ={})
        self.assertEqual(code, 0)

    def test_any_mode_passes_with_one_survivor(self):
        config = {"providers": [
            self.provider("nocap-model"),
            self.provider("good-model"),
        ]}
        _results, code = preflight.run_preflight(config, mode="any", environ={})
        self.assertEqual(code, 0)
        config["providers"] = [self.provider("nocap-model")]
        _results, code = preflight.run_preflight(config, mode="any", environ={})
        self.assertEqual(code, 1)

    def test_unreachable_provider_is_network_class(self):
        provider = {"name": "dead", "base_url": "http://127.0.0.1:1/v1",
                    "model": "good-model", "timeout_seconds": 2}
        result = preflight.probe_provider(provider, environ={})
        self.assertFalse(result["ok"])
        self.assertEqual(result["class"], "network")


class TestClassify(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(preflight.classify(200, '{"choices": [1]}')[1], "ok")
        self.assertEqual(preflight.classify(200, '{"nope": true}')[1], "bad_response")
        self.assertEqual(preflight.classify(200, "not json")[1], "bad_response")
        self.assertEqual(preflight.classify(403, "")[1], "auth")
        self.assertEqual(preflight.classify(503, '{"error":"no_capacity"}')[1], "no_capacity")
        self.assertEqual(preflight.classify(503, '{"error":"other"}')[1], "upstream")
        self.assertEqual(preflight.classify(500, "")[1], "http_500")


if __name__ == "__main__":
    unittest.main()
