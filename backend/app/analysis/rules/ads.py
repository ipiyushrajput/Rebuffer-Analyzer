"""SSAI and ad-splice detectors."""

from __future__ import annotations

from typing import Any

from app.analysis.rules import catalogue as R
from app.analysis.rules.base import Finding, StreamLayer
from app.config import Thresholds
from app.hls.playlist import MediaPlaylist
from app.hls.uri import host_of


def check_cue_windows(
    playlist: MediaPlaylist,
    *,
    variant: str,
    layer: StreamLayer,
    thresholds: Thresholds,
) -> list[Finding]:
    """The ad breaks one playlist shows, judged as if it were the only poll of a run.

    A run follows its breaks across polls with `AdBreakTracker`; this is the same walk over a
    single window, for a playlist read on its own.
    """
    from app.analysis.ad_breaks import AdBreakTracker

    return AdBreakTracker(variant=variant, layer=layer).observe(playlist, thresholds=thresholds)


def check_ad_delivery(
    *,
    content_host_p95_ms: float,
    ad_host_p95_ms: float,
    ad_host: str,
    content_host: str,
    variant: str,
    layer: StreamLayer,
    factor: float = 1.5,
) -> Finding | None:
    if content_host_p95_ms <= 0 or ad_host_p95_ms <= content_host_p95_ms * factor:
        return None
    return R.ADS_HOST_SLOW.raise_finding(
        f"Ad segments from {ad_host} return their first byte at a 95th percentile of "
        f"{ad_host_p95_ms:.0f} ms while content segments from {content_host} return at "
        f"{content_host_p95_ms:.0f} ms.",
        evidence={
            "ad_host": ad_host,
            "content_host": content_host,
            "ad_p95_ms": ad_host_p95_ms,
            "content_p95_ms": content_host_p95_ms,
        },
        stream_layer=layer,
        variant=variant,
    )


def check_creative_configuration(
    *,
    content_sps: dict[str, Any] | None,
    ad_sps: dict[str, Any] | None,
    content_audio: dict[str, Any] | None,
    ad_audio: dict[str, Any] | None,
    variant: str,
    layer: StreamLayer,
    msn: int,
) -> Finding | None:
    """A creative encoded differently from the rung it is spliced into."""
    differences: dict[str, list[Any]] = {}
    for key in ("resolution", "profile", "level", "max_num_ref_frames"):
        before = (content_sps or {}).get(key)
        after = (ad_sps or {}).get(key)
        if before is not None and after is not None and before != after:
            differences[key] = [before, after]
    for key in ("sample_rate", "channel_config", "aot"):
        before = (content_audio or {}).get(key)
        after = (ad_audio or {}).get(key)
        if before is not None and after is not None and before != after:
            differences[f"audio_{key}"] = [before, after]

    if not differences:
        return None
    return R.ADS_CREATIVE_MISMATCH.raise_finding(
        f"The creative spliced at media sequence {msn} on {variant} differs from the content: "
        + ", ".join(f"{k} {v[0]} -> {v[1]}" for k, v in differences.items())
        + ".",
        evidence={"variant": variant, "msn": msn, "differences": differences},
        stream_layer=layer,
        variant=variant,
    )


def ad_host_of(uri: str, content_host: str) -> str | None:
    """The host of an ad segment, when it differs from the content host."""
    host = host_of(uri)
    return host if host and host != content_host else None
