"""Ad breaks followed across polls (`app/analysis/ad_breaks.py`).

The playlists are written the way a live origin writes them: a five-segment window that moves
one segment a poll, so a 120 s break on six-second segments is never inside one window. The
CUE-OUT rolls off, twenty `EXT-X-CUE-OUT-CONT` segments follow, and the CUE-IN arrives in a
later poll. Every check here is the question a single window could not answer.
"""

from __future__ import annotations

from app.analysis.ad_breaks import AdBreakTracker, segment_source
from app.analysis.rules.base import StreamLayer
from app.config import Thresholds
from app.hls.playlist import parse_media
from app.hls.scte35 import SpliceInfo

T = Thresholds()
LAYER = StreamLayer.PLAYBACK
BASE = "https://origin.example/live/gptv/1080p.m3u8"
WINDOW = 5
CONTENT = "gptv_h265_1080p_h265/00017/gptv_h265_1080p_h265_{msn:05d}.ts"


def ids(findings) -> list[str]:  # type: ignore[no-untyped-def]
    return [f.rule.id for f in findings]


def render(
    first: int,
    tags: dict[int, list[str]],
    *,
    count: int = WINDOW,
    durations: dict[int, float] | None = None,
    uris: dict[int, str] | None = None,
) -> str:
    """One live window starting at `first`, with the tags written before each segment."""
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        "#EXT-X-TARGETDURATION:6",
        f"#EXT-X-MEDIA-SEQUENCE:{first}",
        "#EXT-X-DISCONTINUITY-SEQUENCE:2720",
    ]
    for msn in range(first, first + count):
        lines.extend(tags.get(msn, []))
        lines.append(f"#EXTINF:{(durations or {}).get(msn, 6.0):.5f},")
        lines.append((uris or {}).get(msn, CONTENT.format(msn=msn)))
    return "\n".join(lines) + "\n"


def break_tags(
    start: int, end: int | None, *, declared: float = 120.0, until: int = 175400
) -> dict[int, list[str]]:
    """CUE-OUT before `start`, CUE-OUT-CONT before every later segment of the break, and
    CUE-IN before `end`, the first segment after it. `end=None` never closes the break."""
    tags: dict[int, list[str]] = {start: [f"#EXT-X-CUE-OUT:Duration={declared:.3f}"]}
    for msn in range(start + 1, end if end is not None else until):
        elapsed = (msn - start) * 6.0 + 1.067
        tags[msn] = [
            f"#EXT-X-CUE-OUT-CONT:ElapsedTime={elapsed:.3f},Duration={declared:.3f},"
            "SCTE35=/DAlAAAAAAAAAP/wFAUAAAACf+//scGkeP4ApMuAAAECAgAAJzE8Qw=="
        ]
    if end is not None:
        tags.setdefault(end, []).append("#EXT-X-CUE-IN")
    return tags


def run(
    first: int, last: int, tags: dict[int, list[str]], step: int = 1, **kwargs: object
) -> tuple[AdBreakTracker, list[str]]:
    """Poll a moving window from `first` until it lists `last`, `step` segments a poll."""
    tracker = AdBreakTracker(variant="1080p", layer=LAYER)
    found: list[str] = []
    start = first
    while start + WINDOW - 1 <= last:
        playlist = parse_media(render(start, tags, **kwargs), BASE)  # type: ignore[arg-type]
        found += ids(tracker.observe(playlist, thresholds=T))
        start += step
    return tracker, found


# -- the parser ----------------------------------------------------------------


def test_cue_out_cont_is_its_own_tag_and_never_a_new_cue_out() -> None:
    playlist = parse_media(render(175329, break_tags(175320, 175348)), BASE)
    assert all(segment.cue_out is None for segment in playlist.segments)
    assert playlist.segments[0].cue_out_cont == (55.067, 120.0)
    assert all(segment.has_ad_marker for segment in playlist.segments)


def test_both_spellings_of_cue_out_cont_and_cue_out_parse() -> None:
    text = render(
        10,
        {
            10: ["#EXT-X-CUE-OUT:120"],
            11: ["#EXT-X-CUE-OUT-CONT:12.0/120"],
            12: ["#EXT-X-CUE-OUT"],
        },
    )
    segments = parse_media(text, BASE).segments
    assert segments[0].cue_out == 120.0
    assert segments[1].cue_out_cont == (12.0, 120.0)
    assert segments[2].cue_out == 0.0  # a break of unstated length


def test_every_scte35_marker_counts_as_a_marker() -> None:
    text = render(
        10,
        {
            10: ["#EXT-OATCLS-SCTE35:/DAlAAAA"],
            11: [
                '#EXT-X-DATERANGE:ID="splice-1",START-DATE="2026-12-10T10:00:00Z",SCTE35-OUT=0xFC'
            ],
            12: ["#EXT-X-SPLICEPOINT-SCTE35:/DAlAAAA"],
            13: ['#EXT-X-DATERANGE:ID="chapter-1",START-DATE="2026-12-10T10:00:00Z"'],
        },
    )
    segments = parse_media(text, BASE).segments
    assert [s.has_ad_marker for s in segments] == [True, True, True, False, False]


# -- duration across polls -------------------------------------------------------


def test_a_break_longer_than_the_window_is_measured_from_cue_out_to_cue_in() -> None:
    """20 segments of 6 s between CUE-OUT and CUE-IN is the 120 s it declares."""
    tracker, found = run(175300, 175352, break_tags(175320, 175340))
    assert "ADS-005" not in found
    assert "ADS-010" not in found
    assert "ADS-003" not in found
    assert found.count("ADS-900") == 1
    closed = tracker.closed[-1]
    assert (closed.start_msn, closed.end_msn, closed.segment_count) == (175320, 175340, 20)
    assert closed.delivered_s == 120.0


def test_a_break_delivering_more_than_it_declares_fires_once() -> None:
    _, found = run(175300, 175352, break_tags(175320, 175342))  # 22 segments, 132 s
    assert found.count("ADS-005") == 1


def test_each_segment_counts_once_however_many_polls_list_it() -> None:
    # The window moves one segment a poll, so each segment is listed five times.
    tracker, _ = run(175300, 175352, break_tags(175320, 175340), step=1)
    assert tracker.closed[-1].delivered_s == 120.0


def test_a_break_the_run_joined_mid_way_is_not_judged_for_duration() -> None:
    """The first poll lands on CUE-OUT-CONT: the start was never seen, so there is no total."""
    _, found = run(175329, 175352, break_tags(175320, 175342))
    assert "ADS-005" not in found
    assert "ADS-003" not in found
    assert "ADS-900" not in found


def test_a_break_with_a_segment_no_poll_listed_is_not_judged() -> None:
    # Three segments a poll on a five-segment window loses none; six loses one each time.
    _, found = run(175300, 175370, break_tags(175320, 175342), step=6)
    assert "ADS-005" not in found


def test_a_running_break_is_not_unbalanced_until_it_outlasts_its_declaration() -> None:
    tags = break_tags(175320, None)  # no CUE-IN within the run
    _, running = run(175300, 175338, tags)  # 18 segments in: 108 s of 120 s
    assert "ADS-010" not in running
    _, overrun = run(175300, 175345, tags)  # 25 segments in: 150 s
    assert overrun.count("ADS-010") == 1


def test_a_joined_break_overruns_from_the_elapsed_time_its_cont_states() -> None:
    tags = break_tags(175320, None)
    _, found = run(175335, 175350, tags)  # joined 91 s in, runs to 186 s with no CUE-IN
    assert found.count("ADS-010") == 1


# -- discontinuity -----------------------------------------------------------------


def test_cue_tags_around_one_encode_are_markers_and_need_no_discontinuity() -> None:
    _, found = run(175300, 175352, break_tags(175320, 175340))
    assert "ADS-003" not in found


def test_a_creative_from_another_host_without_a_discontinuity_fires() -> None:
    ad = {
        msn: f"https://ads.example/creative/77/1080p/seg{msn}.ts" for msn in range(175320, 175340)
    }
    _, found = run(175300, 175352, break_tags(175320, 175340), uris=ad)
    assert found.count("ADS-003") == 1


def test_a_creative_from_another_host_with_its_discontinuities_passes() -> None:
    ad = {
        msn: f"https://ads.example/creative/77/1080p/seg{msn}.ts" for msn in range(175320, 175340)
    }
    tags = break_tags(175320, 175340)
    tags[175320].insert(0, "#EXT-X-DISCONTINUITY")
    tags[175340].insert(0, "#EXT-X-DISCONTINUITY")
    _, found = run(175300, 175352, tags, uris=ad)
    assert "ADS-003" not in found
    assert "ADS-900" in found


def test_a_packager_rolling_its_folder_is_one_source() -> None:
    assert segment_source(
        "https://o.example/gptv_h265_1080p_h265/00017/gptv_h265_1080p_h265_05329.ts"
    ) == segment_source(
        "https://o.example/gptv_h265_1080p_h265/00018/gptv_h265_1080p_h265_05330.ts"
    )


# -- in-band SCTE-35 against the playlist ----------------------------------------------


def splice() -> SpliceInfo:
    return SpliceInfo(
        command_type=5, command_name="splice_insert", out_of_network=True, break_duration_s=120.0
    )


def test_an_inband_splice_with_a_cue_in_the_playlist_matches() -> None:
    tracker, _ = run(175300, 175330, break_tags(175320, 175340))
    found = ids(tracker.observe_sample(msn=175319, splices=[splice()], readable=True, thresholds=T))
    assert "ADS-007" not in found
    assert "ADS-009" not in found


def test_an_inband_splice_with_no_marker_anywhere_near_fires_once_the_span_is_listed() -> None:
    tracker, _ = run(175300, 175312, {})
    early = ids(tracker.observe_sample(msn=175310, splices=[splice()], readable=True, thresholds=T))
    assert "ADS-007" not in early  # 175313 not listed yet: a CUE-OUT could still follow
    later = ids(tracker.observe(parse_media(render(175309, {}), BASE), thresholds=T))
    assert later.count("ADS-007") == 1


def test_a_daterange_counts_as_the_playlist_cue() -> None:
    tags = {
        175311: [
            '#EXT-X-DATERANGE:ID="splice-7",START-DATE="2026-12-10T10:00:00Z",'
            "PLANNED-DURATION=120,SCTE35-OUT=0xFC30"
        ]
    }
    tracker, _ = run(175300, 175315, tags)
    found = ids(tracker.observe_sample(msn=175310, splices=[splice()], readable=True, thresholds=T))
    assert "ADS-007" not in found


def test_a_cue_without_an_inband_splice_fires_only_when_every_segment_was_read() -> None:
    tracker, _ = run(175300, 175324, break_tags(175320, 175340))
    for msn in (175317, 175318, 175319):
        assert "ADS-008" not in ids(
            tracker.observe_sample(msn=msn, splices=[], readable=True, thresholds=T)
        )
    found = ids(tracker.observe_sample(msn=175320, splices=[], readable=True, thresholds=T))
    assert found.count("ADS-008") == 1


def test_a_cue_is_not_judged_when_a_segment_before_it_was_not_sampled() -> None:
    tracker, _ = run(175300, 175324, break_tags(175320, 175340))
    found: list[str] = []
    for msn in (175317, 175319, 175320):  # 175318 skipped by the sampler
        found += ids(tracker.observe_sample(msn=msn, splices=[], readable=True, thresholds=T))
    found += ids(tracker.observe(parse_media(render(175330, {}), BASE), thresholds=T))
    assert "ADS-008" not in found


def test_a_segment_that_could_not_be_read_is_not_a_segment_without_a_splice() -> None:
    tracker, _ = run(175300, 175324, break_tags(175320, 175340))
    found: list[str] = []
    for msn in (175317, 175318, 175319, 175320):
        found += ids(
            tracker.observe_sample(msn=msn, splices=[], readable=msn != 175318, thresholds=T)
        )
    assert "ADS-008" not in found


def test_a_splice_null_heartbeat_is_not_a_break() -> None:
    tracker, _ = run(175300, 175320, {})
    heartbeat = SpliceInfo(command_type=0, command_name="splice_null")
    found = ids(
        tracker.observe_sample(msn=175310, splices=[heartbeat], readable=True, thresholds=T)
    )
    found += ids(tracker.observe(parse_media(render(175320, {}), BASE), thresholds=T))
    assert "ADS-007" not in found


def test_inband_and_playlist_durations_that_disagree_fire() -> None:
    tracker, _ = run(175300, 175330, break_tags(175320, 175340))
    short = SpliceInfo(
        command_type=5, command_name="splice_insert", out_of_network=True, break_duration_s=60.0
    )
    found = ids(tracker.observe_sample(msn=175319, splices=[short], readable=True, thresholds=T))
    assert found.count("ADS-009") == 1
