"""CASCADA viewership: how much one channel was watched this week, and the week before.

Two calls measure it, the same two that measure rebuffering, with one parameter changed:

* **realtime**: the GET with `target_metrics[]=view_time_in_sec`. The answer carries one row a
  minute under `viewing_time`, tagged `origin` for the requested window (midnight UTC
  `cascada_window_days` ago to now) and `comparison` for the seven days before it.
* **historical**: the POST with `"target_metrics": ["viewing_time"]`. The answer carries one
  row a UTC day. The window asked for is fourteen complete days, today excluded, so the last
  seven are this week and the seven before them are last week. CASCADA tags both `origin`;
  they are split by date.

Every figure stated is an average of the points that carry a value. A null minute or day is a
gap, never a zero. A week-on-week change within `viewership_constant_band_pct` percent either
way is "Constant"; past it, the change is stated with its amount and its percentage.

Windows are cached in `cascada_viewership_samples`, which is a cache: dropping it costs only a
second call.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.cascada import client, historical
from app.cascada.auth import CascadaAuth, resolve_auth
from app.cascada.series import VIEWERSHIP, ChannelSeries, Point, Window
from app.cascada.store import points_from
from app.config import Thresholds, get_settings, get_thresholds
from app.db import session as db_session
from app.db.models import CascadaViewershipSample
from app.net.fetcher import Fetcher

logger = logging.getLogger(__name__)

REALTIME = "realtime"
HISTORICAL = "historical"
HISTORICAL_METRIC = "viewing_time"
# The historical unit when the answer does not state one: CASCADA's unit table says hours.
HISTORICAL_UNIT = "hours"

# CASCADA answers the realtime call in seconds of viewing per minute. Both sources are stated in
# hours, so a week reads the same whichever one measured it: 11535334 s is 3204 h, "3K".
SECONDS_UNITS = frozenset({"s", "sec", "secs", "second", "seconds"})
SECONDS_PER_HOUR = 3600.0

DROPPED = "Dropped"
CONSTANT = "Constant"
INCREASED = "Increased"


def compact(value: float | None) -> str:
    """A viewing time as a reader scans it: 54611 is 54K, 11539944 is 11.5M.

    Rounded down, so a figure never reads larger than it was.
    """
    if value is None:
        return ""
    sign = "-" if value < 0 else ""
    magnitude = abs(value)
    if magnitude >= 1_000_000_000:
        return f"{sign}{math.floor(magnitude / 100_000_000) / 10:g}B"
    if magnitude >= 1_000_000:
        return f"{sign}{math.floor(magnitude / 100_000) / 10:g}M"
    if magnitude >= 1_000:
        return f"{sign}{math.floor(magnitude / 1_000)}K"
    return f"{sign}{math.floor(magnitude)}"


@dataclass(frozen=True, slots=True)
class Change:
    """How this week's viewing time compares with last week's."""

    verdict: str  # Dropped | Constant | Increased, or "" when either week is unmeasured
    amount: float | None
    percent: float | None

    @property
    def text(self) -> str:
        """The report's `Viewership drops` cell: "Dropped 100K (-33%)", "Constant", ""."""
        if not self.verdict or self.verdict == CONSTANT:
            return self.verdict
        assert self.amount is not None and self.percent is not None
        return f"{self.verdict} {compact(abs(self.amount))} ({self.percent:+.0f}%)"

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "amount": self.amount,
            "percent": self.percent,
            "text": self.text,
        }


def change(current: float | None, previous: float | None, band_pct: float) -> Change:
    """This week against last week, with "Constant" inside `band_pct` percent either way."""
    if current is None or previous is None:
        return Change("", None, None)
    amount = current - previous
    if previous == 0:
        percent = 0.0 if amount == 0 else math.copysign(100.0, amount)
    else:
        percent = amount / previous * 100
    if abs(percent) <= band_pct:
        return Change(CONSTANT, amount, percent)
    return Change(DROPPED if amount < 0 else INCREASED, amount, percent)


def _average(points: list[Point]) -> float | None:
    values = [p.value for p in points if p.value is not None]
    return sum(values) / len(values) if values else None


@dataclass(slots=True)
class ViewershipWindow:
    """One channel's viewing time for a week and the week before it."""

    service_id: str
    channel_name: str
    country: str
    source: str
    window: Window
    unit: str
    origin: list[Point]
    comparison: list[Point]
    fetched_at: dt.datetime
    truncated: bool = False
    cached: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def granularity(self) -> str:
        return "day" if self.source == HISTORICAL else "minute"

    @property
    def average(self) -> float | None:
        return _average(self.origin)

    @property
    def previous_average(self) -> float | None:
        return _average(self.comparison)

    @property
    def age_minutes(self) -> float:
        return (dt.datetime.now(dt.UTC) - self.fetched_at).total_seconds() / 60

    def change(self, thresholds: Thresholds | None = None) -> Change:
        band = (thresholds or get_thresholds()).viewership_constant_band_pct
        return change(self.average, self.previous_average, band)

    def as_dict(self) -> dict[str, Any]:
        measured = [p for p in self.origin if p.value is not None]
        peak = max(measured, key=lambda p: p.value or 0.0) if measured else None
        moved = self.change()
        return {
            "metric": VIEWERSHIP.id,
            "source": self.source,
            "granularity": self.granularity,
            "unit": self.unit,
            "service_id": self.service_id,
            "channel_name": self.channel_name,
            "country": self.country,
            "average": self.average,
            "previous_average": self.previous_average,
            "max": peak.value if peak else None,
            "max_at": peak.at.isoformat() if peak else None,
            "points_counted": len(measured),
            "points_missing": len(self.origin) - len(measured),
            "change": moved.as_dict(),
            "constant_band_pct": get_thresholds().viewership_constant_band_pct,
            "truncated": self.truncated,
            "fetched_at": self.fetched_at.isoformat(),
            "cached": self.cached,
            "window": self.window.as_dict(),
            "origin": [p.as_dict() for p in self.origin],
            "comparison": [p.as_dict() for p in self.comparison],
            **({"details": self.details} if self.details else {}),
        }


# -- the store ---------------------------------------------------------------


def _matching(service_id: str, source: str, window: Window) -> Any:
    return select(CascadaViewershipSample).where(
        CascadaViewershipSample.service_id == service_id,
        CascadaViewershipSample.source == source,
        CascadaViewershipSample.window_from == int(window.start.timestamp()),
        CascadaViewershipSample.window_to == int(window.end.timestamp()),
    )


def in_hours(unit: str, points: list[Point]) -> tuple[str, list[Point]]:
    """Points stated in seconds, restated in hours; any other unit is returned as it was."""
    if unit.strip().lower() not in SECONDS_UNITS:
        return unit, points
    return HISTORICAL_UNIT, [
        Point(p.at, None if p.value is None else p.value / SECONDS_PER_HOUR) for p in points
    ]


def _hours(entry: ViewershipWindow) -> ViewershipWindow:
    unit, origin = in_hours(entry.unit, entry.origin)
    _, comparison = in_hours(entry.unit, entry.comparison)
    entry.unit, entry.origin, entry.comparison = unit, origin, comparison
    return entry


def _from_row(row: CascadaViewershipSample) -> ViewershipWindow:
    series = row.series if isinstance(row.series, dict) else {}
    fetched = row.fetched_at if row.fetched_at.tzinfo else row.fetched_at.replace(tzinfo=dt.UTC)
    # A window stored before viewing time was restated in hours still holds seconds.
    return _hours(
        ViewershipWindow(
            service_id=row.service_id,
            channel_name=row.channel_name,
            country=row.country or "",
            source=row.source,
            window=Window(
                start=dt.datetime.fromtimestamp(row.window_from, dt.UTC),
                end=dt.datetime.fromtimestamp(row.window_to, dt.UTC),
            ),
            unit=str(series.get("unit") or VIEWERSHIP.unit),
            origin=points_from(series.get("origin")),
            comparison=points_from(series.get("comparison")),
            fetched_at=fetched,
            truncated=row.truncated,
            cached=True,
            details=dict(series.get("details") or {}),
        )
    )


async def read(
    service_id: str, source: str, window: Window, thresholds: Thresholds
) -> ViewershipWindow | None:
    """A stored window for this channel and source, if one is held and still fresh."""
    try:
        async with db_session.session_scope() as session:
            row = (await session.execute(_matching(service_id, source, window))).scalars().first()
            if row is None:
                return None
            entry = _from_row(row)
    except Exception as exc:
        logger.warning("the CASCADA viewership store could not be read: %s", type(exc).__name__)
        return None
    return entry if entry.age_minutes <= thresholds.cascada_cache_ttl_minutes else None


async def write(entry: ViewershipWindow) -> None:
    """Store one channel's window, replacing whatever was held for the same window."""
    payload = {
        "unit": entry.unit,
        "origin": [p.as_dict() for p in entry.origin],
        "comparison": [p.as_dict() for p in entry.comparison],
        "details": entry.details,
    }
    try:
        async with db_session.session_scope() as session:
            found = (
                (await session.execute(_matching(entry.service_id, entry.source, entry.window)))
                .scalars()
                .first()
            )
            row = found or CascadaViewershipSample(
                service_id=entry.service_id,
                source=entry.source,
                window_from=int(entry.window.start.timestamp()),
                window_to=int(entry.window.end.timestamp()),
            )
            row.channel_name = entry.channel_name
            row.country = entry.country or None
            row.fetched_at = entry.fetched_at
            row.average = entry.average
            row.previous_average = entry.previous_average
            row.truncated = entry.truncated
            row.series = payload
            if found is None:
                session.add(row)
    except Exception as exc:
        # Failing to cache must never fail the call that produced the measurement.
        logger.warning(
            "the CASCADA viewership window for %s was not stored: %s",
            entry.service_id,
            type(exc).__name__,
        )


# -- realtime ----------------------------------------------------------------


def from_series(
    *, service_id: str, channel_name: str, country: str, series: ChannelSeries, window: Window
) -> ViewershipWindow:
    return _hours(
        ViewershipWindow(
            service_id=service_id,
            channel_name=channel_name,
            country=country,
            source=REALTIME,
            window=window,
            unit=series.unit,
            origin=series.origin,
            comparison=series.comparison,
            fetched_at=dt.datetime.now(dt.UTC),
            truncated=series.truncated,
        )
    )


async def realtime_window(
    *,
    service_id: str,
    channel_name: str,
    country: str,
    thresholds: Thresholds | None = None,
    window: Window | None = None,
    auth: CascadaAuth | None = None,
    fetcher: Fetcher | None = None,
    refresh: bool = False,
) -> ViewershipWindow:
    """One channel's per-minute viewing time over the rebuffering window and the week before."""
    limits = thresholds or get_thresholds()
    span = window or client.window_for(limits)
    if not refresh:
        held = await read(service_id, REALTIME, span, limits)
        if held is not None:
            return held
    series = await client.fetch_series(
        channel_name=channel_name,
        channel_id=service_id,
        auth=auth or await resolve_auth(),
        thresholds=limits,
        window=span,
        fetcher=fetcher,
        metric=VIEWERSHIP,
    )
    entry = from_series(
        service_id=service_id,
        channel_name=channel_name,
        country=country,
        series=series,
        window=span,
    )
    await write(entry)
    return entry


# -- historical --------------------------------------------------------------


def weeks(now: dt.datetime | None = None) -> tuple[historical.DayWindow, historical.DayWindow]:
    """This week (the seven most recent complete UTC days) and the seven days before it."""
    current = historical.window_for(now)
    previous = historical.DayWindow(
        first=current.first - dt.timedelta(days=historical.DAYS),
        last=current.first - dt.timedelta(days=1),
    )
    return current, previous


def _points(days: dict[dt.date, float | None], window: historical.DayWindow) -> list[Point]:
    return [Point(at=historical._midnight(day), value=days.get(day)) for day in window.days]


def from_days(
    series: historical.DaySeries,
    channel: historical.HistoricalChannel,
    current: historical.DayWindow,
    previous: historical.DayWindow,
) -> ViewershipWindow:
    """A fourteen-day historical answer split into this week and last week."""
    return ViewershipWindow(
        service_id=channel.service_id,
        channel_name=channel.catalogue_name,
        country=channel.country,
        source=HISTORICAL,
        window=current.as_window(),
        unit=HISTORICAL_UNIT,
        origin=_points(series.days, current),
        comparison=_points(series.days, previous),
        fetched_at=dt.datetime.now(dt.UTC),
        details={
            "provider_name": channel.provider_name,
            "cascada_channel_name": channel.cascada_name,
            "current_days": current.as_dict(),
            "previous_days": previous.as_dict(),
        },
    )


def _span(current: historical.DayWindow, previous: historical.DayWindow) -> historical.DayWindow:
    return historical.DayWindow(first=previous.first, last=current.last)


async def historical_windows(
    channels: list[historical.HistoricalChannel],
    auth: CascadaAuth,
    fetcher: Fetcher,
    now: dt.datetime | None = None,
) -> tuple[dict[str, ViewershipWindow], dict[str, str]]:
    """Every channel's daily viewing time for both weeks, in batches of POSTs."""
    current, previous = weeks(now)
    span = _span(current, previous)
    size = max(1, get_thresholds().cascada_historical_batch_size)
    windows: dict[str, ViewershipWindow] = {}
    failures: dict[str, str] = {}
    for start in range(0, len(channels), size):
        chunk = channels[start : start + size]
        results, failed = await historical.fetch_days(
            chunk, span, auth, fetcher, metric=HISTORICAL_METRIC
        )
        failures.update(failed)
        for channel in chunk:
            series = results.get(channel.service_id)
            if series is not None:
                windows[channel.service_id] = from_days(series, channel, current, previous)
    for entry in windows.values():
        await write(entry)
    return windows, failures


async def historical_window(
    *,
    service_id: str,
    channel_name: str,
    country: str,
    thresholds: Thresholds | None = None,
    auth: CascadaAuth | None = None,
    refresh: bool = False,
) -> ViewershipWindow:
    """One channel's daily viewing time for this week and last week."""
    limits = thresholds or get_thresholds()
    current, _ = weeks()
    if not refresh:
        held = await read(service_id, HISTORICAL, current.as_window(), limits)
        if held is not None:
            return held
    provider = auth or await resolve_auth()
    channel, _resolution = await historical.resolve_channel(
        service_id=service_id, channel_name=channel_name, country=country, auth=provider
    )
    settings = get_settings()
    fetcher = Fetcher(
        timeout_s=settings.cascada_timeout_s,
        per_host_connections=settings.rba_per_host_connections,
    )
    try:
        windows, failures = await historical_windows([channel], provider, fetcher)
    finally:
        await fetcher.aclose()
    if service_id not in windows:
        raise client.CascadaError(
            failures.get(service_id) or "CASCADA returned no historical viewing time."
        )
    return windows[service_id]
