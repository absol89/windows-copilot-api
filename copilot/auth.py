"""Signed-in session caching for the pure-HTTP path.

Bridges the one-time browser login to the headless :class:`copilot.driver.Copilot`
driver. ``session/token.json`` holds the chat access token (valid ~8h), the
refresh token that renews it, and the account id the chat socket is routed by.
Renewal is plain HTTP; the browser is only a fallback when the refresh token has
expired, and for the very first sign-in.
"""

import base64
import json
import os
import threading
import time
from pathlib import Path
from typing import Optional

from curl_cffi.requests import Session

from .protocol import (
    BROKER_CLIENT_ID, BROKER_REDIRECT_URI, CHAT_CLIENT_ID, CHAT_REDIRECT_URI,
    CHAT_SCOPE, TOKEN_ORIGIN, TOKEN_URL,
)

# All session state (browser profile + cached auth) lives under one folder.
SESSION_DIR = os.environ.get("COPILOT_SESSION_DIR", "session")
DEFAULT_PROFILE_DIR = str(Path(SESSION_DIR) / "profile")
DEFAULT_AUTH_FILE = str(Path(SESSION_DIR) / "token.json")
# Chat access tokens live ~8h; this caps how long a cached one is trusted.
AUTH_MAX_AGE = 7 * 60 * 60
# Renew this long before the token's own expiry.
_EXPIRY_MARGIN = 5 * 60
# Microsoft caps a browser app's refresh token at 24 hours from the sign-in
# that minted it, and renewing does not extend that. Past it, only the
# signed-in browser profile can start a new chain.
REFRESH_CHAIN_LIFETIME = 24 * 60 * 60
# Try to start a new chain from the profile this long before the cap.
_EXTEND_WINDOW = 4 * 60 * 60
# One load at a time: concurrent renewals would each rotate the refresh token.
_auth_lock = threading.RLock()
# What silent renewal has already proved impossible, so neither a poll nor a
# send repeats a doomed attempt. A rejected refresh is keyed by the snapshot's
# saved_at; a failed profile recapture by its chain (minted_at), which
# survives renewals. A new sign-in changes both.
_refresh_rejected: dict = {}
_recapture_failed: dict = {}


class AuthUnavailable(RuntimeError):
    """No usable token, and why: ``offline``, ``reauth_required`` or ``sign_in_required``."""

    def __init__(self, state: str, message: str):
        super().__init__(message)
        self.state = state


class RefreshUnreachable(ConnectionError):
    """The token endpoint gave no verdict, so the sign-in itself may be fine."""


def _chain_key(auth: dict):
    return auth.get("minted_at") or auth.get("saved_at")


def _jwt_claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
    except (IndexError, ValueError, UnicodeDecodeError):
        return {}


def _anchor_tenant(anchor: Optional[str]) -> Optional[str]:
    if not anchor or "@" not in anchor:
        return None
    return anchor.rsplit("@", 1)[-1] or None


def auth_from_token_response(
    body: dict,
    oid: str,
    anchor: str,
    stamp: float,
    token_url: Optional[str] = None,
) -> dict:
    """Build the ``token.json`` dict from an OAuth token-endpoint response."""
    claims = _jwt_claims(body["access_token"])
    return {
        "access_token": body["access_token"],
        "refresh_token": body.get("refresh_token"),
        "oid": oid,
        "anchor": anchor,
        "tenant": _anchor_tenant(anchor) or claims.get("tid"),
        "token_url": token_url,
        "expires_at": stamp + int(body.get("expires_in", 3600)),
        "saved_at": stamp,
        # When the browser minted this refresh chain; refresh_auth carries it over.
        "minted_at": stamp,
    }


def save_auth(auth: dict, path: str = DEFAULT_AUTH_FILE) -> dict:
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(auth, indent=2), encoding="utf-8")
    return auth


def read_cached_auth(path: str = DEFAULT_AUTH_FILE) -> dict:
    """Read the auth snapshot without refreshing it or opening a browser."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def refresh_auth(auth: dict, proxy: Optional[str] = None) -> Optional[dict]:
    """Renew the chat token over plain HTTP with the cached refresh token.

    Mirrors the request copilot.com's own MSAL broker makes. Returns the new
    auth dict, or ``None`` if the refresh token is missing, expired or revoked.
    Raises :class:`RefreshUnreachable` when the endpoint gave no verdict
    (offline, throttled, server error): that says nothing about the sign-in.
    """
    if not auth.get("refresh_token"):
        return None
    data = {
        "client_id": CHAT_CLIENT_ID,
        "redirect_uri": CHAT_REDIRECT_URI,
        "scope": CHAT_SCOPE,
        "grant_type": "refresh_token",
        "refresh_token": auth["refresh_token"],
        "client_info": "1",
        "brk_client_id": BROKER_CLIENT_ID,
        "brk_redirect_uri": BROKER_REDIRECT_URI,
    }
    if auth.get("anchor"):
        data["X-AnchorMailbox"] = auth["anchor"]
    try:
        with Session(impersonate="chrome", proxy=proxy, timeout=30) as session:
            token_url = auth.get("token_url") or TOKEN_URL
            separator = "&" if "?" in token_url else "?"
            response = session.post(
                f"{token_url}{separator}brk_client_id={BROKER_CLIENT_ID}",
                data=data,
                headers={"Origin": TOKEN_ORIGIN},
            )
    except Exception as exc:
        raise RefreshUnreachable("Microsoft's token endpoint could not be reached") from exc
    if response.status_code == 429 or response.status_code >= 500:
        raise RefreshUnreachable(f"Microsoft's token endpoint answered HTTP {response.status_code}")
    try:
        body = response.json()
    except Exception:
        return None
    if response.status_code != 200 or not isinstance(body, dict) or "access_token" not in body:
        return None
    # Refresh uses the previous OID as an input, so the reconstructed auth
    # cannot by itself detect a changed token identity. Reject a contradictory
    # Microsoft OID claim when the renewed access token exposes one. Some
    # tokens are opaque and have no decodable claims; the route still stays
    # bound to the previous browser-verified snapshot in that case.
    token_oid = _jwt_claims(body["access_token"]).get("oid")
    if isinstance(token_oid, str) and token_oid and token_oid.casefold() != auth["oid"].casefold():
        raise RuntimeError(
            "COPILOT_ACCOUNT_CHANGED: Microsoft refreshed a token for a different "
            "account. No chat was sent; explicitly sign in to the original "
            "account in Eve's Copilot Edge window."
        )
    renewed = auth_from_token_response(
        body,
        auth["oid"],
        auth.get("anchor"),
        time.time(),
        token_url=auth.get("token_url") or TOKEN_URL,
    )
    # The captured Chathub tenant is the verified *routing* tenant. The OAuth
    # anchor can name a different tenant; deriving tenant afresh here silently
    # changes the account fingerprint of an unchanged signed-in account.
    # A refresh-token grant does not rediscover the browser's chat route.
    # The 24-hour cap likewise runs from the browser sign-in, not this renewal;
    # a snapshot from before minted_at existed keeps an unknown cap.
    renewed.pop("minted_at", None)
    for key in ("tenant", "license_type", "scenario", "agent_host", "product", "minted_at"):
        if auth.get(key) is not None:
            renewed[key] = auth[key]
    # Some responses omit a new refresh token; keep the old one then.
    renewed["refresh_token"] = renewed["refresh_token"] or auth["refresh_token"]
    return renewed


def load_auth(
    path: str = DEFAULT_AUTH_FILE,
    profile_dir: str = DEFAULT_PROFILE_DIR,
    max_age: int = AUTH_MAX_AGE,
    proxy: Optional[str] = None,
    auto_login: bool = True,
    force: bool = False,
    retry_recapture: bool = False,
    use_profile: bool = True,
) -> dict:
    """Return ``{access_token, refresh_token, oid, ...}`` for the signed-in user.

    One caller at a time; see :func:`_load_auth`.
    """
    with _auth_lock:
        return _load_auth(path, profile_dir, max_age, proxy, auto_login, force, retry_recapture,
                          use_profile)


def _load_auth(path, profile_dir, max_age, proxy, auto_login, force, retry_recapture, use_profile) -> dict:
    """Return ``{access_token, refresh_token, oid, ...}`` for the signed-in user.

    In order: the cached token at ``path`` while fresh; a plain-HTTP refresh with
    the cached refresh token; a headless browser on the persistent
    ``profile_dir`` re-minting the token; and — when nothing is signed in yet and
    ``auto_login`` is true — a visible browser for interactive sign-in. Set
    ``auto_login=False`` (headless/CI) to get an :class:`AuthUnavailable`
    instead, whose ``state`` says whether Microsoft was unreachable or a human
    has to sign in. ``force`` skips the cached token (e.g. after the server
    rejected it). Without ``auto_login`` a profile recapture that already
    failed for this sign-in is not repeated unless ``retry_recapture``.
    ``use_profile=False`` stops after the HTTP renewal: a caller with a person
    waiting would rather open the sign-in window than wait on a headless browser.

    Intended for the pure-HTTP :class:`copilot.driver.Copilot` path::

        auth = load_auth()
        Copilot().create_completion(..., access_token=auth["access_token"],
                                    oid=auth["oid"])
    """
    cached: dict = {}
    p = Path(path)
    if p.exists():
        try:
            cached = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            cached = {}  # corrupt/unreadable -> refresh below
    now = time.time()
    if (not force and cached.get("access_token") and cached.get("oid")
            and now < cached.get("expires_at", 0) - _EXPIRY_MARGIN
            and now - cached.get("saved_at", 0) < max_age):
        return cached

    if cached.get("oid"):
        try:
            renewed = refresh_auth(cached, proxy=proxy)
        except RefreshUnreachable as exc:
            # Being offline is not being signed out: keep a token that is merely
            # inside the renewal margin, and never fall through to the browser.
            if not force and cached.get("access_token") and now < cached.get("expires_at", 0):
                return cached
            raise AuthUnavailable(
                "offline",
                "COPILOT_AUTH_OFFLINE: Microsoft could not be reached to renew the Copilot sign-in.",
            ) from exc
        if renewed:
            _refresh_rejected.pop(path, None)
            return save_auth(renewed, path)
        _refresh_rejected[path] = cached.get("saved_at")
    if not use_profile and not auto_login:
        raise AuthUnavailable(
            "reauth_required" if cached.get("oid") else "sign_in_required",
            "Not signed in (the cached Copilot sign-in could not be renewed over HTTP).",
        )
    return _recapture(cached, path, profile_dir, proxy, auto_login, retry_recapture)


def _recapture(cached: dict, path: str, profile_dir: str, proxy, auto_login: bool, retry: bool) -> dict:
    """Mint a new chain from the signed-in browser profile, headless first."""
    known = bool(cached.get("oid"))
    if known and not auto_login and not retry and _recapture_failed.get(path) == _chain_key(cached):
        raise AuthUnavailable(
            "reauth_required",
            "Not signed in (the browser profile could not renew this sign-in without a window).",
        )

    from .browser import BrowserCopilot

    # Refresh token expired: a signed-in profile can still mint a new one.
    bot = BrowserCopilot(profile_dir=profile_dir, headless=True, proxy=proxy)
    try:
        bot.start()
        auth = bot.capture_auth()
    finally:
        bot.close()
    if auth:
        if cached.get("oid"):
            # A headless recapture is not user authorization to switch the
            # profile to a different Microsoft account or Chathub route. Keep
            # the previous snapshot untouched so its Eve thread can recover
            # after the human explicitly signs back into that account.
            old_anchor = _anchor_tenant(cached.get("anchor"))
            new_anchor = _anchor_tenant(auth.get("anchor"))
            same_account = (
                cached.get("oid") == auth.get("oid")
                and (not old_anchor or old_anchor == new_anchor)
                and cached.get("tenant") == auth.get("tenant")
                and all(
                    cached.get(key) is None or cached[key] == auth.get(key)
                    for key in ("license_type", "scenario", "agent_host", "product")
                )
            )
            if not same_account:
                raise RuntimeError(
                    "COPILOT_ACCOUNT_CHANGED: background account refresh found a "
                    "different Microsoft account or chat route. No chat was sent "
                    "and the previous account snapshot was preserved. Explicitly "
                    "sign in to the original Microsoft account in Eve's Copilot "
                    "Edge window to continue the existing Eve chat."
                )
        _refresh_rejected.pop(path, None)
        _recapture_failed.pop(path, None)
        return save_auth(auth, path)

    if not auto_login:
        if known:
            _recapture_failed[path] = _chain_key(cached)
        raise AuthUnavailable(
            "reauth_required" if known else "sign_in_required",
            "Not signed in (no Copilot token in the browser profile). "
            "Run `python -m copilot login` and sign in first.",
        )

    print("No saved Copilot session found — opening a browser to sign in...")
    auth = BrowserCopilot(profile_dir=profile_dir, headless=False, proxy=proxy).login(path=path)
    if not auth.get("access_token"):
        raise RuntimeError(
            "Sign-in did not complete (no Copilot token captured). "
            "Run `python -m copilot login` and finish the Microsoft sign-in."
        )
    return auth


def auth_status(auth: Optional[dict] = None, path: str = DEFAULT_AUTH_FILE) -> dict:
    """Describe the cached sign-in without network, browser or secrets.

    ``ready``: the access token is unexpired. ``refreshable``: it expired but a
    silent renewal has not been ruled out. ``reauth_required``: silent renewal
    was tried for exactly this sign-in and a human has to sign in again.
    ``sign_in_required``: no account was ever signed in here.
    """
    if auth is None:
        auth = read_cached_auth(path)
    now = time.time()
    expires = auth.get("expires_at")
    expires = expires if isinstance(expires, (int, float)) and not isinstance(expires, bool) else None
    minted = auth.get("minted_at")
    minted = minted if isinstance(minted, (int, float)) and not isinstance(minted, bool) else None
    if not auth.get("oid"):
        state = "sign_in_required"
    elif auth.get("access_token") and expires is not None and expires > now:
        state = "ready"
    elif (_recapture_failed.get(path) == _chain_key(auth)
          and (_refresh_rejected.get(path) == auth.get("saved_at") or not auth.get("refresh_token"))):
        state = "reauth_required"
    else:
        state = "refreshable"
    return {
        "auth_state": state,
        "access_expires_in": None if expires is None else int(expires - now),
        # Seconds until plain-HTTP renewal stops working; None when unknown.
        "renewable_for": None if minted is None else int(minted + REFRESH_CHAIN_LIFETIME - now),
    }


def renew_auth(
    path: str = DEFAULT_AUTH_FILE,
    profile_dir: str = DEFAULT_PROFILE_DIR,
    proxy: Optional[str] = None,
    extend: bool = False,
    use_profile: bool = True,
) -> dict:
    """Renew the sign-in without a chat request and without a visible window.

    Safe to call from an idle timer: a fresh token is a no-op, an expired one is
    renewed over HTTP, and the headless profile is tried at most once per
    sign-in. ``extend`` also tries the profile shortly before the 24-hour cap
    while the current token still works, so a failure there costs nothing.
    ``use_profile=False`` is for a person who is waiting: HTTP renewal only, so
    the answer comes in seconds and ``reauth_required`` then means "not without
    the profile", which the visible sign-in settles.
    Returns :func:`auth_status`, with ``offline`` or ``account_mismatch`` when
    that is what stopped this attempt. Never raises.
    """
    with _auth_lock:
        stopped = None
        cached = read_cached_auth(path)
        if cached.get("oid"):
            try:
                current = load_auth(path, profile_dir, proxy=proxy, auto_login=False,
                                    use_profile=use_profile)
                left = auth_status(current, path)["renewable_for"]
                if (extend and use_profile and left is not None and left < _EXTEND_WINDOW
                        and _recapture_failed.get(path) != _chain_key(current)):
                    try:
                        _recapture(current, path, profile_dir, proxy, False, False)
                    except AuthUnavailable:
                        pass  # the current token still works; reauth comes at the cap
            except AuthUnavailable as exc:
                stopped = exc.state
            except Exception as exc:
                stopped = ("account_mismatch" if str(exc).startswith("COPILOT_ACCOUNT_CHANGED")
                           else "reauth_required")
        status = auth_status(path=path)
        if stopped and status["auth_state"] != "ready":
            status["auth_state"] = stopped
        return status
