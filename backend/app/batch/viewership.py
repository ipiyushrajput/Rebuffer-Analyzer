"""Viewership for the channels a batch selected: did the audience move with the rebuffering?

For every channel above the rebuffering threshold, the batch measures its average viewing time
this week and last week, with the same CASCADA source the selection used, and states how it
moved (`viewership.change`: "Constant" within `viewership_constant_band_pct`, otherwise
"Dropped" or "Increased" with the amount and the percentage).

A comparison against last week is only fair when last week was healthy, so it also states
whether last week's average rebuffering ratio was itself above the threshold:

* **realtime**: the rebuffering call already returned last week (`compare_with=1WEEK`), so it
  is the selection's own `previous_week_average_pct`. No extra call.
* **historical**: the selection measured only this week, so one more POST per batch of
  channels asks for the seven days before it.

Every figure lands on the batch item as `viewership` and reaches the report's columns. A
channel CASCADA could not measure carries the reason; nothing here fails the batch.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.batch import store
from app.cascada import historical, providers, viewership
from app.cascada.auth import CascadaAuth, CascadaAuthError, resolve_auth
from app.cascada.client import CascadaError
from app.cascada.series import is_above
from app.cascada.store import ChannelWindow
from app.config import Thresholds, get_settings, get_thresholds
from app.net.fetcher import Fetcher

logger = logging.getLogger(__name__)

REALTIME = "realtime"
HISTORICAL = "historical"


def high_rr_last_week(previous_pct: float | None, thresholds: Thresholds) -> bool | None:
    """Whether last week's average was above the threshold; None when it was not measured."""
    if previous_pct is None:
        return None
    return is_above(previous_pct, thresholds)


def record(
    *,
    source: str,
    window: viewership.ViewershipWindow | None,
    previous_pct: float | None,
    thresholds: Thresholds,
    error: str = "",
) -> dict[str, Any]:
    """What one batch item stores for the report."""
    moved = window.change(thresholds) if window is not None else viewership.Change("", None, None)
    return {
        "source": source,
        "unit": window.unit if window is not None else "",
        "granularity": window.granularity if window is not None else "",
        "current": window.average if window is not None else None,
        "previous": window.previous_average if window is not None else None,
        "change": moved.as_dict(),
        "previous_average_pct": previous_pct,
        "high_rr_last_week": high_rr_last_week(previous_pct, thresholds),
        "error": error,
    }


async def _realtime(
    items: list[dict[str, Any]],
    above: dict[str, ChannelWindow],
    auth: CascadaAuth,
    thresholds: Thresholds,
) -> dict[str, dict[str, Any]]:
    settings = get_settings()
    fetcher = Fetcher(
        timeout_s=settings.cascada_timeout_s,
        per_host_connections=settings.rba_per_host_connections,
    )
    gate = asyncio.Semaphore(max(1, thresholds.cascada_scan_concurrency))
    out: dict[str, dict[str, Any]] = {}

    async def one(item: dict[str, Any]) -> None:
        service_id = item["service_id"]
        entry = above.get(service_id)
        previous_pct = entry.stats.previous_week_average_pct if entry is not None else None
        async with gate:
            try:
                window = await viewership.realtime_window(
                    service_id=service_id,
                    channel_name=item["channel_name"],
                    country=item.get("country") or "",
                    thresholds=thresholds,
                    window=entry.window if entry is not None else None,
                    auth=auth,
                    fetcher=fetcher,
                )
                out[service_id] = record(
                    source=REALTIME, window=window, previous_pct=previous_pct, thresholds=thresholds
                )
            except CascadaAuthError:
                raise
            except CascadaError as exc:
                out[service_id] = record(
                    source=REALTIME,
                    window=None,
                    previous_pct=previous_pct,
                    thresholds=thresholds,
                    error=str(exc),
                )

    try:
        await asyncio.gather(*(one(item) for item in items))
    finally:
        await fetcher.aclose()
    return out


def _average(days: dict[Any, float | None]) -> float | None:
    values = [v for v in days.values() if v is not None]
    return sum(values) / len(values) if values else None


async def _historical(
    items: list[dict[str, Any]], auth: CascadaAuth, thresholds: Thresholds
) -> dict[str, dict[str, Any]]:
    mapping = await providers.provider_map(auth)
    channels: list[historical.HistoricalChannel] = []
    out: dict[str, dict[str, Any]] = {}
    for item in items:
        resolution = mapping.resolve(item["service_id"])
        if resolution.chosen is None:
            out[item["service_id"]] = record(
                source=HISTORICAL,
                window=None,
                previous_pct=None,
                thresholds=thresholds,
                error="Provider not found in CASCADA's channel list.",
            )
            continue
        channels.append(
            historical.HistoricalChannel(
                service_id=item["service_id"],
                provider_name=resolution.chosen.provider_name,
                cascada_name=resolution.chosen.channel_name or item["channel_name"],
                catalogue_name=item["channel_name"],
                country=item.get("country") or "",
            )
        )
    if not channels:
        return out

    settings = get_settings()
    fetcher = Fetcher(
        timeout_s=settings.cascada_timeout_s,
        per_host_connections=settings.rba_per_host_connections,
    )
    _, previous_week = viewership.weeks()
    size = max(1, thresholds.cascada_historical_batch_size)
    try:
        watched, watch_failures = await viewership.historical_windows(channels, auth, fetcher)
        previous_rr: dict[str, float | None] = {}
        rr_failures: dict[str, str] = {}
        for start in range(0, len(channels), size):
            days, failed = await historical.fetch_days(
                channels[start : start + size], previous_week, auth, fetcher
            )
            rr_failures.update(failed)
            for service_id, series in days.items():
                # Too few days says nothing about last week, exactly as it does for this week.
                enough = series.days_with_data >= thresholds.cascada_historical_min_days
                previous_rr[service_id] = _average(series.days) if enough else None
    finally:
        await fetcher.aclose()

    for channel in channels:
        sid = channel.service_id
        error = watch_failures.get(sid, "") or (
            f"Last week's rebuffering was not measured: {rr_failures[sid]}"
            if sid in rr_failures
            else ""
        )
        out[sid] = record(
            source=HISTORICAL,
            window=watched.get(sid),
            previous_pct=previous_rr.get(sid),
            thresholds=thresholds,
            error=error,
        )
    return out


async def measure(
    batch_id: str,
    items: list[dict[str, Any]],
    source: str,
    above: dict[str, ChannelWindow],
) -> None:
    """Measure and store every selected channel's viewership. Never fails the batch."""
    if not items:
        return
    thresholds = get_thresholds()
    try:
        auth = await resolve_auth()
        results = (
            await _historical(items, auth, thresholds)
            if source == HISTORICAL
            else await _realtime(items, above, auth, thresholds)
        )
    except (CascadaAuthError, CascadaError) as exc:
        await store.log(batch_id, f"Viewership was not measured: {exc}", "WARN")
        return
    except Exception as exc:  # the report is still worth having without the audience
        logger.exception("viewership for batch %s failed", batch_id)
        await store.log(batch_id, f"Viewership was not measured: {type(exc).__name__}", "WARN")
        return

    for service_id, values in results.items():
        await store.update_item(batch_id, service_id, viewership=values)
    unmeasured = [sid for sid, values in results.items() if values["error"]]
    measured = len(results) - len(unmeasured)
    await store.log(
        batch_id,
        f"Viewership measured for {measured} of {len(items)} selected channel(s)"
        + (f"; not for {', '.join(unmeasured)}." if unmeasured else "."),
        "WARN" if unmeasured else "INFO",
    )
