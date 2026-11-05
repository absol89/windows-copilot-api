"""Tests for server startup configuration."""

import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from server import app
from server.api import _account_capabilities, chat_completions
from server.schemas import ChatCompletionRequest, ChatMessage


class ServerStartupTests(unittest.TestCase):
    def test_health_account_fingerprint_is_opaque_and_account_specific(self):
        from copilot.capabilities import account_fingerprint
        auth = { "tenant": "tenant-a", "oid": "person-a", "access_token": "SECRET", "expires_at": 99999999999 }
        with patch("server.api.read_cached_auth", return_value=auth):
            capabilities = _account_capabilities()
        self.assertEqual(capabilities["account_fingerprint"], account_fingerprint(auth))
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
        send.assert_called_once_with("Continue", conversation_id=ms_id, model="copilot",
                                    expected_account_fingerprint=account)
        self.assertEqual(response["conversation_id"], ms_id)
    @patch("uvicorn.run")
    @patch("copilot.auth.load_auth")
    def test_uses_default_address(self, _load_auth, run):
        with patch.dict(os.environ, {}, clear=True):
            app()

        self.assertEqual(run.call_args.kwargs["host"], "127.0.0.1")
        self.assertEqual(run.call_args.kwargs["port"], 8000)

    @patch("uvicorn.run")
    @patch("copilot.auth.load_auth")
    def test_uses_address_from_environment(self, _load_auth, run):
        with patch.dict(os.environ, {"HOST": "0.0.0.0", "PORT": "8080"}, clear=True):
            app()

        self.assertEqual(run.call_args.kwargs["host"], "0.0.0.0")
        self.assertEqual(run.call_args.kwargs["port"], 8080)

    @patch("uvicorn.run")
    @patch("copilot.auth.load_auth")
    def test_explicit_address_takes_precedence(self, _load_auth, run):
        with patch.dict(os.environ, {"HOST": "0.0.0.0", "PORT": "8080"}, clear=True):
            app(host="localhost", port=0)

        self.assertEqual(run.call_args.kwargs["host"], "localhost")
        self.assertEqual(run.call_args.kwargs["port"], 0)


if __name__ == "__main__":
    unittest.main()
