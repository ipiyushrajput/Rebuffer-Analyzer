"""Which channel catalogue the analyzer reads, Dataplus or OSB, in one place.

The All channels tab, the CASCADA country scan and the automated batch (through the scan) all
read the catalogue through this module, so the choice made in Settings applies to every one of
them and no caller holds a second switch.

The choice is the `catalogue_source` preference, read from the settings table on every call
so a change made on one instance is in force on all of them; `RBA_CATALOGUE_SOURCE` is the
default before anyone has chosen.

Dataplus is read exactly as it always was: one request per page, PRD or STG. OSB answers a
country's whole list at once, so it is fetched once, kept for a few minutes, and sliced into
the same pages the tab already walks.

A search (service id or name) and the DRM filter apply to the whole list before it is paged,
so a match on the last page is found from the first. OSB filters its cached list. Dataplus
walks every page once for a search, keeps the walk for a few minutes, and pages the matches;
it reports no DRM, so the DRM filter is refused for it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from app.config import get_settings
from app.net.fetcher import Fetcher
from app.tvplus import catalogue as cat
from app.tvplus import osb

logger = logging.getLogger(__name__)

SOURCES = (cat.OSB, cat.DATAPLUS)
LABELS = {cat.OSB: "OSB", cat.DATAPLUS: "Dataplus"}
# The name an earlier build gave OSB; a stored preference or a .env value still saying it
# means OSB.
LEGACY = {"orb": cat.OSB}


def normalise(source: str) -> str:
    value = source.strip().lower()
    return LEGACY.get(value, value)


PREFERENCES_KEY = "preferences"
PREFERENCE = "catalogue_source"

DATAPLUS_TIMEOUT_S = 20.0
# Dataplus pages a country; this bounds a listing that never reports its last page.
DATAPLUS_MAX_PAGES = 100
# How long one OSB read serves later pages of the same country.
OSB_CACHE_S = 300.0


class CatalogueUnavailable(Exception):
    """The catalogue did not serve: it did not answer, refused, or answered something unreadable.

    Distinct from `CatalogueError`, which is a selection the operator can correct.
    """


def label(source: str) -> str:
    return LABELS.get(normalise(source), source)


def default_source() -> str:
    configured = normalise(get_settings().rba_catalogue_source)
    return configured if configured in SOURCES else cat.OSB


async def active_source() -> str:
    """The catalogue in force: the stored preference, else the configured default."""
    from app.db import session as db_session
    from app.db.models import SettingRow

    try:
        async with db_session.session_scope() as session:
            row = await session.get(SettingRow, PREFERENCES_KEY)
        stored = normalise(str((row.value or {}).get(PREFERENCE) or "")) if row is not None else ""
        if stored in SOURCES:
            return stored
    except Exception as exc:
        logger.warning("the catalogue source preference could not be read: %s", type(exc).__name__)
    return default_source()


def countries(source: str) -> list[cat.Country]:
    """The countries one source serves, in the table's order."""
    return [c for c in cat.COUNTRIES if source in c.sources]


def environments(source: str) -> list[str]:
    """Dataplus reads PRD or STG; OSB has one catalogue and no environment to choose."""
    return list(cat.ENVIRONMENTS) if source == cat.DATAPLUS else []


# -- OSB, read once and paged locally --------------------------------------------


@dataclass(slots=True)
class _Listing:
    channels: list[cat.Channel]
    skipped: int
    url: str
    at: float


_osb_cache: dict[str, _Listing] = {}


def clear_cache() -> None:
    _osb_cache.clear()
    _dataplus_walks.clear()


async def _osb_listing(code: str, *, fresh: bool) -> _Listing:
    country = cat.served_by(code, cat.OSB)
    cached = _osb_cache.get(country.code)
    if not fresh and cached is not None and time.monotonic() - cached.at < OSB_CACHE_S:
        return cached
    try:
        found, skipped, url = await osb.fetch_channels(country.code)
    except osb.OsbError as exc:
        raise CatalogueUnavailable(str(exc)) from exc
    channels, duplicates = cat.dedupe(found)
    listing = _Listing(
        channels=channels, skipped=skipped + duplicates, url=url, at=time.monotonic()
    )
    _osb_cache[country.code] = listing
    return listing


# -- what the callers use ------------------------------------------------------------


DRM_FILTERS = ("all", "yes", "no")


def matches(channel: cat.Channel, query: str, drm: str) -> bool:
    """Whether a channel answers a search (service id or name, any case) and the DRM filter."""
    needle = query.strip().lower()
    if needle and needle not in channel.service_id.lower() and needle not in channel.name.lower():
        return False
    if drm == "yes":
        return channel.drm is True
    if drm == "no":
        return channel.drm is False
    return True


def _paged(
    channels: list[cat.Channel], *, page: int, url: str, today: str, skipped: int
) -> cat.Page:
    size = cat.PAGE_SIZE
    total = len(channels)
    total_pages = max(1, -(-total // size))
    return cat.Page(
        channels=channels[(page - 1) * size : page * size],
        page=page,
        page_size=size,
        total=total,
        total_pages=total_pages,
        has_next=page < total_pages,
        url=url,
        today=today,
        duplicates_removed=skipped,
    )


# A Dataplus search walks every page; the walk serves the pages of its matches for a while.
_dataplus_walks: dict[tuple[str, str, str], _Listing] = {}


async def _dataplus_walk(code: str, environment: str, today: str, *, fresh: bool) -> _Listing:
    key = (code.upper(), environment.upper(), today)
    cached = _dataplus_walks.get(key)
    if not fresh and cached is not None and time.monotonic() - cached.at < OSB_CACHE_S:
        return cached
    channels: list[cat.Channel] = []
    url = ""
    duplicates = 0
    for number in range(1, DATAPLUS_MAX_PAGES + 1):
        parsed = await _dataplus_page(code, environment=environment, page=number, today=today)
        url = url or parsed.url
        duplicates += parsed.duplicates_removed
        channels.extend(parsed.channels)
        if not parsed.has_next:
            break
    walk = _Listing(channels=channels, skipped=duplicates, url=url, at=time.monotonic())
    _dataplus_walks[key] = walk
    return walk


async def channel_page(
    code: str,
    *,
    environment: str,
    page: int,
    today: str,
    source: str,
    query: str = "",
    drm: str = "all",
    refresh: bool = False,
) -> cat.Page:
    """One page of a country's channels from the chosen source, searched and filtered first.

    `refresh` reads the source afresh (the Search button); paging, a search and the DRM filter
    reuse the last read, so the pages of one search are slices of the same list.
    """
    if page < 1:
        raise cat.CatalogueError(f"Page {page} is below the first page.")
    if drm not in DRM_FILTERS:
        raise cat.CatalogueError(f"drm is one of {', '.join(DRM_FILTERS)}, not {drm!r}.")
    if source == cat.OSB:
        listing = await _osb_listing(code, fresh=refresh)
        chosen = [c for c in listing.channels if matches(c, query, drm)]
        return _paged(
            chosen, page=page, url=listing.url, today=today, skipped=listing.skipped
        )

    if drm != "all":
        raise cat.CatalogueError(
            "The Dataplus catalogue does not report DRM; the DRM filter needs OSB."
        )
    if query.strip():
        walk = await _dataplus_walk(code, environment, today, fresh=refresh and page == 1)
        chosen = [c for c in walk.channels if matches(c, query, drm)]
        return _paged(chosen, page=page, url=walk.url, today=today, skipped=walk.skipped)
    return await _dataplus_page(code, environment=environment, page=page, today=today)


async def _dataplus_page(code: str, *, environment: str, page: int, today: str) -> cat.Page:

    url = cat.build_url(code=code, environment=environment, page=page, today=today)
    settings = get_settings()
    fetcher = Fetcher(
        timeout_s=DATAPLUS_TIMEOUT_S, per_host_connections=settings.rba_per_host_connections
    )
    try:
        result = await fetcher.fetch(url)
    finally:
        await fetcher.aclose()
    if result.error is not None:
        raise CatalogueUnavailable(f"The Dataplus catalogue did not answer: {result.error}.")
    if not result.ok:
        body = result.text.strip().replace("\n", " ")[:200]
        raise CatalogueUnavailable(
            f"The Dataplus catalogue answered HTTP {result.status} for {code.upper()} "
            f"{environment.upper()} page {page}." + (f" It said: {body}" if body else "")
        )
    try:
        return cat.parse_page(result.text, page=page, page_size=cat.PAGE_SIZE, url=url, today=today)
    except cat.CatalogueError as exc:
        raise CatalogueUnavailable(str(exc)) from exc


async def country_channels(
    code: str, *, source: str, environment: str = "PRD"
) -> list[cat.Channel]:
    """Every channel the chosen source lists for one country, across every page."""
    if source == cat.OSB:
        return list((await _osb_listing(code, fresh=True)).channels)

    stamp = cat.today_stamp()
    channels: list[cat.Channel] = []
    for page in range(1, DATAPLUS_MAX_PAGES + 1):
        parsed = await channel_page(
            code, environment=environment, page=page, today=stamp, source=source
        )
        channels.extend(parsed.channels)
        if not parsed.has_next:
            break
    return channels
