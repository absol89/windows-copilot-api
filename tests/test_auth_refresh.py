"""Account and route continuity across gateway token renewal."""

import json
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from copilot.auth import load_auth, refresh_auth
from copilot.capabilities import account_fingerprint
from copilot.client import CopilotClient


class _TokenResponse:
    status_code = 200

    def json(self):
        return {"access_token": "header.payload.signature",
                "refresh_token": "renewed-refresh", "expires_in": 3600}


class _TokenSession:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def post(self, *_args, **_kwargs):
        return _TokenResponse()


class AuthRefreshContinuityTests(unittest.TestCase):
    def test_refresh_refuses_contradictory_oid_claim_without_rebinding(self):
        encoded_claims = base64.urlsafe_b64encode(
            json.dumps({"oid": "other-object"}).encode("utf-8")
        ).decode("ascii").rstrip("=")
        token = f"header.{encoded_claims}.signature"
        original = {"access_token": "old", "refresh_token": "refresh-one",
                    "oid": "original-object", "tenant": "original-work-route"}
        with patch("copilot.auth.Session", return_value=_TokenSession()), \
             patch.object(_TokenResponse, "json", return_value={
                 "access_token": token, "expires_in": 3600,
             }):
            with self.assertRaisesRegex(RuntimeError, "COPILOT_ACCOUNT_CHANGED"):
                refresh_auth(original)
        self.assertEqual(original["tenant"], "original-work-route")

    def test_existing_gateway_client_reads_explicit_new_login_snapshot_each_turn(self):
        client = CopilotClient(interactive_clear=False)
        original = {"oid": "original", "tenant": "work-route", "access_token": "old"}
        reauthorized = {**original, "access_token": "new"}
        with patch("copilot.client.load_auth", side_effect=[original, reauthorized]) as load:
            self.assertEqual(client._fresh_auth(), original)
            self.assertEqual(client._fresh_auth(), reauthorized)
        self.assertEqual(load.call_count, 2)

    def test_refresh_keeps_captured_chathub_tenant_and_fingerprint(self):
        original = {
            "access_token": "old-token", "refresh_token": "refresh-one",
            "oid": "same-object", "anchor": "Oid:same-object@oauth-anchor-tenant",
            "tenant": "captured-chathub-tenant",
            "license_type": "Starter", "scenario": "OfficeWebIncludedCopilot",
            "agent_host": "Bizchat.FullScreen", "product": "Office",
        }
        with patch("copilot.auth.Session", return_value=_TokenSession()):
            renewed = refresh_auth(original)
        self.assertEqual(renewed["tenant"], "captured-chathub-tenant")
        self.assertEqual(renewed["license_type"], "Starter")
        self.assertEqual(renewed["scenario"], "OfficeWebIncludedCopilot")
        self.assertEqual(renewed["anchor"], original["anchor"])
        self.assertEqual(account_fingerprint(renewed), account_fingerprint(original))
        self.assertEqual(renewed["refresh_token"], "renewed-refresh")

    def test_headless_capture_cannot_replace_another_account_or_route(self):
        with tempfile.TemporaryDirectory() as folder:
            auth_path = Path(folder) / "token.json"
            original = {
                "access_token": "expired", "oid": "original-object",
                "anchor": "Oid:original-object@oauth-tenant",
                "tenant": "observed-work-route", "scenario": "OfficeWebIncludedCopilot",
                "expires_at": 0, "saved_at": 0,
            }
            auth_path.write_text(json.dumps(original), encoding="utf-8")
            for candidate in (
                {**original, "access_token": "another-account", "oid": "other-object"},
                {**original, "access_token": "another-route", "tenant": "other-work-route"},
                {**original, "access_token": "another-scenario",
                 "scenario": "unexpected-consumer-scenario"},
            ):
                with self.subTest(candidate=candidate["access_token"]):
                    with patch("copilot.auth.refresh_auth", return_value=None), \
                         patch("copilot.browser.BrowserCopilot") as browser:
                        browser.return_value.capture_auth.return_value = candidate
                        with self.assertRaisesRegex(RuntimeError, "COPILOT_ACCOUNT_CHANGED"):
                            load_auth(path=str(auth_path), profile_dir=folder, auto_login=False)
                        browser.return_value.close.assert_called_once()
                    self.assertEqual(json.loads(auth_path.read_text(encoding="utf-8")), original)

    def test_same_account_headless_recapture_can_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            auth_path = Path(folder) / "token.json"
            original = {
                "access_token": "expired", "oid": "original-object",
                "anchor": "Oid:original-object@oauth-tenant",
                "tenant": "observed-work-route", "expires_at": 0, "saved_at": 0,
            }
            candidate = {**original, "access_token": "fresh", "expires_at": 9999999999}
            auth_path.write_text(json.dumps(original), encoding="utf-8")
            with patch("copilot.auth.refresh_auth", return_value=None), \
                 patch("copilot.browser.BrowserCopilot") as browser:
                browser.return_value.capture_auth.return_value = candidate
                self.assertEqual(
                    load_auth(path=str(auth_path), profile_dir=folder, auto_login=False),
                    candidate,
                )
            self.assertEqual(json.loads(auth_path.read_text(encoding="utf-8")), candidate)


if __name__ == "__main__":
    unittest.main()
