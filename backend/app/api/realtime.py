"""Realtime sessions.

A session starts an analysis immediately and streams every measurement over
`/ws/realtime/{id}`. A report can be generated at any moment from the data collected so
far, without stopping the session.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app import preview as preview_module
from app.api.drm import PROBE_TIMEOUT_S, player_config, read_protection
from app.api.schemas import RealtimeSessionIn
from app.drm import settings as drm_settings
from app.drm.detect import DrmInfo
from app.jobs.manager import job_manager

router = APIRouter(prefix="/realtime", tags=["realtime"])


@router.post("/sessions", status_code=201)
async def create_session(payload: RealtimeSessionIn) -> dict[str, Any]:
    options = payload.options.to_session_options(
        duration_s=payload.max_duration_minutes * 60, default_record=False
    )
    handle = await job_manager.submit(
        job_type="realtime",
        playback_url=payload.playback_url,
        origin_url=payload.origin_url,
        cdn_url=payload.cdn_url,
        ssai_url=payload.ssai_url,
        channel_name=payload.channel_name,
        options=options,
    )
    # Where the preview loads from: straight from the CDN wherever a browser may, so its bytes
    # do not cross the shared load balancer, and through the proxy only for the hosts that
    # refuse a browser. Worked out alongside the DRM probe, not after it.
    preview, protection = await asyncio.gather(
        preview_module.plan(payload.playback_url, handle.id), _protection(payload.playback_url)
    )
    return {
        **handle.summary(),
        "ws_url": f"/ws/realtime/{handle.id}",
        "player_url": preview.player_url,
        "preview": preview.as_dict(),
        # What the player needs to play this particular channel, worked out here rather than
        # asked of the analyst: a protected channel and a clear one are started the same way,
        # and the page configures itself from this.
        "player_drm": player_config(protection, await drm_settings.load()),
    }


async def _protection(url: str) -> DrmInfo:
    """What the playback URL is protected with, bounded so a session start cannot wait on it.

    The answer only configures the player. A URL that does not answer inside the budget comes
    back as unknown, the player is left as it is for a clear channel, and the page can ask
    `GET /api/drm/probe` for a full answer without holding up the run.
    """
    try:
        return await asyncio.wait_for(read_protection(url), timeout=PROBE_TIMEOUT_S * 2)
    except TimeoutError:
        return DrmInfo(reason="The playback URL did not answer inside the probe budget.")


@router.get("/sessions")
async def list_sessions() -> dict[str, Any]:
    return {"sessions": [h.summary() for h in job_manager.list_jobs(job_type="realtime")]}


@router.get("/sessions/{session_id}")
async def read_session(session_id: str) -> dict[str, Any]:
    handle = job_manager.get(session_id)
    if handle is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return handle.summary()


@router.delete("/sessions/{session_id}")
async def stop_session(session_id: str) -> dict[str, Any]:
    handle = await job_manager.cancel(session_id)
    if handle is None:
        # Run by another instance: `cancel` wrote a stop request its owner reads.
        from app.db import session as db_session
        from app.db.models import Job as JobRow

        async with db_session.session_scope() as db:
            row = await db.get(JobRow, session_id)
        if row is not None and row.stop_requested:
            return {"id": session_id, "status": "CANCELLING", "stop_requested": True}
        raise HTTPException(status_code=404, detail="Session not found")
    return handle.summary()


@router.get("/sessions/{session_id}/result")
async def read_result(session_id: str) -> dict[str, Any]:
    """The full result. Available while the session runs, from what has been collected."""
    handle = job_manager.get(session_id)
    if handle is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if handle.result is not None:
        return handle.result.as_dict()
    if handle.session is None:
        raise HTTPException(status_code=409, detail="The session has not started collecting yet")
    return _interim(handle)


def _interim(handle: Any) -> dict[str, Any]:
    """A snapshot of a running session, shaped like a finished result."""
    from app.analysis import attribution, correlate
    from app.analysis.verdict import build as build_verdict

    session = handle.session
    findings = session.collector.all()
    findings, diffs = attribution.attribute(findings, layers_analysed=set(session.layers.keys()))
    target_duration = 6.0
    for context in session.layers.values():
        for value in context.target_duration_by_variant.values():
            if value:
                target_duration = value
                break
    chains = correlate.correlate(
        session.stalls, findings, target_duration=target_duration, thresholds=session.thresholds
    )
    playlists = sum(c.playlist_count for c in session.layers.values())
    segments = sum(c.segment_count for c in session.layers.values())
    verdict = build_verdict(
        findings=findings,
        chains=chains,
        incidents=session.incidents.incidents,
        thresholds=session.thresholds,
        window_seconds=session.elapsed_s,
        playlists_checked=playlists,
        segments_checked=segments,
    )
    return {
        "interim": True,
        "verdict": verdict.as_dict(),
        "findings": [f.as_dict() for f in findings],
        "incidents": [i.as_dict() for i in session.incidents.incidents],
        "chains": [c.as_dict() for c in chains],
        "layer_diffs": [d.as_dict() for d in diffs],
        "vpb": {
            variant: buffer.result.as_dict()
            for context in session.layers.values()
            for variant, buffer in context.buffers.items()
        },
        "started_at": session.started_at.isoformat(),
        "thresholds": session.thresholds.model_dump(mode="json"),
        "options": session.options.public(),
        "ladder": session._ladder_table(),
        "redirect_chains": session.redirect_chains,
        "event_log": session.event_log[-500:],
        "owner_summary": attribution.owner_summary(findings),
    }


@router.get("/sessions/{session_id}/manifests")
async def read_manifests(
    session_id: str, variant: str | None = Query(default=None)
) -> dict[str, Any]:
    """The latest raw playlist text per rendition, for the manifest viewers."""
    handle = job_manager.get(session_id)
    if handle is None or handle.session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    manifests: list[dict[str, Any]] = []
    # The latest same-round MSN / DSN agreement per layer, for the out-of-sync badge.
    sync = [
        context.ladder_sync
        for context in handle.session.layers.values()
        if context.ladder_sync is not None
    ]
    for context in handle.session.layers.values():
        if context.master is not None:
            manifests.append(
                {
                    "layer": context.layer.value,
                    "variant": "master",
                    "url": context.master.final_url,
                    "raw": context.master.raw,
                    "at": handle.session.started_at.isoformat(),
                }
            )
        for name, target in context.targets.items():
            if variant and name != variant:
                continue
            latest = target.latest
            if latest is None or not latest.raw:
                continue
            manifests.append(
                {
                    "layer": context.layer.value,
                    "variant": name,
                    "kind": target.kind,
                    "url": latest.result.final_url,
                    "raw": latest.raw,
                    "at": latest.at.isoformat(),
                }
            )
    return {"manifests": manifests, "sync": sync}


@router.get("/sessions/{session_id}/snapshots")
async def read_snapshots(
    session_id: str,
    variant: str = Query(...),
    at: str | None = Query(default=None, description="ISO-8601 moment to travel to"),
) -> dict[str, Any]:
    """The playlist exactly as it was fetched at a moment, with a diff against the one before."""
    import datetime as dt
    import difflib

    moment: dt.datetime | None = None
    if at:
        try:
            moment = dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="at must be ISO-8601") from exc
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.UTC)

    handle = job_manager.get(session_id)
    if handle is None or handle.session is None:
        # The run is over or the process restarted: the poll log still has every poll.
        return await _logged_snapshot(session_id, variant, moment)

    target = None
    for context in handle.session.layers.values():
        if variant in context.targets:
            target = context.targets[variant]
            break
    if target is None:
        raise HTTPException(status_code=404, detail=f"No rendition named {variant}")

    history = [s for s in target.history if s.raw]
    if not history:
        raise HTTPException(status_code=404, detail="No snapshot has been captured yet")
    if moment is not None and moment < history[0].at - dt.timedelta(seconds=1):
        # Older than the poller's in-memory window, which holds the last few hundred polls.
        return await _logged_snapshot(session_id, variant, moment)

    index = len(history) - 1
    if moment is not None:
        index = min(
            range(len(history)), key=lambda i: abs((history[i].at - moment).total_seconds())
        )

    chosen = history[index]
    previous = history[index - 1] if index > 0 else None
    diff = (
        list(
            difflib.unified_diff(
                previous.raw.splitlines(),
                chosen.raw.splitlines(),
                fromfile=f"{variant} @ {previous.at.isoformat()}",
                tofile=f"{variant} @ {chosen.at.isoformat()}",
                lineterm="",
            )
        )
        if previous
        else []
    )
    return {
        "variant": variant,
        "at": chosen.at.isoformat(),
        "url": chosen.result.final_url,
        "raw": chosen.raw,
        "summary": chosen.summary(),
        "diff": diff,
        "available": [s.at.isoformat() for s in history],
    }


async def _logged_snapshot(job_id: str, variant: str, moment: Any) -> dict[str, Any]:
    """The same answer as `read_snapshots`, from the poll log rather than memory."""
    import difflib

    from app.reports import network_log

    poll = await network_log.poll_with_context(job_id, variant=variant, at=moment)
    if poll is None:
        raise HTTPException(status_code=404, detail=f"No poll of {variant} is recorded")
    previous = poll.get("previous")
    diff = (
        list(
            difflib.unified_diff(
                (previous.get("raw") or "").splitlines(),
                (poll.get("raw") or "").splitlines(),
                fromfile=f"{variant} @ {previous['at']}",
                tofile=f"{variant} @ {poll['at']}",
                lineterm="",
            )
        )
        if previous
        else []
    )
    return {
        "variant": variant,
        "at": poll["at"],
        "url": poll.get("final_url") or poll["url"],
        "raw": poll.get("raw") or "",
        "summary": {
            "seq": poll["seq"],
            "at": poll["at"],
            "variant": variant,
            "url": poll["url"],
            "status": poll["status"],
            "msn": poll["msn"],
            "last_msn": poll["last_msn"],
            "ttfb_ms": poll["ttfb_ms"],
            "total_ms": poll["total_ms"],
            "bytes": poll["bytes"],
            "error": poll["error"],
        },
        "diff": diff,
        "available": [],
        "source": "poll_log",
    }
