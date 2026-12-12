"""Where the Realtime preview loads from (`app/preview.py`).

Every byte the preview plays through `/api/proxy` crosses the shared load balancer, so it plays
straight from the CDN wherever a browser may, and the proxy carries only the hosts that refuse
a browser. The decision is measured the way a browser would meet it: this deployment's
`Origin`, every redirect hop, and an https page never loading http media.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app import preview
from app.config import get_settings
from app.main import create_app
from tests.fixtures.server import FixtureServer, Route, build_simple_channel


def _mode(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    async def chosen() -> str:
        return mode

    monkeypatch.setattr(preview, "active_mode", chosen)


async def test_a_cdn_that_answers_browsers_is_played_directly(
    origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mode(monkeypatch, preview.DIRECT_FIRST)
    url = build_simple_channel(origin, variant_count=2, segment_count=3)
    plan = await preview.plan(url, "s1")
    assert plan.delivery == "direct"
    assert plan.player_url == url
    assert plan.proxy_hosts == []
    assert [c["role"] for c in plan.checked] == ["master", "rendition", "segment"]
    assert all(c["direct"] for c in plan.checked)
    # Asked as a browser on this deployment would ask.
    asked = [entry["headers"] for entry in origin.request_log]
    assert all(h.get("Origin") == get_settings().site_origin for h in asked)


async def test_a_cdn_without_cors_goes_through_the_proxy_with_the_reason(
    origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mode(monkeypatch, preview.DIRECT_FIRST)
    origin.cors_enabled = False
    url = build_simple_channel(origin, variant_count=1, segment_count=3)
    plan = await preview.plan(url, "s2")
    assert plan.delivery == "proxy"
    assert plan.player_url == f"/api/proxy?u={quote(url, safe='')}&session=s2"
    assert plan.proxy_hosts == [f"127.0.0.1:{origin.port}"]
    assert "no Access-Control-Allow-Origin header" in plan.reason


async def test_only_the_refusing_segment_host_is_marked_for_the_proxy(
    origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Playlists that answer browsers start direct; the segment host is listed for the loader."""
    _mode(monkeypatch, preview.DIRECT_FIRST)
    origin.cors_enabled = False
    url = build_simple_channel(origin, variant_count=1, segment_count=3)
    for path in ("master.m3u8", "low.m3u8"):
        route = origin.get(path)
        assert route is not None
        route.headers["Access-Control-Allow-Origin"] = "*"
    plan = await preview.plan(url, "s3")
    assert plan.delivery == "direct"
    assert plan.player_url == url
    assert plan.proxy_hosts == [f"127.0.0.1:{origin.port}"]
    assert f"segment host 127.0.0.1:{origin.port}" in plan.reason


async def test_a_redirect_without_cors_counts_as_a_refusal(
    origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A browser follows a cross-origin redirect only when the redirect itself allows it."""
    _mode(monkeypatch, preview.DIRECT_FIRST)
    url = build_simple_channel(origin, variant_count=1, segment_count=2)
    origin.add("redirect.m3u8", Route(body=b"", redirect_to=url))
    plan = await preview.plan(origin.url("redirect.m3u8"), "s4")
    assert plan.delivery == "proxy"
    assert not plan.checked[0]["direct"]


async def test_direct_only_never_uses_the_proxy(
    origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mode(monkeypatch, preview.DIRECT_ONLY)
    origin.cors_enabled = False
    url = build_simple_channel(origin, variant_count=1, segment_count=2)
    plan = await preview.plan(url, "s5")
    assert plan.delivery == "unavailable"
    assert plan.player_url == url
    assert "cannot load this stream directly" in plan.reason


async def test_proxy_mode_is_todays_behaviour_and_asks_nothing(
    origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mode(monkeypatch, preview.PROXY)
    url = build_simple_channel(origin, variant_count=1, segment_count=2)
    plan = await preview.plan(url, "s6")
    assert plan.delivery == "proxy"
    assert plan.player_url.startswith("/api/proxy?u=")
    assert origin.request_log == []


async def test_an_http_stream_on_an_https_page_is_mixed_content(
    origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mode(monkeypatch, preview.DIRECT_FIRST)
    monkeypatch.setattr(get_settings(), "rba_public_origin", "https://streamlens.example")
    url = build_simple_channel(origin, variant_count=1, segment_count=2)
    plan = await preview.plan(url, "s7")
    assert plan.delivery == "proxy"
    assert "cannot be loaded by an https:// page" in plan.reason
    assert origin.request_log == []


def test_browser_may_read_accepts_only_star_or_this_origin() -> None:
    from app.net.fetcher import FetchResult, Timings

    def answered(allow: str | None) -> Any:
        headers = {"access-control-allow-origin": allow} if allow else {}
        return FetchResult(
            requested_url="u",
            final_url="u",
            status=200,
            headers=headers,
            body=b"",
            timings=Timings(),
        )

    origin = "https://dev.example"
    assert preview.browser_may_read(answered("*"), origin)[0]
    assert preview.browser_may_read(answered(origin), origin)[0]
    assert not preview.browser_may_read(answered("https://other.example"), origin)[0]
    assert not preview.browser_may_read(answered(None), origin)[0]


def test_the_policy_is_a_validated_preference() -> None:
    with TestClient(create_app()) as client:
        read = client.get("/api/settings").json()
        assert [m["id"] for m in read["preview_deliveries"]] == list(preview.MODES)
        assert read["preferences"]["preview_delivery"] in preview.MODES
        refused = client.put("/api/settings", json={"preferences": {"preview_delivery": "cdn"}})
        assert refused.status_code == 400
        saved = client.put(
            "/api/settings", json={"preferences": {"preview_delivery": preview.DIRECT_ONLY}}
        )
        assert saved.status_code == 200
        assert saved.json()["preferences"]["preview_delivery"] == preview.DIRECT_ONLY
        client.put(
            "/api/settings", json={"preferences": {"preview_delivery": preview.DIRECT_FIRST}}
        )
