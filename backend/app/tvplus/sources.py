"""Which channel catalogue the analyzer reads, Dataplus or ORB, in one place.

The All channels tab, the CASCADA country scan and the automated batch (through the scan) all
read the catalogue through this module, so the choice made in Settings applies to every one of
them and no caller holds a second switch.

The choice is the `catalogue_source` preference, read from the settings table on every call
so a change made on one instance is in force on all of them; `RBA_CATALOGUE_SOURCE` is the
default before anyone has chosen.

Dataplus is read exactly as it always was: one request per page, PRD or STG. ORB answers a
country's whole list at once, so it is fetched once, kept for a few minutes, and sliced into
the same pages the tab already walks.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from app.config import get_settings
from app.net.fetcher import Fetcher
from app.tvplus import catalogue as cat
from app.tvplus import orb

logger = logging.getLogger(__name__)

SOURCES = (cat.ORB, cat.DATAPLUS)
LABELS = {cat.ORB: "ORB", cat.DATAPLUS: "Dataplus"}
PREFERENCES_KEY = "preferences"
PREFERENCE = "catalogue_source"

DATAPLUS_TIMEOUT_S = 20.0
# Dataplus pages a country; this bounds a listing that never reports its last page.
DATAPLUS_MAX_PAGES = 100
# How long one ORB read serves later pages of the same country.
ORB_CACHE_S = 300.0


class CatalogueUnavailable(Exception):
    """The catalogue did not serve: it did not answer, refused, or answered something unreadable.

    Distinct from `CatalogueError`, which is a selection the operator can correct.
    """


def label(source: str) -> str:
    return LABELS.get(source, source)


def default_source() -> str:
    configured = get_settings().rba_catalogue_source.strip().lower()
    return configured if configured in SOURCES else cat.ORB


async def active_source() -> str:
    """The catalogue in force: the stored preference, else the configured default."""
    from app.db import session as db_session
    from app.db.models import SettingRow

    try:
        async with db_session.session_scope() as session:
            row = await session.get(SettingRow, PREFERENCES_KEY)
        stored = str((row.value or {}).get(PREFERENCE) or "").lower() if row is not None else ""
        if stored in SOURCES:
            return stored
    except Exception as exc:
        logger.warning("the catalogue source preference could not be read: %s", type(exc).__name__)
    return default_source()


def countries(source: str) -> list[cat.Country]:
    """The countries one source serves, in the table's order."""
    return [c for c in cat.COUNTRIES if source in c.sources]


def environments(source: str) -> list[str]:
    """Dataplus reads PRD or STG; ORB has one catalogue and no environment to choose."""
    return list(cat.ENVIRONMENTS) if source == cat.DATAPLUS else []


# -- ORB, read once and paged locally --------------------------------------------


@dataclass(slots=True)
class _Listing:
    channels: list[cat.Channel]
    skipped: int
    url: str
    at: float


_orb_cache: dict[str, _Listing] = {}


def clear_cache() -> None:
    _orb_cache.clear()


async def _orb_listing(code: str, *, fresh: bool) -> _Listing:
    country = cat.served_by(code, cat.ORB)
    cached = _orb_cache.get(country.code)
    if not fresh and cached is not None and time.monotonic() - cached.at < ORB_CACHE_S:
        return cached
    try:
        found, skipped, url = await orb.fetch_channels(country.code)
    except orb.OrbError as exc:
        raise CatalogueUnavailable(str(exc)) from exc
    channels, duplicates = cat.dedupe(found)
    listing = _Listing(
        channels=channels, skipped=skipped + duplicates, url=url, at=time.monotonic()
    )
    _orb_cache[country.code] = listing
    return listing


# -- what the callers use ------------------------------------------------------------


async def channel_page(
    code: str, *, environment: str, page: int, today: str, source: str
) -> cat.Page:
    """One page of a country's channels from the chosen source."""
    if page < 1:
        raise cat.CatalogueError(f"Page {page} is below the first page.")
    if source == cat.ORB:
        # The first page of a search reads ORB afresh; later pages reuse that read, so the
        # pages of one search are slices of the same list.
        listing = await _orb_listing(code, fresh=page == 1)
        size = cat.PAGE_SIZE
        total = len(listing.channels)
        total_pages = max(1, -(-total // size))
        return cat.Page(
            channels=listing.channels[(page - 1) * size : page * size],
            page=page,
            page_size=size,
            total=total,
            total_pages=total_pages,
            has_next=page < total_pages,
            url=listing.url,
            today=today,
            duplicates_removed=listing.skipped,
        )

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
    if source == cat.ORB:
        return list((await _orb_listing(code, fresh=True)).channels)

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
