"""The Samsung TV Plus channel catalogue, served to the All channels tab.

The catalogue is fetched here rather than in the browser: the URL carries the environment
mapping and the date the operator searched, the origin sends no CORS headers, OSB needs a
token issued against a service key the page must never see, and the request needs the
analyzer's fetcher, which is the one place TLS verification is disabled. Which catalogue is
read, Dataplus or OSB, is the Settings choice applied in `app/tvplus/sources.py`.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.tvplus import catalogue as cat
from app.tvplus import sources

router = APIRouter(prefix="/catalogue", tags=["catalogue"])


@router.get("/countries")
async def list_countries() -> dict[str, Any]:
    """The countries the chosen catalogue serves, so the tab holds no copy of the mapping.

    `environments` is empty for OSB, which has one catalogue; the tab hides the picker then.
    """
    source = await sources.active_source()
    return {
        "source": source,
        "source_label": sources.label(source),
        "countries": [c.as_dict() for c in sources.countries(source)],
        "environments": sources.environments(source),
        "page_size": cat.PAGE_SIZE,
    }


@router.get("/channels")
async def list_channels(
    country: str = Query(..., min_length=2, max_length=2, description="Country code, e.g. AU"),
    env: str = Query("PRD", description="PRD or STG; ignored by OSB"),
    page: int = Query(1, ge=1),
    today: str | None = Query(
        None,
        pattern=r"^\d{8}$",
        description="YYYYMMDD. Sent back by a search so paging keeps that search's date.",
    ),
    q: str = Query("", max_length=200, description="Service id or channel name, any case"),
    drm: str = Query("all", pattern="^(all|yes|no)$", description="all, yes (DRM) or no"),
    refresh: bool = Query(False, description="Read the catalogue afresh (the Search button)"),
) -> dict[str, Any]:
    """One page of the live channel list for a country, from the chosen catalogue."""
    source = await sources.active_source()
    stamp = today or cat.today_stamp()
    try:
        cat.served_by(country, source)
        parsed = await sources.channel_page(
            country,
            environment=env,
            page=page,
            today=stamp,
            source=source,
            query=q,
            drm=drm,
            refresh=refresh,
        )
    except sources.CatalogueUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except cat.CatalogueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        **parsed.as_dict(),
        "country": cat.country(country).as_dict(),
        "environment": env.upper() if source == cat.DATAPLUS else "",
        "source": source,
        "source_label": sources.label(source),
        "query": q.strip(),
        "drm_filter": drm,
        # Dataplus rows say nothing about DRM; the tab hides the filter for it.
        "reports_drm": source == cat.OSB,
    }
