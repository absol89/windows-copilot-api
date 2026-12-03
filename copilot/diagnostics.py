"""Bounded, metadata-only gateway diagnostics for Eve debug builds.

No messages, reply text, tokens, socket URLs, account identifiers, raw errors,
conversation IDs or HTTP headers are ever serialized. The local diagnostic id
is independent of all Microsoft request/conversation identifiers.
"""

import hashlib
import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path


_LOCK = threading.Lock()
_MAX_BYTES = 512 * 1024
_ALLOWED_EVENTS = frozenset({
    "http_request", "auth_checked", "auth_rejected", "route_checked",
    "socket_connect", "socket_connected", "chat_sent", "upstream_complete",
    "upstream_failure", "fallback_decision", "http_result", "outbound_frame",
    "upstream_record", "auth_shape", "request_capture",
})
_ALLOWED_FIELDS = {
    "account": {"consumer", "organization", "unknown"},
    "conversation": {"new", "existing"},
    "route": {"consumer", "organization", "missing"},
    "request_shape": {"joined_uuid", "independent_uuid"},
    "stage": {"preflight", "preconnect", "connected", "sent", "response", "complete"},
    "outcome": {"success", "failed", "unknown", "blocked"},
    "reason": {
        "none", "account_changed", "tenant_missing", "route_missing",
        "http_rejected_pre_send", "hub_auth_rejected_after_send",
        "upstream_rejected", "socket_failure", "stream_timeout",
        "stream_incomplete", "human_verification", "unexpected",
        "model_route_unverified",
    },
    "fallback": {
        "none", "refresh_token_pre_send", "no_replay", "manual_sign_in",
    },
    "attempt": {"first", "one_preconnect_refresh"},
    "result_value": {
        "success", "error", "failure", "invalid_request", "unauthorized",
        "forbidden", "rate_limited", "server_error", "cancelled", "other",
        "empty", "non_string",
    },
    "result_message_category": {
        "none", "authorization", "rate_limited", "policy", "unsupported",
        "invalid_request", "payload_limit", "server_error", "other",
    },
    "capture_status": {"captured", "too_large", "failed"},
}
_ID_FIELDS = frozenset({
    "conversation_id", "request_id", "client_session_id", "upstream_conversation_id",
    "record_conversation_id", "item_conversation_id", "parser_conversation_id",
    "account_fingerprint", "tenant_id", "oid", "requested_conversation_id",
    "wire_conversation_id",
})
_SECRET_FIELDS = frozenset({"access_token", "gateway_secret"})
_DIGEST_FIELDS = frozenset({"prompt_sha256", "frame_sha256", "reply_sha256"})
_COUNT_FIELDS = frozenset({"prompt_chars", "reply_chars", "message_count", "record_type", "frame_type"})
_BOOL_FIELDS = frozenset({
    "start_of_session", "parser_done", "parser_error", "record_has_messages",
    "result_message_present",
})
_TEXT_FIELDS = {
    "model": re.compile(r"^[A-Za-z0-9_.-]{1,80}$"),
    "tone": re.compile(r"^[A-Za-z0-9_.-]{1,80}$"),
    "license_type": re.compile(r"^[A-Za-z0-9_.-]{1,80}$"),
    "scenario": re.compile(r"^[A-Za-z0-9_.-]{1,80}$"),
    "agent_host": re.compile(r"^[A-Za-z0-9_.-]{1,80}$"),
    "product": re.compile(r"^[A-Za-z0-9_.-]{1,80}$"),
    "source": re.compile(r"^(officeweb|copilotcom)$"),
    "locale": re.compile(r"^[a-z]{2}-[a-z]{2}$"),
    "frame_target": re.compile(r"^(chat|unknown)$"),
    "record_target": re.compile(r"^(update|other|none)$"),
    "record_keys": re.compile(r"^[A-Za-z0-9_,]{0,200}$"),
    "item_keys": re.compile(r"^[A-Za-z0-9_,]{0,200}$"),
    "result_keys": re.compile(r"^[A-Za-z0-9_,]{0,200}$"),
}


def result_value_marker(value) -> str | None:
    """Classify an upstream result without printing untrusted response text."""
    if value is None:
        return None
    if not isinstance(value, str):
        return "non_string"
    if not value:
        return "empty"
    known = {
        "success": "success", "error": "error", "failed": "failure",
        "failure": "failure", "invalidrequest": "invalid_request",
        "unauthorized": "unauthorized", "forbidden": "forbidden",
        "toomanyrequests": "rate_limited", "ratelimited": "rate_limited",
        "throttled": "rate_limited", "internalservererror": "server_error",
        "cancelled": "cancelled", "canceled": "cancelled",
    }
    return known.get(value.replace("_", "").replace("-", "").lower(), "other")


def result_message_category(value) -> str:
    """Only log a coarse classification of a potentially sensitive error message."""
    if not isinstance(value, str) or not value:
        return "none"
    message = value.lower()
    if any(word in message for word in ("unauthorized", "unauthenticated", "token", "authentication", "sign in")):
        return "authorization"
    if any(word in message for word in ("rate limit", "quota", "throttl", "too many requests", "429")):
        return "rate_limited"
    if any(word in message for word in ("policy", "permission", "not allowed", "not permitted", "blocked by")):
        return "policy"
    if any(word in message for word in ("unsupported", "not supported", "unavailable for")):
        return "unsupported"
    if any(word in message for word in ("invalid", "bad request", "malformed")):
        return "invalid_request"
    if any(word in message for word in ("too long", "too large", "exceeds", "length limit", "size limit")):
        return "payload_limit"
    if any(word in message for word in ("internal server", "service unavailable", "server error")):
        return "server_error"
    return "other"


def id_marker(value) -> str | None:
    """Preserve literal null, empty and missing separately; hash present identifiers."""
    if value is None:
        return None
    if value == "":
        return "[empty]"
    return "sha256:" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def secret_marker(value) -> str | None:
    """A missing secret must print as null; a present secret never prints its value."""
    if value is None:
        return None
    return "[empty]" if value == "" else "[present: redacted]"


def content_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_diagnostic_id() -> str:
    return secrets.token_hex(6)


def diagnostic_path() -> Path:
    # Eve sets COPILOT_DEBUG_LOG for its debug flavor; keep a separate bounded file.
    return Path(os.environ.get("COPILOT_SESSION_DIR", "session")) / "diagnostics" / "gateway-debug.jsonl"


def diagnostics_enabled() -> bool:
    """Fail closed: only Eve's compiled debug flavor opts in with exact '1'."""
    return os.environ.get("COPILOT_DEBUG_LOG") == "1"


def diagnostic_event(diagnostic_id: str, event: str, **fields: object) -> None:
    if not diagnostics_enabled():
        return
    if not re.fullmatch(r"[a-f0-9]{12}", diagnostic_id) or event not in _ALLOWED_EVENTS:
        return
    safe = {
        key: value
        for key, value in fields.items()
        if key in _ALLOWED_FIELDS and isinstance(value, str)
        and value in _ALLOWED_FIELDS[key]
    }
    for key, value in fields.items():
        if key == "result_value" and value is None:
            safe[key] = None
        elif key in _ID_FIELDS:
            safe[key] = id_marker(value)
        elif key in _SECRET_FIELDS:
            safe[key] = secret_marker(value)
        elif key in _DIGEST_FIELDS and isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value):
            safe[key] = value
        elif key in _COUNT_FIELDS and type(value) is int and 0 <= value <= 1000000:
            safe[key] = value
        elif key in _BOOL_FIELDS and type(value) is bool:
            safe[key] = value
        elif key in _TEXT_FIELDS and isinstance(value, str) and _TEXT_FIELDS[key].fullmatch(value):
            safe[key] = value
    line = json.dumps({
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "diagnostic_id": diagnostic_id,
        "event": event,
        **safe,
    }, separators=(",", ":")) + "\n"
    try:
        with _LOCK:
            dest = diagnostic_path()
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Bound the size without retaining a second long-lived copy.
            if dest.exists() and dest.stat().st_size + len(line.encode("utf-8")) > _MAX_BYTES:
                dest.write_text("", encoding="utf-8")
            with dest.open("a", encoding="utf-8") as stream:
                stream.write(line)
    except OSError:
        # Diagnostics must never change whether a tool call is executed.
        return
