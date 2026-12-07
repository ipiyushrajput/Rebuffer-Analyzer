"""Reports API: generation, history, download and deletion."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.realtime import _interim
from app.hls.locate import locate
from app.jobs.manager import job_manager
from app.net.curl import curl_command
from app.reports import artifacts, network_log, service

router = APIRouter(tags=["reports"])


@router.post("/realtime/sessions/{session_id}/report")
async def realtime_report(
    session_id: str, format: Literal["html", "pdf"] = Query(default="html")
) -> dict[str, Any]:
    """Generate a report from what the session has collected so far, without stopping it."""
    handle = job_manager.get(session_id)
    if handle is None:
        raise HTTPException(status_code=404, detail="Session not found")

    result = handle.result
    if result is None:
        if handle.session is None:
            raise HTTPException(
                status_code=409, detail="The session has not started collecting yet"
            )
        result = _snapshot_result(handle)

    return await service.generate(handle, fmt=format, result=result)


def _snapshot_result(handle: Any) -> Any:
    """Build an AnalysisResult from a running session so a report can be produced mid-flight."""
    from app.analysis.engine import AnalysisResult
    from app.analysis.verdict import Verdict, VerdictStatus

    interim = _interim(handle)
    session = handle.session

    findings = session.collector.all()
    verdict_data = interim["verdict"]
    verdict = Verdict(
        status=VerdictStatus(verdict_data["status"]),
        headline=verdict_data["headline"],
        primary=None,
        contributing=[],
        risk_score=verdict_data["risk_score"],
        owner=verdict_data["owner"],
        owner_label=verdict_data["owner_label"],
        required_fix=verdict_data["required_fix"],
        measured_rebuffer_ratio=verdict_data["measured_rebuffer_ratio"],
        worst_variant=verdict_data["worst_variant"],
        incident_count=verdict_data["incident_count"],
        incident_seconds=verdict_data["incident_seconds"],
        counts=verdict_data["counts"],
        window_seconds=verdict_data["window_seconds"],
        playlists_checked=verdict_data["playlists_checked"],
        segments_checked=verdict_data["segments_checked"],
    )

    from app.analysis import attribution, correlate

    _, diffs = attribution.attribute(findings, layers_analysed=set(session.layers.keys()))
    chains = correlate.correlate(
        session.stalls, findings, target_duration=6.0, thresholds=session.thresholds
    )

    return AnalysisResult(
        findings=findings,
        incidents=session.incidents.incidents,
        chains=chains,
        verdict=verdict,
        layer_diffs=diffs,
        vpb_results={
            variant: buffer.result
            for context in session.layers.values()
            for variant, buffer in context.buffers.items()
        },
        started_at=session.started_at,
        ended_at=dt.datetime.now(dt.UTC),
        thresholds=session.thresholds,
        options=session.options.public(),
        ladder=session._ladder_table(),
        redirect_chains=session.redirect_chains,
        event_log=session.event_log,
        owner_summary=attribution.owner_summary(findings),
        drm=session.drm.summary() if session.drm is not None else {},
    )


@router.get("/reports")
async def list_reports(
    channel: str | None = Query(default=None),
    owner: str | None = Query(default=None),
    verdict: str | None = Query(default=None),
    since: str | None = Query(default=None, description="ISO-8601 lower bound"),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    moment: dt.datetime | None = None
    if since:
        try:
            moment = dt.datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="since must be ISO-8601") from exc

    reports = await service.list_reports(
        channel=channel, owner=owner, verdict=verdict, since=moment, limit=limit
    )
    return {"reports": reports, "count": len(reports)}


@router.get("/reports/{report_id}")
async def read_report(report_id: int) -> dict[str, Any]:
    found = await service.get_report(report_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Report not found")
    data, media, filename = found
    return {
        "id": report_id,
        "media_type": media,
        "filename": filename,
        "size_bytes": len(data),
        "exists": True,
        "url": f"/api/reports/{report_id}/download",
    }


@router.get("/reports/{report_id}/download")
async def download_report(report_id: int, inline: bool = Query(default=False)) -> Response:
    """
    Serve a stored report, streamed from the database.

    ``inline=1`` drops the attachment disposition so the Reports tab renders the document in
    place. The bytes are identical either way; only the disposition header changes. A report
    in object storage is downloaded straight from it (a CloudFront URL on S3); viewed inline it
    is read through the backend, which sets the inline disposition.
    """
    if not inline:
        # A report in object storage is downloaded straight from it (CloudFront on S3).
        located = await service.report_location(report_id)
        if located is not None:
            key, media, filename = located
            return artifacts.stored_response(key, media_type=media, filename=filename)
    found = await service.get_report(report_id)
    if found is None:
        raise HTTPException(
            status_code=404, detail="Report not found, or its content is no longer stored"
        )
    data, media, filename = found
    disposition = "inline" if inline else "attachment"
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
    )


@router.delete("/reports/{report_id}")
async def remove_report(report_id: int) -> dict[str, bool]:
    deleted = await service.delete_report(report_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Report not found")
    return {"deleted": True}


@router.get("/jobs/{job_id}/evidence.zip")
async def evidence_bundle(job_id: str, check: Annotated[bool, Query()] = False) -> Response:
    """The evidence archive: the copy the run filed in storage, streamed by this server.

    While the run's files are still being written, the answer is 202 "being prepared". A run
    archived before storage existed is built from the database and the poll log; one still in
    memory includes the segment bytes its session held.
    """
    handle = job_manager.get(job_id)
    running = handle is not None and handle.status in ("RUNNING", "PENDING")
    if not running:
        key = await artifacts.find(job_id, artifacts.EVIDENCE)
        if key is not None:
            if check:
                return JSONResponse({"ready": True})
            return artifacts.stored_response(
                key, media_type="application/zip", filename=f"evidence-{job_id[:8]}.zip"
            )
        if artifacts.archiving(job_id):
            return _preparing_answer(job_id)
    if check:
        if handle is None and not await _job_exists(job_id):
            raise HTTPException(status_code=404, detail="Job not found")
        return JSONResponse({"ready": True})
    if handle is not None:
        archive = await service.build_evidence_bundle(handle)
    else:
        stored = await service.build_stored_evidence_bundle(job_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="Job not found")
        archive = stored
    return Response(
        content=archive,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="evidence-{job_id[:8]}.zip"'},
    )


@router.get("/jobs/{job_id}/request-profile")
async def job_request_profile(job_id: str) -> dict[str, Any]:
    """The User-Agent a run went out as, so a copied cURL asks exactly what the run asked."""
    handle = job_manager.get(job_id)
    if handle is not None:
        options = handle.options.public()
        return {"ua_profile": options["ua_profile"], "user_agent": options["user_agent"]}
    return {"ua_profile": "", "user_agent": await network_log.job_user_agent(job_id)}


@router.get("/jobs/{job_id}/escalation.zip")
async def escalation_pack(job_id: str, owner: str = Query(...)) -> Response:
    """Everything one owner needs: the escalation text, their findings, the playlists the
    findings fired on with the lines marked, and a cURL per request."""
    from app.reports.escalation_pack import build_pack

    pack = await build_pack(job_id, owner)
    filename = f"escalation-{owner.lower()}-{job_id[:8]}.zip"
    if pack is None:
        raise HTTPException(
            status_code=404, detail=f"This run has no actionable finding for {owner}"
        )
    return Response(
        content=pack,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# -- the timeline --------------------------------------------------------------


@router.get("/jobs/{job_id}/timeline")
async def job_timeline(
    job_id: str,
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    variant: str | None = Query(default=None),
    limit: int = Query(default=1500, ge=10, le=10000),
) -> dict[str, Any]:
    """Polls, segment fetches, player events, findings and incidents of a window, in order."""
    from app.reports.timeline import build_timeline

    handle = job_manager.get(job_id)
    live_findings = None
    live_incidents = None
    if handle is not None and handle.session is not None and handle.result is None:
        # A running job: what is buffered is written first, and its findings are in memory.
        if handle.poll_log is not None:
            await handle.poll_log.flush()
        if handle.recorder is not None:
            await handle.recorder.flush()
        live_findings = [f.as_dict() for f in handle.session.collector.all()]
        live_incidents = [i.as_dict() for i in handle.session.incidents.incidents]
    return await build_timeline(
        job_id,
        start=_moment(start, "start"),
        end=_moment(end, "end"),
        variant=variant,
        live_findings=live_findings,
        live_incidents=live_incidents,
        limit=limit,
    )


# -- the recording -------------------------------------------------------------


@router.get("/jobs/{job_id}/recording")
async def job_recording(job_id: str) -> dict[str, Any]:
    """Whether a run was recorded, and what its recording holds."""
    # On disk while the run writes it; in object storage once it ended.
    return await artifacts.recording_info(job_id)


@router.get("/jobs/{job_id}/recording.zip")
async def job_recording_archive(job_id: str, check: Annotated[bool, Query()] = False) -> Response:
    """The recording: each rendition joined into one playable file per clip, the decrypted
    copy of a protected rendition, audio and video joined when ffmpeg is installed, and the
    network log of the clip's own minutes.

    A finished run's recording is the archive it filed in storage, streamed by this server.
    Building it is heavy — every segment joined, video and audio muxed — so a finished run's
    recording is never built inside a request: while it is still being filed, or left on this
    host, it is moved to storage in the background and the answer is 202 until it is there.
    Only a run still recording is streamed as it is built.
    """
    from app.config import get_settings
    from app.reports.recording import recording_state, stream_recording

    root = get_settings().rba_recordings_dir
    handle = job_manager.get(job_id)
    running = handle is not None and handle.status in ("RUNNING", "PENDING")
    if not running:
        key = await artifacts.find(job_id, artifacts.RECORDING_ZIP)
        if key is not None:
            if check:
                return JSONResponse({"ready": True})
            return artifacts.stored_response(
                key, media_type="application/zip", filename=f"recording-{job_id[:8]}.zip"
            )
        if artifacts.archiving(job_id) or artifacts.recording_preparing(job_id):
            return _preparing_answer(job_id)
    state = recording_state(root, job_id)
    if not state.get("available"):
        raise HTTPException(
            status_code=404,
            detail="This run has no recording: start it with Record stream on.",
        )
    if not running:
        artifacts.prepare_recording(job_id)
        return _preparing_answer(job_id)
    if check:
        return JSONResponse({"ready": True})
    return StreamingResponse(
        stream_recording(root, job_id),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="recording-{job_id[:8]}.zip"'},
    )


async def _job_exists(job_id: str) -> bool:
    from app.db import session as db_session
    from app.db.models import Job as JobRow

    async with db_session.session_scope() as session:
        return (await session.scalar(select(JobRow.id).where(JobRow.id == job_id))) is not None


@router.get("/jobs/{job_id}/downloads")
async def job_downloads(job_id: str) -> dict[str, Any]:
    """What a run offers to download, for the Reports tab's per-channel menu.

    Each entry says whether it is there now, is being prepared, or does not exist for this run
    (no recording when the run was not recorded). The files themselves come through this
    server from storage; the menu never holds a storage or CDN address.
    """
    from app.config import get_settings
    from app.db import session as db_session
    from app.db.models import Report
    from app.reports.recording import recording_state

    handle = job_manager.get(job_id)
    running = handle is not None and handle.status in ("RUNNING", "PENDING")
    if handle is None and not await _job_exists(job_id):
        raise HTTPException(status_code=404, detail="Job not found")
    async with db_session.session_scope() as session:
        rows = (
            await session.execute(
                select(Report.id, Report.format)
                .where(Report.job_id == job_id, Report.size_bytes > 0)
                .order_by(Report.id.desc())
            )
        ).all()
    latest: dict[str, int] = {}
    for report_id, fmt in rows:
        latest.setdefault(str(fmt), int(report_id))
    busy = artifacts.archiving(job_id)
    recorded = await artifacts.find(job_id, artifacts.RECORDING_ZIP) is not None or bool(
        recording_state(get_settings().rba_recordings_dir, job_id).get("available")
    )
    return {
        "job_id": job_id,
        "running": running,
        # Reports, evidence and archives are written when the run ends; until then: preparing.
        "preparing": busy,
        "html": {"report_id": latest.get("html"), "url": _report_url(latest.get("html"))},
        "pdf": {"report_id": latest.get("pdf"), "url": _report_url(latest.get("pdf"))},
        "evidence": {"available": True, "url": file_url(job_id, "evidence")},
        "network_log": {
            "available": await network_log.poll_count(job_id) > 0,
            "url": file_url(job_id, "network-log"),
        },
        "recording": {"available": recorded, "url": file_url(job_id, "recording")},
    }


def _report_url(report_id: int | None) -> str | None:
    return f"/api/reports/{report_id}/download" if report_id is not None else None


# -- the poll log --------------------------------------------------------------


def _moment(value: str | None, name: str) -> dt.datetime | None:
    if not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{name} must be ISO-8601") from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)


async def _with_curl(job_id: str, poll: dict[str, Any]) -> dict[str, Any]:
    poll["curl"] = curl_command(poll["url"], await network_log.job_user_agent(job_id))
    return poll


# Above this many polls, a finished run's log that is not in storage is built in the background
# rather than inside the request: building it first and sending it after outlasted the load
# balancer's idle timeout and held the server, which nginx reported as 503.
PREPARE_ABOVE_POLLS = 2000
RETRY_AFTER_S = 5


def _preparing_answer(job_id: str) -> JSONResponse:
    return JSONResponse(
        {
            "ready": False,
            "preparing": True,
            "retry_after_s": RETRY_AFTER_S,
            "detail": "The network log is being prepared. It downloads as soon as it is ready.",
        },
        status_code=202,
        headers={"Retry-After": str(RETRY_AFTER_S), "Cache-Control": "no-store"},
    )


@router.get("/jobs/{job_id}/network-log.zip")
async def network_log_archive(job_id: str, check: Annotated[bool, Query()] = False) -> Response:
    """Every playlist poll of the run as files, a HAR and a CSV, as one ZIP.

    A finished run's archive is served from storage, where the run filed it when it ended. If
    it is not there, a small one is built in the request and a large one is prepared in the
    background (202 with `Retry-After`) and filed, so the next request serves it from storage.
    `?check=true` answers only whether it is ready, which the page asks before downloading.
    """
    handle = job_manager.get(job_id)
    finished = handle is None or handle.status not in ("RUNNING", "PENDING")
    if finished:
        key = await artifacts.find(job_id, artifacts.NETWORK_LOG)
        if key is not None:
            if check:
                return JSONResponse({"ready": True})
            return artifacts.stored_response(
                key, media_type="application/zip", filename=f"network-log-{job_id[:8]}.zip"
            )
        if artifacts.preparing(job_id) or artifacts.archiving(job_id):
            return _preparing_answer(job_id)
    count = await network_log.poll_count(job_id)
    if count == 0:
        raise HTTPException(
            status_code=404,
            detail="This run has no poll log: it ran before the poll log existed, or wrote none.",
        )
    if finished and count > PREPARE_ABOVE_POLLS:
        artifacts.prepare_network_log(job_id)
        return _preparing_answer(job_id)
    if check:
        return JSONResponse({"ready": True})
    return StreamingResponse(
        network_log.stream_archive(job_id),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="network-log-{job_id[:8]}.zip"'},
    )


@router.get("/jobs/{job_id}/polls")
async def job_polls(
    job_id: str,
    variant: str | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=5000),
) -> dict[str, Any]:
    """The poll log in poll order, a page at a time."""
    polls = await network_log.list_polls(
        job_id,
        variant=variant,
        start=_moment(start, "start"),
        end=_moment(end, "end"),
        after_seq=after_seq,
        limit=limit,
    )
    return {"polls": polls, "total": await network_log.poll_count(job_id)}


@router.get("/jobs/{job_id}/polls/{seq}")
async def job_poll(job_id: str, seq: int) -> dict[str, Any]:
    """One poll with its body and the rendition's previous poll, as a finding names it."""
    poll = await network_log.poll_with_context(job_id, seq=seq)
    if poll is None:
        raise HTTPException(status_code=404, detail=f"Poll {seq} is not in this run's log")
    return await _with_curl(job_id, poll)


@router.get("/jobs/{job_id}/poll-at")
async def job_poll_at(
    job_id: str, variant: str = Query(...), at: str | None = Query(default=None)
) -> dict[str, Any]:
    """The poll of a rendition current at a moment: the latest at or before it."""
    poll = await network_log.poll_with_context(job_id, variant=variant, at=_moment(at, "at"))
    if poll is None:
        raise HTTPException(status_code=404, detail=f"No poll of {variant} is in this run's log")
    return await _with_curl(job_id, poll)


class LocateIn(BaseModel):
    """What a finding knows about where it fired: its poll, or its rendition and moment."""

    seq: int | None = None
    variant: str | None = None
    at: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    # The finding's title and sentence, for the tags they name.
    text: str = ""


def _snapshot_payload(snapshot: Any, layer: str, variant: str, kind: str) -> dict[str, Any]:
    """An in-memory poll in the shape the poll log serves."""
    return {
        "seq": snapshot.seq,
        "at": snapshot.at.isoformat(),
        "layer": layer,
        "variant": variant,
        "kind": kind,
        "url": snapshot.url,
        "final_url": snapshot.result.final_url,
        "status": snapshot.result.status,
        "error": snapshot.result.error,
        "ttfb_ms": snapshot.result.timings.ttfb_ms,
        "total_ms": snapshot.result.timings.total_ms,
        "bytes": snapshot.result.bytes_received,
        "msn": snapshot.playlist.media_sequence if snapshot.playlist else None,
        "last_msn": snapshot.playlist.last_msn if snapshot.playlist else None,
        "headers": dict(snapshot.result.headers),
        "hops": [hop.as_dict() for hop in snapshot.result.hops],
        "timings": snapshot.result.timings.as_dict(),
        "body_hash": "",
        "pinned": False,
        "raw": snapshot.raw or snapshot.result.text,
    }


def _memory_poll(job_id: str, body: LocateIn) -> dict[str, Any] | None:
    """A poll the log has not flushed yet, from the live session's own history."""
    handle = job_manager.get(job_id)
    if handle is None or handle.session is None:
        return None
    moment = _moment(body.at, "at")
    for context in handle.session.layers.values():
        for variant, target in context.targets.items():
            history = [s for s in target.history if s.raw or s.result.body]
            if not history:
                continue
            chosen = None
            if body.seq is not None:
                chosen = next((s for s in history if s.seq == body.seq), None)
            elif body.variant == variant:
                before = [s for s in history if moment is None or s.at <= moment]
                chosen = (before or history)[-1]
            if chosen is None:
                continue
            index = history.index(chosen)
            previous = history[index - 1] if index > 0 else None

            layer = context.layer.value
            payload = _snapshot_payload(chosen, layer, variant, target.kind)
            payload["previous"] = (
                _snapshot_payload(previous, layer, variant, target.kind)
                if previous is not None
                else None
            )
            return payload
    return None


@router.post("/jobs/{job_id}/polls/locate")
async def locate_poll(job_id: str, body: LocateIn) -> dict[str, Any]:
    """The playlist a finding fired on, with the lines its evidence points at highlighted.

    The poll the finding names when it carries one; otherwise the rendition's poll current
    at the moment given. Never the live window: a finding is shown against the playlist as it
    stood when the rule fired.
    """
    poll = await network_log.poll_with_context(
        job_id, seq=body.seq, variant=body.variant, at=_moment(body.at, "at")
    )
    if poll is None or (body.seq is not None and poll.get("seq") != body.seq):
        poll = _memory_poll(job_id, body) or poll
    if poll is None:
        raise HTTPException(status_code=404, detail="No poll of this rendition is recorded")
    highlights = locate(
        poll.get("raw") or "",
        evidence=body.evidence,
        text=body.text,
        base_url=poll.get("final_url") or poll.get("url") or "",
    )
    poll["highlights"] = [h.as_dict() for h in highlights]
    # Whether this is the poll the finding named, or the nearest one to its moment.
    poll["exact"] = body.seq is not None and poll.get("seq") == body.seq
    return await _with_curl(job_id, poll)


@router.get("/jobs/{job_id}/snapshots")
async def job_snapshots(
    job_id: str, variant: str = Query(...), at: str | None = Query(default=None)
) -> dict[str, Any]:
    """Time travel for any job: the playlist exactly as it was fetched at a moment."""
    from app.api.realtime import read_snapshots

    return await read_snapshots(job_id, variant=variant, at=at)


# -- the same files at addresses without a file extension -------------------------------------
#
# StreamLens sits behind SMS's shared load balancer, which keeps rules of its own for paths
# ending in `.zip` and answers them itself (503) before they reach this server. Every download
# the page offers therefore uses an address with no extension; the file name still arrives in
# Content-Disposition. The `.zip` routes above stay for scripts and links that still use them.
FILE_KINDS = ("network-log", "evidence", "recording", "escalation")


@router.get("/jobs/{job_id}/files/{kind}")
async def job_file(
    job_id: str,
    kind: str,
    check: Annotated[bool, Query()] = False,
    owner: Annotated[str | None, Query()] = None,
) -> Response:
    """A run's network log, evidence, recording or escalation pack, from storage (S3)."""
    if kind == "network-log":
        return await network_log_archive(job_id, check=check)
    if kind == "evidence":
        return await evidence_bundle(job_id, check=check)
    if kind == "recording":
        return await job_recording_archive(job_id, check=check)
    if kind == "escalation":
        if not owner:
            raise HTTPException(status_code=400, detail="An escalation pack needs ?owner=")
        return await escalation_pack(job_id, owner=owner)
    raise HTTPException(
        status_code=404, detail=f"No such file: {kind}. Known: {', '.join(FILE_KINDS)}."
    )


def file_url(job_id: str, kind: str) -> str:
    return f"/api/jobs/{job_id}/files/{kind}"
