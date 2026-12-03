"""Offline Copilot protocol, debug-trace privacy and safe fallback tests."""

import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from copilot.client import CopilotClient
from copilot.diagnostics import diagnostic_event, new_diagnostic_id
from copilot.driver import AuthExpired, Copilot, _confirmed_preconnect_auth_rejection
from copilot.protocol import MSA_TENANT, split_records
from server.api import _safe_upstream_message


WORK_AUTH = {
    "access_token": "TOP_SECRET_ACCESS_TOKEN",
    "oid": "TOP_SECRET_OID",
    "tenant": "test-company-tenant",
    "scenario": "OfficeWebIncludedCopilot",
    "license_type": "Starter",
    "agent_host": "Bizchat.FullScreen",
}


class C14DiagnosticsTests(unittest.TestCase):
    def test_c20_full_request_capture_is_opt_in_one_shot_and_redacts_url_credentials(self):
        from copilot.request_capture import capture_request_if_armed
        from copilot.protocol import HANDSHAKE, PING, chat_frame, encode

        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ):
            directory = Path(temp) / "diagnostics"
            directory.mkdir()
            identifier = new_diagnostic_id()
            frame = encode(chat_frame("SAFE USER MESSAGE AND TOOL CATALOG", "request-id", "session-id", True))
            url = ("wss://substrate.office.com/m365Copilot/Chathub/SECRET_OID@SECRET_TENANT"
                   "?access_token=SECRET_BEARER&XRoutingParameterSessionKey=SECRET_OID"
                   "&ConversationId=new-uuid&source=officeweb&variants=a%2Cb")

            capture_request_if_armed(identifier, url, "https://copilot.cloud.microsoft", HANDSHAKE, PING, frame)
            self.assertFalse((directory / f"request-{identifier}.json").exists())

            marker = directory / "capture-next-request.json"
            marker.write_text(json.dumps({
                "schema": "eve.copilot-request-capture-arm/1",
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            }), encoding="utf-8")
            capture_request_if_armed(identifier, url, "https://copilot.cloud.microsoft", HANDSHAKE, PING, frame)
            self.assertFalse(marker.exists())
            result_path = directory / f"request-{identifier}.json"
            result_text = result_path.read_text(encoding="utf-8")
            self.assertNotIn("SECRET_BEARER", result_text)
            self.assertNotIn("SECRET_OID", result_text)
            self.assertNotIn("SECRET_TENANT", result_text)
            result = json.loads(result_text)
            self.assertEqual(result["schema"], "eve.copilot-request-capture/1")
            self.assertEqual(result["websocket_connect"]["explicit_headers"]["Origin"],
                             "https://copilot.cloud.microsoft")
            query = {item["name"]: item["value"] for item in result["websocket_connect"]["url"]["query_parameters"]}
            self.assertEqual(query["access_token"], "[REDACTED]")
            self.assertEqual(query["source"], "officeweb")
            self.assertEqual(query["variants"], "a,b")
            self.assertEqual(result["outbound_signalr_frames"][2]["json"], json.loads(frame.rstrip(b"\x1e")))
            self.assertIn("SAFE USER MESSAGE", result_text)
            log_text = (directory / "gateway-debug.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("SAFE USER MESSAGE", log_text)
            self.assertNotIn("SECRET", log_text)
            self.assertEqual(json.loads(log_text)["capture_status"], "captured")

    def test_c20_expired_capture_marker_is_consumed_without_writing(self):
        from copilot.request_capture import capture_request_if_armed
        from copilot.protocol import HANDSHAKE, PING, encode

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"
        }):
            directory = Path(temp) / "diagnostics"
            directory.mkdir()
            marker = directory / "capture-next-request.json"
            marker.write_text(json.dumps({
                "schema": "eve.copilot-request-capture-arm/1",
                "created_at_utc": (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat(),
            }), encoding="utf-8")
            capture_request_if_armed(new_diagnostic_id(),
                "wss://substrate.office.com/m365Copilot/Chathub/oid@tenant?access_token=secret",
                "https://copilot.cloud.microsoft", HANDSHAKE, PING, encode({"type": 4}))
            self.assertFalse(marker.exists())
            self.assertEqual(list(directory.glob("request-*.json")), [])

    def test_c20_driver_captures_exact_chat_frame_sent_on_socket(self):
        sockets = []

        class FakeSocket:
            def __init__(self):
                self.sent = []

            def send(self, body, _flags):
                self.sent.append(body)

        class FakeSession:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def ws_connect(self, _url):
                socket = FakeSocket()
                sockets.append(socket)
                return socket

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
            "COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"
        }), patch("copilot.driver.Session", side_effect=FakeSession), patch.object(
            Copilot, "_read_stream", side_effect=lambda *_, **_kw: iter(["OK"])
        ):
            directory = Path(temp) / "diagnostics"
            directory.mkdir()
            (directory / "capture-next-request.json").write_text(json.dumps({
                "schema": "eve.copilot-request-capture-arm/1",
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            }), encoding="utf-8")
            driver = Copilot()
            self.assertEqual(list(driver.create_completion("compare the two machines", **WORK_AUTH)), ["OK"])
            self.assertEqual(list(driver.create_completion("no second capture", **WORK_AUTH)), ["OK"])
            files = list(directory.glob("request-*.json"))
            self.assertEqual(len(files), 1)
            captured = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(captured["outbound_signalr_frames"][2]["json"],
                             json.loads(sockets[0].sent[2].rstrip(b"\x1e")))
            self.assertEqual(len(sockets), 2)
            self.assertEqual(len(sockets[0].sent), 3)
            self.assertEqual(len(sockets[1].sent), 3)

    def test_auth_retry_requires_explicit_handshake_status_not_token_digits(self):
        self.assertTrue(_confirmed_preconnect_auth_rejection(
            RuntimeError("WebSocket handshake HTTP response code: 401")))
        self.assertTrue(_confirmed_preconnect_auth_rejection(
            RuntimeError("server returned HTTP/1.1 403 Forbidden")))
        self.assertFalse(_confirmed_preconnect_auth_rejection(
            RuntimeError("socket failed https://host/?access_token=SECRET401TOKEN")))
        self.assertFalse(_confirmed_preconnect_auth_rejection(
            RuntimeError("close code 401 with unknown request outcome")))

    def test_diagnostics_metadata_only_even_with_malicious_values(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ):
            identifier = new_diagnostic_id()
            diagnostic_event(
                identifier, "fallback_decision",
                stage="response", fallback="no_replay",
                reason="upstream_rejected",
                access_token="TOP_SECRET_ACCESS_TOKEN",
                conversation_id="TOP_SECRET_CONVERSATION_ID",
                text="TOP_SECRET_COMPANY_DOCUMENT",
                error="TOP_SECRET_COMPANY_DOCUMENT",
                account="TOP_SECRET_OID",
            )
            path = Path(temp) / "diagnostics" / "gateway-debug.jsonl"
            content = path.read_text(encoding="utf-8")
            self.assertIn(identifier, content)
            self.assertEqual(json.loads(content)["fallback"], "no_replay")
            for secret in ("TOP_SECRET_ACCESS_TOKEN", "TOP_SECRET_COMPANY_DOCUMENT",
                           "TOP_SECRET_CONVERSATION_ID", "TOP_SECRET_OID"):
                self.assertNotIn(secret, content)
            self.assertEqual(json.loads(content)["access_token"], "[present: redacted]")
            self.assertRegex(json.loads(content)["conversation_id"], r"^sha256:[a-f0-9]{16}$")
            self.assertNotIn("text", content)
            self.assertNotIn("error", content)

    def test_null_and_absent_identifiers_and_secrets_are_distinct(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ):
            diagnostic_event(new_diagnostic_id(), "outbound_frame",
                             conversation_id=None, request_id="", client_session_id="id",
                             access_token=None, gateway_secret="", record_conversation_id=None)
            obj = json.loads((Path(temp) / "diagnostics" / "gateway-debug.jsonl").read_text("utf-8"))
            self.assertIsNone(obj["conversation_id"])
            self.assertIsNone(obj["record_conversation_id"])
            self.assertIsNone(obj["access_token"])
            self.assertEqual(obj["request_id"], "[empty]")
            self.assertEqual(obj["gateway_secret"], "[empty]")
            self.assertRegex(obj["client_session_id"], r"^sha256:[a-f0-9]{16}$")
            self.assertNotIn("oid", obj)

    def test_c14_debug_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "0"}
        ):
            diagnostic_event(new_diagnostic_id(), "http_request", conversation="new")
            self.assertFalse((Path(temp) / "diagnostics").exists())

    def test_c22_unset_or_non_debug_flag_never_writes_diagnostics_or_captures(self):
        from copilot.request_capture import capture_request_if_armed
        from copilot.protocol import HANDSHAKE, PING, encode

        for debug_value in (None, "0", "true", "yes", "2"):
            with self.subTest(debug_value=debug_value), tempfile.TemporaryDirectory() as temp:
                env = {"COPILOT_SESSION_DIR": temp}
                if debug_value is not None:
                    env["COPILOT_DEBUG_LOG"] = debug_value
                with patch.dict(os.environ, env, clear=True):
                    # A stale/forged operator marker must not enable logging on a
                    # normal build, even when a complete request is constructed.
                    directory = Path(temp) / "diagnostics"
                    directory.mkdir()
                    marker = directory / "capture-next-request.json"
                    marker.write_text(json.dumps({
                        "schema": "eve.copilot-request-capture-arm/1",
                        "created_at_utc": datetime.now(timezone.utc).isoformat(),
                    }), encoding="utf-8")
                    identifier = new_diagnostic_id()
                    diagnostic_event(identifier, "http_request", access_token="SECRET_TOKEN")
                    capture_request_if_armed(
                        identifier, "wss://substrate.office.com/?access_token=SECRET_TOKEN",
                        "https://copilot.cloud.microsoft", HANDSHAKE, PING,
                        encode({"type": 4, "content": "SECRET_COMPANY_PROMPT"}),
                    )
                    self.assertTrue(marker.exists())
                    self.assertEqual(sorted(path.name for path in directory.iterdir()),
                                     ["capture-next-request.json"])

    def test_work_account_request_id_matches_client_session_uuid(self):
        observations = []

        class FakeSocket:
            def __init__(self, url, origin):
                self.url = url
                self.origin = origin
                self.frames = []

            def send(self, data, _flags):
                self.frames.extend(split_records(data))

        class FakeSession:
            def __init__(self, **kwargs):
                self.origin = kwargs["headers"]["Origin"]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def ws_connect(self, url):
                socket = FakeSocket(url, self.origin)
                observations.append(socket)
                return socket

        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ), patch("copilot.driver.Session", side_effect=FakeSession), patch.object(
            Copilot, "_read_stream", side_effect=lambda *_, **_kw: iter(["OK"])
        ):
            driver = Copilot()
            for tenant in (WORK_AUTH["tenant"], MSA_TENANT):
                result = list(driver.create_completion(
                    "TOP_SECRET_COMPANY_DOCUMENT", access_token="TOP_SECRET_ACCESS_TOKEN",
                    oid="TOP_SECRET_OID", tenant=tenant, license_type="Starter",
                    scenario="OfficeWebIncludedCopilot",
                ))
                self.assertEqual(result, ["OK"])
            log_content = (Path(temp) / "diagnostics" / "gateway-debug.jsonl").read_text("utf-8")
            self.assertNotIn("TOP_SECRET", log_content)
            entries = [json.loads(row) for row in log_content.splitlines()]
            outbound = [row for row in entries if row["event"] == "outbound_frame"]
            self.assertEqual(len(outbound), 2)
            self.assertRegex(outbound[0]["conversation_id"], r"^sha256:[a-f0-9]{16}$")
            self.assertIsNone(outbound[0]["requested_conversation_id"])
            self.assertIsNone(outbound[0]["wire_conversation_id"])
            self.assertEqual(outbound[0]["access_token"], "[present: redacted]")
            self.assertEqual(len(outbound[0]["prompt_sha256"]), 64)

        work = observations[0]
        self.assertEqual(work.origin, "https://copilot.cloud.microsoft")
        query = parse_qs(urlparse(work.url).query)
        frame = next(f for f in work.frames if f.get("target") == "chat")
        arg = frame["arguments"][0]
        request_id = arg["requestId"]
        session_id = arg["clientInfo"]["clientSessionId"]
        self.assertEqual(len(request_id), 32)
        self.assertEqual(session_id, str(uuid.UUID(hex=request_id)))
        self.assertEqual(arg["sessionId"], session_id)
        self.assertEqual(arg["clientCorrelationId"], request_id)
        self.assertEqual(arg["message"]["requestId"], request_id)
        self.assertEqual(query["clientrequestid"], [request_id])
        self.assertEqual(query["X-SessionId"], [session_id])
        self.assertEqual(query["source"], ["officeweb"])
        self.assertTrue(arg["isStartOfSession"])
        self.assertNotIn("conversationId", arg)
        self.assertEqual(observations[1].origin, "https://copilot.com")

    def test_post_send_auth_error_is_not_replayed(self):
        attempts = []
        client = CopilotClient(interactive_clear=False)

        def failed(_prompt, **kwargs):
            attempts.append(kwargs)
            raise AuthExpired("after-send", retry_safe=False)
            yield "never"

        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ), patch.object(client, "_fresh_auth", return_value=WORK_AUTH) as refresh, patch.object(
            client._driver, "create_completion", side_effect=failed
        ):
            with self.assertRaises(AuthExpired):
                list(client.stream("SECRET_USER_PROMPT", model="copilot"))
            log_content = (Path(temp) / "diagnostics" / "gateway-debug.jsonl").read_text("utf-8")
            self.assertIn('"fallback":"no_replay"', log_content)
            self.assertNotIn("SECRET_USER_PROMPT", log_content)
        self.assertEqual(len(attempts), 1)
        refresh.assert_called_once_with(force=False)

    def test_verified_preconnect_auth_rejection_refreshes_only_once(self):
        attempts = []
        client = CopilotClient(interactive_clear=False)

        def retry(_prompt, **kwargs):
            attempts.append(kwargs)
            if len(attempts) == 1:
                raise AuthExpired("before-send", retry_safe=True)
            yield "OK"

        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ), patch.object(client, "_fresh_auth", return_value=WORK_AUTH) as refresh, patch.object(
            client._driver, "create_completion", side_effect=retry
        ):
            self.assertEqual(list(client.stream("SECRET_USER_PROMPT", model="copilot")), ["OK"])
            log_content = (Path(temp) / "diagnostics" / "gateway-debug.jsonl").read_text("utf-8")
            self.assertIn('"fallback":"refresh_token_pre_send"', log_content)
            self.assertNotIn("SECRET_USER_PROMPT", log_content)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(refresh.call_count, 2)
        self.assertEqual(refresh.call_args_list[0].kwargs, {"force": False})
        self.assertEqual(refresh.call_args_list[1].kwargs, {"force": True})

    def test_no_account_switch_during_preconnect_refresh(self):
        from copilot.capabilities import account_fingerprint
        other = {**WORK_AUTH, "oid": "different-account"}
        calls = []
        client = CopilotClient(interactive_clear=False)

        def retry(_prompt, **kwargs):
            calls.append(kwargs)
            raise AuthExpired("before-send", retry_safe=True)
            yield "never"

        with patch.object(client, "_fresh_auth", side_effect=[WORK_AUTH, other]), patch.object(
            client._driver, "create_completion", side_effect=retry
        ):
            with self.assertRaisesRegex(RuntimeError, "COPILOT_ACCOUNT_CHANGED"):
                list(client.stream("hello", model="copilot",
                                   expected_account_fingerprint=account_fingerprint(WORK_AUTH)))
        self.assertEqual(len(calls), 1)

    def test_incomplete_stream_does_not_return_a_false_success(self):
        driver = Copilot()
        chunks = [
            b'{"type":1,"target":"update","arguments":[{"writeAtCursor":"partial"}]}\x1e',
        ]

        def next_frame(_sock, _deadline):
            if chunks:
                return chunks.pop(0)
            raise ConnectionError("socket closed")

        with patch.object(driver, "_recv_frame", side_effect=next_frame):
            stream = driver._read_stream(object(), timeout=10)
            self.assertEqual(next(stream), "partial")
            with self.assertRaisesRegex(RuntimeError, "COPILOT_STREAM_INCOMPLETE"):
                list(stream)

    def test_upstream_completion_without_conversation_id_logs_explicit_null(self):
        driver = Copilot()
        frames = [b'{"type":3,"invocationId":"0"}\x1e']
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ), patch.object(driver, "_recv_frame", side_effect=lambda *_: frames.pop(0)):
            identifier = new_diagnostic_id()
            self.assertEqual(list(driver._read_stream(object(), timeout=10, diagnostic_id=identifier)), [])
            records = [json.loads(row) for row in (Path(temp) / "diagnostics" / "gateway-debug.jsonl").read_text("utf-8").splitlines()]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["event"], "upstream_record")
            self.assertIsNone(records[0]["parser_conversation_id"])
            self.assertIsNone(records[0]["record_conversation_id"])
            self.assertTrue(records[0]["parser_done"])

    def test_upstream_failure_logs_only_sanitized_result_details(self):
        driver = Copilot()
        frames = [
            b'{"type":2,"item":{"conversationId":"TOP_SECRET_CONVERSATION_ID",'
            b'"result":{"value":"InvalidRequest","message":'
            b'"TOP_SECRET_COMPANY_DOCUMENT invalid request"}}}\x1e',
        ]
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ), patch.object(driver, "_recv_frame", side_effect=lambda *_: frames.pop(0)):
            identifier = new_diagnostic_id()
            with self.assertRaises(RuntimeError):
                list(driver._read_stream(object(), timeout=10, diagnostic_id=identifier))
            content = (Path(temp) / "diagnostics" / "gateway-debug.jsonl").read_text("utf-8")
            self.assertNotIn("TOP_SECRET_COMPANY_DOCUMENT", content)
            self.assertNotIn("TOP_SECRET_CONVERSATION_ID", content)
            record = json.loads(content)
            self.assertEqual(record["result_value"], "invalid_request")
            self.assertEqual(record["result_keys"], "message,value")
            self.assertTrue(record["result_message_present"])
            self.assertEqual(record["result_message_category"], "invalid_request")
            self.assertTrue(record["parser_error"])

    def test_upstream_unknown_result_value_is_not_disclosed(self):
        driver = Copilot()
        frames = [b'{"type":2,"item":{"result":{"value":"TOP_SECRET_OPAQUE_VALUE"}}}\x1e']
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            os.environ, {"COPILOT_SESSION_DIR": temp, "COPILOT_DEBUG_LOG": "1"}
        ), patch.object(driver, "_recv_frame", side_effect=lambda *_: frames.pop(0)):
            with self.assertRaises(RuntimeError):
                list(driver._read_stream(object(), timeout=10, diagnostic_id=new_diagnostic_id()))
            content = (Path(temp) / "diagnostics" / "gateway-debug.jsonl").read_text("utf-8")
            self.assertNotIn("TOP_SECRET_OPAQUE_VALUE", content)
            record = json.loads(content)
            self.assertEqual(record["result_value"], "other")
            self.assertFalse(record["result_message_present"])
            self.assertEqual(record["result_message_category"], "none")

    def test_sensitive_transport_errors_do_not_reach_http(self):
        secret = RuntimeError("https://substrate.office.com/?access_token=SECRET")
        message = _safe_upstream_message(secret)
        self.assertNotIn("SECRET", message)
        self.assertNotIn("substrate", message)
        self.assertIn("COPILOT_UPSTREAM_FAILED", message)


if __name__ == "__main__":
    unittest.main()
