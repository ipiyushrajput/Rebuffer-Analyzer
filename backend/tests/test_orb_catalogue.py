"""The ORB channel catalogue and the Settings choice between it and Dataplus.

ORB is read in two calls — a fresh atoken from the token service, then the country's
providers list carrying that token — from a US or an EU host. Both are played here by the
fixture origin, so no Samsung service is reached and every header and parameter the real ones
expect is asserted.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.tvplus import catalogue as cat
from app.tvplus import orb, sources
from tests.fixtures.server import FixtureServer, Route

SERVICE_KEY = "test-service-key-0001"
TOKEN = "TEST-ATOKEN-not-a-real-token-0123456789abcdefABCDEF+/=="


def _entry(service_id: str, name: str, url: str, major: str = "2918") -> dict[str, Any]:
    return {
        "provider_id": "USQU352137A",
        "provider_name": "Wurl",
        "service_id": service_id,
        "tune_info": {"air": {"major": major, "minor": ""}, "cable": {"major": major}},
        "name": name,
        "stream_type": "LIVE",
        "genre": {"id": "CHG005", "name": "Lifestyle", "rank": "14"},
        "default_url": url,
        "hidden_ch": "N",
    }


CHEDDAR = _entry(
    "USAJ3504714A",
    "Cheddar News",
    "https://wurlcheddar.global.transmit.live/hls/x/playlist.m3u8"
    "?wurl_channel=172&rdid=%7BPSID%7D|COMPONENT=HLS",
)
RIFFTRAX = _entry(
    "USAJ3504706A",
    "RiffTrax",
    "https://wurlrifftrax.global.transmit.live/hls/y/playlist.m3u8",
    "2690",
)


def providers(*entries: dict[str, Any]) -> bytes:
    return json.dumps({"rsp": {"connected": list(entries)}}).encode()


EXPIRED = "2026-11-30T13:10:40.6222527Z"


def token_reply(token: str) -> bytes:
    """The token service's reply, in the shape it answers."""
    return json.dumps({"rsp": "ok", "atoken": {"value": token, "expired": EXPIRED}}).encode()


@pytest.fixture()
def orb_origin(origin: FixtureServer, monkeypatch: pytest.MonkeyPatch) -> Iterator[FixtureServer]:
    """ORB's three endpoints on the fixture origin, with a service key configured."""
    settings = get_settings()
    monkeypatch.setattr(settings, "rba_orb_token_url", origin.url("sas/dummy/atoken"))
    monkeypatch.setattr(settings, "rba_orb_us_url", origin.url("us/providers"))
    monkeypatch.setattr(settings, "rba_orb_eu_url", origin.url("eu/providers"))
    monkeypatch.setattr(settings, "rba_orb_service_key", SERVICE_KEY)
    origin.add(
        "sas/dummy/atoken",
        Route(body=token_reply(TOKEN), content_type="application/json"),
    )
    origin.add(
        "us/providers",
        Route(body=providers(CHEDDAR, RIFFTRAX), content_type="application/json"),
    )
    origin.add("eu/providers", Route(body=providers(RIFFTRAX), content_type="application/json"))
    sources.clear_cache()
    yield origin
    sources.clear_cache()


def _requests(origin: FixtureServer) -> list[dict[str, Any]]:
    return [entry for entry in origin.request_log if entry["path"] != "/favicon.ico"]


def _header(entry: dict[str, Any], name: str) -> str | None:
    for key, value in entry["headers"].items():
        if key.lower() == name.lower():
            return str(value)
    return None


# -- the two calls -----------------------------------------------------------


async def test_a_fresh_token_is_fetched_first_and_the_providers_call_carries_it(
    orb_origin: FixtureServer,
) -> None:
    channels, skipped, url = await orb.fetch_channels("us")

    token_call, providers_call = _requests(orb_origin)
    assert token_call["path"] == "/sas/dummy/atoken"
    query = parse_qs(token_call["query"], keep_blank_values=True)
    assert query["ServiceId"] == ["sms"]
    assert query["ServiceKey"] == [SERVICE_KEY]
    assert query["CountryCode"] == ["US"]
    assert query["ExpiryDuration"] == ["30"]
    assert query["ModelName"] == query["ModelId"] == query["DUID"] == [""]

    assert providers_call["path"] == "/us/providers"
    assert parse_qs(providers_call["query"]) == {
        "country": ["US"],
        "platform": ["FREESIA_PLATFORM_2023_0.3"],
        "model": ["18_KANTM2"],
    }
    assert _header(providers_call, "atoken") == TOKEN
    assert _header(providers_call, "X-Vd-Caller") == "slive-provider-daemon"
    assert _header(providers_call, "accept-encoding") == "true"
    assert _header(providers_call, "cache-control") == "true,no-cache"
    assert _header(providers_call, "duid") == "1234"
    assert _header(providers_call, "guid") == "GK123456"
    assert _header(providers_call, "smarttvclient") == "abc"

    # The URL the page is shown carries neither the token nor the service key.
    assert TOKEN not in url and SERVICE_KEY not in url
    assert [c.service_id for c in channels] == ["USAJ3504714A", "USAJ3504706A"]
    assert skipped == 0


async def test_an_eu_country_is_read_from_the_eu_host_with_an_eu_token(
    orb_origin: FixtureServer,
) -> None:
    channels, _, _ = await orb.fetch_channels("GB")

    token_call, providers_call = _requests(orb_origin)
    assert parse_qs(token_call["query"])["CountryCode"] == ["EU"]
    assert providers_call["path"] == "/eu/providers"
    assert parse_qs(providers_call["query"])["country"] == ["GB"]
    assert [c.name for c in channels] == ["RiffTrax"]


async def test_every_read_asks_for_a_new_token(orb_origin: FixtureServer) -> None:
    await orb.fetch_channels("US")
    await orb.fetch_channels("US")
    assert orb_origin.hits("/sas/dummy/atoken") == 2


async def test_without_a_service_key_nothing_goes_out(
    orb_origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rba_orb_service_key", "")
    with pytest.raises(orb.OrbError, match="RBA_ORB_SERVICE_KEY"):
        await orb.fetch_channels("US")
    assert _requests(orb_origin) == []


async def test_a_failing_token_service_is_reported_without_repeating_the_key(
    orb_origin: FixtureServer,
) -> None:
    orb_origin.add(
        "sas/dummy/atoken",
        Route(
            body=f"invalid ServiceKey {SERVICE_KEY}".encode(), status=401, content_type="text/plain"
        ),
    )
    with pytest.raises(orb.OrbError) as raised:
        await orb.fetch_channels("US")
    message = str(raised.value)
    assert "HTTP 401" in message
    assert SERVICE_KEY not in message and "<service key>" in message
    assert orb_origin.hits("/us/providers") == 0


async def test_a_refused_providers_call_names_the_country(orb_origin: FixtureServer) -> None:
    orb_origin.add("us/providers", Route(body=b"forbidden", status=403, content_type="text/plain"))
    with pytest.raises(orb.OrbError, match="HTTP 403 for US"):
        await orb.fetch_channels("US")


# -- reading the replies -------------------------------------------------------


def test_only_the_three_fields_are_read_and_the_number_comes_from_tune_info() -> None:
    channels, skipped = orb.parse_channels(providers(CHEDDAR, RIFFTRAX).decode(), "us")
    cheddar = channels[0]
    assert (cheddar.service_id, cheddar.name, cheddar.number, cheddar.country) == (
        "USAJ3504714A",
        "Cheddar News",
        "2918",
        "US",
    )
    # The playback URL is the one the analyzer reads: verbatim, routing marker removed.
    assert cheddar.playback_url == (
        "https://wurlcheddar.global.transmit.live/hls/x/playlist.m3u8"
        "?wurl_channel=172&rdid=%7BPSID%7D"
    )
    assert cheddar.analysable and cheddar.extra == []
    assert skipped == 0


def test_an_entry_without_a_service_id_is_skipped_and_counted() -> None:
    broken = {**CHEDDAR, "service_id": ""}
    channels, skipped = orb.parse_channels(
        providers(broken, RIFFTRAX, "not an object").decode(), "US"
    )  # type: ignore[arg-type]
    assert [c.service_id for c in channels] == ["USAJ3504706A"]
    assert skipped == 2


def test_a_channel_without_a_playback_url_is_listed_but_not_analysable() -> None:
    channels, _ = orb.parse_channels(providers({**CHEDDAR, "default_url": None}).decode(), "US")
    assert channels[0].playback_url == "" and not channels[0].analysable


def test_a_reply_without_rsp_connected_names_what_it_carried() -> None:
    with pytest.raises(orb.OrbError, match=r"no rsp.connected list .*'error'"):
        orb.parse_channels(json.dumps({"error": "x"}), "US")
    with pytest.raises(orb.OrbError, match="do not parse as JSON"):
        orb.parse_channels("<html>", "US")


@pytest.mark.parametrize(
    "reply",
    [
        {"rsp": "ok", "atoken": {"value": TOKEN, "expired": EXPIRED}},
        {"rsp": "OK", "atoken": {"expired": EXPIRED, "value": TOKEN}},
        {"atoken": TOKEN},
        {"data": {"atoken": {"value": TOKEN}}},
        {"rsp": {"stat": "ok", "aToken": TOKEN}},
        {"data": [{"access_token": TOKEN}]},
        {"result": TOKEN, "status": "ok"},
    ],
)
def test_the_token_is_found_wherever_the_reply_puts_it(reply: dict[str, Any]) -> None:
    assert orb.parse_token(json.dumps(reply)) == TOKEN


def test_a_reply_without_a_token_says_so_without_echoing_its_values() -> None:
    with pytest.raises(orb.OrbError) as raised:
        orb.parse_token(
            json.dumps({"status": "denied", "reason": "The service key was not recognised here"})
        )
    assert "without a token" in str(raised.value)
    assert "recognised" not in str(raised.value)


def test_a_failed_rsp_is_named() -> None:
    with pytest.raises(orb.OrbError, match="rsp='fail'"):
        orb.parse_token(json.dumps({"rsp": "fail", "atoken": {"value": TOKEN}}))


@pytest.mark.parametrize("atoken", [{"expired": EXPIRED}, {"value": "", "expired": EXPIRED}])
def test_an_atoken_without_a_value_names_its_keys_and_no_values(atoken: dict[str, str]) -> None:
    with pytest.raises(orb.OrbError) as raised:
        orb.parse_token(json.dumps({"rsp": "ok", "atoken": atoken}))
    assert "without a value" in str(raised.value)
    assert "expired" in str(raised.value)
    assert EXPIRED not in str(raised.value)


def test_a_timestamp_is_never_taken_for_the_token() -> None:
    assert orb.parse_token(json.dumps({"result": TOKEN, "expires": EXPIRED})) == TOKEN


# -- the Settings switch and the readers ----------------------------------------


@pytest.fixture()
def orb_api(orb_origin: FixtureServer, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    from app.main import create_app

    async def chosen() -> str:
        return cat.ORB

    monkeypatch.setattr(sources, "active_source", chosen)
    with TestClient(create_app()) as client:
        yield client


def test_the_countries_offered_are_the_ones_orb_serves(orb_api: TestClient) -> None:
    body = orb_api.get("/api/catalogue/countries").json()
    codes = {c["code"] for c in body["countries"]}
    assert {"CO", "CL", "PE", "AR", "US", "GB"} <= codes
    assert body["source"] == cat.ORB and body["source_label"] == "ORB"
    # ORB has one catalogue, so the tab offers no environment.
    assert body["environments"] == []


def test_orb_is_paged_locally_from_one_read(orb_api: TestClient, orb_origin: FixtureServer) -> None:
    many = [
        _entry(f"US{n:06d}A", f"Channel {n}", f"https://cdn.example/{n}.m3u8") for n in range(250)
    ]
    orb_origin.add("us/providers", Route(body=providers(*many), content_type="application/json"))

    first = orb_api.get("/api/catalogue/channels", params={"country": "US"}).json()
    second = orb_api.get(
        "/api/catalogue/channels", params={"country": "US", "page": 2, "today": first["today"]}
    ).json()
    third = orb_api.get("/api/catalogue/channels", params={"country": "US", "page": 3}).json()

    assert (first["total"], first["total_pages"], first["has_next"]) == (250, 3, True)
    assert len(first["channels"]) == len(second["channels"]) == 100
    assert second["channels"][0]["service_id"] == "US000100A"
    assert len(third["channels"]) == 50 and third["has_next"] is False
    # Pages 2 and 3 are slices of the first read: one token, one providers call.
    assert orb_origin.hits("/us/providers") == 1
    assert first["source"] == cat.ORB and first["environment"] == ""
    assert TOKEN not in json.dumps(first) and SERVICE_KEY not in json.dumps(first)


def test_orb_failures_reach_the_tab_as_gateway_errors(
    orb_api: TestClient, orb_origin: FixtureServer
) -> None:
    orb_origin.add("us/providers", Route(body=b"down", status=503, content_type="text/plain"))
    response = orb_api.get("/api/catalogue/channels", params={"country": "US"})
    assert response.status_code == 502
    assert "ORB catalogue answered HTTP 503" in response.json()["detail"]


async def test_the_cascada_scan_lists_channels_from_orb(
    orb_origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.cascada import service

    async def chosen() -> str:
        return cat.ORB

    monkeypatch.setattr(sources, "active_source", chosen)
    channels = await service.country_channels("CO")
    assert [c.service_id for c in channels] == ["USAJ3504714A", "USAJ3504706A"]
    assert parse_qs(_requests(orb_origin)[0]["query"])["CountryCode"] == ["US"]


def test_the_choice_is_saved_in_settings_and_the_key_is_never_shown(
    orb_origin: FixtureServer,
) -> None:
    from app.main import create_app

    with TestClient(create_app()) as client:
        before = client.get("/api/settings").json()
        listed = {s["id"]: s for s in before["catalogue_sources"]}
        assert listed[cat.ORB]["configured"] is True
        assert "CO" in listed[cat.ORB]["countries"]
        assert "CO" not in listed[cat.DATAPLUS]["countries"]

        refused = client.put("/api/settings", json={"preferences": {"catalogue_source": "x"}})
        assert refused.status_code == 400

        try:
            for choice in (cat.DATAPLUS, cat.ORB):
                saved = client.put(
                    "/api/settings", json={"preferences": {"catalogue_source": choice}}
                )
                assert saved.json()["preferences"]["catalogue_source"] == choice
                countries = client.get("/api/catalogue/countries").json()
                assert countries["source"] == choice
        finally:
            client.put("/api/settings", json={"preferences": {"catalogue_source": cat.ORB}})

        everything = json.dumps(client.get("/api/settings").json())
        assert SERVICE_KEY not in everything


async def test_the_token_is_never_logged(
    orb_origin: FixtureServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await orb.fetch_channels("US")
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert TOKEN not in logged and SERVICE_KEY not in logged
