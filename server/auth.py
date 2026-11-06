"""Mutual authentication for the loopback gateway.

Binding to 127.0.0.1 keeps other machines out, not other local programs or web
pages. The process that launches the gateway shares one key with it. Every
request is signed with that key and every response carries a proof over the
request's nonce, so neither side ever puts the key on the wire: a program on the
port without the key can neither call the signed-in account nor pass as this
gateway. Responses are buffered to hash them, including an SSE stream.
"""

import hashlib
import hmac
import json
import os
import threading
import time
from collections import OrderedDict

AUTH_HEADER = b"x-eve-gateway-auth"
PROOF_HEADER = b"x-eve-gateway-proof"
KEY_ENV = "COPILOT_GATEWAY_KEY"
MAX_CLOCK_SKEW_MS = 120_000
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_REMEMBERED_NONCES = 4096

_key = b""
_seen = OrderedDict()
_seen_lock = threading.Lock()


def configure_key(value: str) -> None:
    global _key
    _key = value.encode("utf-8")


def load_key_from_environment() -> bool:
    """Take the key out of the environment so no child process inherits it."""
    value = os.environ.pop(KEY_ENV, "").strip()
    if len(value) < 32:
        return False
    configure_key(value)
    return True


def _hmac(text: str) -> str:
    return hmac.new(_key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def request_signature(method: str, path: str, timestamp: str, nonce: str, body: bytes) -> str:
    digest = hashlib.sha256(body).hexdigest()
    return _hmac("\n".join(["req", method, path, timestamp, nonce, digest]))


def response_proof(nonce: str, status: int, body: bytes) -> str:
    digest = hashlib.sha256(body).hexdigest()
    return _hmac("\n".join(["res", nonce, str(status), digest]))


def verify_request(header: str, method: str, path: str, body: bytes, now_ms=None):
    """Return the request's nonce when its signature is fresh, valid and unused."""
    if not _key:
        return None
    parts = header.split(".")
    if len(parts) != 4 or parts[0] != "v1" or not parts[1].isdigit() or not parts[2]:
        return None
    _, timestamp, nonce, signature = parts
    now = time.time() * 1000 if now_ms is None else now_ms
    if abs(now - int(timestamp)) > MAX_CLOCK_SKEW_MS:
        return None
    if not hmac.compare_digest(signature, request_signature(method, path, timestamp, nonce, body)):
        return None
    with _seen_lock:
        if nonce in _seen:
            return None
        _seen[nonce] = True
        while len(_seen) > MAX_REMEMBERED_NONCES:
            _seen.popitem(last=False)
    return nonce


class GatewayAuthMiddleware:
    """Pure ASGI, so the body it hashes is the body the route receives."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body = b""
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY_BYTES:
                await _refuse(send, 413, "request_too_large")
                return
        header = dict(scope.get("headers") or []).get(AUTH_HEADER, b"").decode("latin-1")
        nonce = verify_request(header, scope["method"], scope["path"], body)
        if nonce is None:
            await _refuse(send, 401, "gateway_auth_required")
            return

        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        start = {}
        chunks = []

        async def buffer(message):
            if message["type"] == "http.response.start":
                start.update(message)
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await self.app(scope, replay, buffer)
        payload = b"".join(chunks)
        headers = [
            (name, value) for name, value in start.get("headers", [])
            if name.lower() not in (b"content-length", PROOF_HEADER)
        ]
        headers.append((b"content-length", str(len(payload)).encode("ascii")))
        headers.append((PROOF_HEADER, response_proof(nonce, start["status"], payload).encode("ascii")))
        await send({"type": "http.response.start", "status": start["status"], "headers": headers})
        await send({"type": "http.response.body", "body": payload})


async def _refuse(send, status: int, code: str) -> None:
    payload = json.dumps({"error": {"code": code, "message": "This gateway only answers the Eve that started it."}}).encode("utf-8")
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode("ascii")),
    ]})
    await send({"type": "http.response.body", "body": payload})
