"""Settings and analysis thresholds.

Every number a rule compares against lives here. Rules never inline a threshold: they
read it from `Thresholds` so the Settings tab can change behaviour without a code change.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from pydantic import AliasChoices, BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parent.parent


class UserAgentProfile(NamedTuple):
    """One Smart-TV client the analyzer can identify as."""

    label: str
    user_agent: str


# Every Tizen release TV Plus ships on, newest first, as the device sends it. A CDN or a
# packager can serve differently per User-Agent, so which one a run went out as is part of
# what the run measured — it is recorded in the result and stated in the report.
#
# **These strings are copied character for character from the device.** The 2.4 entry says
# `Linux` where every later one says `LINUX`, and `Tizen 2.4.0` where the others carry one
# decimal; both are correct and neither is to be tidied up.
USER_AGENT_PROFILE_TABLE: dict[str, UserAgentProfile] = {
    "tizen10": UserAgentProfile(
        "Tizen 10.0 (2026)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 10.0) AppleWebKit/537.36 "
        "(KHTML, like Gecko) 130.0.6723.116/10.0 TV Safari/537.36",
    ),
    "tizen9": UserAgentProfile(
        "Tizen 9.0 (2025)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 9.0) AppleWebKit/537.36 "
        "(KHTML, like Gecko) 120.0.6099.5/9.0 TV Safari/537.36",
    ),
    "tizen8": UserAgentProfile(
        "Tizen 8.0 (2024)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 8.0) AppleWebKit/537.36 "
        "(KHTML, like Gecko) 108.0.5359.1/8.0 TV Safari/537.36",
    ),
    "tizen7": UserAgentProfile(
        "Tizen 7.0 (2023)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 7.0) AppleWebKit/537.36 "
        "(KHTML, like Gecko) 94.0.4606.31/7.0 TV Safari/537.36",
    ),
    "tizen65": UserAgentProfile(
        "Tizen 6.5 (2022)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.5) AppleWebKit/537.36 "
        "(KHTML, like Gecko) 85.0.4183.93/6.5 TV Safari/537.36",
    ),
    "tizen6": UserAgentProfile(
        "Tizen 6.0 (2021)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.0) AppleWebKit/537.36 "
        "(KHTML, like Gecko) 76.0.3809.146/6.0 TV Safari/537.36",
    ),
    "tizen55": UserAgentProfile(
        "Tizen 5.5 (2020)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 5.5) AppleWebKit/537.36 "
        "(KHTML, like Gecko) 69.0.3497.106.1/5.5 TV Safari/537.36",
    ),
    "tizen5": UserAgentProfile(
        "Tizen 5.0 (2019)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 5.0) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Version/5.0 TV Safari/537.36",
    ),
    "tizen4": UserAgentProfile(
        "Tizen 4.0 (2018)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 4.0) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Version/4.0 TV Safari/537.36",
    ),
    "tizen3": UserAgentProfile(
        "Tizen 3.0 (2017)",
        "Mozilla/5.0 (SMART-TV; LINUX; Tizen 3.0) AppleWebKit/538.1 "
        "(KHTML, like Gecko) Version/3.0 TV Safari/538.1",
    ),
    "tizen24": UserAgentProfile(
        "Tizen 2.4 (2016)",
        "Mozilla/5.0 (SMART-TV; Linux; Tizen 2.4.0) AppleWebKit/538.1 "
        "(KHTML, like Gecko) Version/2.4.0 TV Safari/538.1",
    ),
    # Not a television. Kept for the comparison an analyst runs when a CDN is suspected of
    # serving Smart-TV clients differently.
    "desktop": UserAgentProfile(
        "Desktop Chrome (comparison)",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    ),
}

# The profile a job uses when nothing else says otherwise. A deployment changes this in
# Settings, which is read through `default_ua_profile()`; this is the fallback when no
# setting has been stored.
DEFAULT_UA_PROFILE = "tizen10"

USER_AGENT_PROFILES: dict[str, str] = {
    key: profile.user_agent for key, profile in USER_AGENT_PROFILE_TABLE.items()
}

TIZEN_USER_AGENT = USER_AGENT_PROFILES[DEFAULT_UA_PROFILE]


class VpbMode(str, Enum):
    """Virtual Player Buffer sensitivity."""

    STRICT = "STRICT"
    NORMAL = "NORMAL"
    OUTAGE_ONLY = "OUTAGE_ONLY"


# The product's name, as a page, a report and an alert print it. Package, service and database
# names keep `rba`: renaming those would move a deployment's files, units and schema.
PRODUCT_NAME = "StreamLens"


class Thresholds(BaseModel):
    """Analysis thresholds (§6.1). Persisted in the DB, editable in the Settings tab."""

    rebuffer_ratio_threshold: float = 0.25
    cross_variant_msn_error_spread: int = 5
    # A packager publishes each rendition a moment apart, so even in one poll round one rung
    # can carry a discontinuity the next has not published yet. Past this spread the ladder
    # disagrees by more than publication order can account for.
    cross_variant_dsn_tolerance: int = 2
    # Renditions are polled together in rounds; a cross-variant rule (SEQ-008 to SEQ-012,
    # AV-003) is recorded only once it has fired in this many consecutive rounds, so a rung
    # caught mid-publication in one round is not reported as a ladder that disagrees.
    cross_variant_confirm_rounds: int = 2
    # Two rungs' EXTINF for the same media sequence number may differ by this much (encoder
    # rounding, frame or audio-frame alignment) before SEQ-010 reads them as different.
    cross_variant_duration_tolerance_s: float = 0.1
    # SEQ-012: the most two rungs' program date time may differ at the same media sequence.
    cross_variant_pdt_tolerance_s: float = 1.0
    # ADS-005: how far a break's delivered EXTINF total, CUE-OUT to CUE-IN, may differ from the
    # duration its CUE-OUT declares. ADS-009 uses the same allowance between the in-band
    # SCTE-35 break duration and the playlist cue.
    ad_break_duration_tolerance_s: float = 1.0
    # ADS-007 / ADS-008: how many segments apart an in-band SCTE-35 splice and a playlist cue may
    # sit and still be one signal. A splice is carried at, or a preroll before, the break.
    ad_cue_match_segments: int = 3
    # AUD-007: how far audio may move against video across a run of matched pairs on a demuxed
    # rung — the larger of the floor and the fraction of the span measured.
    av_drift_min_s: float = 0.5
    av_drift_fraction: float = 0.02
    stale_playlist_factor: float = 1.5
    download_ratio_warn: float = 0.5
    download_ratio_error: float = 1.0
    ttfb_budget_ms: int = 1500
    bandwidth_overshoot_tolerance: float = 0.10
    extinf_vs_actual_tolerance_s: float = 0.1
    pts_gap_tolerance_ms: int = 50
    av_skew_normal_ms: int = 40
    av_skew_error_ms: int = 200
    tiny_segment_bytes: int = 32768
    min_live_window_multiple: int = 3
    lowest_rung_max_kbps: int = 800
    max_adjacent_rung_ratio: float = 2.0
    playlist_cache_max_age_factor: float = 0.5
    request_timeout_s: float = 5.0
    segment_extinf_max_ratio_to_td: float = 1.5
    segment_extinf_absolute_max_s: float = 120.0
    av_pts_delta_critical_ms: int = 1000
    # A demuxed rung and its audio rendition are polled independently, so the audio segment
    # matching a video segment is often not published yet at the moment the video one is
    # sampled. The pair is held for this many playlist refreshes before it is given up on,
    # rather than measured against whichever audio segment happens to be there.
    av_pair_defer_refreshes: int = 3
    # How much of a video segment's own range an audio segment has to cover to be judged the
    # same moment on the timeline, as a fraction of that segment's length. Audio and video are
    # segmented on their own boundaries, so a pair that shares a media sequence number still
    # starts a fraction of a second apart by design — but the segment *before* the right one
    # also touches it, at its boundary, and shares milliseconds. Measuring against that one
    # reports a skew of exactly one segment duration on a stream that is in step.
    av_pair_min_overlap_fraction: float = 0.5
    master_repoll_interval_s: int = 20
    # A packager recomputes BANDWIDTH and AVERAGE-BANDWIDTH per poll, so a small drift is
    # ordinary. Past this fraction the declared rate no longer describes the rung and ABR
    # picks against a figure that is not true.
    bandwidth_variation_tolerance: float = 0.05

    # Virtual Player Buffer.
    #
    # Plus Player's multiqueue is bounded by a byte cap and a time cap together, and the
    # smaller one binds: at 7.5 Mbit/s the FHD cap of 3 MB is 3.2 s of media, nowhere near
    # its 15 s. The profile is chosen from the tallest rung the ladder offers — a ladder
    # topping out at 1080p is FHD, one reaching 2160p is UHD.
    # The byte caps are implemented and configurable, and applied only when this is on.
    # Taken literally they say a healthy 1080p channel underruns every segment — 3 MB is
    # 3.2 s at 7.5 Mbit/s, less than one segment — which is not what devices do. Section 2
    # of the player document lists `OutputMgr` as a separate queue holding downloaded
    # segments, so the byte figures describe the decoder-side multiqueue rather than the
    # buffer that governs rebuffering. The time figures are applied; these wait on the
    # player team confirming which queue they size.
    vpb_apply_byte_caps: bool = False
    vpb_fhd_total_mb: float = 3.0
    vpb_fhd_total_s: float = 15.0
    vpb_uhd_total_mb: float = 60.0
    vpb_uhd_total_s: float = 15.0
    vpb_uhd_min_height: int = 2160
    # Multiqueue watermarks, as fractions of the profile total. Startup fills to the lower
    # one so playback begins quickly; a resume after an underrun fills to the higher one so
    # it does not empty again immediately.
    vpb_startup_fraction: float = 0.33
    vpb_resume_fraction: float = 0.66
    vpb_low_watermark_fraction: float = 0.01
    vpb_mode: VpbMode = VpbMode.NORMAL
    vpb_outage_threshold_s: float = 2.0

    # CASCADA rebuffering data.
    #
    # CASCADA reports `rebuffering_ratio` in percent — a value of 0.159 is 0.159% — which is
    # not the same quantity as `rebuffer_ratio_threshold` above, a fraction where 0.25 means
    # 25%. The two are a hundredfold apart, so the field metric carries its own threshold and
    # the comparison lives in one place, `app.cascada.series.is_above`.
    cascada_rebuffering_threshold_pct: float = 0.25
    # CASCADA error data: `errors` per minute, a count summed over every device, so it scales
    # with the audience and one number cannot mean the same thing for every channel. 0 draws
    # no threshold and states no above/below verdict; a team that has a number sets it here.
    cascada_error_threshold_per_min: float = 0.0
    # Week-on-week viewing time within this many percent either way reads "Constant" in the
    # batch report; past it, "Dropped" or "Increased" with the amount and the percentage.
    viewership_constant_band_pct: float = 10.0
    # The current window. CASCADA answers with this window tagged `origin` and the week before
    # it tagged `comparison`, which is what makes the week-over-week overlay possible.
    cascada_window_days: int = 7
    # A country scan is one call per channel, so the whole country is walked a few at a time.
    cascada_scan_concurrency: int = 4
    # How long a stored channel window is served before CASCADA is asked again.
    cascada_cache_ttl_minutes: int = 45
    # Historical (daily) rebuffering. A channel's historical average counts only when this many
    # of its 7 days carry a value; below it the channel is "insufficient data", neither flagged
    # nor passed.
    cascada_historical_min_days: int = 4
    # Channels per historical POST. The request takes a list, so a country is a handful of
    # calls; a batch that fails is retried channel by channel.
    cascada_historical_batch_size: int = 25
    # How long the channel → provider map read from CASCADA's channel-group list is kept. The
    # list is ~20 MB and changes rarely.
    cascada_provider_map_ttl_hours: int = 12

    incident_open_s: float = 10.0
    incident_clear_s: float = 60.0
    nth_segment_sampling_other_rungs: int = 3
    ladder_sweep_interval_s: int = 300

    # Evidence recording window around an incident, in seconds.
    evidence_window_s: float = 30.0
    # How much sampled media an evidence bundle may carry. A rung sampled in full for a day
    # is tens of gigabytes, so the store keeps a rolling window: the newest segments per
    # rendition, under one overall budget, with anything sampled during an incident evicted
    # last. A bundle states how many segments it holds and how many were dropped.
    #
    # **This budget is per job, and aging runs record evidence by default.** The analyzer's
    # worst case is therefore `evidence_max_bytes * rba_max_concurrent_jobs` held in memory —
    # 480 MB at these defaults and twenty concurrent jobs. Raise it only against the memory
    # the host actually has.
    evidence_max_bytes: int = 24 * 1024 * 1024
    # Twelve segments of a six-second rung is just over a minute of each rendition, which is
    # long enough to carry an incident and its approach.
    evidence_segments_per_rendition: int = 12

    # Stream recording. Aging records incident clips only: segments older than the pre-roll
    # are deleted unless an incident spans them, and an incident keeps the pre-roll before it
    # and the post-roll after it.
    recording_preroll_s: float = 120.0
    recording_postroll_s: float = 60.0

    # The analyzer's own timing (INFO-007). A supervisor wake this much later than its one
    # second means the event loop was held and every poll and fetch behind it was late.
    selfcheck_loop_lag_ms: float = 1000.0

    # Tizen segment retry policy modelled by the Virtual Player Buffer.
    segment_retry_attempts: int = 2
    segment_retry_backoff_s: float = 0.5


@dataclass(frozen=True)
class Environment:
    """One deployment: the origin its UI is served from and whether SMS logs visitors in."""

    name: str
    origin: str
    login_required: bool
    cors_origins: tuple[str, ...]


# Domains are not secrets, so they live here; `.env` names the row and can override a value.
ENVIRONMENTS: dict[str, Environment] = {
    "local": Environment(
        "local",
        "http://127.0.0.1:5173",
        False,
        (
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8080",
            "http://localhost:8080",
        ),
    ),
    "dev": Environment(
        "dev",
        "https://dev-sridce.samsungcloud.tv",
        True,
        ("https://dev-sridce.samsungcloud.tv",),
    ),
    "stg": Environment(
        "stg",
        "https://stg-sridce.samsungcloud.tv",
        True,
        ("https://stg-sridce.samsungcloud.tv",),
    ),
    "prd": Environment(
        "prd",
        "https://sridtvplus-sms.samsungcloud.tv",
        True,
        ("https://sridtvplus-sms.samsungcloud.tv",),
    ),
}


class Settings(BaseSettings):
    """Process configuration. Values come from `backend/.env`, which is git-ignored."""

    model_config = SettingsConfigDict(
        env_file=(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        env_prefix="",
    )

    db_engine: str = Field(default="sqlite")
    db_host: str = Field(default="")
    db_port: int = Field(default=0)
    db_user: str = Field(default="")
    db_password: str = Field(default="")
    db_name: str = Field(default="rba")
    db_table_prefix: str = Field(default="")

    # Where this deployment runs: local, dev, stg or prd (`ENVIRONMENTS` below). It decides
    # the site's origin, whether the SMS login is checked, and where a refused visitor is sent.
    rba_env: str = "local"
    rba_host: str = "127.0.0.1"
    rba_port: int = 8010
    # Overrides of the environment's own values; empty takes the table's.
    rba_public_origin: str = ""
    rba_cors_origins: str = ""

    # The SMS login (`app/auth.py`). The check forwards the visitor's own SMS cookie, so no
    # credential of ours is involved; the base URL overrides the environment's SMS origin.
    rba_sms_base_url: str = ""
    rba_sms_cookie_name: str = "cnamet"
    rba_sms_verify_path: str = "/sms/v1/auth/isAuthenticated"
    rba_sms_timeout_s: float = 10.0
    # isAuthenticated reads the token from this header as well as the cookie, and refuses
    # (403) a call without it or without the `Menu` header SMS's own pages send.
    rba_sms_token_header: str = "X-Access-Token"
    rba_sms_menu: str = "Login"
    # A token is trusted until its own `exp`; one without a readable `exp` for this long.
    rba_sms_auth_fallback_s: int = 4 * 3600
    # Re-ask SMS sooner than `exp` (seconds); 0 keeps a verdict until the token expires.
    rba_sms_auth_max_cache_s: int = 0
    # How long a token SMS refused is refused without asking again.
    rba_sms_auth_refused_cache_s: int = 60
    # Who may use StreamLens among SMS's users: `getUserRoles` lists the SMS menu headers a user
    # has, and only a user holding this one is let in. Empty lets every signed-in user in.
    rba_sms_roles_path: str = "/sms/v1/roles/getUserRoles"
    rba_sms_required_header: str = "Settings"
    # The SMS home page: the rail's Home and Logout, and where a refused user is sent.
    rba_sms_home_path: str = "/portalOptions"

    rba_data_dir: Path = BACKEND_ROOT / "var"
    rba_reports_dir: Path = BACKEND_ROOT / "var" / "reports"
    rba_evidence_dir: Path = BACKEND_ROOT / "var" / "evidence"

    # Where a rendered report lives: "database" keeps the bytes in the reports table and
    # writes nothing to disk; "both" also mirrors a copy into RBA_REPORTS_DIR. Evidence and
    # bulk archives are built in memory and streamed either way.
    # "storage" puts the bytes in object storage (RBA_STORAGE_BACKEND) and keeps the row as the
    # index, which is what production uses.
    # "auto" (the default): "storage" outside RBA_ENV=local, so a deployed instance keeps no
    # report bytes in MySQL, and "database" on a developer's machine.
    rba_report_storage: str = "auto"

    rba_max_concurrent_jobs: int = 20
    rba_bulk_default_concurrency: int = 5
    rba_per_host_connections: int = 8
    # How long everything a run, a batch or a scan leaves is kept: the run and its findings,
    # samples, poll log, reports, recordings and archives, batches, CASCADA samples — in the
    # database, on local disk, and in object storage. Settings → Preferences can change it at
    # runtime (`app/jobs/retention.py::retention_days`).
    rba_retention_days: int = 30
    # Optional overrides, 0 = RBA_RETENTION_DAYS. `sample` is the raw measurements and an
    # ordinary poll; `pinned` is what a finding or an incident points at.
    rba_sample_retention_days: int = 0
    # The poll log: every playlist fetch of every run, bodies compressed and stored once per
    # distinct content. A poll a finding fired on or an incident spanned is pinned.
    rba_manifest_log: bool = True
    rba_pinned_retention_days: int = 0

    # Stream recordings: segment files written to disk, the one thing the analyzer host
    # keeps, because video does not belong in a database row. Bounded by a quota and purged
    # with the samples; a recording that was pinned (an aging incident clip) follows the
    # pinned retention.
    rba_recordings_dir: Path = BACKEND_ROOT / "var" / "recordings"
    rba_recordings_quota_gb: float = 200.0

    rba_log_level: str = "INFO"

    # Object storage for what a run produces as files: report bytes, recordings and the
    # archives a finished run leaves (network log, evidence, recording). "local" writes them
    # under RBA_STORAGE_DIR, for development; "s3" writes them to RBA_S3_BUCKET, laid out one
    # folder per channel (`app/storage/keys.py`). Credentials come from the IAM role the host
    # runs as — never from this file. Downloads go through the CloudFront distribution in
    # RBA_CDN_BASE_URL when one is set, signed when RBA_CDN_KEY_PAIR_ID is set.
    rba_storage_backend: str = "local"
    rba_storage_dir: Path = BACKEND_ROOT / "var" / "storage"
    rba_s3_bucket: str = ""
    rba_s3_prefix: str = ""
    rba_s3_region: str = ""
    # Only for an S3-compatible endpoint (MinIO in a test rig); empty for AWS.
    rba_s3_endpoint_url: str = ""
    rba_cdn_base_url: str = ""
    rba_cdn_key_pair_id: str = ""
    # A path to the CloudFront signing key (PEM) on this host, never the key itself.
    rba_cdn_private_key: str = ""
    rba_cdn_url_ttl_s: int = 3600
    # Off: every download is read from storage and streamed by this server, so the browser only
    # ever sees this deployment's own address and the CloudFront domain is never exposed. On:
    # a download is answered with a redirect to a (signed) CloudFront URL, which keeps large
    # files off the load balancer but shows the browser the CDN's address.
    rba_cdn_downloads: bool = False
    # A realtime or aging run files its HTML and PDF report in the Reports tab when it ends.
    rba_auto_reports: bool = True
    # Write a finished run's network log, evidence and recording archives to storage, so a
    # download is a file in the bucket rather than an archive rebuilt on request.
    rba_archive_artifacts: bool = True

    # Database connection pool. Every running job writes samples through it, so it is sized
    # for RBA_MAX_CONCURRENT_JOBS plus the API, not left at the driver's default of five.
    rba_db_pool_size: int = 20
    rba_db_max_overflow: int = 20
    rba_db_pool_timeout_s: float = 30.0

    # Running more than one instance: a job is run by the instance holding its lease, renewed
    # every third of this period. A lease that lapses — its instance stopped — is taken over by
    # another instance, which resumes the job. Empty instance id means hostname and process id.
    rba_instance_id: str = ""
    rba_job_lease_s: int = 60

    # Encrypts the secrets operators store through the Settings tab (the CASCADA session, the
    # alert webhook) before they reach the settings table. A Fernet key; generate one with
    # `python -m app.cli secret-key`. Empty stores them as they are.
    rba_secrets_key: str = ""

    # CASCADA. The session cookies belong in `backend/.env`, never in git; `.env.example`
    # carries the names with empty values. An operator can paste a session in the Settings
    # tab instead, which is stored in the settings table rather than on disk.
    cascada_base_url: str = "https://cascada.samsungcloud.tv"
    cascada_sessionid: str = ""
    cascada_csrftoken: str = ""
    # `limit` is computed from the window the call asks for; this is the headroom added on
    # top, so a window that grows by a few minutes between the request and the answer is
    # still served whole.
    cascada_row_limit_margin: int = 600
    cascada_timeout_s: float = 60.0

    # The channel catalogue. `dataplus` or `osb`; the value stored in Settings → Catalogue
    # outranks this one (`app/tvplus/sources.py`). OSB is read with a short-lived atoken that
    # the token service issues against a service key: the key is a credential and belongs in
    # `backend/.env` only, never in git. The device values are the fixed ones the content-list
    # endpoint expects from a server-side caller, not secrets. `orb` is read as `osb`, the
    # name an earlier build mistakenly used.
    rba_catalogue_source: str = "osb"
    # How the Realtime preview reaches the stream (`app/preview.py`): direct-first, direct-only
    # or proxy. Settings -> Preferences outranks it.
    rba_preview_delivery: str = "direct-first"
    rba_osb_token_url: str = "https://sas-token.samsungqbe.com/sas/dummy/atoken"
    rba_osb_service_id: str = "sms"
    # RBA_ORB_SERVICE_KEY is the name an earlier build read; a .env still carrying it works.
    rba_osb_service_key: str = Field(
        default="",
        validation_alias=AliasChoices("rba_osb_service_key", "rba_orb_service_key"),
    )
    rba_osb_token_expiry_minutes: int = 30
    # The content list names the schedule zips; the latest one holds every channel. New keys
    # on purpose: an older .env pins RBA_ORB_US_URL / RBA_ORB_EU_URL to the retired endpoint.
    rba_osb_us_content_url: str = (
        "https://osb-ussvc-v2.samsungqbe.com/ontv/connected/channel/v2/all_content_list"
    )
    rba_osb_eu_content_url: str = (
        "https://osb-eusvc-v2.samsungqbe.com/ontv/connected/channel/v2/all_content_list"
    )
    rba_osb_caller: str = "slive-provider-daemon"
    rba_osb_duid: str = "1234"
    rba_osb_smarttvclient: str = "abc"
    rba_osb_cache_control: str = "true"
    rba_osb_timeout_s: float = 30.0
    # The largest schedule JSON a zip may unpack to; a bigger member is refused unread.
    rba_osb_schedule_max_bytes: int = 200 * 1024 * 1024

    # DRM. The CPIX credentials are a filesystem path or an HTTPS URL, never key material:
    # `.env.example` carries the names with empty values, and an operator sets them either
    # there or in Settings → DRM, which stores them in the settings table. Nothing about DRM
    # is per-channel — a protected playback URL is pasted into Realtime, Aging, Bulk or a
    # batch exactly like a clear one.
    rba_drm_enabled: bool = True
    cpix_endpoint: str = ""
    cpix_client_cert: str = ""
    cpix_client_key: str = ""
    cpix_server_cert: str = ""
    cpix_content_id: str = "rba"
    # The Widevine licence server the player acquires a licence from, relayed by
    # `POST /api/drm/license` so a browser never has to reach it directly.
    drm_license_url: str = ""

    @property
    def environment(self) -> Environment:
        """This deployment's row of `ENVIRONMENTS`; an unknown name is refused at startup."""
        name = self.rba_env.strip().lower()
        if name not in ENVIRONMENTS:
            choices = ", ".join(ENVIRONMENTS)
            raise ValueError(f"RBA_ENV={self.rba_env!r}; expected one of {choices}.")
        return ENVIRONMENTS[name]

    @property
    def site_origin(self) -> str:
        """The origin the UI is served from, e.g. https://dev-sridce.samsungcloud.tv."""
        return (self.rba_public_origin.strip() or self.environment.origin).rstrip("/")

    @property
    def sms_origin(self) -> str:
        return (self.rba_sms_base_url.strip() or self.environment.origin).rstrip("/")

    @property
    def login_required(self) -> bool:
        return self.environment.login_required

    @property
    def login_url(self) -> str:
        """Where a visitor without a valid SMS login is sent: the SMS home page."""
        return f"{self.sms_origin}/"

    @property
    def home_url(self) -> str:
        """The SMS home page, e.g. https://sridtvplus-sms.samsungcloud.tv/portalOptions."""
        path = self.rba_sms_home_path.strip() or "/"
        return f"{self.sms_origin}{path if path.startswith('/') else '/' + path}"

    @property
    def cors_origins(self) -> list[str]:
        configured = [o.strip() for o in self.rba_cors_origins.split(",") if o.strip()]
        return configured or list(self.environment.cors_origins)

    @property
    def database_url(self) -> str:
        """Async SQLAlchemy URL. Credentials stay in the environment; this is never logged."""
        from urllib.parse import quote_plus

        engine = self.db_engine.lower()
        if engine in ("sqlite", ""):
            self.rba_data_dir.mkdir(parents=True, exist_ok=True)
            return f"sqlite+aiosqlite:///{self.rba_data_dir / 'rba.db'}"
        pwd = quote_plus(self.db_password)
        if engine in ("mysql", "mariadb"):
            driver = "aiomysql"
            return f"mysql+{driver}://{self.db_user}:{pwd}@{self.db_host}:{self.db_port}/{self.db_name}"
        if engine in ("postgres", "postgresql"):
            return (
                f"postgresql+asyncpg://{self.db_user}:{pwd}@"
                f"{self.db_host}:{self.db_port}/{self.db_name}"
            )
        raise ValueError(f"Unsupported DB_ENGINE: {self.db_engine}")

    @property
    def server_database_url(self) -> str:
        """URL without a database name, used once to create the `rba` database."""
        from urllib.parse import quote_plus

        engine = self.db_engine.lower()
        pwd = quote_plus(self.db_password)
        if engine in ("mysql", "mariadb"):
            return f"mysql+aiomysql://{self.db_user}:{pwd}@{self.db_host}:{self.db_port}"
        if engine in ("postgres", "postgresql"):
            return (
                f"postgresql+asyncpg://{self.db_user}:{pwd}@{self.db_host}:{self.db_port}/postgres"
            )
        raise ValueError(f"Unsupported DB_ENGINE: {self.db_engine}")

    def table_name(self, base: str) -> str:
        return f"{self.db_table_prefix}{base}"

    @property
    def report_storage(self) -> str:
        """Where report bytes go, with `auto` resolved for this environment."""
        chosen = self.rba_report_storage.strip().lower()
        if chosen in ("", "auto"):
            return "database" if self.environment.name == "local" else "storage"
        return chosen

    @property
    def reports_on_disk(self) -> bool:
        """True when a rendered report is also mirrored into RBA_REPORTS_DIR."""
        return self.report_storage in ("disk", "both")

    @property
    def sample_retention_days(self) -> int:
        return self.rba_sample_retention_days or self.rba_retention_days

    @property
    def pinned_retention_days(self) -> int:
        return self.rba_pinned_retention_days or self.rba_retention_days

    @property
    def reports_in_database(self) -> bool:
        """True when the report bytes are stored in the reports table."""
        return self.report_storage in ("database", "db", "both")

    @property
    def reports_in_storage(self) -> bool:
        """True when the report bytes go to object storage (local or S3)."""
        return self.report_storage in ("storage", "s3", "object")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


_thresholds = Thresholds()


def get_thresholds() -> Thresholds:
    """Current thresholds. Replaced at startup by the values stored in the DB."""
    return _thresholds


def set_thresholds(new: Thresholds) -> Thresholds:
    global _thresholds
    _thresholds = new
    return _thresholds


# The profile every job starts with, replaced at startup and on save by what Settings holds.
# It lived as a hardcoded literal in five places, so the Settings selection was stored and
# never read: changing it changed nothing. One value, one reader.
_default_ua_profile = DEFAULT_UA_PROFILE


def default_ua_profile() -> str:
    """The User-Agent profile a job uses unless it names another one."""
    return _default_ua_profile


def set_default_ua_profile(profile: str) -> str:
    """Adopt the stored default. A profile the table no longer declares is refused.

    A stale id must not silently become somebody else's User-Agent, for the same reason a
    stale rule-severity override is dropped rather than carried onto whichever rule takes
    that identifier next.
    """
    global _default_ua_profile
    _default_ua_profile = profile if profile in USER_AGENT_PROFILE_TABLE else DEFAULT_UA_PROFILE
    return _default_ua_profile
