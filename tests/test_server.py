"""Tests for server startup configuration."""

import os
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from server import app
from server.api import _account_capabilities, chat_completions
from server.schemas import ChatCompletionRequest, ChatMessage


class ServerStartupTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {"COPILOT_GATEWAY_KEY": "k" * 64})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_health_account_fingerprint_is_opaque_and_account_specific(self):
        from copilot.capabilities import account_fingerprint, account_fingerprint_aliases
        auth = { "tenant": "tenant-a", "oid": "person-a", "anchor": "Oid:person-a@oauth-tenant",
                 "access_token": "SECRET", "expires_at": 99999999999 }
        with patch("server.api.read_cached_auth", return_value=auth):
            capabilities = _account_capabilities()
        self.assertEqual(capabilities["account_fingerprint"], account_fingerprint(auth))
        self.assertEqual(capabilities["account_fingerprint_aliases"], list(account_fingerprint_aliases(auth)))
        self.assertNotIn("SECRET", str(capabilities))
        self.assertNotIn("person-a", str(capabilities))

    def test_chat_endpoint_passes_upstream_id_and_account_guard_to_client(self):
        ms_id = "dddddddd-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        account = "a" * 64
        with patch("server.api._rate_limited_response", return_value=None), \
             patch("server.api.client.chat", return_value=SimpleNamespace(
                 text="done", conversation_id=ms_id
             )) as send:
            response = chat_completions(ChatCompletionRequest(
                model="copilot", messages=[ChatMessage(role="user", content="Continue")],
                conversation_id=ms_id, expected_account_fingerprint=account
            ))
        send.assert_called_once()
        self.assertEqual(send.call_args.args, ("Continue",))
        self.assertEqual(send.call_args.kwargs["conversation_id"], ms_id)
        self.assertEqual(send.call_args.kwargs["model"], "copilot")
        self.assertEqual(send.call_args.kwargs["expected_account_fingerprint"], account)
        self.assertRegex(send.call_args.kwargs["diagnostic_id"], r"^[a-f0-9]{12}$")
        self.assertEqual(response["conversation_id"], ms_id)

    def test_preflight_refusal_is_409_and_never_reported_as_uncertain(self):
        from copilot.client import PreflightRefused
        with patch("server.api._rate_limited_response", return_value=None),              patch("server.api.client.chat", side_effect=PreflightRefused("COPILOT_MODEL_ROUTE_UNVERIFIED: choose Auto")):
            response = chat_completions(ChatCompletionRequest(
                model="copilot", messages=[ChatMessage(role="user", content="x")]
            ))
        self.assertEqual(response.status_code, 409)
        self.assertIn("COPILOT_MODEL_ROUTE_UNVERIFIED", json.loads(response.body)["error"]["message"])

    def test_c14_gateway_health_and_safe_error_trace_without_token_leaks(self):
        from server.api import health
        with patch.dict(os.environ, {"COPILOT_DEBUG_LOG": "1"}), patch("server.api.read_cached_auth", return_value={
            "tenant": "work-tenant", "oid": "oid-secret", "access_token": "secret",
            "expires_at": 99999999999,
            "scenario": "OfficeWebIncludedCopilot", "license_type": "Starter",
        }):
            result = health()
            self.assertEqual(result["gateway_build"], "c28")
            self.assertTrue(result["diagnostics_enabled"])
        self.assertNotIn("oid-secret", json.dumps(result))

        with patch.dict(os.environ, {"COPILOT_DEBUG_LOG": "0"}):
            self.assertFalse(health()["diagnostics_enabled"])
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(health()["diagnostics_enabled"])

        with patch("server.api._rate_limited_response", return_value=None), \
             patch("server.api.client.chat", side_effect=RuntimeError(
                 "https://substrate.office.com/?access_token=TOP_SECRET_TOKEN"
             )):
            response = chat_completions(ChatCompletionRequest(
                model="copilot", messages=[ChatMessage(role="user", content="private input")]
            ))
        self.assertEqual(response.status_code, 502)
        payload = json.loads(response.body)["error"]
        self.assertRegex(payload["diagnostic_id"], r"^[a-f0-9]{12}$")
        self.assertIn(payload["diagnostic_id"], payload["message"])
        self.assertIn("COPILOT_UPSTREAM_FAILED", payload["message"])
        self.assertNotIn("TOP_SECRET_TOKEN", json.dumps(payload))
    @patch("uvicorn.run")
    @patch("copilot.auth.load_auth")
    def test_uses_default_address(self, _load_auth, run):
        with patch.dict(os.environ, {"COPILOT_GATEWAY_KEY": "k" * 64}, clear=True):
            app()

        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")
        self.assertEqual(run.call_args.kwargs["port"], 8000)

    @patch("uvicorn.run")
    @patch("copilot.auth.load_auth")
    def test_uses_address_from_environment(self, _load_auth, run):
        with patch.dict(os.environ, {"COPILOT_GATEWAY_KEY": "k" * 64, "HOST": "0.0.0.0", "PORT": "8080"}, clear=True):
            app()

        self.assertEqual(run.call_args.kwargs["host"], "0.0.0.0")
        self.assertEqual(run.call_args.kwargs["port"], 8080)

    @patch("uvicorn.run")
    @patch("copilot.auth.load_auth")
    def test_explicit_address_takes_precedence(self, _load_auth, run):
        with patch.dict(os.environ, {"COPILOT_GATEWAY_KEY": "k" * 64, "HOST": "0.0.0.0", "PORT": "8080"}, clear=True):
            app(host="localhost", port=0)

        self.assertEqual(run.call_args.kwargs["host"], "localhost")
        self.assertEqual(run.call_args.kwargs["port"], 0)


if __name__ == "__main__":
    unittest.main()
