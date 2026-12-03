"""One-shot, human-armed capture of the app-constructed Copilot WebSocket request.

Unlike ordinary diagnostics, a capture deliberately includes the entire user
prompt and JSON hub frames. It is OFF unless the operator arms a short-lived
marker in this gateway's private session directory. Reusable credentials and
account identifiers in the URL are removed before writing to disk.
"""

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from .diagnostics import diagnostic_event, diagnostics_enabled


_LOCK = threading.Lock()
_MAX_CAPTURE_BYTES = 512 * 1024
_MAX_ARM_SECONDS = 10 * 60
_SECRET_KEY = re.compile(r"token|secret|cookie|password|authorization|signature|credential", re.I)


def capture_directory() -> Path:
    return Path(os.environ.get("COPILOT_SESSION_DIR", "session")) / "diagnostics"


def _fingerprint(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _safe_url(url: str) -> dict:
    parsed = urlsplit(url)
    # The Chathub route puts account oid and tenant in its path.
    path = re.sub(
        r"(/Chathub/)([^/@]+)@([^/]+)$",
        lambda match: match.group(1) + _fingerprint(match.group(2)) + "@" + _fingerprint(match.group(3)),
        parsed.path, flags=re.I,
    )
    parameters = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() == "xroutingparametersessionkey":
            safe_value = _fingerprint(value)
        elif _SECRET_KEY.search(key) or key.lower() in {"oid", "tenant", "tenantid"}:
            safe_value = "[REDACTED]"
        else:
            safe_value = value
        # Preserve parameter ordering and duplicate keys; URL escaping is transport-owned.
        parameters.append({"name": key, "value": safe_value})
    return {"scheme": parsed.scheme, "host": parsed.netloc, "path": path, "query_parameters": parameters}


def _armed(marker: Path) -> bool:
    try:
        # Consume before dispatch; an ambiguous send must never generate an
        # automatic second capture or replay.
        marker_data = marker.read_text(encoding="utf-8-sig")
        marker.unlink()
        payload = json.loads(marker_data)
        if payload.get("schema") != "eve.copilot-request-capture-arm/1":
            return False
        timestamp = datetime.fromisoformat(payload["created_at_utc"].replace("Z", "+00:00"))
        seconds = (datetime.now(timezone.utc) - timestamp.astimezone(timezone.utc)).total_seconds()
        return 0 <= seconds <= _MAX_ARM_SECONDS
    except (ValueError, KeyError, TypeError, UnicodeError, OSError, AttributeError):
        return False


def capture_request_if_armed(diagnostic_id: str, websocket_url: str, origin: str,
                             handshake: bytes, ping: bytes, chat_frame: bytes) -> None:
    """Write one opt-in export without changing the network request or its outcome."""
    # A marker must never override a shipping/dev gateway's disabled diagnostics.
    # Return before even inspecting the session directory or request bytes.
    if not diagnostics_enabled():
        return
    directory = capture_directory()
    marker = directory / "capture-next-request.json"
    if not marker.exists():
        return
    try:
        with _LOCK:
            if not marker.exists() or not _armed(marker):
                return
        request = {
            "schema": "eve.copilot-request-capture/1",
            "captured_at_utc": datetime.now(timezone.utc).isoformat(),
            "diagnostic_id": diagnostic_id,
            "privacy_warning": "Contains the full prompt and tool instructions. Review locally before sharing. Credentials and account identifiers in the URL are redacted; text may itself contain sensitive information.",
            "websocket_connect": {
                "url": _safe_url(websocket_url),
                "explicit_headers": {"Origin": origin},
                "note": "Curl-generated handshake headers and TLS details are not captured.",
            },
            "outbound_signalr_frames": [
                {"name": "handshake", "json": json.loads(handshake.decode("utf-8").rstrip("\x1e"))},
                {"name": "ping", "json": json.loads(ping.decode("utf-8").rstrip("\x1e"))},
                {"name": "chat", "json": json.loads(chat_frame.decode("utf-8").rstrip("\x1e"))},
            ],
            "frame_wire_sha256": hashlib.sha256(chat_frame).hexdigest(),
        }
        data = (json.dumps(request, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        if len(data) > _MAX_CAPTURE_BYTES:
            diagnostic_event(diagnostic_id, "request_capture", capture_status="too_large")
            return
        filename = directory / f"request-{diagnostic_id}.json"
        # No overwrites, no content in the regular diagnostics, no debug-mode
        # auto-enablement, and private-by-default permissions on POSIX.
        descriptor = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
        diagnostic_event(diagnostic_id, "request_capture", capture_status="captured")
    except (OSError, ValueError, TypeError, UnicodeError):
        diagnostic_event(diagnostic_id, "request_capture", capture_status="failed")
