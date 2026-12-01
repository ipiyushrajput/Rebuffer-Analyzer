"""The Samsung TV Plus live channel catalogue.

One host serves every country and both environments; which data set it reads is decided by
the `dbconnect` parameter, which depends on the country's group and the environment. That
mapping, the country list and the URL it produces live here and nowhere else, so adding a
country or moving an environment is one edit in one file.

The catalogue is reached from the analyzer host, never from the browser: the URL is built
server-side and the request goes out through the shared fetcher, which already disables TLS
verification and suppresses the warning that would otherwise be logged per call.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from app.net.fetcher import strip_component_suffix

CATALOGUE_URL = "https://tvp-prd-us.samsungdataplus.net/api/live"
PLATFORM = "FREESIA_PLATFORM_2023_0.3"
PAGE_SIZE = 100

ENVIRONMENTS = ("PRD", "STG")


# The catalogue sources (`app/tvplus/sources.py`). Each country names the ones that serve it.
DATAPLUS = "dataplus"
OSB = "osb"
BOTH = (OSB, DATAPLUS)


@dataclass(frozen=True, slots=True)
class Country:
    """One selectable country, the data set its channels come from, and who serves it.

    `group` is Dataplus's split and OSB's region at once: group A countries are read from
    OSB's US endpoint, group B from its EU endpoint.
    """

    code: str
    name: str
    group: str
    sources: tuple[str, ...] = BOTH

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "group": self.group,
            "sources": list(self.sources),
        }


# Group A and Group B read different data sets, so each has its own dbconnect pair.
GROUP_DBCONNECT: dict[str, dict[str, int]] = {
    "A": {"PRD": 1, "STG": 3},
    "B": {"PRD": 0, "STG": 2},
}

COUNTRIES: tuple[Country, ...] = (
    Country("AR", "Argentina", "A", (OSB,)),
    Country("AU", "Australia", "A"),
    Country("BR", "Brazil", "A"),
    Country("CA", "Canada", "A"),
    Country("CL", "Chile", "A", (OSB,)),
    Country("CO", "Colombia", "A", (OSB,)),
    Country("IN", "India", "A"),
    Country("KR", "South Korea", "A"),
    Country("MX", "Mexico", "A"),
    Country("NZ", "New Zealand", "A"),
    Country("PE", "Peru", "A", (OSB,)),
    Country("PH", "Philippines", "A"),
    Country("SG", "Singapore", "A"),
    Country("TH", "Thailand", "A"),
    Country("US", "United States", "A"),
    Country("AE", "United Arab Emirates", "B"),
    Country("AT", "Austria", "B"),
    Country("BE", "Belgium", "B"),
    Country("CH", "Switzerland", "B"),
    Country("DE", "Germany", "B"),
    Country("DK", "Denmark", "B"),
    Country("EG", "Egypt", "B"),
    Country("ES", "Spain", "B"),
    Country("FI", "Finland", "B"),
    Country("FR", "France", "B"),
    Country("GB", "United Kingdom", "B"),
    Country("IE", "Ireland", "B"),
    Country("IT", "Italy", "B"),
    Country("LU", "Luxembourg", "B"),
    Country("NL", "Netherlands", "B"),
    Country("NO", "Norway", "B"),
    Country("PT", "Portugal", "B"),
    Country("SA", "Saudi Arabia", "B"),
    Country("SE", "Sweden", "B"),
)

BY_CODE: dict[str, Country] = {c.code: c for c in COUNTRIES}


class CatalogueError(Exception):
    """A request the operator can act on: a bad selection, or an origin that did not serve."""


def country(code: str) -> Country:
    found = BY_CODE.get(code.strip().upper())
    if found is None:
        raise CatalogueError(
            f"{code!r} is not a supported country. Supported: {', '.join(sorted(BY_CODE))}."
        )
    return found


def served_by(code: str, source: str) -> Country:
    """The country, refused when the chosen catalogue source does not serve it."""
    found = country(code)
    if source not in found.sources:
        label = "Dataplus" if source == DATAPLUS else "OSB"
        raise CatalogueError(
            f"{found.name} ({found.code}) is not served by the {label} catalogue. "
            "Choose another source in Settings."
        )
    return found


def dbconnect(code: str, environment: str) -> int:
    """The data set the catalogue reads for this country in this environment."""
    env = environment.strip().upper()
    if env not in ENVIRONMENTS:
        raise CatalogueError(f"{environment!r} is not an environment. Use PRD or STG.")
    return GROUP_DBCONNECT[served_by(code, DATAPLUS).group][env]


def today_stamp(now: dt.datetime | None = None) -> str:
    """The catalogue's `today`, as YYYYMMDD, taken when the operator searches."""
    return (now or dt.datetime.now(dt.UTC)).strftime("%Y%m%d")


def build_url(
    *,
    code: str,
    environment: str,
    page: int = 1,
    page_size: int = PAGE_SIZE,
    today: str | None = None,
) -> str:
    """The catalogue URL for one page of one country in one environment."""
    if page < 1:
        raise CatalogueError(f"Page {page} is below the first page.")
    query = urlencode(
        {
            "dbconnect": dbconnect(code, environment),
            "country": country(code).code,
            "countryCnt": 1,
            "platform": PLATFORM,
            "today": today or today_stamp(),
            "page": page,
            "pageSize": page_size,
        }
    )
    return f"{CATALOGUE_URL}?{query}"


# -- response parsing --------------------------------------------------------

# The catalogue serves each channel as a positional array and describes the columns in a
# `metaData` block. The block is authoritative and is used when present; these positions are
# the fallback for a response that omits it.
IDX_NUMBER, IDX_SERVICE_ID, IDX_COUNTRY, IDX_NAME, IDX_URL = 0, 1, 2, 3, 4
MIN_FIELDS = 5

# The column the catalogue publishes for each field the tab shows.
COLUMNS: dict[str, str] = {
    "number": "CHN_NUM",
    "service_id": "SVC_ID",
    "country": "COUNTRY",
    "name": "SVC_NAME",
    "playback_url": "CNTN_URI",
}
DEFAULT_INDEX: dict[str, int] = {
    "number": IDX_NUMBER,
    "service_id": IDX_SERVICE_ID,
    "country": IDX_COUNTRY,
    "name": IDX_NAME,
    "playback_url": IDX_URL,
}

TOTAL_KEYS = ("total", "totalCount", "totalCnt", "count", "totalRows", "totalElements")
PAGES_KEYS = ("totalPage", "totalPages", "pageCount", "lastPage")


@dataclass(slots=True)
class Channel:
    """One catalogue row, with the playback URL the analyzer can use as-is.

    `playback_url` is empty for a channel the catalogue lists with no CNTN_URI. Such a
    channel is still shown — it exists, and an operator looking for it has to find it — but
    there is nothing to analyse, which the tab says rather than offering an action that
    cannot run.
    """

    number: str
    service_id: str
    country: str
    name: str
    playback_url: str
    extra: list[str]
    # Whether the source says the channel is protected; None when the source does not say
    # (Dataplus). The system is e.g. `widevine`.
    drm: bool | None = None
    drm_system: str = ""

    @property
    def analysable(self) -> bool:
        return bool(self.playback_url)

    def as_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "service_id": self.service_id,
            "country": self.country,
            "name": self.name,
            "playback_url": self.playback_url,
            "analysable": self.analysable,
            "extra": self.extra,
            "drm": self.drm,
            "drm_system": self.drm_system,
        }


def _looks_like_row(item: Any) -> bool:
    """A channel row is a positional array of scalars carrying a service id and a name.

    The playback URL is deliberately not part of the test: the catalogue lists channels with
    CNTN_URI null, and a row is no less a row for having no URL in it.
    """
    return (
        isinstance(item, list)
        and len(item) >= MIN_FIELDS
        and all(field is None or isinstance(field, str | int | float | bool) for field in item)
        and isinstance(item[IDX_SERVICE_ID], str)
        and isinstance(item[IDX_NAME], str)
    )


def column_index(payload: Any) -> dict[str, int] | None:
    """Field name to row position, read from the response's own column metadata.

    The catalogue describes its columns in `metaData`, so the tab does not have to trust the
    order they happen to arrive in. A block that does not name every column the tab shows is
    not used at all, rather than used for half the fields.
    """
    if not isinstance(payload, dict):
        return None
    for value in payload.values():
        if not isinstance(value, list) or not value:
            continue
        names = [
            item.get("name") or item.get("dbColumnName") for item in value if isinstance(item, dict)
        ]
        if len(names) != len(value):
            continue
        positions = {str(name).upper(): index for index, name in enumerate(names) if name}
        mapped = {
            field: positions[column] for field, column in COLUMNS.items() if column in positions
        }
        if len(mapped) == len(COLUMNS):
            return mapped
    return None


@dataclass(slots=True)
class Table:
    """The channel rows of one response, and where each field sits in them."""

    rows: list[list[Any]]
    index: dict[str, int]


def find_rows(payload: Any) -> list[list[Any]]:
    """Locate the channel rows, whether they sit at the top level or under a key.

    The rows are found by their shape rather than by a key name, so a response that renames
    its envelope still reads. A payload carrying no row of that shape raises, and the caller
    reports what arrived.
    """
    if isinstance(payload, list):
        rows = [item for item in payload if _looks_like_row(item)]
        if rows or not payload:
            return rows
    if isinstance(payload, dict):
        for value in payload.values():
            if isinstance(value, list):
                rows = [item for item in value if _looks_like_row(item)]
                if rows:
                    return rows
            elif isinstance(value, dict):
                # A branch that holds no rows is not an unreadable response; the next key
                # may still carry them.
                try:
                    nested = find_rows(value)
                except CatalogueError:
                    continue
                if nested:
                    return nested
        # An empty list under any key is an empty page, not an unreadable one.
        if any(isinstance(v, list) for v in payload.values()):
            return []
    raise CatalogueError(
        "The catalogue response carries no channel rows. A row is an array carrying a "
        f"service id and a channel name; the response was {type(payload).__name__}."
    )


def find_table(payload: Any) -> Table:
    """The rows of a response together with the column positions to read them by."""
    return Table(rows=find_rows(payload), index=column_index(payload) or dict(DEFAULT_INDEX))


def _first_int(payload: Any, keys: tuple[str, ...]) -> int | None:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = payload.get(key)
        if isinstance(value, int) and value >= 0:
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    for value in payload.values():
        if isinstance(value, dict):
            found = _first_int(value, keys)
            if found is not None:
                return found
    return None


def parse_row(row: list[Any], index: dict[str, int] | None = None) -> Channel:
    """One positional array as a channel, with the routing marker removed from the URL."""
    position = index or DEFAULT_INDEX

    def text(field: str) -> str:
        at = position.get(field, DEFAULT_INDEX[field])
        value = row[at] if 0 <= at < len(row) else None
        # A column the catalogue leaves null is an absent value, not the word "None".
        return "" if value is None else str(value).strip()

    shown = set(position.values())
    return Channel(
        number=text("number"),
        service_id=text("service_id"),
        country=text("country"),
        name=text("name"),
        # Every consumer — the table, the copy button, Realtime and Aging — gets the clean URL.
        playback_url=strip_component_suffix(text("playback_url")),
        extra=["" if row[i] is None else str(row[i]) for i in range(len(row)) if i not in shown],
    )


def dedupe(channels: list[Channel]) -> tuple[list[Channel], int]:
    """Drop rows the catalogue lists more than once, keeping the first of each.

    A page can carry the same channel twice — same service id, same channel number, same
    name. Two identical rows are one channel however many times it is published, and
    carrying both makes every consumer handle a channel that is its own duplicate: the
    table renders two rows under one identity, and a country scan measures it twice.

    Identity is the service id and the channel number together, which is what names a
    channel in the listing. A row the catalogue publishes twice with different numbers is
    two listings of one service and both are kept.
    """
    seen: set[tuple[str, str]] = set()
    kept: list[Channel] = []
    for channel in channels:
        identity = (channel.service_id, channel.number)
        if identity in seen:
            continue
        seen.add(identity)
        kept.append(channel)
    return kept, len(channels) - len(kept)


@dataclass(slots=True)
class Page:
    """One page of the catalogue, and what is known about the pages around it."""

    channels: list[Channel]
    page: int
    page_size: int
    total: int | None
    total_pages: int | None
    has_next: bool
    url: str
    today: str
    # How many rows this page published twice. Reported rather than dropped quietly, so a
    # count that does not match the origin's total has a stated reason.
    duplicates_removed: int = 0

    @property
    def has_previous(self) -> bool:
        return self.page > 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "channels": [c.as_dict() for c in self.channels],
            "page": self.page,
            "page_size": self.page_size,
            "total": self.total,
            "total_pages": self.total_pages,
            "has_next": self.has_next,
            "has_previous": self.has_previous,
            "url": self.url,
            "today": self.today,
            "duplicates_removed": self.duplicates_removed,
        }


def parse_page(body: str, *, page: int, page_size: int, url: str, today: str) -> Page:
    """Turn one catalogue response into a page of channels."""
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise CatalogueError(
            f"The catalogue returned {len(body)} byte(s) that do not parse as JSON: {exc}."
        ) from exc

    table = find_table(payload)
    channels, duplicates = dedupe([parse_row(row, table.index) for row in table.rows])

    total = _first_int(payload, TOTAL_KEYS)
    total_pages = _first_int(payload, PAGES_KEYS)
    if total_pages is None and total is not None and page_size > 0:
        total_pages = max(1, -(-total // page_size))

    # Without a count from the origin, a short page is the last one. The rows the origin
    # served decide that, not the rows left after de-duplication: a full page that carried a
    # duplicate is still a full page, and the next one still exists.
    counted = page < total_pages if total_pages is not None else len(table.rows) >= page_size

    return Page(
        channels=channels,
        duplicates_removed=duplicates,
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
        has_next=counted and bool(channels),
        url=url,
        today=today,
    )
