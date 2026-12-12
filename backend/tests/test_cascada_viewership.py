"""CASCADA viewership: the realtime and historical calls, the weeks, and the batch report.

The realtime call is the rebuffering GET with `target_metrics[]=view_time_in_sec`, answered
under `viewing_time` once a minute. The historical call is the rebuffering POST with
`"target_metrics": ["viewing_time"]`, answered once a UTC day; it asks for fourteen days so
that the last seven are this week and the seven before them last week. The samples below are
cut from real answers.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.batch import exports as batch_exports
from app.batch import viewership as batch_viewership
from app.cascada import client, historical, series, viewership
from app.cascada.series import VIEWERSHIP, Point, Window
from app.config import Thresholds, get_settings
from app.main import create_app
from tests.fixtures.server import FixtureServer, Route

T = Thresholds()
NOW = dt.datetime(2026, 12, 10, 7, 40, tzinfo=dt.UTC)


# -- formatting and the week-on-week verdict ----------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (54611, "54K"),
        (11539944.943, "11.5M"),
        (999.9, "999"),
        (1_000, "1K"),
        (2_500_000_000, "2.5B"),
        (-100_400, "-100K"),
        (None, ""),
    ],
)
def test_viewing_time_reads_in_k_and_m_rounded_down(value: float | None, text: str) -> None:
    assert viewership.compact(value) == text


def test_a_change_within_the_band_is_constant_and_past_it_says_how_much() -> None:
    assert viewership.change(300_000, 300_000, 10).text == "Constant"
    assert viewership.change(275_000, 300_000, 10).text == "Constant"  # -8.3 %
    dropped = viewership.change(200_000, 300_000, 10)
    assert dropped.verdict == "Dropped" and dropped.text == "Dropped 100K (-33%)"
    increased = viewership.change(360_000, 300_000, 10)
    assert increased.text == "Increased 60K (+20%)"
    assert viewership.change(None, 300_000, 10).text == ""


# -- the realtime call ---------------------------------------------------------


def test_the_realtime_call_differs_only_in_its_metric() -> None:
    window = Window(
        start=dt.datetime(2026, 12, 3, tzinfo=dt.UTC), end=dt.datetime(2026, 12, 7, tzinfo=dt.UTC)
    )
    url = client.build_url(
        channel_name="BABY SHARK TV",
        channel_id="US17000208H",
        window=window,
        limit=14710,
        base_url="https://cascada.samsungcloud.tv",
        metric=VIEWERSHIP,
    )
    query = parse_qs(urlsplit(url).query)
    assert query["target_metrics[]"] == ["view_time_in_sec"]
    assert query["compare_with"] == ["1WEEK"]
    rebuffering = parse_qs(
        urlsplit(
            client.build_url(
                channel_name="BABY SHARK TV",
                channel_id="US17000208H",
                window=window,
                limit=14710,
                base_url="https://cascada.samsungcloud.tv",
            )
        ).query
    )
    assert {k: v for k, v in query.items() if k != "target_metrics[]"} == {
        k: v for k, v in rebuffering.items() if k != "target_metrics[]"
    }


def realtime_answer(minutes: int = 3, base: float = 11_539_944.943) -> dict[str, Any]:
    rows = []
    for category, start, scale in (
        ("comparison", "2026-11-30", 1.0),
        ("origin", "2026-12-07", 0.5),
    ):
        first = dt.datetime.fromisoformat(f"{start}T00:00:00+00:00")
        for minute in range(minutes):
            rows.append(
                {
                    "target_time": (first + dt.timedelta(minutes=minute)).isoformat(),
                    "date_category": category,
                    "viewing_time": base * scale,
                }
            )
    return {"data": rows}


def test_the_realtime_answer_is_read_from_viewing_time() -> None:
    window = Window(start=dt.datetime(2026, 12, 7, tzinfo=dt.UTC), end=NOW)
    parsed = series.parse(realtime_answer(), requested=window, metric=VIEWERSHIP)
    entry = viewership.from_series(
        service_id="US17000208H", channel_name="BABY SHARK TV", country="US", series=parsed,
        window=window,
    )  # fmt: skip
    # CASCADA answers in seconds; both sources are stated in hours.
    assert entry.unit == "hours"
    assert entry.average == pytest.approx(11_539_944.943 * 0.5 / 3600)
    assert entry.previous_average == pytest.approx(11_539_944.943 / 3600)
    assert entry.change(T).text == "Dropped 1K (-50%)"
    body = entry.as_dict()
    assert body["metric"] == "viewership" and body["granularity"] == "minute"
    assert len(body["origin"]) == 3 and len(body["comparison"]) == 3


@pytest.fixture()
def cascada(origin: FixtureServer) -> Iterator[FixtureServer]:
    settings = get_settings()
    previous = settings.cascada_base_url
    settings.cascada_base_url = origin.base_url
    origin.add(
        "/api/data/v1/realtime",
        Route(body=json.dumps(realtime_answer()).encode(), content_type="application/json"),
    )
    try:
        yield origin
    finally:
        settings.cascada_base_url = previous


@pytest.fixture()
def api(cascada: FixtureServer) -> Iterator[TestClient]:
    with TestClient(create_app()) as test_client:
        test_client.delete("/api/cascada/session")
        response = test_client.put(
            "/api/cascada/session",
            json={"cookie_header": "sessionid=test-session-value; csrftoken=test-csrf"},
        )
        assert response.status_code == 200, response.text
        try:
            yield test_client
        finally:
            test_client.delete("/api/cascada/session")


def test_the_viewership_endpoint_asks_for_view_time_and_caches_the_answer(
    api: TestClient, cascada: FixtureServer
) -> None:
    params = {"service_id": "US17000208H", "channel_name": "BABY SHARK TV", "country": "US"}
    first = api.get("/api/cascada/channel/viewership", params={**params, "refresh": "true"})
    assert first.status_code == 200, first.text
    body = first.json()
    sent = [
        parse_qs(entry["query"])["target_metrics[]"][0]
        for entry in cascada.request_log
        if entry["path"] == "/api/data/v1/realtime"
    ]
    # Saving the session validated it with one rebuffering call; this request asked once.
    assert sent.count("view_time_in_sec") == 1 and sent[-1] == "view_time_in_sec"
    assert body["change"]["verdict"] == "Dropped"
    assert "test-session-value" not in first.text

    cascada.clear_log()
    again = api.get("/api/cascada/channel/viewership", params=params)
    assert again.status_code == 200 and again.json()["cached"] is True
    assert cascada.request_log == []

    report = api.get("/api/cascada/channel/viewership/report.csv", params=params)
    assert report.status_code == 200
    assert report.text.splitlines()[0] == "time_utc,week,viewing_time"
    assert "viewership_realtime_US17000208H" in report.headers["content-disposition"]


# -- the historical call -------------------------------------------------------


MOVIE_HUB = historical.HistoricalChannel(
    service_id="USBA3000041ZP",
    provider_name="NASB_Engineering",
    cascada_name="Movie Hub",
    catalogue_name="Movie Hub",
    country="US",
)

# The real answer for 2026-11-26 to 2026-12-09, today being 2026-12-10.
HISTORICAL_ANSWER = {
    "unit": {"viewing_time": "hours", "rebuffering_ratio": "%"},
    "columns": ["target_time", "date_category", "channel_id", "channel_name", "channel_country",
                "genre_name", "provider_name", "platform", "model", "viewing_time"],
    "data": [
        [day, "origin", "USBA3000041ZP", "Movie Hub", "US", "Movies", "NASB_Engineering",
         "Samsung TV", "ALL", value]
        for day, value in [
            ("20261126", 685011.0), ("20261127", 545624.0), ("20261128", 521274.0),
            ("20261129", 557561.0), ("20261130", 515263.0), ("20261201", 449878.0),
            ("20261202", 478361.0), ("20261203", 398697.0), ("20261204", 453634.0),
            ("20261205", 466346.0), ("20261206", 481134.0), ("20261207", 406264.0),
            ("20261208", 382718.0), ("20261209", None),
        ]
    ],
}  # fmt: skip


def test_the_historical_call_asks_for_viewing_time_over_fourteen_days() -> None:
    current, previous = viewership.weeks(NOW)
    assert (current.first, current.last) == (dt.date(2026, 12, 3), dt.date(2026, 12, 9))
    assert (previous.first, previous.last) == (dt.date(2026, 11, 26), dt.date(2026, 12, 2))
    span = viewership._span(current, previous)
    body = historical.payload(span, [MOVIE_HUB], viewership.HISTORICAL_METRIC)
    assert body["target_metrics"] == ["viewing_time"]
    assert (body["from"], body["to"]) == (1795651200, 1796774400)  # the user's sample request
    # The rebuffering POST is unchanged.
    assert historical.payload(current, [MOVIE_HUB])["target_metrics"] == ["rebuffering_ratio"]


def test_fourteen_days_split_into_this_week_and_last_week() -> None:
    current, previous = viewership.weeks(NOW)
    span = viewership._span(current, previous)
    days = historical.parse(HISTORICAL_ANSWER, span, viewership.HISTORICAL_METRIC)
    entry = viewership.from_days(days["USBA3000041ZP"], MOVIE_HUB, current, previous)

    this_week = [398697.0, 453634.0, 466346.0, 481134.0, 406264.0, 382718.0]  # 12-09 is null
    last_week = [685011.0, 545624.0, 521274.0, 557561.0, 515263.0, 449878.0, 478361.0]
    assert entry.average == pytest.approx(sum(this_week) / 6)
    assert entry.previous_average == pytest.approx(sum(last_week) / 7)
    assert entry.unit == "hours" and entry.granularity == "day"
    assert entry.origin[-1].value is None  # a gap, never a zero
    # 431,465 a day this week against 536,138 last week.
    assert entry.change(T).text == "Dropped 104K (-20%)"


# -- the batch report ----------------------------------------------------------


def test_last_weeks_rebuffering_is_judged_with_the_selection_threshold() -> None:
    assert batch_viewership.high_rr_last_week(0.85, T) is True
    assert batch_viewership.high_rr_last_week(0.14, T) is False
    assert batch_viewership.high_rr_last_week(None, T) is None


def _window(current: float, previous: float) -> viewership.ViewershipWindow:
    start = dt.datetime(2026, 12, 3, tzinfo=dt.UTC)
    return viewership.ViewershipWindow(
        service_id="A", channel_name="A", country="US", source="historical",
        window=Window(start=start, end=start + dt.timedelta(days=6)), unit="hours",
        origin=[Point(at=start, value=current)], comparison=[Point(at=start, value=previous)],
        fetched_at=NOW,
    )  # fmt: skip


def test_the_report_cells_state_both_weeks_the_move_and_last_weeks_rebuffering() -> None:
    values = batch_viewership.record(
        source="historical", window=_window(200_000, 300_000), previous_pct=0.14, thresholds=T
    )
    assert batch_exports._viewership_cells(values) == [
        "No",
        "200K hours/day",
        "300K hours/day",
        "Dropped 100K (-33%)",
    ]
    constant = batch_viewership.record(
        source="historical", window=_window(305_000, 300_000), previous_pct=0.9, thresholds=T
    )
    assert batch_exports._viewership_cells(constant)[0] == "Yes"
    assert batch_exports._viewership_cells(constant)[3] == "Constant"


def test_a_channel_cascada_could_not_measure_says_so() -> None:
    values = batch_viewership.record(
        source="realtime", window=None, previous_pct=None, thresholds=T, error="HTTP 500"
    )
    assert batch_exports._viewership_cells(values) == [
        "Not measured",
        "Not measured",
        "Not measured",
        "Not measured",
    ]
    assert batch_exports._viewership_cells({}) == ["", "", "", ""]


def test_the_report_row_carries_the_viewership_columns_after_the_average() -> None:
    batch = {
        "window_from": "2026-12-03T00:00:00+00:00",
        "window_to": "2026-12-09T00:00:00+00:00",
        "items": [
            {
                "channel_name": "Movie Hub", "service_id": "USBA3000041ZP", "country": "US",
                "status": "ANALYSED", "average_pct": 0.85, "issues": "", "summary": "",
                "viewership": batch_viewership.record(
                    source="historical", window=_window(200_000, 300_000), previous_pct=0.14,
                    thresholds=T,
                ),
            }
        ],
    }  # fmt: skip
    [row] = batch_exports._rows(batch)
    assert row[3:8] == ["0.8500", "No", "200K hours/day", "300K hours/day", "Dropped 100K (-33%)"]


async def test_the_batch_step_stores_each_channels_viewership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored: dict[str, dict[str, Any]] = {}
    logged: list[str] = []

    async def fake_auth() -> object:
        return object()

    async def fake_window(**kwargs: Any) -> viewership.ViewershipWindow:
        return _window(200_000, 300_000)

    async def fake_update(batch_id: str, service_id: str, **fields: Any) -> None:
        stored[service_id] = fields["viewership"]

    async def fake_log(batch_id: str, message: str, level: str = "INFO") -> None:
        logged.append(message)

    monkeypatch.setattr(batch_viewership, "resolve_auth", fake_auth)
    monkeypatch.setattr(viewership, "realtime_window", fake_window)
    monkeypatch.setattr(batch_viewership.store, "update_item", fake_update)
    monkeypatch.setattr(batch_viewership.store, "log", fake_log)

    class Entry:
        window = None

        class stats:
            previous_week_average_pct = 0.9

    await batch_viewership.measure(
        "b1",
        [{"service_id": "A", "channel_name": "A", "country": "US"}],
        "realtime",
        {"A": Entry()},  # type: ignore[dict-item]
    )
    assert stored["A"]["high_rr_last_week"] is True
    assert stored["A"]["change"]["text"] == "Dropped 100K (-33%)"
    assert logged == ["Viewership measured for 1 of 1 selected channel(s)."]


def test_seconds_are_restated_in_hours_and_other_units_are_left_alone() -> None:
    at = dt.datetime(2026, 12, 7, tzinfo=dt.UTC)
    unit, points = viewership.in_hours("seconds", [Point(at, 11_535_334.111), Point(at, None)])
    assert unit == "hours"
    assert points[0].value == pytest.approx(3204.2595, abs=1e-4)
    assert points[1].value is None
    assert viewership.compact(points[0].value) == "3K"
    assert viewership.in_hours("hours", [Point(at, 5.0)]) == ("hours", [Point(at, 5.0)])
