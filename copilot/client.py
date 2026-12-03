"""High-level Copilot client — the recommended entry point.

One client, many conversations addressed by id. :meth:`CopilotClient.chat`
returns the full reply plus the conversation id; pass that id back to continue
the same conversation, or omit it to start a fresh one. :meth:`CopilotClient.stream`
is the incremental variant.

    from copilot import CopilotClient

    client = CopilotClient()                       # reads current signed-in auth for each turn
    r = client.chat("My name is Tomato. Remember it.")
    print(r.text, r.conversation_id)

    r2 = client.chat("What's my name?", r.conversation_id)   # continue
    print(r2.text)

    for chunk in client.stream("Tell me a joke"):  # new conversation, streamed
        print(chunk, end="", flush=True)

The signed-in access token is refreshed transparently over HTTP; sign in once
with ``python -m copilot login``. Pass ``proxy=...`` to route requests through a
proxy.
"""

import sys
from dataclasses import dataclass, field
from typing import Generator, List, Optional, Union

from .auth import AUTH_MAX_AGE, load_auth
from .capabilities import resolve_model
from .driver import AuthExpired, Copilot
from .models import Conversation, ImageResponse
from .protocol import MSA_TENANT


class PreflightRefused(RuntimeError):
    """Refused before the request could leave this process; safe to send again."""


def _auth_refusal(exc: Exception) -> str:
    """Word a failed token renewal for the caller; fixed text, never the raw error."""
    state = getattr(exc, "state", None)
    if state == "offline":
        return ("COPILOT_AUTH_OFFLINE: Microsoft could not be reached to renew the Copilot "
                "sign-in. No message was sent; check the connection and send again.")
    if str(exc).startswith("COPILOT_ACCOUNT_CHANGED"):
        return str(exc)
    if state == "sign_in_required":
        return ("COPILOT_SIGN_IN_REQUIRED: no Microsoft account is signed in to Eve's Copilot "
                "gateway. No message was sent.")
    return ("COPILOT_REAUTH_REQUIRED: Microsoft needs you to sign in again before Copilot can "
            "continue. No message was sent; reconnect Copilot in Eve, then send again.")


def _status(msg: str) -> None:
    """Emit a recovery/progress line to stderr.

    Goes to stderr (not stdout) so it never mixes into the reply text the CLI and
    callers read off stdout. Plain ``print`` keeps it visible by default — this is
    a personal bridge, not a library that should stay silent."""
    print(f"[copilot] {msg}", file=sys.stderr, flush=True)


@dataclass
class ChatReply:
    """The full result of a :meth:`CopilotClient.chat` call."""

    text: str
    conversation_id: Optional[str]
    images: List[ImageResponse] = field(default_factory=list)


class ChatStream:
    """Iterable stream of reply chunks that also exposes the conversation id.

    Yields ``str`` text chunks (and :class:`~copilot.models.ImageResponse` for
    generated images). ``conversation_id`` is known up front when continuing an
    existing conversation, and is populated as soon as iteration begins when a
    new conversation is created.
    """

    def __init__(self, chunks: Generator, conversation_id: Optional[str]):
        self._chunks = chunks
        self.conversation_id = conversation_id

    def __iter__(self) -> Generator[Union[str, ImageResponse], None, None]:
        for item in self._chunks:
            if isinstance(item, Conversation):
                self.conversation_id = item.conversation_id
            else:
                yield item


class CopilotClient:
    """A Copilot client: one object, many conversations addressed by id.

    Parameters
    ----------
    anonymous:
        Not supported: copilot.com only chats when signed in. Kept so existing
        callers passing ``anonymous=False`` keep working.
    proxy:
        Optional ``scheme://user:pass@host:port`` proxy, applied to both the
        auth refresh and every request.
    max_age:
        Seconds a cached access token is trusted before it is refreshed.
    interactive_clear:
        Allow opening a visible sign-in window when no usable session exists.
        Default ``True``. Set ``False`` for headless/server use, where a
        ``RuntimeError`` is raised instead of popping a window.
    headless_clear:
        No effect; kept for compatibility with the previous version.
    """

    def __init__(
        self,
        anonymous: bool = False,
        proxy: Optional[str] = None,
        max_age: int = AUTH_MAX_AGE,
        interactive_clear: bool = True,
        headless_clear: bool = False,
    ):
        if anonymous:
            raise ValueError("copilot.com requires sign-in; anonymous chat isn't available.")
        self._driver = Copilot()
        self._proxy = proxy
        self._max_age = max_age
        self._interactive_clear = interactive_clear

    def stream(
        self,
        prompt: str,
        conversation_id: Optional[str] = None,
        **kwargs,
    ) -> ChatStream:
        """Stream the reply to ``prompt`` as a :class:`ChatStream`.

        Starts a new conversation when ``conversation_id`` is ``None``; otherwise
        continues that conversation. Read ``.conversation_id`` on the returned
        stream (during/after iteration) to continue the chat later.

        Token refresh can retry once only after a proven rejection before
        WebSocket connection; post-send errors are never replayed.
        """
        return ChatStream(
            self._stream_with_recovery(prompt, conversation_id, kwargs),
            conversation_id,
        )

    def _stream_with_recovery(self, prompt, conversation_id, kwargs):
        """Drive one turn; refresh/retry only after a verified pre-send 401/403."""
        from .diagnostics import diagnostic_event, new_diagnostic_id
        options = dict(kwargs)
        diagnostic_id = options.pop("diagnostic_id", None) or new_diagnostic_id()
        expected_account = options.pop("expected_account_fingerprint", None)
        spec = resolve_model(options.pop("model", None))
        for attempt in range(2):
            attempt_label = "first" if attempt == 0 else "one_preconnect_refresh"
            try:
                auth = self._fresh_auth(force=attempt > 0)
            except Exception as exc:
                # Whatever stopped the renewal, nothing has left this process: the
                # second attempt only follows a rejection proven before connecting.
                diagnostic_event(diagnostic_id, "auth_rejected",
                                 reason=getattr(exc, "state", None) or "renewal_failed",
                                 fallback="manual_sign_in", outcome="blocked", stage="preflight")
                raise PreflightRefused(_auth_refusal(exc)) from None
            diagnostic_event(diagnostic_id, "auth_shape", stage="preflight",
                             access_token=auth.get("access_token"), oid=auth.get("oid"),
                             tenant_id=auth.get("tenant"),
                             conversation_id=conversation_id)
            if expected_account is not None:
                from .capabilities import account_fingerprint, account_fingerprint_aliases
                if expected_account not in (account_fingerprint(auth), *account_fingerprint_aliases(auth)):
                    diagnostic_event(diagnostic_id, "auth_rejected", reason="account_changed",
                                     fallback="none", outcome="blocked", stage="preflight")
                    raise PreflightRefused(
                        "COPILOT_ACCOUNT_CHANGED: the signed-in account no longer matches "
                        "the account for this Eve conversation. No message was sent. "
                        "Sign back into the original Microsoft account through Eve's "
                        "Copilot Edge sign-in to continue this chat; use a new Eve chat "
                        "only if you intentionally changed Microsoft accounts."
                    )
            tenant = auth.get("tenant")
            if not tenant:
                diagnostic_event(diagnostic_id, "auth_rejected", reason="tenant_missing",
                                 fallback="manual_sign_in", outcome="blocked", stage="preflight")
                raise PreflightRefused(
                    "Copilot gateway cannot verify the signed-in account's tenant. "
                    "Sign in again before sending; no tenant is guessed."
                )
            if tenant != MSA_TENANT and not (
                auth.get("scenario") and auth.get("license_type")
            ):
                diagnostic_event(diagnostic_id, "auth_rejected", reason="route_missing",
                                 fallback="manual_sign_in", outcome="blocked", stage="preflight")
                raise PreflightRefused(
                    "Copilot work-account license/scenario was not observed during sign-in. "
                    "Re-discover the account before sending; the consumer-Free route is not used."
                )
            # A named model's paid route is not evidence about this work account: only
            # what sign-in observed is. A consumer account has no observed route to override.
            if tenant != MSA_TENANT and (
                (spec.license_type and spec.license_type != auth.get("license_type"))
                or (spec.scenario and spec.scenario != auth.get("scenario"))
            ):
                diagnostic_event(diagnostic_id, "auth_rejected", reason="model_route_unverified",
                                 fallback="none", outcome="blocked", stage="preflight")
                raise PreflightRefused(
                    "COPILOT_MODEL_ROUTE_UNVERIFIED: this model needs a Copilot license this work "
                    "account was not observed to have. Choose Auto or another model."
                )
            diagnostic_event(diagnostic_id, "auth_checked", stage="preflight",
                             account="consumer" if tenant == MSA_TENANT else "organization",
                             attempt=attempt_label,
                             conversation="new" if conversation_id is None else "existing")
            kw = dict(
                stream=True,
                proxy=self._proxy,
                access_token=auth["access_token"],
                oid=auth["oid"],
                tenant=tenant,
                license_type=spec.license_type or auth.get("license_type"),
                scenario=spec.scenario or auth.get("scenario"),
                agent_host=auth.get("agent_host"),
                product=auth.get("product"),
                tone=spec.tone,
                diagnostic_id=diagnostic_id,
                **options,
            )
            if conversation_id is None:
                kw["return_conversation"] = True  # have the driver hand back its id
            else:
                kw["conversation_id"] = conversation_id

            produced = False  # any user-visible output yet? (Conversation doesn't count)
            try:
                for item in self._driver.create_completion(prompt, **kw):
                    if not isinstance(item, Conversation):
                        produced = True
                    yield item
                return
            except AuthExpired as exc:
                if produced or attempt or not exc.retry_safe:
                    diagnostic_event(diagnostic_id, "fallback_decision", fallback="no_replay",
                                     reason="hub_auth_rejected_after_send", outcome="blocked",
                                     stage="response")
                    raise
                diagnostic_event(diagnostic_id, "fallback_decision", fallback="refresh_token_pre_send",
                                 reason="http_rejected_pre_send", stage="preconnect")
                _status("Connection rejected before chat was sent — refreshing the token once...")
            except Exception:
                diagnostic_event(diagnostic_id, "fallback_decision", fallback="no_replay",
                                 reason="upstream_rejected", outcome="blocked", stage="response")
                raise

    def chat(
        self,
        prompt: str,
        conversation_id: Optional[str] = None,
        **kwargs,
    ) -> ChatReply:
        """Return the full reply to ``prompt`` as a :class:`ChatReply`.

        Buffers the whole response; use :meth:`stream` for incremental output.
        """
        s = self.stream(prompt, conversation_id=conversation_id, **kwargs)
        text: List[str] = []
        images: List[ImageResponse] = []
        for item in s:
            if isinstance(item, str):
                text.append(item)
            elif isinstance(item, ImageResponse):
                images.append(item)
        return ChatReply("".join(text), s.conversation_id, images)

    def _fresh_auth(self, force: bool = False) -> dict:
        """Read the gateway-owned snapshot every turn, including explicit re-sign-in.

        The sign-in subprocess updates token.json independently. Caching a second
        copy here could keep sending under an old account after the user
        reauthorized the original account in Edge.
        """
        return load_auth(max_age=self._max_age, proxy=self._proxy,
                         auto_login=self._interactive_clear, force=force)
