"""`GET /api/auth/verify`: the question nginx asks before serving anything under /streamlens/.

200 lets the request through and names the user (`X-StreamLens-User`, passed on to the backend
for the record). 401 means no valid SMS login and names the SMS sign-in page in `X-Login-URL`,
where nginx sends a page request and an API caller is told to go. A signed-in user without the
SMS role StreamLens requires is answered 403 with `X-StreamLens-Denied: role` and the SMS home
page in `X-SMS-Home`; nginx shows "Access Denied" and sends a page there. SMS that could not be
asked is answered 403 without that header rather than 503: nginx's `auth_request` accepts only
2xx, 401 and 403 and turns anything else into a bare 500, and the template maps that 403 to its
own 503. The decision itself is `app/auth.py`.

`GET /api/auth/me` names the signed-in user for the page header, with the SMS home page its
Home and Logout lead to.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from app import auth
from app.config import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/verify")
async def verify(request: Request) -> Response:
    verdict = await auth.verify(auth.cookie_token(request.headers.get("cookie")))
    if not verdict.allowed:
        status = auth.NGINX_UNVERIFIABLE if verdict.status == auth.UNVERIFIABLE else None
        return auth.refusal(verdict, status_code=status)
    return Response(
        status_code=200,
        headers={auth.USER_HEADER: verdict.user, "Cache-Control": "no-store"},
    )


@router.get("/me")
async def me(request: Request) -> dict[str, Any]:
    """Who is signed in. Reached only past the same check, so the verdict is a cached Pass."""
    settings = get_settings()
    verdict = await auth.verify(auth.cookie_token(request.headers.get("cookie")))
    return {
        "user": verdict.user if verdict.allowed else "",
        "login_required": settings.login_required,
        "home_url": settings.home_url,
        "logout_url": settings.home_url,
    }
