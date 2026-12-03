"""Deterministic capability/model routing tests."""

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from copilot.auth import auth_from_token_response
from copilot.capabilities import MODEL_CATALOG
from copilot.capabilities import (
    account_fingerprint,
    account_fingerprint_aliases,
    available_models,
    resolve_model,
    save_discovered_models,
)
from copilot.protocol import HUB_PARAMS, chat_frame, chat_origin
from copilot.client import CopilotClient
from copilot.browser import BrowserCopilot
from copilot.protocol import MSA_TENANT


def _token(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"x.{payload}.x"


class CapabilityTests(unittest.TestCase):
    def test_auth_snapshot_keeps_real_tenant(self):
        auth = auth_from_token_response(
            {
                "access_token": _token({"tid": "tenant-work"}),
                "refresh_token": "r",
                "expires_in": 60,
            },
            "oid",
            "Oid:oid@anchor-tenant",
            time.time(),
            token_url="https://login.microsoftonline.com/tenant-work/oauth2/v2.0/token",
        )
        self.assertEqual(auth["tenant"], "anchor-tenant")
        self.assertIn("tenant-work", auth["token_url"])

    def test_browser_needs_actual_work_chathub_route_not_just_a_token(self):
        self.assertFalse(BrowserCopilot._has_verified_routing({
            "access_token": "opaque", "tenant": "work-tenant"
        }))
        self.assertTrue(BrowserCopilot._has_verified_routing({
            "access_token": "opaque",
            "tenant": "work-tenant",
            "scenario": "OfficeWebIncludedCopilot",
            "license_type": "Starter",
        }))
        self.assertTrue(BrowserCopilot._has_verified_routing({
            "access_token": "opaque", "tenant": MSA_TENANT
        }))

    def test_picker_discovery_controls_named_models(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "capabilities.json")
            initial = [model.id for model in available_models(path, account_key="free-a")]
            self.assertEqual(initial, ["copilot", "quick", "think-deeper"])

            saved = save_discovered_models(
                ["Auto", "Quick response", "Think deeper", "GPT 5.6 Think deeper"],
                path, account_key="free-a",
            )
            self.assertIn("gpt-5.6-think-deeper", saved)
            self.assertEqual(
                resolve_model("gpt-5.6-think-deeper", path, account_key="free-a").tone,
                "Gpt_5_6_Reasoning",
            )
            other = [model.id for model in available_models(path, account_key="work-b")]
            self.assertNotIn("gpt-5.6-think-deeper", other)
            self.assertEqual(other, ["copilot", "quick", "think-deeper"])

    def test_unknown_picker_label_is_not_silently_advertised(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "capabilities.json")
            with self.assertRaises(ValueError):
                save_discovered_models(
                    ["Definitely Not A Real Model"], path, account_key="free-a"
                )

    def test_chat_frame_uses_requested_tone(self):
        frame = chat_frame(
            "hello", "request", "session", True, tone="Gpt_5_6_Reasoning"
        )
        self.assertEqual(frame["arguments"][0]["tone"], "Gpt_5_6_Reasoning")

    def test_company_and_consumer_chat_origins_are_isolated(self):
        self.assertEqual(chat_origin(MSA_TENANT), "https://copilot.com")
        self.assertEqual(chat_origin("tenant-work"), "https://copilot.cloud.microsoft")
        with self.assertRaisesRegex(ValueError, "verified tenant"):
            chat_origin("")

    def test_source_preserves_consumer_route_until_it_is_recaptured(self):
        self.assertEqual(HUB_PARAMS["source"], '"officeweb"')

    def test_driver_uses_tenant_origin_and_exact_query_parameters(self):
        from copilot.driver import Copilot
        from urllib.parse import parse_qs, urlparse

        observations = []

        class MockSocket:
            def send(self, *_args):
                pass

        class MockSession:
            def __init__(self, **kwargs):
                self.headers = kwargs["headers"]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def ws_connect(self, url):
                observations.append((self.headers["Origin"], parse_qs(urlparse(url).query)))
                return MockSocket()

        with patch("copilot.driver.Session", side_effect=MockSession), \
             patch.object(Copilot, "_read_stream", side_effect=lambda *_args, **_kwargs: iter(["OK"])):
            driver = Copilot()
            for tenant, license_type, scenario in (
                (MSA_TENANT, "Free", "OfficeWebFreeConsumerCopilot"),
                ("tenant-work", "Starter", "OfficeWebIncludedCopilot"),
            ):
                result = list(driver.create_completion(
                    "Hello", access_token="fake-token", oid="fake-oid", tenant=tenant,
                    license_type=license_type, scenario=scenario,
                    agent_host="Bizchat.FullScreen", product="Office",
                ))
                self.assertEqual(result, ["OK"])

        self.assertEqual([origin for origin, _ in observations], [
            "https://copilot.com", "https://copilot.cloud.microsoft"
        ])
        for _, query in observations:
            self.assertEqual(query["agentHost"], ["Bizchat.FullScreen"])
            self.assertEqual(query["product"], ["Office"])
        self.assertEqual(observations[0][1]["source"], ['"officeweb"'])
        self.assertEqual(observations[1][1]["source"], ["officeweb"])
        self.assertEqual(observations[0][1]["licenseType"], ["Free"])
        self.assertEqual(observations[1][1]["licenseType"], ["Starter"])
        self.assertEqual(observations[1][1]["scenario"], ["OfficeWebIncludedCopilot"])

    def test_work_account_without_routing_proof_does_not_borrow_free_scenario(self):
        client = CopilotClient(interactive_clear=False)
        with patch.object(client, "_fresh_auth", return_value={
            "access_token": "opaque-token",
            "oid": "work-account",
            "tenant": "work-tenant",
        }):
            with self.assertRaisesRegex(RuntimeError, "consumer-Free route is not used"):
                list(client.stream("Hello", model="copilot"))

    def test_work_account_named_model_cannot_override_its_observed_route(self):
        client = CopilotClient(interactive_clear=False)
        calls = []
        def driver(_prompt, **kwargs):
            calls.append(kwargs)
            yield "ok"
        auth = {
            "access_token": "opaque-token", "oid": "work-account", "tenant": "work-tenant",
            "license_type": "Starter", "scenario": "OfficeWebIncludedCopilot",
        }
        spec = MODEL_CATALOG["gpt-6-think-deeper"]
        with patch.object(client, "_fresh_auth", return_value=auth),              patch.object(client._driver, "create_completion", side_effect=driver),              patch("copilot.client.resolve_model", return_value=spec):
            with self.assertRaisesRegex(RuntimeError, "COPILOT_MODEL_ROUTE_UNVERIFIED"):
                list(client.stream("Hello", model=spec.id))
            self.assertEqual(calls, [])
            # Auto keeps exactly the observed route.
            with patch("copilot.client.resolve_model", return_value=MODEL_CATALOG["copilot"]):
                list(client.stream("Hello", model="copilot"))
            self.assertEqual((calls[0]["license_type"], calls[0]["scenario"]), ("Starter", "OfficeWebIncludedCopilot"))
            # Evidence of the paid route lets the named model through.
            auth.update(license_type="Premium", scenario="OfficeWebPaidCopilot")
            list(client.stream("Hello", model=spec.id))
            self.assertEqual(calls[1]["license_type"], "Premium")

    def test_consumer_auto_uses_exact_account_tenant_and_model_tone(self):
        client = CopilotClient(interactive_clear=False)
        calls = []
        def driver(_prompt, **kwargs):
            calls.append(kwargs)
            yield "OK"
        with patch.object(client, "_fresh_auth", return_value={
            "access_token": "opaque-token",
            "oid": "consumer-account",
            "tenant": MSA_TENANT,
        }), patch.object(client._driver, "create_completion", side_effect=driver):
            self.assertEqual(list(client.stream("Hello", model="think-deeper")), ["OK"])
        self.assertEqual(calls[0]["tenant"], MSA_TENANT)
        self.assertEqual(calls[0]["tone"], "Gpt_5_5_Reasoning")
        self.assertNotIn("browser", calls[0])

    def test_organization_auto_preserves_captured_starter_route(self):
        client = CopilotClient(interactive_clear=False)
        calls = []

        def driver(_prompt, **kwargs):
            calls.append(kwargs)
            yield "OK"

        work_auth = {
            "access_token": "opaque-token", "oid": "work-account",
            "tenant": "work-tenant", "license_type": "Starter",
            "scenario": "OfficeWebIncludedCopilot",
            "agent_host": "Bizchat.FullScreen", "product": None,
        }
        with patch.object(client, "_fresh_auth", return_value=work_auth), \
             patch.object(client._driver, "create_completion", side_effect=driver):
            self.assertEqual(list(client.stream("Hello", model="copilot")), ["OK"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tenant"], "work-tenant")
        self.assertEqual(calls[0]["license_type"], "Starter")
        self.assertEqual(calls[0]["scenario"], "OfficeWebIncludedCopilot")
        self.assertEqual(calls[0]["agent_host"], "Bizchat.FullScreen")
        self.assertEqual(calls[0]["tone"], "Magic")

    def test_upstream_id_requires_same_verified_account_before_any_driver_request(self):
        client = CopilotClient(interactive_clear=False)
        auth = { "access_token": "opaque-token", "oid": "person-a", "tenant": MSA_TENANT }
        calls = []
        def driver(_prompt, **kwargs):
            calls.append(kwargs)
            yield "OK"
        account = account_fingerprint(auth)
        with patch.object(client, "_fresh_auth", return_value=auth), \
             patch.object(client._driver, "create_completion", side_effect=driver):
            self.assertEqual(list(client.stream(
                "Continue", model="copilot",
                conversation_id="dddddddd-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                expected_account_fingerprint=account
            )), ["OK"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["conversation_id"], "dddddddd-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
        with patch.object(client, "_fresh_auth", return_value={
            "access_token": "opaque-token-b", "oid": "person-b", "tenant": MSA_TENANT
        }), patch.object(client._driver, "create_completion", side_effect=driver):
            with self.assertRaisesRegex(RuntimeError, "COPILOT_ACCOUNT_CHANGED"):
                list(client.stream(
                    "Continue", model="copilot",
                    conversation_id="dddddddd-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    expected_account_fingerprint=account
                ))
        self.assertEqual(len(calls), 1)

    def test_legacy_anchor_fingerprint_is_accepted_only_for_the_same_oid(self):
        client = CopilotClient(interactive_clear=False)
        auth = {
            "access_token": "opaque", "oid": "same-person",
            "tenant": MSA_TENANT, "anchor": "Oid:same-person@oauth-anchor-tenant",
        }
        aliases = account_fingerprint_aliases(auth)
        self.assertEqual(len(aliases), 1)
        self.assertNotEqual(aliases[0], account_fingerprint(auth))
        calls = []
        def driver(_prompt, **kwargs):
            calls.append(kwargs)
            yield "OK"
        with patch.object(client, "_fresh_auth", return_value=auth), \
             patch.object(client._driver, "create_completion", side_effect=driver):
            self.assertEqual(list(client.stream(
                "Continue", model="copilot", conversation_id="dddddddd-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                expected_account_fingerprint=aliases[0])), ["OK"])
        self.assertEqual(len(calls), 1)
        changed = {**auth, "oid": "another-person"}
        with patch.object(client, "_fresh_auth", return_value=changed), \
             patch.object(client._driver, "create_completion", side_effect=driver):
            with self.assertRaisesRegex(RuntimeError, "COPILOT_ACCOUNT_CHANGED"):
                list(client.stream("Continue", model="copilot",
                                   conversation_id="dddddddd-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                                   expected_account_fingerprint=aliases[0]))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
