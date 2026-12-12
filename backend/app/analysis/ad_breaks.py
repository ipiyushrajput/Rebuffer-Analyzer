"""Ad breaks followed across polls, from EXT-X-CUE-OUT to EXT-X-CUE-IN.

A break is rarely inside one playlist window: a 120 s break on six-second segments outlasts a
five-segment window several times over, so the CUE-OUT has rolled off long before the CUE-IN
arrives. Judging one window at a time read the segments a window happened to hold as the whole
break, and a window holding only `EXT-X-CUE-OUT-CONT` lines read as a break that started there,
with no discontinuity where it "opened". This tracker keeps every segment of a rendition it has
seen, by media sequence number, and walks them once, in order:

* a break opens at the segment carrying `EXT-X-CUE-OUT`, and closes at the segment carrying
  `EXT-X-CUE-IN`, which is the first segment after the break and is not counted in it;
* its delivered duration is the sum of the EXTINF of every segment between the two, whichever
  poll first listed each one;
* `EXT-X-CUE-OUT-CONT` never opens a break. A run that starts while a break is running joins it
  at its first CONT and knows its start only from the packager's own `ElapsedTime`.

What is judged, and only on measured evidence:

* ADS-005 (duration) only for a break whose CUE-OUT and every segment up to its CUE-IN were
  seen. A break joined mid-way, or one with a segment that rolled off between two polls, has
  no complete total and is not judged.
* ADS-010 (no CUE-IN) once a break has delivered more than it declared plus one target
  duration, counted from its CUE-OUT, or from the elapsed time its first CONT states.
* ADS-003 (no discontinuity) only where the segment source changes at the cue: a different
  host or directory on the two sides of the CUE-OUT or the CUE-IN. Cue tags around segments of
  the same encode are markers only, and an origin that marks its breaks without splicing
  anything carries no discontinuity, correctly. A discontinuity missing where the timestamps
  themselves jump (a program boundary, a splice with no cue) is SEG-008 / SEG-010, measured on
  the segments.
* ADS-007 / ADS-008 compare in-band SCTE-35 with the playlist's markers (CUE-OUT, CUE-OUT-CONT,
  CUE-IN, an SCTE-35 DATERANGE, EXT-OATCLS-SCTE35, EXT-X-SCTE35, EXT-X-SPLICEPOINT-SCTE35)
  within `ad_cue_match_segments` of each other, and only once every segment in that span has
  been listed (ADS-007) or sampled and read (ADS-008). A segment the sampler skipped is never
  read as one without a splice.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.analysis.rules import catalogue as R
from app.analysis.rules.base import Finding, StreamLayer
from app.config import Thresholds
from app.hls.playlist import MediaPlaylist, Segment
from app.hls.scte35 import SpliceInfo

# Segments kept per rendition: far longer than any break, bounded for a day-long run.
MAX_TRACKED_SEGMENTS = 4000
# Closed breaks kept for matching an in-band splice that is judged after the break ended.
MAX_CLOSED_BREAKS = 20
# How long, in multiples of the match span, a break waits for its in-band samples.
CUE_WAIT_SPANS = 4


def segment_source(uri: str) -> str:
    """Where a segment comes from: its host and its directory, with numbers generalised.

    Numbers are generalised because a packager rolls its own folders (`00017/` to `00018/`)
    and numbers every file; a creative spliced in by an ad server comes from another host or
    another tree, whatever its numbers.
    """
    parts = urlsplit(uri)
    directory = parts.path.rsplit("/", 1)[0]
    return f"{parts.netloc.lower()}{re.sub(r'[0-9]+', '#', directory)}"


@dataclass(slots=True)
class SeenSegment:
    msn: int
    duration: float
    uri: str
    discontinuity_before: bool
    has_marker: bool


@dataclass(slots=True)
class Break:
    """One ad break as the tracker has seen it so far."""

    start_msn: int
    declared_s: float | None
    # The CUE-OUT itself was seen. False for a break the run joined at a CUE-OUT-CONT.
    observed_start: bool
    discontinuity_at_out: bool
    start_uri: str
    before_uri: str | None
    # For a joined break: the elapsed time its first CONT states, at the start of that segment.
    elapsed_anchor_s: float | None = None
    delivered_s: float = 0.0
    segment_count: int = 0
    last_break_msn: int | None = None
    last_break_uri: str = ""
    # Every segment from the first one seen to the latest was listed by some poll.
    complete: bool = True
    longest: tuple[int, float] | None = None
    end_msn: int | None = None
    discontinuity_at_in: bool = False
    in_uri: str = ""
    overrun_reported: bool = False
    extinf_reported: bool = False

    @property
    def running_s(self) -> float | None:
        """How long the break has run at the end of its latest segment, when that is known."""
        if not self.complete:
            return None
        if self.observed_start:
            return self.delivered_s
        if self.elapsed_anchor_s is not None:
            return self.elapsed_anchor_s + self.delivered_s
        return None

    def evidence(self, variant: str) -> dict[str, Any]:
        return {
            "variant": variant,
            "start_msn": self.start_msn,
            "end_msn": self.end_msn,
            "declared_duration_s": self.declared_s,
            "delivered_duration_s": round(self.delivered_s, 3),
            "segment_count": self.segment_count,
            "cue_out_seen": self.observed_start,
            "every_segment_seen": self.complete,
            "elapsed_at_join_s": self.elapsed_anchor_s,
        }


@dataclass
class AdBreakTracker:
    """Every ad break on one rendition, across every poll of a run."""

    variant: str
    layer: StreamLayer
    segments: dict[int, SeenSegment] = field(default_factory=dict)
    last_msn: int | None = None
    target_duration: float = 0.0
    open: Break | None = None
    closed: list[Break] = field(default_factory=list)
    # msn -> the ad-start splices read in that segment; None when the segment was sampled but
    # its payload could not be read for SCTE-35 (not TS, encrypted, unparsable).
    samples: dict[int, list[SpliceInfo] | None] = field(default_factory=dict)
    pending_inband: list[tuple[int, SpliceInfo]] = field(default_factory=list)
    pending_cues: list[Break] = field(default_factory=list)

    # -- the playlist --------------------------------------------------------

    def observe(
        self, playlist: MediaPlaylist, *, thresholds: Thresholds, at: dt.datetime | None = None
    ) -> list[Finding]:
        """Read one poll. Only segments newer than any seen before are walked."""
        if playlist.target_duration:
            self.target_duration = playlist.target_duration
        findings: list[Finding] = []
        for segment in playlist.segments:
            if self.last_msn is not None and segment.msn <= self.last_msn:
                continue
            skipped = self.last_msn is not None and segment.msn != self.last_msn + 1
            if skipped and self.open is not None:
                # Segments rolled off between two polls unseen: an open break has no total.
                self.open.complete = False
            self.segments[segment.msn] = SeenSegment(
                msn=segment.msn,
                duration=segment.duration,
                uri=segment.resolved_uri or segment.uri,
                discontinuity_before=segment.discontinuity_before,
                has_marker=segment.has_ad_marker,
            )
            findings.extend(self._step(segment, thresholds, at))
            self.last_msn = segment.msn
        self._prune()
        findings.extend(self._judge_agreement(thresholds, at))
        return findings

    def _step(
        self, segment: Segment, thresholds: Thresholds, at: dt.datetime | None
    ) -> list[Finding]:
        findings: list[Finding] = []
        uri = segment.resolved_uri or segment.uri

        if segment.cue_in and self.open is not None:
            ended = self.open
            ended.end_msn = segment.msn
            ended.discontinuity_at_in = segment.discontinuity_before
            ended.in_uri = uri
            findings.extend(self._judge_closed(ended, thresholds, at))
            self.closed = [*self.closed, ended][-MAX_CLOSED_BREAKS:]
            self.open = None

        if segment.cue_out is not None:
            # A new CUE-OUT while a break is open supersedes it; the earlier one is left
            # unjudged rather than read as a break that ran into the next.
            before = self.segments.get(segment.msn - 1)
            self.open = Break(
                start_msn=segment.msn,
                declared_s=segment.cue_out or None,
                observed_start=True,
                discontinuity_at_out=segment.discontinuity_before,
                start_uri=uri,
                before_uri=before.uri if before is not None else None,
            )
            self.pending_cues.append(self.open)
        elif segment.cue_out_cont is not None and self.open is None:
            elapsed, declared = segment.cue_out_cont
            self.open = Break(
                start_msn=segment.msn,
                declared_s=declared,
                observed_start=False,
                discontinuity_at_out=False,
                start_uri=uri,
                before_uri=None,
                elapsed_anchor_s=elapsed,
            )

        current = self.open
        if current is None:
            return findings
        if current.declared_s is None and segment.cue_out_cont is not None:
            current.declared_s = segment.cue_out_cont[1]
        if segment.duration >= 0:
            current.delivered_s += segment.duration
        current.segment_count += 1
        current.last_break_msn = segment.msn
        current.last_break_uri = uri
        if current.longest is None or segment.duration > current.longest[1]:
            current.longest = (segment.msn, segment.duration)

        target = self.target_duration
        # RFC 8216 4.3.3.1: the EXTINF rounded to the nearest integer may not exceed the target
        # duration, so 6.006 s under TARGETDURATION:6 is conformant.
        if target and not current.extinf_reported and round(segment.duration) > target:
            current.extinf_reported = True
            findings.append(
                R.ADS_EXTINF_OVER_TD.raise_finding(
                    f"Ad segment {segment.msn} on {self.variant} declares EXTINF "
                    f"{segment.duration:.3f} s against a channel target duration of "
                    f"{target:.0f} s.",
                    evidence={
                        **current.evidence(self.variant),
                        "msn": segment.msn,
                        "extinf": segment.duration,
                    },
                    stream_layer=self.layer,
                    variant=self.variant,
                    at=at,
                )
            )

        running = current.running_s
        if (
            not current.overrun_reported
            and running is not None
            and current.declared_s
            and target
            and running > current.declared_s + target
        ):
            current.overrun_reported = True
            since = (
                f"opened EXT-X-CUE-OUT at media sequence {current.start_msn}"
                if current.observed_start
                else (
                    f"was joined at media sequence {current.start_msn}, "
                    f"{current.elapsed_anchor_s:.1f} s into the break by its EXT-X-CUE-OUT-CONT"
                )
            )
            findings.append(
                R.ADS_CUE_UNBALANCED.raise_finding(
                    f"The break on {self.variant} {since}, declares "
                    f"{current.declared_s:.1f} s and has run {running:.1f} s to media sequence "
                    f"{segment.msn} without an EXT-X-CUE-IN.",
                    evidence={**current.evidence(self.variant), "running_s": round(running, 3)},
                    stream_layer=self.layer,
                    variant=self.variant,
                    at=at,
                )
            )
        return findings

    def _judge_closed(
        self, closed: Break, thresholds: Thresholds, at: dt.datetime | None
    ) -> list[Finding]:
        findings: list[Finding] = []
        evidence = closed.evidence(self.variant)
        whole = closed.observed_start and closed.complete

        if whole and closed.declared_s:
            delta = closed.delivered_s - closed.declared_s
            if abs(delta) > thresholds.ad_break_duration_tolerance_s:
                findings.append(
                    R.ADS_DURATION_MISMATCH.raise_finding(
                        f"The break from media sequence {closed.start_msn} to "
                        f"{closed.end_msn} on {self.variant} declares "
                        f"{closed.declared_s:.1f} s and delivers {closed.delivered_s:.1f} s "
                        f"across {closed.segment_count} segment(s), a difference of "
                        f"{delta:+.1f} s.",
                        evidence=evidence,
                        stream_layer=self.layer,
                        variant=self.variant,
                        at=at,
                    )
                )

        missing: list[str] = []
        if (
            closed.observed_start
            and closed.before_uri is not None
            and not closed.discontinuity_at_out
            and segment_source(closed.before_uri) != segment_source(closed.start_uri)
        ):
            missing.append(
                f"the ad in at media sequence {closed.start_msn} ({closed.before_uri} then "
                f"{closed.start_uri})"
            )
        if (
            closed.end_msn is not None
            and closed.last_break_msn == closed.end_msn - 1
            and not closed.discontinuity_at_in
            and segment_source(closed.last_break_uri) != segment_source(closed.in_uri)
        ):
            missing.append(
                f"the ad out at media sequence {closed.end_msn} ({closed.last_break_uri} then "
                f"{closed.in_uri})"
            )
        if missing:
            findings.append(
                R.ADS_NO_DISCONTINUITY.raise_finding(
                    f"The segment source changes without EXT-X-DISCONTINUITY on {self.variant} "
                    f"at {' and at '.join(missing)}.",
                    evidence={**evidence, "boundaries": missing},
                    stream_layer=self.layer,
                    variant=self.variant,
                    at=at,
                )
            )

        if whole and not findings and not closed.overrun_reported and not closed.extinf_reported:
            delivered = f"{closed.delivered_s:.1f} s"
            declared = f" of a declared {closed.declared_s:.1f} s" if closed.declared_s else ""
            findings.append(
                R.ADS_OK.raise_finding(
                    f"The break from media sequence {closed.start_msn} to {closed.end_msn} on "
                    f"{self.variant} opened and closed with matching cues and delivered "
                    f"{delivered}{declared}.",
                    evidence=evidence,
                    stream_layer=self.layer,
                    variant=self.variant,
                    at=at,
                )
            )
        return findings

    # -- in-band SCTE-35 -----------------------------------------------------

    def observe_sample(
        self,
        *,
        msn: int,
        splices: list[SpliceInfo],
        readable: bool,
        thresholds: Thresholds,
        at: dt.datetime | None = None,
    ) -> list[Finding]:
        """One sampled segment: the ad-start splices it carries, or that it could not be read."""
        starts = [info for info in splices if info.is_ad_start]
        self.samples[msn] = starts if readable else None
        for info in starts:
            self.pending_inband.append((msn, info))
        return self._judge_agreement(thresholds, at)

    def _break_near(self, msn: int, span: int) -> Break | None:
        candidates = [*self.closed, *([self.open] if self.open is not None else [])]
        for candidate in candidates:
            if candidate.observed_start and msn - span <= candidate.start_msn <= msn + span:
                return candidate
        return None

    def _judge_agreement(self, thresholds: Thresholds, at: dt.datetime | None) -> list[Finding]:
        findings: list[Finding] = []
        if self.last_msn is None:
            return findings
        span = max(0, thresholds.ad_cue_match_segments)

        waiting: list[tuple[int, SpliceInfo]] = []
        for msn, info in self.pending_inband:
            if self.last_msn < msn + span:
                waiting.append((msn, info))
                continue
            around = range(msn - span, msn + span + 1)
            if not all(m in self.segments for m in around):
                continue  # part of the span was never listed to this run: not judged
            markers = [m for m in around if self.segments[m].has_marker]
            if not markers:
                findings.append(
                    R.ADS_CUE_MISSING_IN_MANIFEST.raise_finding(
                        f"Segment {msn} on {self.variant} carries an in-band SCTE-35 "
                        f"{info.command_name} that starts a break, and no playlist listing "
                        f"media sequence {msn - span} to {msn + span} carries an ad marker.",
                        evidence={
                            "variant": self.variant,
                            "msn": msn,
                            "inband": info.as_dict(),
                            "span_segments": span,
                        },
                        stream_layer=self.layer,
                        variant=self.variant,
                        at=at,
                    )
                )
                continue
            matched = self._break_near(msn, span)
            if (
                matched is not None
                and matched.declared_s is not None
                and info.break_duration_s is not None
            ):
                delta = matched.declared_s - info.break_duration_s
                if abs(delta) > thresholds.ad_break_duration_tolerance_s:
                    findings.append(
                        R.ADS_CUE_DURATION.raise_finding(
                            f"The SCTE-35 {info.command_name} in segment {msn} on "
                            f"{self.variant} declares a break of {info.break_duration_s:.1f} s "
                            f"and the playlist cue at media sequence {matched.start_msn} "
                            f"declares {matched.declared_s:.1f} s, a difference of "
                            f"{delta:+.1f} s.",
                            evidence={
                                "variant": self.variant,
                                "inband": info.as_dict(),
                                "start_msn": matched.start_msn,
                                "declared_duration_s": matched.declared_s,
                            },
                            stream_layer=self.layer,
                            variant=self.variant,
                            at=at,
                        )
                    )
        self.pending_inband = waiting

        still: list[Break] = []
        for cue in self.pending_cues:
            before = range(cue.start_msn - span, cue.start_msn + 1)
            if any(self.samples.get(m) for m in before):
                continue  # an in-band splice was read at, or a preroll before, the CUE-OUT
            if all(m in self.samples and self.samples[m] is not None for m in before):
                findings.append(
                    R.ADS_CUE_MISSING_INBAND.raise_finding(
                        f"{self.variant} opens a break with EXT-X-CUE-OUT at media sequence "
                        f"{cue.start_msn}, and segments {cue.start_msn - span} to "
                        f"{cue.start_msn}, every one sampled and read, carry no SCTE-35 "
                        "splice that starts a break.",
                        evidence={
                            **cue.evidence(self.variant),
                            "sampled": list(before),
                            "span_segments": span,
                        },
                        stream_layer=self.layer,
                        variant=self.variant,
                        at=at,
                    )
                )
                continue
            if self.last_msn > cue.start_msn + CUE_WAIT_SPANS * max(span, 1):
                continue  # not every segment was sampled: not judged
            still.append(cue)
        self.pending_cues = still
        return findings

    def _prune(self) -> None:
        if len(self.segments) <= MAX_TRACKED_SEGMENTS:
            return
        keep_from = (self.last_msn or 0) - MAX_TRACKED_SEGMENTS
        self.segments = {m: s for m, s in self.segments.items() if m >= keep_from}
        self.samples = {m: s for m, s in self.samples.items() if m >= keep_from}
