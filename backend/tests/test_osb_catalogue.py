"""The OSB channel catalogue and the Settings choice between it and Dataplus.

OSB is read in three calls: a fresh atoken from the token service, the country's content list
carrying that token, then the schedule zip with the latest start time. All three are played
here by the fixture origin, so no Samsung service is reached and every header and parameter
the real ones expect is asserted. Every token, key and URL below is made up.
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.tvplus import catalogue as cat
from app.tvplus import osb, sources
from tests.fixtures.server import FixtureServer, Route

SERVICE_KEY = "test-service-key-0001"
TOKEN = "TEST-ATOKEN-not-a-real-token-0123456789abcdefABCDEF+/=="
LICENCE = "https://licence.example.test/drm/v3/license?drm-type=widevine"
WIDEVINE = {"license_url": LICENCE, "type": "widevine", "custom_header_name": ""}


def _content(uri: str, drm: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": "x",
        "content_type": "Program",
        "content_uri": uri,
        "drm": drm if drm is not None else {},
        "genre": {"id": "Kids"},
    }


def channel(service_id: str, name: str, *contents: dict[str, Any]) -> dict[str, Any]:
    return {
        "service_id": service_id,
        "name": name,
        "backupstream_uri": "",
        "content": list(contents),
    }


SHARK = channel(
    "US17000208H",
    "BABY SHARK TV",
    _content(
        "https://ads.example.test/api/manifest.m3u8?tp=x&ads.service_id=US17000208H%7CCOMPONENT=HLS"
    ),
    _content("https://ads.example.test/second-programme.m3u8"),
)
KPOP = channel(
    "USAJ3000013FJ",
    "NEW KPOP",
    _content("https://cdn.example.test/kpop/index.m3u8|COMPONENT=HLS", WIDEVINE),
)


def schedule(*channels: dict[str, Any]) -> bytes:
    """A schedule zip as OSB publishes it: one JSON file."""
    payload = {
        "rsp": {
            "stat": "ok",
            "version": "1.0",
            "providers": [{"provider_id": "KRPBA3501QY", "channel": list(channels)}],
        }
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("p_0100_1203_00_05_8021e.json", json.dumps(payload))
    return buffer.getvalue()


def content_list(origin: FixtureServer, latest: str) -> bytes:
    """A content list whose latest entry, deliberately not the last one, is `latest`."""
    entries = [
        ("2026-12-01T00:00:00Z", "zips/old.zip"),
        ("2026-12-03T00:00:00Z", latest),
        ("2026-12-02T18:00:00Z", "zips/older-but-later-in-the-list.zip"),
    ]
    return json.dumps(
        {
            "rsp": {
                "schedule_url": [
                    {"starttime": t, "interval": "360", "url": origin.url(u)} for t, u in entries
                ],
                "stat": "ok",
            }
        }
    ).encode()


EXPIRED = "2026-11-30T13:10:40.6222527Z"


def token_reply(token: str) -> bytes:
    """The token service's reply, in the shape it answers."""
    return json.dumps({"rsp": "ok", "atoken": {"value": token, "expired": EXPIRED}}).encode()


def serve(origin: FixtureServer, region: str, *channels: dict[str, Any]) -> None:
    """One region's content list and its latest zip, holding `channels`."""
    origin.add(
        f"{region}/all_content_list",
        Route(
            body=content_list(origin, f"zips/{region}-latest.zip"), content_type="application/json"
        ),
    )
    origin.add(
        f"zips/{region}-latest.zip",
        Route(body=schedule(*channels), content_type="application/zip"),
    )


@pytest.fixture()
def osb_origin(origin: FixtureServer, monkeypatch: pytest.MonkeyPatch) -> Iterator[FixtureServer]:
    """OSB's endpoints on the fixture origin, with a service key configured."""
    settings = get_settings()
    monkeypatch.setattr(settings, "rba_osb_token_url", origin.url("sas/dummy/atoken"))
    monkeypatch.setattr(settings, "rba_osb_us_content_url", origin.url("us/all_content_list"))
    monkeypatch.setattr(settings, "rba_osb_eu_content_url", origin.url("eu/all_content_list"))
    monkeypatch.setattr(settings, "rba_osb_service_key", SERVICE_KEY)
    origin.add("sas/dummy/atoken", Route(body=token_reply(TOKEN), content_type="application/json"))
    serve(origin, "us", SHARK, KPOP)
    serve(origin, "eu", KPOP)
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


# -- the three calls -----------------------------------------------------------


async def test_token_then_content_list_then_the_latest_zip(osb_origin: FixtureServer) -> None:
    channels, skipped, url = await osb.fetch_channels("us")

    token_call, list_call, zip_call = _requests(osb_origin)
    assert token_call["path"] == "/sas/dummy/atoken"
    query = parse_qs(token_call["query"], keep_blank_values=True)
    assert query["ServiceId"] == ["sms"]
    assert query["ServiceKey"] == [SERVICE_KEY]
    assert query["CountryCode"] == ["US"]
    assert query["ExpiryDuration"] == ["30"]

    assert list_call["path"] == "/us/all_content_list"
    assert parse_qs(list_call["query"]) == {"country": ["US"]}
    assert _header(list_call, "atoken") == TOKEN
    assert _header(list_call, "duid") == "1234"
    assert _header(list_call, "smarttvclient") == "abc"
    assert _header(list_call, "cache-control") == "true"
    assert _header(list_call, "X-Vd-Caller") == "slive-provider-daemon"

    # The latest start time wins, wherever it sits in the list; the zip goes out bare.
    assert zip_call["path"] == "/zips/us-latest.zip"
    assert _header(zip_call, "atoken") is None

    # The URL the page is shown carries neither the token nor the service key.
    assert TOKEN not in url and SERVICE_KEY not in url
    assert [c.service_id for c in channels] == ["US17000208H", "USAJ3000013FJ"]
    assert skipped == 0


async def test_an_eu_country_is_read_from_the_eu_host_for_that_country(
    osb_origin: FixtureServer,
) -> None:
    channels, _, _ = await osb.fetch_channels("GB")

    token_call, list_call, _ = _requests(osb_origin)
    assert parse_qs(token_call["query"])["CountryCode"] == ["EU"]
    assert list_call["path"] == "/eu/all_content_list"
    assert parse_qs(list_call["query"])["country"] == ["GB"]
    assert [c.name for c in channels] == ["NEW KPOP"]


async def test_every_read_asks_for_a_new_token(osb_origin: FixtureServer) -> None:
    await osb.fetch_channels("US")
    await osb.fetch_channels("US")
    assert osb_origin.hits("/sas/dummy/atoken") == 2


async def test_without_a_service_key_nothing_goes_out(
    osb_origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rba_osb_service_key", "")
    with pytest.raises(osb.OsbError, match="RBA_OSB_SERVICE_KEY"):
        await osb.fetch_channels("US")
    assert _requests(osb_origin) == []


async def test_a_failing_token_service_is_reported_without_repeating_the_key(
    osb_origin: FixtureServer,
) -> None:
    osb_origin.add(
        "sas/dummy/atoken",
        Route(
            body=f"invalid ServiceKey {SERVICE_KEY}".encode(), status=401, content_type="text/plain"
        ),
    )
    with pytest.raises(osb.OsbError) as raised:
        await osb.fetch_channels("US")
    message = str(raised.value)
    assert "HTTP 401" in message
    assert SERVICE_KEY not in message and "<service key>" in message
    assert osb_origin.hits("/us/all_content_list") == 0


async def test_a_refused_content_list_names_the_country(osb_origin: FixtureServer) -> None:
    osb_origin.add(
        "us/all_content_list", Route(body=b"forbidden", status=403, content_type="text/plain")
    )
    with pytest.raises(osb.OsbError, match="content list answered HTTP 403 for US"):
        await osb.fetch_channels("US")


async def test_a_missing_zip_is_named(osb_origin: FixtureServer) -> None:
    osb_origin.add("zips/us-latest.zip", Route(body=b"gone", status=404, content_type="text/plain"))
    with pytest.raises(osb.OsbError, match=r"us-latest\.zip answered HTTP 404"):
        await osb.fetch_channels("US")


# -- reading the replies -------------------------------------------------------


def test_the_first_content_uri_is_the_playback_url_with_the_marker_removed() -> None:
    channels, skipped = osb.parse_content(osb.read_schedule_zip(schedule(SHARK, KPOP)), "us")
    shark, kpop = channels
    assert (shark.service_id, shark.name, shark.country, shark.number) == (
        "US17000208H",
        "BABY SHARK TV",
        "US",
        "",
    )
    assert shark.playback_url == (
        "https://ads.example.test/api/manifest.m3u8?tp=x&ads.service_id=US17000208H"
    )
    assert kpop.playback_url == "https://cdn.example.test/kpop/index.m3u8"
    assert shark.analysable and skipped == 0


def test_drm_is_read_from_the_chosen_content_and_the_licence_url_is_not_kept() -> None:
    channels, _ = osb.parse_content(osb.read_schedule_zip(schedule(SHARK, KPOP)), "US")
    shark, kpop = channels
    assert (shark.drm, shark.drm_system) == (False, "")
    assert (kpop.drm, kpop.drm_system) == (True, "widevine")
    assert LICENCE not in json.dumps([c.as_dict() for c in channels])


def test_an_entry_without_a_service_id_is_skipped_and_counted() -> None:
    broken = {**SHARK, "service_id": ""}
    channels, skipped = osb.parse_content(
        osb.read_schedule_zip(schedule(broken, KPOP, "not an object")),  # type: ignore[arg-type]
        "US",
    )
    assert [c.service_id for c in channels] == ["USAJ3000013FJ"]
    assert skipped == 2


def test_a_channel_without_a_content_uri_is_listed_but_not_analysable() -> None:
    bare = channel("USX1", "No stream", _content(""))
    channels, _ = osb.parse_content(osb.read_schedule_zip(schedule(bare)), "US")
    assert channels[0].playback_url == "" and not channels[0].analysable
    assert channels[0].drm is False


def test_the_latest_starttime_wins() -> None:
    body = json.dumps(
        {
            "rsp": {
                "stat": "ok",
                "schedule_url": [
                    {"starttime": "2026-12-03T00:00:00Z", "url": "https://z.example.test/c.zip"},
                    {"starttime": "2026-12-01T00:00:00Z", "url": "https://z.example.test/a.zip"},
                ],
            }
        }
    )
    assert osb.parse_schedule(body) == "https://z.example.test/c.zip"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"rsp": {"stat": "fail", "schedule_url": []}}, "stat='fail'"),
        ({"rsp": {"stat": "ok", "schedule_url": []}}, "names no schedule zip"),
        ({"error": "x"}, "carries no rsp object"),
    ],
)
def test_a_content_list_without_a_zip_says_why(body: dict[str, Any], message: str) -> None:
    with pytest.raises(osb.OsbError, match=message):
        osb.parse_schedule(json.dumps(body))


def test_a_corrupt_zip_or_one_without_json_is_named() -> None:
    with pytest.raises(osb.OsbError, match="not a readable zip"):
        osb.read_schedule_zip(b"not a zip")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.txt", "x")
        archive.writestr("b.txt", "y")
    with pytest.raises(osb.OsbError, match="holds no JSON file"):
        osb.read_schedule_zip(buffer.getvalue())


def test_an_oversized_schedule_is_refused_unread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rba_osb_schedule_max_bytes", 10)
    with pytest.raises(osb.OsbError, match="over the 10-byte limit"):
        osb.read_schedule_zip(schedule(SHARK))


def test_a_schedule_without_providers_names_what_it_carried() -> None:
    with pytest.raises(osb.OsbError, match=r"no rsp.providers list"):
        osb.parse_content(json.dumps({"rsp": {"stat": "ok"}}), "US")
    with pytest.raises(osb.OsbError, match="do not parse as JSON"):
        osb.parse_content("<html>", "US")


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
    assert osb.parse_token(json.dumps(reply)) == TOKEN


def test_a_reply_without_a_token_says_so_without_echoing_its_values() -> None:
    with pytest.raises(osb.OsbError) as raised:
        osb.parse_token(
            json.dumps({"status": "denied", "reason": "The service key was not recognised here"})
        )
    assert "without a token" in str(raised.value)
    assert "recognised" not in str(raised.value)


def test_a_failed_rsp_is_named() -> None:
    with pytest.raises(osb.OsbError, match="rsp='fail'"):
        osb.parse_token(json.dumps({"rsp": "fail", "atoken": {"value": TOKEN}}))


@pytest.mark.parametrize("atoken", [{"expired": EXPIRED}, {"value": "", "expired": EXPIRED}])
def test_an_atoken_without_a_value_names_its_keys_and_no_values(atoken: dict[str, str]) -> None:
    with pytest.raises(osb.OsbError) as raised:
        osb.parse_token(json.dumps({"rsp": "ok", "atoken": atoken}))
    assert "without a value" in str(raised.value)
    assert "expired" in str(raised.value)
    assert EXPIRED not in str(raised.value)


def test_a_timestamp_is_never_taken_for_the_token() -> None:
    assert osb.parse_token(json.dumps({"result": TOKEN, "expires": EXPIRED})) == TOKEN


# -- the Settings switch and the readers ----------------------------------------


@pytest.fixture()
def osb_api(osb_origin: FixtureServer, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    from app.main import create_app

    async def chosen() -> str:
        return cat.OSB

    monkeypatch.setattr(sources, "active_source", chosen)
    with TestClient(create_app()) as client:
        yield client


def test_the_countries_offered_are_the_ones_osb_serves(osb_api: TestClient) -> None:
    body = osb_api.get("/api/catalogue/countries").json()
    codes = {c["code"] for c in body["countries"]}
    assert {"CO", "CL", "PE", "AR", "US", "GB"} <= codes
    assert body["source"] == cat.OSB and body["source_label"] == "OSB"
    # OSB has one catalogue, so the tab offers no environment.
    assert body["environments"] == []


def _many(n: int) -> list[dict[str, Any]]:
    """`n` channels; every third one is protected."""
    return [
        channel(
            f"US{i:06d}A",
            f"Channel {i}",
            _content(f"https://cdn.example.test/{i}.m3u8", WIDEVINE if i % 3 == 0 else {}),
        )
        for i in range(n)
    ]


def _page(api: TestClient, **params: Any) -> dict[str, Any]:
    response = api.get("/api/catalogue/channels", params={"country": "US", **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_osb_is_paged_locally_from_one_read(osb_api: TestClient, osb_origin: FixtureServer) -> None:
    serve(osb_origin, "us", *_many(250))

    first = _page(osb_api, refresh=True)
    second = _page(osb_api, page=2, today=first["today"])
    third = _page(osb_api, page=3)

    assert (first["total"], first["total_pages"], first["has_next"]) == (250, 3, True)
    assert len(first["channels"]) == len(second["channels"]) == 100
    assert second["channels"][0]["service_id"] == "US000100A"
    assert len(third["channels"]) == 50 and third["has_next"] is False
    # Pages 2 and 3 are slices of the first read: one token, one list, one zip.
    assert osb_origin.hits("/us/all_content_list") == 1
    assert osb_origin.hits("/zips/us-latest.zip") == 1
    assert first["source"] == cat.OSB and first["environment"] == ""
    assert first["reports_drm"] is True
    assert TOKEN not in json.dumps(first) and SERVICE_KEY not in json.dumps(first)


def test_a_search_finds_a_channel_on_the_last_page(
    osb_api: TestClient, osb_origin: FixtureServer
) -> None:
    serve(osb_origin, "us", *_many(250))
    _page(osb_api, refresh=True)

    by_id = _page(osb_api, q="us000249a")
    assert [c["service_id"] for c in by_id["channels"]] == ["US000249A"]
    assert (by_id["total"], by_id["total_pages"], by_id["query"]) == (1, 1, "us000249a")

    by_name = _page(osb_api, q="channel 24")
    assert by_name["total"] == 11  # 24 and 240-249
    # Searching never reads OSB again; only the Search button does.
    assert osb_origin.hits("/us/all_content_list") == 1
    _page(osb_api, refresh=True)
    assert osb_origin.hits("/us/all_content_list") == 2


def test_the_drm_filter_counts_only_protected_channels(
    osb_api: TestClient, osb_origin: FixtureServer
) -> None:
    serve(osb_origin, "us", *_many(250))
    protected = _page(osb_api, drm="yes", refresh=True)
    clear = _page(osb_api, drm="no")
    assert protected["total"] == 84 and clear["total"] == 166
    assert all(c["drm"] is True and c["drm_system"] == "widevine" for c in protected["channels"])
    both = _page(osb_api, drm="yes", q="channel 24")
    assert [c["service_id"] for c in both["channels"]] == [
        "US000024A",
        "US000240A",
        "US000243A",
        "US000246A",
        "US000249A",
    ]
    assert (
        osb_api.get("/api/catalogue/channels", params={"country": "US", "drm": "maybe"}).status_code
        == 422
    )


def test_osb_failures_reach_the_tab_as_gateway_errors(
    osb_api: TestClient, osb_origin: FixtureServer
) -> None:
    osb_origin.add(
        "us/all_content_list", Route(body=b"down", status=503, content_type="text/plain")
    )
    response = osb_api.get("/api/catalogue/channels", params={"country": "US"})
    assert response.status_code == 502
    assert "OSB content list answered HTTP 503" in response.json()["detail"]


async def test_the_cascada_scan_lists_channels_from_osb(
    osb_origin: FixtureServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.cascada import service

    async def chosen() -> str:
        return cat.OSB

    monkeypatch.setattr(sources, "active_source", chosen)
    channels = await service.country_channels("CO")
    assert [c.service_id for c in channels] == ["US17000208H", "USAJ3000013FJ"]
    assert parse_qs(_requests(osb_origin)[0]["query"])["CountryCode"] == ["US"]


def test_the_choice_is_saved_in_settings_and_the_key_is_never_shown(
    osb_origin: FixtureServer,
) -> None:
    from app.main import create_app

    with TestClient(create_app()) as client:
        before = client.get("/api/settings").json()
        listed = {s["id"]: s for s in before["catalogue_sources"]}
        assert listed[cat.OSB]["configured"] is True
        assert "CO" in listed[cat.OSB]["countries"]
        assert "CO" not in listed[cat.DATAPLUS]["countries"]

        refused = client.put("/api/settings", json={"preferences": {"catalogue_source": "x"}})
        assert refused.status_code == 400

        try:
            for choice in (cat.DATAPLUS, cat.OSB):
                saved = client.put(
                    "/api/settings", json={"preferences": {"catalogue_source": choice}}
                )
                assert saved.json()["preferences"]["catalogue_source"] == choice
                countries = client.get("/api/catalogue/countries").json()
                assert countries["source"] == choice
        finally:
            client.put("/api/settings", json={"preferences": {"catalogue_source": cat.OSB}})

        everything = json.dumps(client.get("/api/settings").json())
        assert SERVICE_KEY not in everything


async def test_the_token_is_never_logged(
    osb_origin: FixtureServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await osb.fetch_channels("US")
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert TOKEN not in logged and SERVICE_KEY not in logged


# -- the name an earlier build used -----------------------------------------------


def test_the_old_orb_names_still_mean_osb(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RBA_ORB_SERVICE_KEY", "old-name-key")
    monkeypatch.delenv("RBA_OSB_SERVICE_KEY", raising=False)
    assert Settings().rba_osb_service_key == "old-name-key"
    assert sources.normalise("ORB") == cat.OSB
    assert sources.label("orb") == "OSB"
    monkeypatch.setattr(get_settings(), "rba_catalogue_source", "orb")
    assert sources.default_source() == cat.OSB


def test_a_stored_orb_preference_reads_as_osb(osb_origin: FixtureServer) -> None:
    from app.main import create_app

    with TestClient(create_app()) as client:
        try:
            saved = client.put("/api/settings", json={"preferences": {"catalogue_source": "orb"}})
            assert saved.json()["preferences"]["catalogue_source"] == cat.OSB
            assert client.get("/api/settings").json()["preferences"]["catalogue_source"] == cat.OSB
        finally:
            client.put("/api/settings", json={"preferences": {"catalogue_source": cat.OSB}})
