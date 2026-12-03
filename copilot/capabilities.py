"""Account/model capabilities shared by the client and local API.

Copilot's chat protocol does not carry an OpenAI-style model id. The web client
selects a model/mode with the tone field. Keep the mapping explicit here and
only advertise named models after a local discovery declaration. Model discovery
is bound to the active account, but must not be described as live entitlement
verification until the corresponding authenticated picker was actually inspected.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Optional


DEFAULT_CAPABILITIES_FILE = str(
    Path(os.environ.get("COPILOT_SESSION_DIR", "session")) / "capabilities.json"
)


@dataclass(frozen=True)
class ModelSpec:
    id: str
    label: str
    tone: str
    scenario: Optional[str] = None
    license_type: Optional[str] = None


MODEL_CATALOG = {
    "copilot": ModelSpec("copilot", "Auto", "Magic"),
    "quick": ModelSpec("quick", "Quick response", "Gpt_5_5_Chat"),
    "think-deeper": ModelSpec("think-deeper", "Think deeper", "Gpt_5_5_Reasoning"),
    "gpt-5.6-quick": ModelSpec("gpt-5.6-quick", "GPT 5.6 Quick response", "Gpt_5_6_Chat"),
    "gpt-5.6-think-deeper": ModelSpec(
        "gpt-5.6-think-deeper", "GPT 5.6 Think deeper", "Gpt_5_6_Reasoning"
    ),
    "gpt-6-think-deeper": ModelSpec(
        "gpt-6-think-deeper",
        "GPT 6 Think deeper",
        "Gpt_6_Reasoning",
        scenario="OfficeWebPaidCopilot",
        license_type="Premium",
    ),
    "gpt-6-sol": ModelSpec("gpt-6-sol", "GPT 6 Sol", "Gpt_6_Sol_Reasoning"),
    "gpt-6.1-sol": ModelSpec("gpt-6.1-sol", "GPT 6.1 Sol", "Gpt_61_Sol_Reasoning"),
    "claude-sonnet": ModelSpec("claude-sonnet", "Claude Sonnet", "Claude_Sonnet"),
    "claude-sonnet-5": ModelSpec(
        "claude-sonnet-5",
        "Claude Sonnet 5",
        "Claude_Sonnet_5",
        scenario="OfficeWebPaidCopilot",
        license_type="Premium",
    ),
}

BASELINE_MODEL_IDS = ("copilot", "quick", "think-deeper")


def _flat(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


_LABEL_TO_ID = {
    _flat(spec.label): model_id for model_id, spec in MODEL_CATALOG.items()
}
_LABEL_TO_ID.update({
    "auto": "copilot",
    "magic": "copilot",
    "quick": "quick",
    "think": "think-deeper",
    "gpt 5 6 quick": "gpt-5.6-quick",
    "gpt 5 6 think": "gpt-5.6-think-deeper",
    "gpt 6 sol": "gpt-6-sol",
    "gpt 6 1 sol": "gpt-6.1-sol",
})


def normalize_model(value: str) -> Optional[str]:
    raw = value.strip()
    if raw in MODEL_CATALOG:
        return raw
    flat = _flat(raw)
    exact = _LABEL_TO_ID.get(flat)
    if exact:
        return exact
    matches = [
        (len(label), model_id)
        for label, model_id in _LABEL_TO_ID.items()
        if flat.startswith(label + " ")
    ]
    return max(matches)[1] if matches else None


def _capabilities_path(path: Optional[str] = None) -> Path:
    return Path(path or DEFAULT_CAPABILITIES_FILE)


def account_fingerprint(auth: Optional[dict] = None) -> Optional[str]:
    """Bind discovery to one Microsoft account without writing its raw oid."""
    if auth is None:
        from .auth import read_cached_auth
        auth = read_cached_auth()
    oid, tenant = auth.get("oid"), auth.get("tenant")
    if not isinstance(oid, str) or not oid or not isinstance(tenant, str) or not tenant:
        return None
    return hashlib.sha256((tenant + "\0" + oid).encode("utf-8")).hexdigest()


def account_fingerprint_aliases(auth: Optional[dict] = None) -> tuple[str, ...]:
    """Prove a legacy OAuth-anchor scope belongs to this same signed-in OID.

    Earlier gateways sometimes wrote the OAuth anchor tenant into the account
    binding instead of the browser-observed Chathub routing tenant. The alias
    contains no raw account data, and cannot authorize a different OID. It is
    not a route choice or permission to substitute consumer for work Copilot.
    """
    if auth is None:
        from .auth import read_cached_auth
        auth = read_cached_auth()
    current = account_fingerprint(auth)
    oid, anchor = auth.get("oid"), auth.get("anchor")
    if not current or not isinstance(oid, str) or not isinstance(anchor, str) or "@" not in anchor:
        return ()
    anchor_tenant = anchor.rsplit("@", 1)[-1]
    if not anchor_tenant:
        return ()
    legacy = hashlib.sha256((anchor_tenant + "\0" + oid).encode("utf-8")).hexdigest()
    return (legacy,) if legacy != current else ()


def load_discovered_model_ids(
    path: Optional[str] = None, account_key: Optional[str] = None
) -> tuple[str, ...]:
    ids = list(BASELINE_MODEL_IDS)
    p = _capabilities_path(path)
    bound_key = account_key or account_fingerprint()
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    values = (
        payload.get("models")
        if isinstance(payload, dict) and bound_key and payload.get("account") == bound_key
        else None
    )
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str):
                model_id = normalize_model(value)
                if model_id and model_id not in ids:
                    ids.append(model_id)
    return tuple(ids)


def discovery_complete(path: Optional[str] = None, account_key: Optional[str] = None) -> bool:
    bound_key = account_key or account_fingerprint()
    if not bound_key:
        return False
    try:
        payload = json.loads(_capabilities_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(payload, dict)
        and payload.get("account") == bound_key
        and isinstance(payload.get("models"), list)
    )


def save_discovered_models(
    values: Iterable[str], path: Optional[str] = None, account_key: Optional[str] = None
) -> tuple[str, ...]:
    bound_key = account_key or account_fingerprint()
    if not bound_key:
        raise ValueError("Sign in to the Copilot gateway before recording model discovery")
    found = []
    unknown = []
    for value in values:
        model_id = normalize_model(value)
        if model_id:
            if model_id not in found:
                found.append(model_id)
        else:
            unknown.append(value)
    if unknown:
        raise ValueError("Unsupported Copilot model label(s): " + ", ".join(unknown))
    p = _capabilities_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"account": bound_key, "models": found}, indent=2) + "\n",
        encoding="utf-8",
    )
    return load_discovered_model_ids(path, account_key=bound_key)


def available_models(
    path: Optional[str] = None, account_key: Optional[str] = None
) -> list[ModelSpec]:
    return [
        MODEL_CATALOG[model_id]
        for model_id in load_discovered_model_ids(path, account_key=account_key)
    ]


def resolve_model(
    model: Optional[str], path: Optional[str] = None, account_key: Optional[str] = None
) -> ModelSpec:
    model_id = normalize_model(model or "copilot")
    allowed = set(load_discovered_model_ids(path, account_key=account_key))
    if not model_id or model_id not in allowed:
        raise ValueError(
            f"Copilot model {model!r} is not available for this signed-in account. "
            f"Available: {', '.join(load_discovered_model_ids(path, account_key=account_key))}"
        )
    return MODEL_CATALOG[model_id]


def model_payload(spec: ModelSpec) -> dict:
    payload = asdict(spec)
    payload.pop("scenario", None)
    payload.pop("license_type", None)
    return payload
