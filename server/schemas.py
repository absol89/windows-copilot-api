"""Pydantic request models for the OpenAI-compatible endpoints."""

from typing import Any, List, Optional, Union

from pydantic import BaseModel

from .config import MODEL_NAME


class ChatMessage(BaseModel):
    role: str
    # content is a plain string, or OpenAI "content parts" (list of dicts), or
    # null for some tool/assistant messages.
    content: Optional[Union[str, List[Any]]] = None


class ChatCompletionRequest(BaseModel):
    messages: List[ChatMessage]
    model: Optional[str] = MODEL_NAME
    stream: bool = False
    # Copilot's own conversation id (returned in earlier responses). Pass it back
    # to continue that thread; omit it to start a fresh conversation. Outside
    # OpenAI's schema, but standard clients can set it via extra_body.
    conversation_id: Optional[str] = None
    # Eve binds resumed conversations to the exact signed-in account; do not
    # accept an upstream id under a different token after a profile switch.
    expected_account_fingerprint: Optional[str] = None
    # Any other OpenAI fields (temperature, max_tokens, ...) are accepted and
    # ignored — Copilot's consumer protocol doesn't expose those knobs.


class ModelDiscoveryRequest(BaseModel):
    models: List[str]


class AuthRenewRequest(BaseModel):
    # Also try to start a new 24-hour chain from the profile shortly before the cap.
    extend: bool = False
    # False when a person is waiting on the answer: skip the slow headless profile attempt.
    profile: bool = True
