"""The loopback gateway answers only the holder of its key, and proves its answers."""

import asyncio
import json
import os
import time
import unittest
from unittest.mock import patch

from server import app as start_server
from server import auth
from server.api import app


def request(path="/health", method="GET", body=b"", key_nonce="n1", header=None):
    """Drive the real ASGI stack and return (status, headers, body, nonce)."""
    timestamp = str(int(time.time() * 1000))
    signature = auth.request_signature(method, path, timestamp, key_nonce, body)
    value = header if header is not None else ".".join(["v1", timestamp, key_nonce, signature])
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 50000),
        "headers": [(b"content-type", b"application/json"), (b"x-eve-gateway-auth", value.encode())],
    }
    sent = []
    delivered = []

    async def receive():
        if delivered:
            await asyncio.sleep(3600)
        delivered.append(True)
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), payload, key_nonce


class GatewayAuthTests(unittest.TestCase):
    def setUp(self):
        auth.configure_key("k" * 64)
        auth._seen.clear()

    def tearDown(self):
        auth.configure_key("")

    def test_unsigned_request_reaches_no_route(self):
        with patch("server.api.client.chat") as chat:
            body = json.dumps({"model": "copilot", "messages": [{"role": "user", "content": "x"}]}).encode()
            status, headers, payload, _ = request("/v1/chat/completions", "POST", body, header="")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(payload)["error"]["code"], "gateway_auth_required")
        self.assertNotIn(b"x-eve-gateway-proof", headers)
        chat.assert_not_called()

    def test_wrong_key_body_swap_and_replay_are_refused(self):
        timestamp = str(int(time.time() * 1000))
        auth.configure_key("o" * 64)
        forged = auth.request_signature("GET", "/health", timestamp, "n2", b"")
        auth.configure_key("k" * 64)
        self.assertEqual(request(header=".".join(["v1", timestamp, "n2", forged]))[0], 401)
        swapped = auth.request_signature("POST", "/v1/chat/completions", timestamp, "n3", b"original")
        self.assertEqual(request("/v1/chat/completions", "POST", b"changed",
                                 header=".".join(["v1", timestamp, "n3", swapped]))[0], 401)
        stale = str(int(time.time() * 1000) - auth.MAX_CLOCK_SKEW_MS - 5000)
        old = auth.request_signature("GET", "/health", stale, "n4", b"")
        self.assertEqual(request(header=".".join(["v1", stale, "n4", old]))[0], 401)
        once = ".".join(["v1", timestamp, "n5", auth.request_signature("GET", "/health", timestamp, "n5", b"")])
        self.assertEqual(request(key_nonce="n5", header=once)[0], 200)
        self.assertEqual(request(key_nonce="n5", header=once)[0], 401)

    def test_signed_request_gets_a_proof_over_its_own_nonce_and_body(self):
        with patch("server.api.read_cached_auth", return_value={}):
            status, headers, payload, nonce = request(key_nonce="n6")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["gateway_build"], "c18")
        self.assertEqual(headers[b"x-eve-gateway-proof"].decode(), auth.response_proof(nonce, 200, payload))

    def test_a_gateway_without_a_key_refuses_everything(self):
        auth.configure_key("")
        self.assertEqual(request(key_nonce="n7")[0], 401)

    def test_server_refuses_to_start_without_a_key_and_hides_it_from_children(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COPILOT_GATEWAY_KEY", None)
            with self.assertRaises(SystemExit):
                start_server()
            os.environ["COPILOT_GATEWAY_KEY"] = "s" * 64
            with patch("uvicorn.run") as run:
                start_server()
            run.assert_called_once()
            self.assertNotIn("COPILOT_GATEWAY_KEY", os.environ)


if __name__ == "__main__":
    unittest.main()
