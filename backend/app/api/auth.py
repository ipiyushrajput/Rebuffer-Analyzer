"""`GET /api/auth/verify`: the question nginx asks before serving anything under /streamlens/.

200 lets the request through and names the user (`X-StreamLens-User`, passed on to the backend
for the record). 401 means no valid SMS login and names the SMS sign-in page in `X-Login-URL`,
where nginx sends a page request and an API caller is told to go. SMS that could not be asked
is answered 403 here rather than 503: nginx's `auth_request` accepts only 2xx, 401 and 403 and
turns anything else into a bare 500, and the template maps 403 to its own 503. The decision
itself is `app/auth.py`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app import auth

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
