"""C14 bounded, metadata-only gateway diagnostics.

No messages, reply text, tokens, socket URLs, account identifiers, raw errors,
conversation IDs or HTTP headers are ever serialized. The local diagnostic id
is independent of all Microsoft request/conversation identifiers.
"""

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
    "upstream_failure", "fallback_decision", "http_result",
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
    },
    "fallback": {
        "none", "refresh_token_pre_send", "no_replay", "manual_sign_in",
    },
    "attempt": {"first", "one_preconnect_refresh"},
}


def new_diagnostic_id() -> str:
    return secrets.token_hex(6)


def diagnostic_path() -> Path:
    # C14 debug candidate enables metadata diagnostics by default; set
    # COPILOT_DEBUG_LOG=0 to disable without changing an account/session.
    return Path(os.environ.get("COPILOT_SESSION_DIR", "session")) / "diagnostics" / "gateway-c14.jsonl"


def diagnostic_event(diagnostic_id: str, event: str, **fields: str) -> None:
    if os.environ.get("COPILOT_DEBUG_LOG", "1") == "0":
        return
    if not re.fullmatch(r"[a-f0-9]{12}", diagnostic_id) or event not in _ALLOWED_EVENTS:
        return
    safe = {
        key: value
        for key, value in fields.items()
        if key in _ALLOWED_FIELDS and isinstance(value, str)
        and value in _ALLOWED_FIELDS[key]
    }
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
