"""Pure-HTTP Copilot driver.

Speaks copilot.com's chat protocol (a SignalR WebSocket on substrate.office.com,
see :mod:`copilot.protocol`) directly over ``curl_cffi`` — no browser required.
This is the low-level engine; most callers should use
:class:`copilot.client.CopilotClient`. The browser (:mod:`copilot.browser`) is
only used to sign in and, as a fallback, to mint a fresh token.
"""

import re
import time
import uuid
from http.cookiejar import CookieJar
from select import select
from typing import Optional
from urllib.parse import quote, urlencode

from curl_cffi.const import CurlECode, CurlInfo
from curl_cffi.curl import CurlError
from curl_cffi.requests import CurlWsFlag, Session

from .models import AbstractProvider, Conversation, ImageType
from .diagnostics import (
    content_digest, diagnostic_event, new_diagnostic_id,
    result_message_category, result_value_marker,
)
from .request_capture import capture_request_if_armed
from .protocol import (
    CHATHUB_URL, HANDSHAKE, HUB_PARAMS, MSA_TENANT, PING, VARIANTS,
    TurnParser, chat_frame, chat_origin, encode, split_records,
)

# curl_cffi's WebSocket.recv() loops on CURLE_AGAIN forever (select() then retry)
# and never returns on an idle socket, so we drive the fragment loop ourselves to
# honour a deadline. CURL_SOCKET_BAD is libcurl's "no active socket" sentinel.
_CURL_SOCKET_BAD = -1


def _confirmed_preconnect_auth_rejection(error: Exception) -> bool:
    """Only retry on a recognizable handshake HTTP status, never a token substring."""
    return bool(re.search(
        r"\b(?:HTTP(?:/[0-9.]+)?\s+|(?:status|response)\s*(?:code)?\s*[:=]\s*)(?:401|403)\b",
        str(error), flags=re.IGNORECASE,
    ))


class ClearanceRequired(RuntimeError):
    """copilot.com refused the turn pending a human-verification check.

    The chat backend accepts signed-in turns without one today; this is raised
    if it starts rejecting them with a challenge/captcha result, so callers get
    a clear error instead of a generic failure.
    """


class AuthExpired(RuntimeError):
    """The chat socket rejected the access token (expired or revoked)."""

    def __init__(self, message: str, retry_safe: bool = False):
        super().__init__(message)
        # Only a proved 401/403 on WebSocket CONNECT may be retried.
        self.retry_safe = retry_safe


class Copilot(AbstractProvider):
    label = "Microsoft Copilot"
    url = "https://copilot.com"
    working = True
    supports_stream = True
    default_model = "Copilot"
    needs_auth = True  # copilot.com only chats when signed in

    def create_completion(
            self,
            prompt: str,
            stream: bool = False,
            proxy: str = None,
            timeout: int = 900,
            image: ImageType = None,
            conversation: Optional[Conversation] = None,
            conversation_id: str = None,
            return_conversation: bool = False,
            access_token: str = None,
            oid: str = None,
            tenant: str = MSA_TENANT,
            tone: str = "Magic",
            license_type: str = None,
            scenario: str = None,
            agent_host: str = None,
            product: str = None,
            diagnostic_id: str = None,
            **kwargs
        ):
        """Stream a Copilot reply to ``prompt``.

        Opens the chat hub socket with the signed-in ``access_token`` (scope
        ``substrate.office.com/sydney``) for the account ``oid``, sends one
        ``chat`` invocation and yields reply text as it streams. ``prompt`` is
        sent as one user message (the protocol has no separate system/role
        channel).

        Conversation targeting (first match wins):
          * ``conversation`` — reuse an existing :class:`Conversation` object;
          * ``conversation_id`` — continue a conversation by its id string;
          * neither — start a fresh one (the client picks its id). With
            ``return_conversation`` the new :class:`Conversation` is yielded first.
        """
        if image is not None:
            raise NotImplementedError("Image input isn't supported on copilot.com yet.")
        if conversation is not None:
            conversation_id = conversation.conversation_id
            access_token = access_token or conversation.access_token
        if not access_token or not oid:
            raise ValueError("A signed-in access_token and account oid are required "
                             "(see copilot.auth.load_auth).")
        if not tenant:
            raise ValueError("Verified Copilot tenant is required; no consumer fallback.")

        requested_conversation_id = conversation_id
        start_of_session = conversation_id is None
        if start_of_session:
            conversation_id = str(uuid.uuid4())
            if return_conversation:
                yield Conversation(conversation_id, CookieJar(), access_token)

        diagnostic_id = diagnostic_id or new_diagnostic_id()
        if tenant != MSA_TENANT:
            # Captured Microsoft 365 Copilot: same UUID, compact requestId and
            # canonical clientSessionId. Do not alter the consumer route.
            shared = uuid.uuid4()
            request_id, session_id = shared.hex, str(shared)
        else:
            request_id, session_id = str(uuid.uuid4()), str(uuid.uuid4())
        diagnostic_event(
            diagnostic_id, "route_checked",
            route="consumer" if tenant == MSA_TENANT else "organization",
            conversation="new" if start_of_session else "existing",
            request_shape="independent_uuid" if tenant == MSA_TENANT else "joined_uuid",
            conversation_id=conversation_id, requested_conversation_id=requested_conversation_id,
            request_id=request_id,
            client_session_id=session_id, tenant_id=tenant, oid=oid,
            access_token=access_token,
            license_type=license_type, scenario=scenario,
            agent_host=agent_host, product=product,
        )
        hub_params = dict(HUB_PARAMS)
        if tenant != MSA_TENANT:
            hub_params["source"] = "officeweb"
        if license_type:
            hub_params["licenseType"] = license_type
        if scenario:
            hub_params["scenario"] = scenario
        if agent_host:
            hub_params["agentHost"] = agent_host
        if product:
            hub_params["product"] = product
        query = {
            "chatsessionid": request_id,
            "XRoutingParameterSessionKey": oid,
            "clientrequestid": request_id,
            "X-SessionId": session_id,
            "ConversationId": conversation_id,
            "access_token": access_token,
            "variants": VARIANTS,
            **hub_params,
        }
        websocket_url = (CHATHUB_URL.format(oid=oid, tenant=tenant) + "?"
                         + urlencode(query, quote_via=quote, safe=","))

        diagnostic_event(diagnostic_id, "socket_connect", stage="preconnect")
        with Session(timeout=timeout, proxy=proxy, impersonate="chrome",
                     headers={"Origin": chat_origin(tenant)}) as session:
            try:
                wss = session.ws_connect(websocket_url)
            except CurlError as exc:
                if _confirmed_preconnect_auth_rejection(exc):
                    diagnostic_event(diagnostic_id, "upstream_failure", stage="preconnect",
                                     reason="http_rejected_pre_send", outcome="failed")
                    raise AuthExpired("Copilot rejected the access token before chat transmission.", retry_safe=True) from None
                diagnostic_event(diagnostic_id, "upstream_failure", stage="preconnect",
                                 reason="socket_failure", outcome="unknown")
                raise
            diagnostic_event(diagnostic_id, "socket_connected", stage="connected")
            try:
                wss.send(HANDSHAKE, CurlWsFlag.TEXT)
                wss.send(PING, CurlWsFlag.TEXT)
                frame = chat_frame(prompt, request_id, session_id, start_of_session, tone=tone)
                frame_bytes = encode(frame)
                diagnostic_event(
                    diagnostic_id, "outbound_frame", request_id=request_id,
                    client_session_id=session_id, conversation_id=conversation_id,
                    requested_conversation_id=requested_conversation_id,
                    wire_conversation_id=frame["arguments"][0].get("conversationId"),
                    access_token=access_token, prompt_chars=len(prompt),
                    prompt_sha256=content_digest(prompt), frame_sha256=content_digest(frame_bytes.decode("utf-8")),
                    frame_type=frame["type"], frame_target=frame["target"],
                    start_of_session=start_of_session, tone=tone,
                    source=frame["arguments"][0]["source"],
                    locale=frame["arguments"][0]["message"]["locale"],
                )
                capture_request_if_armed(
                    diagnostic_id, websocket_url, chat_origin(tenant),
                    HANDSHAKE, PING, frame_bytes,
                )
                wss.send(frame_bytes, CurlWsFlag.TEXT)
                diagnostic_event(diagnostic_id, "chat_sent", stage="sent", conversation_id=conversation_id)
                upstream_id = yield from self._read_stream(wss, timeout, diagnostic_id=diagnostic_id)
                diagnostic_event(diagnostic_id, "upstream_complete", stage="complete", outcome="success",
                                 conversation_id=conversation_id, upstream_conversation_id=upstream_id)
            except Exception as exc:
                reason = (
                    "human_verification" if isinstance(exc, ClearanceRequired)
                    else "hub_auth_rejected_after_send" if isinstance(exc, AuthExpired)
                    else "stream_timeout" if isinstance(exc, TimeoutError)
                    else "stream_incomplete" if isinstance(exc, RuntimeError) and
                    str(exc).startswith("COPILOT_STREAM_INCOMPLETE")
                    else "upstream_rejected" if isinstance(exc, RuntimeError)
                    else "socket_failure"
                )
                diagnostic_event(diagnostic_id, "upstream_failure", stage="response",
                                 reason=reason, outcome="unknown", upstream_conversation_id=None)
                raise

    def _read_stream(self, wss, timeout: int, idle_timeout: int = 90, diagnostic_id: str = None):
        """Consume hub records until the turn completes, yielding reply text.

        ``idle_timeout`` bounds how long we wait for the *next* frame, so a
        stalled socket raises instead of blocking for the full ``timeout``.
        """
        parser = TurnParser()
        buffer = ""
        last_record = None
        records_logged = 0
        overall_deadline = time.time() + timeout
        while not parser.done:
            idle_deadline = time.time() + idle_timeout
            try:
                chunk = self._recv_frame(wss, min(overall_deadline, idle_deadline))
            except Exception as exc:
                raise RuntimeError("COPILOT_STREAM_INCOMPLETE: socket closed before final acknowledgement.") from exc
            if chunk is None:  # deadline passed with no frame
                if time.time() >= overall_deadline:
                    raise TimeoutError(f"Copilot stream exceeded {timeout}s")
                raise TimeoutError(
                    f"Copilot chat socket went silent for {idle_timeout}s; "
                    "upstream outcome uncertain."
                )
            buffer += chunk.decode("utf-8", "replace")
            *complete, buffer = buffer.split("\x1e")
            for record in split_records("\x1e".join(complete)):
                last_record = record
                for text in parser.feed(record):
                    yield text
                if diagnostic_id and records_logged < 32:
                    item = record.get("item") if isinstance(record.get("item"), dict) else {}
                    safe_keys = {"type", "target", "arguments", "item", "error", "invocationId",
                                 "conversationId", "result", "messages", "writeAtCursor"}
                    result_fields = {}
                    if record.get("type") == 2:
                        result = item.get("result") if isinstance(item.get("result"), dict) else {}
                        message = result.get("message")
                        result_fields = {
                            "result_value": result_value_marker(result.get("value")),
                            "result_keys": ",".join(sorted({"value", "message", "code", "errorCode"}.intersection(result))),
                            "result_message_present": bool(message),
                            "result_message_category": result_message_category(message),
                        }
                    diagnostic_event(
                        diagnostic_id, "upstream_record",
                        record_type=record.get("type") if type(record.get("type")) is int else 0,
                        record_target=record.get("target") if record.get("target") == "update" else
                            "none" if record.get("target") is None else "other",
                        record_conversation_id=record.get("conversationId"),
                        item_conversation_id=item.get("conversationId"),
                        parser_conversation_id=parser.conversation_id,
                        record_keys=",".join(sorted(safe_keys.intersection(record.keys()))),
                        item_keys=",".join(sorted(safe_keys.intersection(item.keys()))),
                        record_has_messages=bool(item.get("messages") or record.get("arguments")),
                        parser_done=parser.done, parser_error=parser.error is not None,
                        **result_fields,
                    )
                    records_logged += 1
                if parser.error:
                    self._raise_error(parser.error)

        if not parser.done:
            raise RuntimeError("COPILOT_STREAM_INCOMPLETE: missing final upstream acknowledgement.")
        return parser.conversation_id

    @staticmethod
    def _raise_error(error) -> None:
        message = str(error)
        lowered = message.lower()
        if any(word in lowered for word in ("challenge", "captcha", "turnstile")):
            raise ClearanceRequired("Copilot asked for human verification.")
        if any(word in lowered for word in ("unauthorized", "token", "authentication")):
            raise AuthExpired("Copilot rejected authentication after chat transmission; do not replay.")
        raise RuntimeError(f"Copilot error: {message}")

    @staticmethod
    def _recv_frame(wss, deadline: float):
        """Block for one complete WS frame, or return ``None`` past ``deadline``.

        Reassembles libcurl's fragments like ``curl_cffi``'s own ``recv()`` but
        breaks out of the ``CURLE_AGAIN`` wait once ``deadline`` (epoch seconds)
        is reached, so an idle socket can't hang us indefinitely. Non-AGAIN curl
        errors (e.g. a closed connection) propagate to the caller.
        """
        sock_fd = wss.curl.getinfo(CurlInfo.ACTIVESOCKET)
        if sock_fd == _CURL_SOCKET_BAD:
            raise ConnectionError("WebSocket has no active socket")
        chunks = []
        while True:
            try:
                chunk, frame = wss.recv_fragment()
                chunks.append(chunk)
                if frame.bytesleft == 0 and frame.flags & CurlWsFlag.CONT == 0:
                    return b"".join(chunks)
            except CurlError as e:
                if e.code != CurlECode.AGAIN:
                    raise
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                select([sock_fd], [], [], min(0.5, remaining))
