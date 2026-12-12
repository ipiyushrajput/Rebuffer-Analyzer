"""The Realtime out-of-sync badge: one round's MSN / DSN agreement across the ladder.

The badge reads exactly what SEQ-008 and SEQ-009 judge — the same round, the same numbers,
the same thresholds from Settings — so the page can never say "out of sync" without the
finding behind it, nor stay quiet while one is raised.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi.testclient import TestClient

from app.analysis.engine import AnalysisSession, SessionOptions
from app.analysis.rules.base import StreamLayer
from app.analysis.rules.sequence import VariantSnapshot, check_cross_variant, ladder_sync
from app.config import Thresholds
from app.hls.playlist import parse_media
from app.main import create_app
from tests.fixtures.server import FixtureServer, build_simple_channel
from tests.fixtures.synth import PlaylistSpec, render_media_playlist

THRESHOLDS = Thresholds()  # MSN spread >= 5, DSN spread > 2


def _snap(
    variant: str, *, msn: int, dsn: int = 0, kind: str = "video", count: int = 6
) -> VariantSnapshot:
    playlist = parse_media(
        render_media_playlist(
            PlaylistSpec(media_sequence=msn, discontinuity_sequence=dsn, segment_count=count)
        ),
        f"https://cdn.example/{variant}.m3u8",
    )
    return VariantSnapshot(
        variant=variant, playlist=playlist, at=dt.datetime.now(dt.UTC), kind=kind
    )


def test_a_ladder_in_step_is_in_sync() -> None:
    sync = ladder_sync([_snap("low", msn=100), _snap("high", msn=100)], THRESHOLDS)
    assert not sync["msn"].out_of_sync and not sync["dsn"].out_of_sync
    assert sync["msn"].deviating == [] and sync["msn"].spread == 0


def test_an_msn_spread_at_the_tolerance_is_out_of_sync_with_the_lagging_rung_named() -> None:
    sync = ladder_sync(
        [_snap("low", msn=100), _snap("mid", msn=100), _snap("high", msn=95)], THRESHOLDS
    )["msn"]
    assert sync.out_of_sync and sync.spread == 5
    assert sync.reference == 105  # the live edge: 100 + 6 segments - 1
    assert sync.delta == {"low": 0, "mid": 0, "high": -5}
    assert sync.deviating == ["high"]


def test_an_msn_spread_below_the_tolerance_is_in_sync() -> None:
    sync = ladder_sync([_snap("low", msn=100), _snap("high", msn=104)], THRESHOLDS)["msn"]
    assert not sync.out_of_sync and sync.deviating == []


def test_dsn_is_out_of_sync_only_past_its_tolerance() -> None:
    at_two = ladder_sync([_snap("a", msn=1, dsn=0), _snap("b", msn=1, dsn=2)], THRESHOLDS)["dsn"]
    assert not at_two.out_of_sync
    past = ladder_sync([_snap("a", msn=1, dsn=0), _snap("b", msn=1, dsn=3)], THRESHOLDS)["dsn"]
    assert past.out_of_sync and past.spread == 3


def test_a_tie_takes_the_lowest_value_as_the_reference() -> None:
    sync = ladder_sync([_snap("a", msn=100), _snap("b", msn=110)], THRESHOLDS)["msn"]
    assert sync.reference == 105
    assert sync.deviating == ["b"]


def test_out_of_sync_always_names_a_rendition_to_mark() -> None:
    """Spread past the tolerance, but no rendition that far from the most common value."""
    sync = ladder_sync(
        [_snap("a", msn=100), _snap("b", msn=103), _snap("c", msn=103), _snap("d", msn=105)],
        THRESHOLDS,
    )["msn"]
    assert sync.out_of_sync and sync.reference == 108
    assert sync.deviating == ["a"]  # three behind the reference, the farthest


def test_audio_renditions_do_not_count_toward_the_msn_spread() -> None:
    sync = ladder_sync(
        [_snap("v1", msn=100), _snap("v2", msn=100), _snap("audio", msn=50, kind="audio")],
        THRESHOLDS,
    )["msn"]
    assert not sync.out_of_sync and set(sync.by_variant) == {"v1", "v2"}


def test_the_badge_and_the_rules_agree() -> None:
    """Whenever the badge says out of sync, the rule fires for the same round; MSN both ways."""
    cases: list[list[VariantSnapshot]] = [
        [_snap("a", msn=100), _snap("b", msn=100)],
        [_snap("a", msn=100), _snap("b", msn=104)],
        [_snap("a", msn=100), _snap("b", msn=105)],
        [_snap("a", msn=100), _snap("b", msn=130)],
        [_snap("a", msn=1, dsn=0), _snap("b", msn=1, dsn=3)],
        [_snap("a", msn=1, dsn=0), _snap("b", msn=1, dsn=9), _snap("c", msn=1, dsn=0)],
    ]
    for snapshots in cases:
        sync = ladder_sync(snapshots, THRESHOLDS)
        fired = {
            f.rule.id
            for f in check_cross_variant(
                snapshots, layer=StreamLayer.PLAYBACK, thresholds=THRESHOLDS
            )
        }
        assert sync["msn"].out_of_sync == ("SEQ-008" in fired)
        if sync["dsn"].out_of_sync:
            assert "SEQ-009" in fired


async def _run(url: str, duration: float = 6.0) -> AnalysisSession:
    session = AnalysisSession(
        session_id="sync",
        playback_url=url,
        options=SessionOptions(duration_s=duration, max_segment_samples=40),
    )
    await session.run()
    return session


async def test_a_lagging_rung_is_confirmed_only_after_the_rules_rounds(
    origin: FixtureServer,
) -> None:
    url = build_simple_channel(origin, variant_count=3, segment_count=6, segment_duration=2.0)
    # The mid rung is 7 segments behind the others on every poll.
    origin.add_text(
        "mid.m3u8",
        render_media_playlist(
            PlaylistSpec(
                media_sequence=0,
                segment_count=6,
                segment_duration=2.0,
                target_duration=2,
                segment_prefix="mid-seg",
            )
        ),
    )
    for name in ("low", "high"):
        origin.add_text(
            f"{name}.m3u8",
            render_media_playlist(
                PlaylistSpec(
                    media_sequence=7,
                    segment_count=6,
                    segment_duration=2.0,
                    target_duration=2,
                    segment_prefix=f"{name}-seg",
                )
            ),
        )
    session = await _run(url)
    sync: dict[str, Any] | None = next(iter(session.layers.values())).ladder_sync
    assert sync is not None
    msn = sync["msn"]
    # Renditions are named by rung; the mid rung is the 720p one.
    mid = next(name for name in msn["by_variant"] if name.startswith("v720p"))
    assert msn["out_of_sync"] and msn["spread"] == 7 and msn["deviating"] == [mid]
    assert msn["delta"][mid] == -7
    assert msn["first_by_variant"][mid] == 0
    assert sorted(msn["first_by_variant"].values()) == [0, 7, 7]
    assert msn["rounds"] >= 2 and msn["confirmed"]
    assert not sync["dsn"]["out_of_sync"]
    assert "SEQ-008" in {f.rule.id for f in session.collector.all()}


def test_the_manifests_endpoint_carries_the_sync(origin: FixtureServer) -> None:
    import time

    url = build_simple_channel(origin, variant_count=2, segment_count=4)
    with TestClient(create_app()) as client:
        session_id = client.post(
            "/api/realtime/sessions",
            json={"playback_url": url, "channel_name": "Sync", "max_duration_minutes": 1},
        ).json()["id"]
        deadline = time.time() + 20
        body: dict[str, Any] = {}
        while time.time() < deadline:
            body = client.get(f"/api/realtime/sessions/{session_id}/manifests").json()
            if body.get("sync"):
                break
            time.sleep(0.5)
        client.delete(f"/api/realtime/sessions/{session_id}")
    assert body["sync"], "a round produced no sync entry"
    entry = body["sync"][0]
    assert entry["layer"] == "PLAYBACK"
    assert entry["msn"]["out_of_sync"] is False and entry["dsn"]["out_of_sync"] is False
