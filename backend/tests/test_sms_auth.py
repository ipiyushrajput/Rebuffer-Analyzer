"""The SMS login: who is let in, how rarely SMS is asked, and what a refused visitor is told.

The fixture origin plays SMS's `POST /sms/v1/auth/isAuthenticated`. Every token here is made
up in this file; no real SMS token, cookie or user belongs in a test.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth
from app.config import ENVIRONMENTS, Settings, get_settings
from app.main import create_app
from tests.fixtures.server import FixtureServer, Route

VERIFY = "sms/v1/auth/isAuthenticated"
PASS = json.dumps(
    {"UserData": {"userId": "test-user-id", "knoxId": "test.knox"}, "Status": "Pass"}
).encode()
ROLES = "sms/v1/roles/getUserRoles"


def roles(*headers: str, status: str = "Pass") -> bytes:
    """A getUserRoles answer listing these SMS menu headers, shaped as SMS shapes it."""
    entries = [
        {
            "headerName": name,
            "icon": "<CharacterAuthorizeIcon />",
            "path": None,
            "permissions": None,
            "services": [{"serviceName": name, "path": "/x", "permissions": ["GET"]}],
        }
        for name in headers
    ]
    return json.dumps({"Result": {"headers": entries}, "Status": status}).encode()


WITH_SETTINGS = roles("Dashboard", "Monitoring", "Settings", "Channel QC")
WITHOUT_SETTINGS = roles("Dashboard", "Monitoring", "Channel QC")


def fake_jwt(exp: float | None = None, **claims: Any) -> str:
    """An unsigned token shaped like SMS's, with only the claims a test gives it."""

    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    payload = dict(claims)
    if exp is not None:
        payload["exp"] = int(exp)
    return f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(payload)}.not-a-signature"


@pytest.fixture()
def sms(origin: FixtureServer, monkeypatch: pytest.MonkeyPatch) -> Iterator[FixtureServer]:
    """RBA_ENV=dev, with SMS played by the fixture origin."""
    settings = get_settings()
    monkeypatch.setattr(settings, "rba_env", "dev")
    monkeypatch.setattr(settings, "rba_sms_base_url", origin.base_url)
    monkeypatch.setattr(settings, "rba_sms_timeout_s", 2.0)
    origin.add(VERIFY, Route(body=PASS, content_type="application/json"))
    origin.add(ROLES, Route(body=WITH_SETTINGS, content_type="application/json"))
    auth.clear_cache()
    yield origin
    auth.clear_cache()


def _calls(origin: FixtureServer) -> list[dict[str, Any]]:
    return [e for e in origin.request_log if e["path"] == "/" + VERIFY]


def _verify(token: str | None) -> auth.Verdict:
    return asyncio.run(auth.verify(token))


# -- the environment table -----------------------------------------------------


@pytest.mark.parametrize(
    ("env", "origin", "login"),
    [
        ("local", "http://127.0.0.1:5173", False),
        ("dev", "https://dev-sridce.samsungcloud.tv", True),
        ("stg", "https://stg-sridce.samsungcloud.tv", True),
        ("prd", "https://sridtvplus-sms.samsungcloud.tv", True),
    ],
)
def test_each_environment_names_its_origin_and_whether_sms_logs_in(
    env: str, origin: str, login: bool
) -> None:
    settings = Settings(rba_env=env, rba_sms_base_url="", rba_public_origin="", rba_cors_origins="")
    assert settings.environment is ENVIRONMENTS[env]
    assert settings.login_required is login
    assert settings.sms_origin == origin
    assert settings.login_url == origin + "/"
    assert origin in settings.cors_origins


def test_an_override_in_env_outranks_the_table() -> None:
    settings = Settings(
        rba_env="dev",
        rba_sms_base_url="https://sms.example.test/",
        rba_cors_origins="https://a.example.test, https://b.example.test",
    )
    assert settings.login_url == "https://sms.example.test/"
    assert settings.cors_origins == ["https://a.example.test", "https://b.example.test"]


def test_an_unknown_environment_is_refused() -> None:
    with pytest.raises(ValueError, match="RBA_ENV"):
        _ = Settings(rba_env="qa").environment


def test_no_deployment_address_is_a_default() -> None:
    assert Settings(rba_env="local", rba_host="127.0.0.1").rba_host == "127.0.0.1"
    assert Settings.model_fields["rba_host"].default == "127.0.0.1"
    assert Settings.model_fields["rba_env"].default == "local"


# -- the verdict ---------------------------------------------------------------


def test_local_lets_everyone_in_without_asking_sms(origin: FixtureServer) -> None:
    assert not get_settings().login_required
    verdict = _verify(None)
    assert verdict.allowed and verdict.user == "local"
    assert _calls(origin) == []


def test_a_valid_login_is_let_in_and_named(sms: FixtureServer) -> None:
    token = fake_jwt(time.time() + 3600)
    verdict = _verify(token)
    assert verdict.allowed
    assert verdict.user == "test.knox"
    (call,) = _calls(sms)
    assert call["method"] == "POST"
    assert call["headers"]["Cookie"] == f"cnamet={token}"
    # SMS answers 403 to a valid token without these two, as its own pages send them.
    assert call["headers"]["X-Access-Token"] == token
    assert call["headers"]["Menu"] == "Login"
    assert call["headers"]["Origin"] == "https://dev-sridce.samsungcloud.tv"
    assert "Tizen" not in call["headers"]["User-Agent"]
    assert call["body"] == b""


def test_sms_refusing_the_login_refuses_the_visitor(sms: FixtureServer) -> None:
    sms.add(VERIFY, Route(body=b'{"Status":"Fail"}', status=403, content_type="application/json"))
    verdict = _verify(fake_jwt(time.time() + 3600))
    assert verdict.status == auth.REFUSED


def test_a_200_that_does_not_say_pass_is_a_refusal(sms: FixtureServer) -> None:
    sms.add(VERIFY, Route(body=b'{"Status":"Fail"}', content_type="application/json"))
    assert _verify(fake_jwt(time.time() + 3600)).status == auth.REFUSED


def test_a_redirect_to_the_sms_login_page_is_a_refusal(sms: FixtureServer) -> None:
    sms.add(VERIFY, Route(body=b"", status=302, headers={"Location": "/login"}))
    assert _verify(fake_jwt(time.time() + 3600)).status == auth.REFUSED


@pytest.mark.parametrize(
    "route",
    [
        Route(body=b"upstream broke", status=500, content_type="text/plain"),
        Route(body=b"<html>gateway</html>", status=502, content_type="text/html"),
    ],
)
def test_sms_that_cannot_answer_lets_nobody_in(sms: FixtureServer, route: Route) -> None:
    sms.add(VERIFY, route)
    token = fake_jwt(time.time() + 3600)
    assert _verify(token).status == auth.UNVERIFIABLE
    # Never remembered: the next request asks again.
    sms.add(VERIFY, Route(body=PASS, content_type="application/json"))
    assert _verify(token).allowed
    assert len(_calls(sms)) == 2


def test_sms_unreachable_lets_nobody_in(
    sms: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rba_sms_base_url", "http://127.0.0.1:9")
    assert _verify(fake_jwt(time.time() + 3600)).status == auth.UNVERIFIABLE


def test_no_cookie_is_refused_without_asking_sms(sms: FixtureServer) -> None:
    assert _verify(None).status == auth.REFUSED
    assert _verify("").status == auth.REFUSED
    assert _calls(sms) == []


def test_an_expired_token_is_refused_without_asking_sms(sms: FixtureServer) -> None:
    verdict = _verify(fake_jwt(time.time() - 5))
    assert verdict.status == auth.REFUSED
    assert "expired" in verdict.reason
    assert _calls(sms) == []


# -- asking SMS rarely ---------------------------------------------------------


def test_sms_is_asked_once_per_login(sms: FixtureServer) -> None:
    token = fake_jwt(time.time() + 4 * 3600)
    for _ in range(20):
        assert _verify(token).allowed
    assert len(_calls(sms)) == 1


def test_a_login_is_trusted_until_its_own_expiry(sms: FixtureServer) -> None:
    exp = time.time() + 4 * 3600
    _verify(fake_jwt(exp))
    (verdict, until) = next(iter(auth._cache.values()))
    assert verdict.allowed
    assert abs(until - exp) < 2


def test_max_cache_re_asks_sms_sooner(sms: FixtureServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rba_sms_auth_max_cache_s", 300)
    _verify(fake_jwt(time.time() + 4 * 3600))
    (_, until) = next(iter(auth._cache.values()))
    assert until - time.time() <= 301


def test_a_token_without_expiry_is_trusted_for_the_fallback(sms: FixtureServer) -> None:
    _verify("opaque-test-token-without-claims")
    (_, until) = next(iter(auth._cache.values()))
    assert abs(until - time.time() - get_settings().rba_sms_auth_fallback_s) < 2


def test_a_refusal_is_remembered_briefly(sms: FixtureServer) -> None:
    sms.add(VERIFY, Route(body=b"{}", status=403, content_type="application/json"))
    token = fake_jwt(time.time() + 3600)
    for _ in range(5):
        assert _verify(token).status == auth.REFUSED
    assert len(_calls(sms)) == 1
    (_, until) = next(iter(auth._cache.values()))
    assert until - time.time() <= get_settings().rba_sms_auth_refused_cache_s + 1


def test_requests_arriving_together_share_one_call(sms: FixtureServer) -> None:
    sms.add(VERIFY, Route(body=PASS, content_type="application/json", delay_s=0.3))
    token = fake_jwt(time.time() + 3600)

    async def together() -> list[auth.Verdict]:
        return list(await asyncio.gather(*(auth.verify(token) for _ in range(10))))

    assert all(v.allowed for v in asyncio.run(together()))
    assert len(_calls(sms)) == 1


def test_the_cache_never_holds_the_token(sms: FixtureServer) -> None:
    token = fake_jwt(time.time() + 3600, sub="test-subject")
    _verify(token)
    assert token not in repr(auth._cache)
    assert all(len(key) == 64 for key in auth._cache)


def test_the_token_is_never_logged(sms: FixtureServer, caplog: pytest.LogCaptureFixture) -> None:
    sms.add(VERIFY, Route(body=b"x", status=500, content_type="text/plain"))
    token = fake_jwt(time.time() + 3600)
    with caplog.at_level("DEBUG"):
        _verify(token)
    assert token not in caplog.text


# -- the cookie ----------------------------------------------------------------


@pytest.mark.parametrize(
    "before",
    [
        'sess={"a":1}',
        "x=a b",
        'JSESSIONID=ab"c',
        "path=/x",
        "x=\u00e9",
        "flag",
        "empty=",
    ],
)
def test_another_cookie_never_hides_the_token(before: str) -> None:
    # SimpleCookie stopped reading at each of these and lost every cookie after it.
    assert auth.cookie_token(f"{before}; cnamet=tok-123; after=1") == "tok-123"


def test_a_quoted_token_is_unquoted_and_the_first_non_empty_one_wins() -> None:
    assert auth.cookie_token('cnamet="tok-123"') == "tok-123"
    assert auth.cookie_token("cnamet=; cnamet=tok-a; cnamet=tok-b") == "tok-a"


def test_every_refusal_states_its_reason_and_never_the_token(
    sms: FixtureServer, caplog: pytest.LogCaptureFixture
) -> None:
    auth._logged.clear()
    sms.add(VERIFY, Route(body=b'{"Status":"Fail"}', status=403, content_type="application/json"))
    token = fake_jwt(time.time() + 3600)
    with caplog.at_level("WARNING"):
        _verify(token)
        _verify(None)
        _verify(fake_jwt(time.time() - 5))
    assert "SMS answered HTTP 403" in caplog.text
    assert "no cnamet cookie" in caplog.text
    assert "exp has passed" in caplog.text
    assert token not in caplog.text


def test_a_redirect_names_where_it_pointed(
    sms: FixtureServer, caplog: pytest.LogCaptureFixture
) -> None:
    auth._logged.clear()
    # The fixture answers a POST with the route's status and headers; redirect_to is GET-only.
    sms.add(
        VERIFY,
        Route(body=b"", status=302, headers={"Location": "/login?next=secret-query"}),
    )
    with caplog.at_level("WARNING"):
        _verify(fake_jwt(time.time() + 3600))
    assert "redirected (HTTP 302) to /login" in caplog.text
    assert "secret-query" not in caplog.text


def test_the_token_is_read_from_its_cookie_only() -> None:
    assert auth.cookie_token("a=1; cnamet=tok-123; b=2") == "tok-123"
    assert auth.cookie_token("a=1; b=2") is None
    assert auth.cookie_token(None) is None
    assert auth.cookie_token("cnamet=") is None


# -- through the application ---------------------------------------------------


@pytest.fixture()
def api(sms: FixtureServer) -> Iterator[TestClient]:
    with TestClient(create_app(), base_url="https://dev-sridce.samsungcloud.tv") as client:
        yield client


def test_verify_lets_a_valid_login_through_and_names_the_user(api: TestClient) -> None:
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    response = api.get("/api/auth/verify")
    assert response.status_code == 200
    assert response.headers[auth.USER_HEADER] == "test.knox"
    assert response.headers["cache-control"] == "no-store"


def test_verify_names_the_sign_in_page_when_refused(api: TestClient, sms: FixtureServer) -> None:
    response = api.get("/api/auth/verify")
    assert response.status_code == 401
    login = get_settings().login_url
    assert response.headers[auth.LOGIN_HEADER] == login
    assert response.json()["login_url"] == login


def test_verify_spells_unverifiable_as_403_for_nginx(api: TestClient, sms: FixtureServer) -> None:
    # nginx's auth_request turns anything but 2xx/401/403 into a bare 500.
    sms.add(VERIFY, Route(body=b"down", status=503, content_type="text/plain"))
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    assert api.get("/api/auth/verify").status_code == 403


def test_the_api_refuses_a_caller_without_a_login(api: TestClient) -> None:
    response = api.get("/api/settings")
    assert response.status_code == 401
    assert response.json()["login_url"] == get_settings().login_url


def test_the_api_serves_a_caller_with_a_login(api: TestClient) -> None:
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    assert api.get("/api/settings").status_code == 200


def test_the_api_answers_503_when_sms_cannot_be_asked(api: TestClient, sms: FixtureServer) -> None:
    sms.add(VERIFY, Route(body=b"down", status=500, content_type="text/plain"))
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    assert api.get("/api/settings").status_code == 503


@pytest.mark.parametrize("path", ["/api/health", "/api/health/live", "/api/metrics"])
def test_probes_stay_open(api: TestClient, path: str) -> None:
    assert api.get(path).status_code != 401


def test_health_states_the_environment(api: TestClient) -> None:
    body = api.get("/api/health").json()
    assert body["environment"] == "dev"
    assert body["login_required"] is True


def test_a_websocket_without_a_login_is_refused(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as closed:
        with api.websocket_connect(
            "/ws/jobs/none", headers={"Origin": "https://dev-sridce.samsungcloud.tv"}
        ):
            pass
    assert closed.value.code == 1008


def test_a_websocket_from_another_site_is_refused(api: TestClient) -> None:
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    with pytest.raises(WebSocketDisconnect) as closed:
        with api.websocket_connect(
            "/ws/jobs/none", headers={"Origin": "https://evil.example.test"}
        ):
            pass
    assert closed.value.code == 1008


def test_local_needs_no_login(origin: FixtureServer) -> None:
    with TestClient(create_app()) as client:
        assert client.get("/api/settings").status_code == 200
        assert client.get("/api/auth/verify").headers[auth.USER_HEADER] == "local"
    assert _calls(origin) == []


# -- a request that changes something comes from our own pages --------------------

OURS = "https://dev-sridce.samsungcloud.tv"
THEIRS = "https://evil.example.test"


def _post(api: TestClient, **headers: str) -> int:
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    return api.post("/api/settings", content=b"{}", headers=headers).status_code


def test_a_post_from_another_site_is_refused_without_asking_sms(
    api: TestClient, sms: FixtureServer
) -> None:
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    response = api.post("/api/settings", content=b"{}", headers={"Origin": THEIRS})
    assert response.status_code == 403
    assert "StreamLens page" in response.json()["detail"]
    assert _calls(sms) == []


def test_a_post_from_our_own_page_goes_through(api: TestClient) -> None:
    assert _post(api, Origin=OURS) not in (401, 403)


def test_the_referer_decides_when_there_is_no_origin(api: TestClient) -> None:
    assert _post(api, Referer=f"{THEIRS}/form.html") == 403
    assert _post(api, Referer=f"{OURS}/streamlens/") not in (401, 403)


def test_an_opaque_origin_is_refused(api: TestClient) -> None:
    assert _post(api, Origin="null") == 403


def test_a_caller_that_is_not_a_browser_needs_only_the_cookie(api: TestClient) -> None:
    assert _post(api) not in (401, 403)


def test_a_cross_site_read_is_left_to_cors(api: TestClient) -> None:
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    assert api.get("/api/settings", headers={"Origin": THEIRS}).status_code == 200


def test_local_does_not_check_where_a_post_came_from(origin: FixtureServer) -> None:
    with TestClient(create_app()) as client:
        status = client.post("/api/settings", content=b"{}", headers={"Origin": THEIRS})
        assert status.status_code not in (401, 403)


# -- the SMS role: who among SMS's users may use StreamLens ------------------------------


def _role_calls(origin: FixtureServer) -> list[dict[str, Any]]:
    return [e for e in origin.request_log if e["path"] == "/" + ROLES]


def test_a_user_holding_the_settings_header_is_let_in(sms: FixtureServer) -> None:
    token = fake_jwt(time.time() + 3600)
    verdict = _verify(token)
    assert verdict.allowed and verdict.user == "test.knox"
    (call,) = _role_calls(sms)
    assert call.get("method", "GET") == "GET"  # the fixture logs a method only for POST
    # The same token, sent as SMS's own pages send it.
    assert call["headers"]["Cookie"] == f"cnamet={token}"
    assert call["headers"]["X-Access-Token"] == token
    assert call["headers"]["Menu"] == "Login"


def test_a_user_without_the_settings_header_is_denied(sms: FixtureServer) -> None:
    sms.add(ROLES, Route(body=WITHOUT_SETTINGS, content_type="application/json"))
    verdict = _verify(fake_jwt(time.time() + 3600))
    assert verdict.status == auth.FORBIDDEN
    assert verdict.reason.startswith("Access Denied")


def test_a_service_named_settings_under_another_header_is_not_the_role(sms: FixtureServer) -> None:
    body = json.dumps(
        {
            "Result": {
                "headers": [
                    {
                        "headerName": "Monitoring",
                        "services": [{"serviceName": "Settings", "path": "/settings"}],
                    }
                ]
            },
            "Status": "Pass",
        }
    ).encode()
    sms.add(ROLES, Route(body=body, content_type="application/json"))
    assert _verify(fake_jwt(time.time() + 3600)).status == auth.FORBIDDEN


def test_a_role_lookup_that_does_not_say_pass_is_denied(sms: FixtureServer) -> None:
    sms.add(ROLES, Route(body=roles("Settings", status="Fail"), content_type="application/json"))
    assert _verify(fake_jwt(time.time() + 3600)).status == auth.FORBIDDEN


def test_a_role_service_that_cannot_answer_lets_nobody_in_and_is_asked_again(
    sms: FixtureServer,
) -> None:
    sms.add(ROLES, Route(body=b"down", status=502, content_type="text/plain"))
    token = fake_jwt(time.time() + 3600)
    assert _verify(token).status == auth.UNVERIFIABLE
    assert _verify(token).status == auth.UNVERIFIABLE
    assert len(_role_calls(sms)) == 2


def test_a_role_lookup_refusing_the_token_is_a_refused_login(sms: FixtureServer) -> None:
    sms.add(ROLES, Route(body=b"{}", status=401, content_type="application/json"))
    assert _verify(fake_jwt(time.time() + 3600)).status == auth.REFUSED


def test_a_denial_is_remembered_briefly_so_a_granted_role_takes_effect(
    sms: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    sms.add(ROLES, Route(body=WITHOUT_SETTINGS, content_type="application/json"))
    token = fake_jwt(time.time() + 3600)
    assert _verify(token).status == auth.FORBIDDEN
    assert _verify(token).status == auth.FORBIDDEN
    assert len(_role_calls(sms)) == 1
    # The role is granted in SMS; once the denial lapses the next request is let in.
    sms.add(ROLES, Route(body=WITH_SETTINGS, content_type="application/json"))
    monkeypatch.setattr(get_settings(), "rba_sms_auth_refused_cache_s", 0)
    auth.clear_cache()
    assert _verify(token).allowed


def test_a_granted_role_is_asked_once_per_login(sms: FixtureServer) -> None:
    token = fake_jwt(time.time() + 3600)
    for _ in range(5):
        assert _verify(token).allowed
    assert len(_role_calls(sms)) == 1


def test_an_empty_required_header_lets_every_sms_user_in(
    sms: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rba_sms_required_header", "")
    sms.add(ROLES, Route(body=WITHOUT_SETTINGS, content_type="application/json"))
    assert _verify(fake_jwt(time.time() + 3600)).allowed
    assert _role_calls(sms) == []


def test_the_role_names_are_read_from_result_headers() -> None:
    assert auth.role_headers(WITH_SETTINGS.decode()) == (
        True,
        ["Dashboard", "Monitoring", "Settings", "Channel QC"],
    )
    assert auth.role_headers("not json") == (False, [])
    assert auth.role_headers('{"Status":"Pass","Result":null}') == (True, [])


@pytest.mark.parametrize(
    ("env", "home"),
    [
        ("dev", "https://dev-sridce.samsungcloud.tv/portalOptions"),
        ("stg", "https://stg-sridce.samsungcloud.tv/portalOptions"),
        ("prd", "https://sridtvplus-sms.samsungcloud.tv/portalOptions"),
    ],
)
def test_each_environment_names_its_sms_home_page(env: str, home: str) -> None:
    settings = Settings(rba_env=env, rba_sms_base_url="", rba_sms_home_path="/portalOptions")
    assert settings.home_url == home


def test_verify_tells_nginx_the_user_is_denied_and_where_home_is(
    api: TestClient, sms: FixtureServer
) -> None:
    sms.add(ROLES, Route(body=WITHOUT_SETTINGS, content_type="application/json"))
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    response = api.get("/api/auth/verify")
    assert response.status_code == 403
    assert response.headers[auth.DENIED_HEADER] == "role"
    assert response.headers[auth.HOME_HEADER] == get_settings().home_url


def test_verify_keeps_unverifiable_apart_from_denied(api: TestClient, sms: FixtureServer) -> None:
    sms.add(ROLES, Route(body=b"down", status=503, content_type="text/plain"))
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    response = api.get("/api/auth/verify")
    assert response.status_code == 403
    assert auth.DENIED_HEADER not in response.headers


def test_the_api_answers_a_denied_user_403_naming_the_sms_home(
    api: TestClient, sms: FixtureServer
) -> None:
    sms.add(ROLES, Route(body=WITHOUT_SETTINGS, content_type="application/json"))
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    response = api.get("/api/settings")
    assert response.status_code == 403
    body = response.json()
    assert body["access_denied"] is True
    assert body["home_url"] == get_settings().home_url
    assert body["detail"].startswith("Access Denied")


def test_a_websocket_from_a_denied_user_is_refused(api: TestClient, sms: FixtureServer) -> None:
    sms.add(ROLES, Route(body=WITHOUT_SETTINGS, content_type="application/json"))
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    with pytest.raises(WebSocketDisconnect) as closed:
        with api.websocket_connect(
            "/ws/jobs/none", headers={"Origin": "https://dev-sridce.samsungcloud.tv"}
        ):
            pass
    assert closed.value.code == 1008


def test_me_names_the_signed_in_user_and_the_sms_home(api: TestClient) -> None:
    api.cookies.set("cnamet", fake_jwt(time.time() + 3600))
    body = api.get("/api/auth/me").json()
    assert body["user"] == "test.knox"
    assert body["home_url"] == get_settings().home_url
    assert body["home_url"].endswith("/portalOptions")
    assert body["logout_url"] == body["home_url"]


def test_me_is_not_open_without_a_login(api: TestClient) -> None:
    assert api.get("/api/auth/me").status_code == 401
