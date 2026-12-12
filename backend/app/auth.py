"""The SMS login, checked on the server for every request under /streamlens/.

StreamLens has no login of its own. It opens from a tab inside SMS (Smart Monitoring System),
whose SingleID sign-in leaves a cookie (`cnamet`, a JWT) in the browser for the whole site.
The same cookie arrives with every StreamLens request, and SMS answers
`POST /sms/v1/auth/isAuthenticated` with it: 200 and `"Status": "Pass"` for a valid login, 403
otherwise. SMS reads the token from the `X-Access-Token` header as well as the cookie and wants
`Menu: Login`, as its own pages send; without them it answers 403 to a valid token. A visitor
without a valid login is sent to the SMS home page to sign in.

A valid login is not enough. StreamLens is for the users SMS grants its `Settings` menu
(`RBA_SMS_REQUIRED_HEADER`): with the same token, `GET /sms/v1/roles/getUserRoles` lists the
menu headers the user holds (`Result.headers[].headerName`), and a user without that one is
refused with "Access Denied" and sent to the SMS home page (`RBA_SMS_HOME_PATH`). SMS that
cannot list the roles lets nobody in, exactly as a login check that cannot answer.

nginx asks `GET /api/auth/verify` before serving the page, its assets, an API call or a
WebSocket (`auth_request`), and `AuthMiddleware` applies the same check to anything reaching the
backend directly, so neither path is open. With `RBA_ENV=local` nothing is checked.

SMS is asked as rarely as the login allows:

- once per token: the answer is kept until the token's own `exp`, about four hours, so a
  signed-in user's clicks never reach SMS;
- requests that arrive together for an unknown token share one call;
- a token whose `exp` has passed is refused without a call;
- a refusal, or a user without the role, is kept for a minute, so a stale cookie cannot hammer
  SMS and a role granted in SMS takes effect within a minute;
- an SMS that cannot answer is never remembered, and never lets anyone in.

An SMS logout does not revoke the token, so StreamLens trusts it until `exp` exactly as SMS
does. The cookie carries no `SameSite`, so a browser sends it with a form another site posts
here: a request that changes something must come from this deployment's own origin.

The token is a credential: it is never logged, never put in a URL or a message, and the cache
holds only its SHA-256.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings
from app.net.fetcher import Fetcher

logger = logging.getLogger(__name__)

ALLOWED, REFUSED, FORBIDDEN, UNVERIFIABLE = 200, 401, 403, 503
# How the verify endpoint spells UNVERIFIABLE to nginx, whose auth_request takes only 2xx/401/403.
NGINX_UNVERIFIABLE = 403
USER_HEADER = "X-StreamLens-User"
LOGIN_HEADER = "X-Login-URL"
# Set on a 403 from the verify endpoint when the user lacks the role, so nginx tells "Access
# Denied" apart from "SMS cannot answer", which travels as 403 too.
DENIED_HEADER = "X-StreamLens-Denied"
HOME_HEADER = "X-SMS-Home"
ACCESS_DENIED = "Access Denied"

# Reachable without a login: the check itself, and the probes a load balancer or monitoring
# makes against the backend directly (they report state, never data).
EXEMPT_PATHS = ("/api/auth/verify", "/api/health", "/api/metrics")
# The cache is bounded; past this, expired entries are dropped before a new one is added.
CACHE_LIMIT = 10_000


@dataclass(frozen=True, slots=True)
class Verdict:
    status: int
    user: str = ""
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.status == ALLOWED


_cache: dict[str, tuple[Verdict, float]] = {}
_inflight: dict[str, asyncio.Future[Verdict]] = {}


def clear_cache() -> None:
    _cache.clear()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_expiry(token: str) -> float | None:
    """The token's `exp` (Unix seconds) from its JWT payload, or None when it has none.

    Read without verifying the signature, so it is used only to refuse early and to bound how
    long SMS's own answer is trusted; it never lets anyone in by itself.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload.encode()))
    except (ValueError, TypeError):
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    return float(exp) if isinstance(exp, int | float) and not isinstance(exp, bool) else None


def _cookies(cookie_header: str | None) -> list[tuple[str, str]]:
    """Every name=value pair in a Cookie header, in order.

    Split by hand: `SimpleCookie` stops reading, silently, at the first cookie it considers
    malformed (a JSON value, a space, a stray quote), and every cookie after it is lost.
    """
    pairs: list[tuple[str, str]] = []
    for part in (cookie_header or "").split(";"):
        name, sep, value = part.partition("=")
        if sep and name.strip():
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            pairs.append((name.strip(), value))
    return pairs


def cookie_token(cookie_header: str | None) -> str | None:
    """The SMS token from a Cookie header, or None. The first non-empty one wins: a browser
    sends the cookie with the most specific path first."""
    wanted = get_settings().rba_sms_cookie_name
    for name, value in _cookies(cookie_header):
        if name == wanted and value:
            return value
    return None


_logged: dict[str, float] = {}


def _log_refusal(reason: str) -> None:
    """A refusal's reason, at most once a minute per reason. Never a token or a value."""
    now = time.time()
    if now - _logged.get(reason, 0.0) >= 60:
        _logged[reason] = now
        logger.warning("SMS login refused: %s", reason)


def _remember(key: str, verdict: Verdict, token: str) -> None:
    settings = get_settings()
    now = time.time()
    if verdict.allowed:
        expiry = token_expiry(token)
        lifetime = (expiry - now) if expiry is not None else float(settings.rba_sms_auth_fallback_s)
        if settings.rba_sms_auth_max_cache_s > 0:
            lifetime = min(lifetime, float(settings.rba_sms_auth_max_cache_s))
    elif verdict.status in (REFUSED, FORBIDDEN):
        lifetime = float(settings.rba_sms_auth_refused_cache_s)
    else:
        return  # SMS could not answer: ask again next time.
    if lifetime <= 0:
        return
    if len(_cache) >= CACHE_LIMIT:
        for stale in [k for k, (_, until) in _cache.items() if until <= now]:
            del _cache[stale]
        if len(_cache) >= CACHE_LIMIT:
            _cache.pop(next(iter(_cache)))
    _cache[key] = (verdict, now + lifetime)


def _read_user(body: str) -> tuple[bool, str]:
    """Whether SMS's reply says Pass, and who the user is."""
    try:
        payload: Any = json.loads(body)
    except ValueError:
        return False, ""
    if not isinstance(payload, dict) or str(payload.get("Status", "")).lower() != "pass":
        return False, ""
    data = payload.get("UserData")
    if isinstance(data, dict):
        name = data.get("knoxId") or data.get("userId") or ""
        return True, str(name)
    return True, ""


def _sms_headers(token: str) -> dict[str, str]:
    """What SMS's own pages send: the token as the cookie and in its header, and `Menu`."""
    settings = get_settings()
    return {
        "Cookie": f"{settings.rba_sms_cookie_name}={token}",
        settings.rba_sms_token_header: token,
        "Menu": settings.rba_sms_menu,
        "Origin": settings.site_origin,
        "Referer": settings.home_url,
        "Accept": "application/json",
        "User-Agent": "StreamLens",
    }


def role_headers(body: str) -> tuple[bool, list[str]]:
    """Whether a getUserRoles reply says Pass, and the menu headers it lists."""
    try:
        payload: Any = json.loads(body)
    except ValueError:
        return False, []
    if not isinstance(payload, dict) or str(payload.get("Status", "")).lower() != "pass":
        return False, []
    result = payload.get("Result")
    entries = result.get("headers") if isinstance(result, dict) else None
    names = [
        str(entry.get("headerName", "")).strip()
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, dict)
    ]
    return True, [name for name in names if name]


async def _ask_roles(token: str, user: str) -> Verdict:
    """Whether SMS grants this user the menu header StreamLens requires."""
    settings = get_settings()
    required = settings.rba_sms_required_header.strip()
    if not required:
        return Verdict(ALLOWED, user=user)
    fetcher = Fetcher(timeout_s=settings.rba_sms_timeout_s, per_host_connections=4)
    try:
        result = await fetcher.fetch(
            f"{settings.sms_origin}{settings.rba_sms_roles_path}",
            headers=_sms_headers(token),
            max_redirects=0,
        )
    finally:
        await fetcher.aclose()

    last = result.hops[-1] if result.hops else None
    if (last is not None and 300 <= last.status < 400) or result.status in (401, 403):
        _log_refusal(f"SMS refused the role lookup (HTTP {last.status if last else result.status})")
        return Verdict(REFUSED, reason="The SMS login is not valid.")
    if result.error is not None and result.status == 0:
        logger.warning("the SMS role lookup did not answer: %s", result.error.split(":")[0])
        return Verdict(UNVERIFIABLE, reason="The SMS role service did not answer.")
    if result.status != 200:
        logger.warning("the SMS role lookup answered HTTP %s", result.status)
        return Verdict(UNVERIFIABLE, reason=f"The SMS role service answered HTTP {result.status}.")
    passed, headers = role_headers(result.text)
    if passed and required.casefold() in {name.casefold() for name in headers}:
        return Verdict(ALLOWED, user=user)
    _log_refusal(
        f"the SMS user holds no {required!r} role"
        if passed
        else "SMS answered the role lookup without Status=Pass"
    )
    return Verdict(
        FORBIDDEN,
        user=user,
        reason=f"{ACCESS_DENIED}: your SMS account does not have {required} access.",
    )


async def _ask_sms(token: str) -> Verdict:
    """SMS's login check, then its role lookup for a login it passed."""
    verdict = await _ask_login(token)
    if not verdict.allowed:
        return verdict
    return await _ask_roles(token, verdict.user)


async def _ask_login(token: str) -> Verdict:
    settings = get_settings()
    url = f"{settings.sms_origin}{settings.rba_sms_verify_path}"
    fetcher = Fetcher(timeout_s=settings.rba_sms_timeout_s, per_host_connections=4)
    try:
        result = await fetcher.fetch(
            url,
            method="POST",
            headers=_sms_headers(token),
            content=b"",
            # SMS sends a signed-out visitor to its login page; that redirect is a refusal.
            max_redirects=0,
        )
    finally:
        await fetcher.aclose()

    # With max_redirects=0 a redirect comes back as an error with status 0; the hop holds it.
    last = result.hops[-1] if result.hops else None
    if last is not None and 300 <= last.status < 400:
        location = urlsplit(last.location or "").path or "?"
        _log_refusal(f"SMS redirected (HTTP {last.status}) to {location}")
        return Verdict(REFUSED, reason="The SMS login is not valid.")
    if result.error is not None and result.status == 0:
        logger.warning("the SMS login check did not answer: %s", result.error.split(":")[0])
        return Verdict(UNVERIFIABLE, reason="The SMS login service did not answer.")
    if result.status in (401, 403):
        _log_refusal(f"SMS answered HTTP {result.status}")
        return Verdict(REFUSED, reason="The SMS login is not valid.")
    if result.status == 200:
        passed, user = _read_user(result.text)
        if passed:
            return Verdict(ALLOWED, user=user)
        _log_refusal("SMS answered 200 without Status=Pass")
        return Verdict(REFUSED, reason="The SMS login is not valid.")
    logger.warning("the SMS login check answered HTTP %s", result.status)
    return Verdict(UNVERIFIABLE, reason=f"The SMS login service answered HTTP {result.status}.")


async def verify(token: str | None) -> Verdict:
    """Whether this visitor may use StreamLens."""
    settings = get_settings()
    if not settings.login_required:
        return Verdict(ALLOWED, user="local")
    if not token:
        _log_refusal(f"no {settings.rba_sms_cookie_name} cookie in the request")
        return Verdict(REFUSED, reason="No SMS login was presented.")
    expiry = token_expiry(token)
    if expiry is not None and expiry <= time.time():
        _log_refusal("the token's exp has passed")
        return Verdict(REFUSED, reason="The SMS login has expired.")

    key = _digest(token)
    cached = _cache.get(key)
    if cached is not None and cached[1] > time.time():
        return cached[0]

    pending = _inflight.get(key)
    if pending is not None:
        return await asyncio.shield(pending)
    future: asyncio.Future[Verdict] = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    try:
        verdict = await _ask_sms(token)
        _remember(key, verdict, token)
        future.set_result(verdict)
        return verdict
    except Exception as exc:
        logger.warning("the SMS login check failed: %s", type(exc).__name__)
        verdict = Verdict(UNVERIFIABLE, reason="The SMS login could not be checked.")
        future.set_result(verdict)
        return verdict
    finally:
        _inflight.pop(key, None)


def refusal(verdict: Verdict, status_code: int | None = None) -> JSONResponse:
    """What an API caller is told: why, and where to sign in, or where to go instead."""
    settings = get_settings()
    if verdict.status == FORBIDDEN:
        return JSONResponse(
            {
                "detail": verdict.reason or ACCESS_DENIED,
                "access_denied": True,
                "home_url": settings.home_url,
            },
            status_code=FORBIDDEN,
            headers={
                DENIED_HEADER: "role",
                HOME_HEADER: settings.home_url,
                "Cache-Control": "no-store",
            },
        )
    login_url = settings.login_url
    return JSONResponse(
        {"detail": verdict.reason or "Sign in to SMS to use StreamLens.", "login_url": login_url},
        status_code=status_code or verdict.status,
        headers={LOGIN_HEADER: login_url, "Cache-Control": "no-store"},
    )


def _same_site(origin: str | None) -> bool:
    """Whether a WebSocket comes from this deployment's own pages."""
    if not origin:
        return True  # Not a browser: the cookie check alone decides.
    allowed = {o.rstrip("/") for o in get_settings().cors_origins}
    allowed.add(get_settings().site_origin)
    return origin.rstrip("/") in allowed


# Methods that only read. Anything else changes something and must come from our own pages.
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def _request_origin(headers: dict[bytes, str]) -> str | None:
    """Where a browser request came from: `Origin`, else the scheme and host of `Referer`."""
    origin = headers.get(b"origin")
    if origin and origin != "null":
        return origin
    if origin == "null":
        return "null"  # a sandboxed or opaque origin is never one of ours
    referer = headers.get(b"referer")
    if not referer:
        return None
    parts = urlsplit(referer)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else "null"


def cross_site(method: str, headers: dict[bytes, str]) -> bool:
    """Whether a request that changes something came from another site.

    SMS sets `cnamet` without `SameSite`, so a browser attaches it to a form another site
    submits here. A request naming neither `Origin` nor `Referer` is not a browser's and is
    left to the cookie check.
    """
    if method.upper() in SAFE_METHODS:
        return False
    origin = _request_origin(headers)
    return origin is not None and not _same_site(origin)


def _exempt(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in EXEMPT_PATHS)


class AuthMiddleware:
    """The same check for anything that reaches the backend without going through nginx."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or not get_settings().login_required:
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        if not path.startswith(("/api", "/ws")) or _exempt(path):
            await self.app(scope, receive, send)
            return
        headers = {k: v.decode("latin-1") for k, v in scope.get("headers", [])}
        if scope["type"] == "websocket" and not _same_site(headers.get(b"origin")):
            # A page on another site cannot open a WebSocket here with the visitor's cookie.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http" and cross_site(str(scope.get("method", "GET")), headers):
            await JSONResponse(
                {"detail": "Refused: the request did not come from a StreamLens page."},
                status_code=403,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return
        verdict = await verify(cookie_token(headers.get(b"cookie")))
        if verdict.allowed:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # Refused before the handshake completes: the browser sees the connection close.
            await send({"type": "websocket.close", "code": 1008})
            return
        await refusal(verdict)(scope, receive, send)
