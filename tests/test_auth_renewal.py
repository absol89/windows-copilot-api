"""Idle renewal and the difference between expired, refreshable, offline and signed out."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from copilot import auth as auth_module
from copilot.auth import (
    REFRESH_CHAIN_LIFETIME, AuthUnavailable, RefreshUnreachable, auth_status, load_auth,
    refresh_auth, renew_auth,
)
from copilot.client import CopilotClient, PreflightRefused


class _Response:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {
            "access_token": "renewed-access", "refresh_token": "renewed-refresh", "expires_in": 3600}

    def json(self):
        return self._body


class _Session:
    def __init__(self, response=None, error=None):
        self._response, self._error, self.posts = response or _Response(), error, 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def post(self, *_args, **_kwargs):
        self.posts += 1
        if self._error:
            raise self._error
        return self._response


def _snapshot(**changes):
    now = time.time()
    return {"access_token": "old-access", "refresh_token": "refresh-one", "oid": "person",
            "anchor": "Oid:person@tenant", "tenant": "tenant", "expires_at": now - 60,
            "saved_at": now - 9 * 3600, "minted_at": now - 9 * 3600, **changes}


class AuthRenewalTests(unittest.TestCase):
    def setUp(self):
        auth_module._refresh_rejected.clear()
        auth_module._recapture_failed.clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.path = str(Path(folder.name) / "token.json")

    def _save(self, snapshot):
        Path(self.path).write_text(json.dumps(snapshot), encoding="utf-8")
        return snapshot

    def _saved(self):
        return json.loads(Path(self.path).read_text(encoding="utf-8"))

    def test_fresh_token_renews_nothing_and_touches_no_network(self):
        self._save(_snapshot(expires_at=time.time() + 3 * 3600, saved_at=time.time() - 3600,
                             minted_at=time.time() - 3600))
        with patch("copilot.auth.Session") as session, patch("copilot.browser.BrowserCopilot") as browser:
            status = renew_auth(self.path, self.folder, extend=True)
        session.assert_not_called()
        browser.assert_not_called()
        self.assertEqual(status["auth_state"], "ready")
        self.assertGreater(status["renewable_for"], 4 * 3600)

    def test_expired_token_renews_over_http_and_keeps_the_sign_in_time(self):
        original = self._save(_snapshot())
        self.assertEqual(auth_status(path=self.path)["auth_state"], "refreshable")
        with patch("copilot.auth.Session", return_value=_Session()), \
             patch("copilot.browser.BrowserCopilot") as browser:
            status = renew_auth(self.path, self.folder)
        browser.assert_not_called()
        self.assertEqual(status["auth_state"], "ready")
        saved = self._saved()
        self.assertEqual(saved["access_token"], "renewed-access")
        self.assertEqual(saved["minted_at"], original["minted_at"])
        self.assertAlmostEqual(status["renewable_for"],
                               original["minted_at"] + REFRESH_CHAIN_LIFETIME - time.time(), delta=5)

    def test_unreachable_token_endpoint_is_offline_not_signed_out(self):
        original = self._save(_snapshot())
        for session in (_Session(error=OSError("no route")), _Session(_Response(503, {}))):
            with self.subTest(posts=session), patch("copilot.auth.Session", return_value=session), \
                 patch("copilot.browser.BrowserCopilot") as browser:
                with self.assertRaises(AuthUnavailable) as raised:
                    load_auth(self.path, self.folder, auto_login=False)
                self.assertEqual(raised.exception.state, "offline")
                self.assertEqual(renew_auth(self.path, self.folder)["auth_state"], "offline")
                browser.assert_not_called()
        # Nothing was concluded about the sign-in, so the next attempt may still renew.
        self.assertEqual(auth_status(path=self.path)["auth_state"], "refreshable")
        self.assertEqual(self._saved(), original)

    def test_offline_keeps_a_token_that_is_only_inside_the_renewal_margin(self):
        snapshot = self._save(_snapshot(expires_at=time.time() + 120))
        with patch("copilot.auth.Session", return_value=_Session(error=OSError("no route"))):
            self.assertEqual(load_auth(self.path, self.folder, auto_login=False), snapshot)
            with self.assertRaises(AuthUnavailable):
                load_auth(self.path, self.folder, auto_login=False, force=True)

    def test_rejected_refresh_and_failed_profile_need_a_human_and_are_not_retried(self):
        original = self._save(_snapshot(minted_at=time.time() - 25 * 3600))
        rejected = _Session(_Response(400, {"error": "invalid_grant"}))
        with patch("copilot.auth.Session", return_value=rejected), \
             patch("copilot.browser.BrowserCopilot") as browser:
            browser.return_value.capture_auth.return_value = None
            self.assertEqual(renew_auth(self.path, self.folder)["auth_state"], "reauth_required")
            self.assertEqual(renew_auth(self.path, self.folder, extend=True)["auth_state"], "reauth_required")
            with self.assertRaises(AuthUnavailable) as raised:
                load_auth(self.path, self.folder, auto_login=False)
            self.assertEqual(raised.exception.state, "reauth_required")
            # One headless attempt for this sign-in, however often Eve polls or sends.
            self.assertEqual(browser.return_value.capture_auth.call_count, 1)
            load_auth_retry = lambda: load_auth(self.path, self.folder, auto_login=False, retry_recapture=True)
            self.assertRaises(AuthUnavailable, load_auth_retry)
            self.assertEqual(browser.return_value.capture_auth.call_count, 2)
        self.assertEqual(auth_status(path=self.path)["auth_state"], "reauth_required")
        self.assertEqual(self._saved(), original)

    def test_a_waiting_person_gets_an_answer_without_the_headless_browser(self):
        original = self._save(_snapshot(minted_at=time.time() - 25 * 3600))
        with patch("copilot.auth.Session", return_value=_Session(_Response(400, {"error": "invalid_grant"}))), \
             patch("copilot.browser.BrowserCopilot") as browser:
            status = renew_auth(self.path, self.folder, extend=True, use_profile=False)
            browser.assert_not_called()
            self.assertEqual(status["auth_state"], "reauth_required")
            # The profile was not tried, so the idle keeper still may, once.
            browser.return_value.capture_auth.return_value = None
            renew_auth(self.path, self.folder)
            self.assertEqual(browser.return_value.capture_auth.call_count, 1)
        self.assertEqual(self._saved(), original)

    def test_a_new_sign_in_clears_the_reauth_verdict(self):
        self._save(_snapshot())
        with patch("copilot.auth.Session", return_value=_Session(_Response(400, {}))), \
             patch("copilot.browser.BrowserCopilot") as browser:
            browser.return_value.capture_auth.return_value = None
            renew_auth(self.path, self.folder)
        self.assertEqual(auth_status(path=self.path)["auth_state"], "reauth_required")
        now = time.time()
        self._save(_snapshot(access_token="signed-in-again", expires_at=now + 3600, saved_at=now, minted_at=now))
        self.assertEqual(auth_status(path=self.path)["auth_state"], "ready")
        # ... and stays renewable after that token expires, e.g. across sleep.
        self._save(_snapshot(access_token="signed-in-again", expires_at=now - 1, saved_at=now, minted_at=now))
        self.assertEqual(auth_status(path=self.path)["auth_state"], "refreshable")

    def test_extend_tries_the_profile_once_near_the_cap_and_failure_costs_nothing(self):
        now = time.time()
        original = self._save(_snapshot(expires_at=now + 3600, saved_at=now - 3600,
                                        minted_at=now - 21 * 3600))
        with patch("copilot.auth.Session") as session, patch("copilot.browser.BrowserCopilot") as browser:
            browser.return_value.capture_auth.return_value = None
            for _ in range(3):
                self.assertEqual(renew_auth(self.path, self.folder, extend=True)["auth_state"], "ready")
            self.assertEqual(browser.return_value.capture_auth.call_count, 1)
            self.assertEqual(renew_auth(self.path, self.folder)["auth_state"], "ready")
        session.assert_not_called()
        self.assertEqual(self._saved(), original)

    def test_extend_starts_a_new_chain_when_the_profile_is_still_signed_in(self):
        now = time.time()
        original = self._save(_snapshot(expires_at=now + 3600, saved_at=now - 3600,
                                        minted_at=now - 21 * 3600))
        reminted = {**original, "access_token": "reminted", "saved_at": now, "minted_at": now,
                    "expires_at": now + 8 * 3600}
        with patch("copilot.browser.BrowserCopilot") as browser:
            browser.return_value.capture_auth.return_value = reminted
            status = renew_auth(self.path, self.folder, extend=True)
        self.assertEqual(status["auth_state"], "ready")
        self.assertGreater(status["renewable_for"], 23 * 3600)
        self.assertEqual(self._saved()["access_token"], "reminted")

    def test_profile_signed_in_to_another_account_is_a_mismatch_and_changes_nothing(self):
        original = self._save(_snapshot())
        with patch("copilot.auth.Session", return_value=_Session(_Response(400, {}))), \
             patch("copilot.browser.BrowserCopilot") as browser:
            browser.return_value.capture_auth.return_value = {**original, "oid": "someone-else"}
            self.assertEqual(renew_auth(self.path, self.folder)["auth_state"], "account_mismatch")
        self.assertEqual(self._saved(), original)

    def test_never_signed_in_is_not_reported_as_an_expired_session(self):
        self.assertEqual(auth_status(path=self.path)["auth_state"], "sign_in_required")
        with patch("copilot.auth.Session") as session, patch("copilot.browser.BrowserCopilot") as browser:
            self.assertEqual(renew_auth(self.path, self.folder)["auth_state"], "sign_in_required")
        session.assert_not_called()
        browser.assert_not_called()

    def test_legacy_snapshot_without_sign_in_time_has_an_unknown_cap(self):
        legacy = _snapshot()
        del legacy["minted_at"]
        self._save(legacy)
        with patch("copilot.auth.Session", return_value=_Session()):
            status = renew_auth(self.path, self.folder, extend=True)
        self.assertEqual(status["auth_state"], "ready")
        self.assertIsNone(status["renewable_for"])
        self.assertNotIn("minted_at", self._saved())

    def test_refresh_reports_no_verdict_for_throttling(self):
        with patch("copilot.auth.Session", return_value=_Session(_Response(429, {}))):
            self.assertRaises(RefreshUnreachable, refresh_auth, _snapshot())


class ChatAuthRefusalTests(unittest.TestCase):
    """A send that cannot get a token is refused before dispatch, never 'uncertain'."""

    def _refusal(self, error):
        client = CopilotClient(interactive_clear=False)
        with patch("copilot.client.load_auth", side_effect=error), \
             patch.object(client._driver, "create_completion") as dispatched:
            with self.assertRaises(PreflightRefused) as raised:
                client.chat("hello")
        dispatched.assert_not_called()
        return str(raised.exception)

    def test_expired_sign_in_is_a_preflight_refusal(self):
        message = self._refusal(AuthUnavailable("reauth_required", "Not signed in"))
        self.assertTrue(message.startswith("COPILOT_REAUTH_REQUIRED:"))
        self.assertIn("No message was sent", message)

    def test_offline_renewal_is_told_apart_from_a_lost_sign_in(self):
        self.assertTrue(self._refusal(AuthUnavailable("offline", "x")).startswith("COPILOT_AUTH_OFFLINE:"))
        self.assertTrue(self._refusal(AuthUnavailable("sign_in_required", "x")).startswith("COPILOT_SIGN_IN_REQUIRED:"))

    def test_account_change_keeps_its_own_refusal_and_raw_errors_are_not_reflected(self):
        self.assertTrue(self._refusal(RuntimeError("COPILOT_ACCOUNT_CHANGED: other account")).startswith("COPILOT_ACCOUNT_CHANGED"))
        self.assertNotIn("SECRET", self._refusal(ConnectionError("Failed to start browser: SECRET path")))


class RenewEndpointTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {"COPILOT_GATEWAY_KEY": "k" * 64})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_renew_endpoint_reports_state_without_any_chat_or_secret(self):
        from server.api import renew
        from server.schemas import AuthRenewRequest
        snapshot = _snapshot(access_token="SECRET-ACCESS", refresh_token="SECRET-REFRESH")
        with patch("server.api.read_cached_auth", return_value=snapshot), \
             patch("server.api.renew_auth", return_value={"auth_state": "offline"}) as renewed, \
             patch("server.api.client.chat") as chat, patch("server.api.client.stream") as stream:
            reply = renew(AuthRenewRequest(extend=True))
        renewed.assert_called_once_with(extend=True, use_profile=True)
        chat.assert_not_called()
        stream.assert_not_called()
        self.assertEqual(reply["auth_state"], "offline")
        self.assertFalse(reply["authenticated"])
        self.assertIn("renewable_for", reply)
        self.assertNotIn("SECRET", json.dumps(reply))

    def test_health_distinguishes_refreshable_from_ready(self):
        from server.api import _account_capabilities
        with patch("server.api.read_cached_auth", return_value=_snapshot()):
            expired = _account_capabilities()
        with patch("server.api.read_cached_auth", return_value=_snapshot(expires_at=time.time() + 600)):
            fresh = _account_capabilities()
        self.assertEqual((expired["authenticated"], expired["auth_state"]), (False, "refreshable"))
        self.assertEqual((fresh["authenticated"], fresh["auth_state"]), (True, "ready"))


if __name__ == "__main__":
    unittest.main()
