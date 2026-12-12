# StreamLens (RBA) — Samsung TV Plus stream analyzer — project memory

Internal platform for the Samsung TV Plus stream quality team. The product name is
**StreamLens** (`PRODUCT_NAME` in `app/config.py`, the browser tab, the rail, the reports and
the alerts); the package, the service units, the database and the CLI keep `rba`. It analyses linear HLS
channels end to end and produces a channel-wise report naming the exact defect, the
evidence, the responsible party, and the fix.

## Non-negotiables

1. **TLS verification is disabled on every outbound fetch** (`verify=False` in httpx).
   The urllib3 `InsecureRequestWarning` is suppressed once, in `app/net/fetcher.py`.
   `app/net/tls_inspect.py` still inspects and reports the certificate chain — disabling
   verification must never hide a finding.
2. **URLs are used verbatim.** Every query parameter (tokens, `ads.*`, session IDs) is
   preserved. Redirects are followed **manually** so each hop, status, header and timing
   is recorded. Child and segment URIs resolve against the **final post-redirect URL**,
   never the original. A `|COMPONENT=HLS` suffix is stripped before the request.
   See `app/net/fetcher.py` and `app/hls/uri.py`.
3. **Deterministic verdicts only.** No "may be", "might", "possibly", "likely", "appears
   to". Every finding is a rule that fired on measured evidence and states: exact error,
   exact evidence, root cause, owner, fix. `tests/test_forbidden_words.py` fails the build
   if hedging words enter rule text or report templates.
4. **No AI attribution in git.** No `Co-Authored-By: Claude`, no "Generated with Claude
   Code", no session links — in commits, PR bodies, README, or code comments. Enforced by
   `.claude/settings.json`, `.githooks/commit-msg`, and a post-push `git log` check.
5. **Secrets never enter git.** DB credentials live only in `backend/.env` (git-ignored).
   `backend/.env.example` carries variable names with empty values.

## Commands

```
make dev          # backend (uvicorn --reload) + frontend (vite) together
make backend      # backend only, port from RBA_PORT (default 8010)
make frontend     # frontend only, port 5173
make test         # pytest + vitest
make lint         # ruff + mypy + eslint + tsc --noEmit
make build        # frontend production build + backend wheel
make up / make down   # docker compose
make rules        # regenerate docs/RULES.md from the rule registry
make migrate      # alembic upgrade head
make serve        # build the bundle, serve it on :8080 with the backend (no nginx)
make analyse URL=… ARGS="…"   /   make diagnose URL=…
```

On an Ubuntu server (22.04 / 24.04), as root, from the checkout:

```
deploy/prereqs-ubuntu.sh            # Python 3.12+, Node 22, nginx 1.30.7, ffmpeg, rsync, mysql-client
deploy/install.sh                   # one machine: /opt/rba + systemd rba-backend + nginx :8080
deploy/install.sh --role backend                        # two machines: the backend one
deploy/install.sh --role frontend --backend IP:8010     # two machines: the nginx one
deploy/install.sh --role frontend --backend IP:8010 --snippet-only   # inside a site owning /
```

Re-running any of them is an upgrade.

**nginx is exactly 1.30.7 and Python is 3.12 or newer.** `prereqs-ubuntu.sh` installs
`NGINX_VERSION` from nginx.org's repository (pinned, `apt-mark hold`), replacing an nginx at any
other version — downgrades included — after backing `/etc/nginx` up to `/var/backups`, and puts
the machine's own configuration back over the package's, because nginx.org's `nginx.conf` has no
`sites-enabled` include and the frontend machine serves other sites. `install.sh` refuses a
frontend on any other nginx and rebuilds a venv older than 3.12. The Docker images, CI,
`pyproject.toml` and the Windows scripts state the same versions.

**The database is ready before the backend starts.** `install.sh` runs
`python -m app.cli create-database` (`session.prepare_database()`: `CREATE DATABASE IF NOT
EXISTS` for `DB_NAME` and nothing else on the server, sharing the one statement with the
backend's own `ensure_database()`), then `alembic upgrade head`, then starts the service, and
stops when either step fails. A backend started on a database the migrations did not build
fills it with `create_all` and no `alembic_version`, and every later migration then fails on
the first table — STG's first install did exactly that. A `DB_NAME` holding tables but no
`alembic_version` is refused with the tables named: another application's database, or one
built outside the migrations. The MySQL server is shared, so `DB_NAME` is StreamLens's alone;
`DB_TABLE_PREFIX` is not a substitute, since the migrations create the unprefixed names.

`install.sh` never replaces `/opt/rba/backend/.env`, installs Chromium into `/opt/rba/browsers`
(the unit sets `PLAYWRIGHT_BROWSERS_PATH`; `ProtectHome` hides root's cache), builds the
frontend for `/streamlens/` without an API base so it calls `/streamlens/api` on its own origin, and stops when `nginx -t`
fails.

On Windows the same tasks run through PowerShell, since there is no `make`:

```
deploy\windows\setup.cmd -Dev       # venv, backend, Playwright, node_modules, .env
deploy\windows\rba.cmd dev          # backend :8010 + Vite dev server :5173
deploy\windows\rba.cmd serve        # build the bundle, serve it on :8080 with the backend
deploy\windows\rba.cmd test|lint|build|rules|migrate|analyse|clean|help
```

`rba.cmd` mirrors the Makefile target for target; add a target to one and add it to the
other. Both installers refuse port 8001, and `tests/test_deploy_scripts.py` fails the build
if either stops doing so. Setup for every platform is documented in `docs/SETUP.md`.

Backend CLI for headless use:

```
python -m app.cli analyse <url> --duration 5m --html out.html
python -m app.cli diagnose <url>              # why sampling measured what it measured
python -m app.cli rules --markdown            # rule catalogue
```

## Layout

```
backend/app/
  api/        REST routers (realtime, catalogue, channels, aging, bulk, batch, reports,
              proxy, drm, settings, health)
  ws/         WebSocket hub + typed message schemas
  jobs/       job manager, persistence, resume-on-restart
  net/        fetcher (manual redirects + timing split), dns, tls_inspect
  hls/        m3u8 master/media models, URI resolution, SCTE-35
  drm/        detect (system + KID), cpix (KeyOS key exchange), cenc (in-process CENC
              decryption), decrypt, context (per-run state), settings
  media/      ts, fmp4, h264_sps, hevc_sps, adts, ffprobe
  analysis/   collectors/, rules/, vpb.py, correlate.py, attribution.py, verdict.py
  reports/    Jinja2 templates + HTML/PDF renderers + escalation blocks
  bulk/       csv/xlsx/json parsing with column alias mapping
  db/         SQLAlchemy models, repository, session factory
  storage/    object storage: local disk or S3 behind CloudFront, per-channel key layout
  tvplus/     the live channel catalogue: country table, dbconnect mapping, row parser
  cascada/    the field metrics: auth, client, series, store, scan, exports, errors,
              historical (the daily source), providers (channel → provider map), sources
  batch/      the automated pipeline: settings, store, runner, scheduler, aging,
              correlate, summary, reporting, exports
frontend/src/
  tabs/       Realtime, AllChannels (the TV Plus catalogue), CascadaData (measured
              rebuffering), AutomatedBatch (Start + Playground), Channels (analysed
              channels), Aging, Bulk, Reports, Settings
  components/ Player, charts/, FindingCard, ManifestViewer, SequenceLadder
```

## Conventions

- Python 3.12+, `ruff` + `mypy --strict` on `app/`, `pytest` with `pytest-asyncio`.
- Every rule is declared in `app/analysis/rules/` and registered in the registry at import
  time. A rule carries `id`, `layer`, `severity`, `owner`, `title`, `root_cause`, `fix`,
  `rebuffer_impact`. Text is written in present-tense definite statements.
- **The declared severity is the product's; the override is the deployment's.** A team
  reassigns a rule in Settings → Rule catalogue rather than by editing `catalogue.py`.
  Overrides live under the `rule_severity` settings key, are applied once in
  `Rule.raise_finding` so every detector picks them up, and outrank a severity a detector
  computed for itself. `docs/RULES.md` and the CLI always print the declaration, the API
  prints both, and a report lists every reassignment in force in its appendix beside the
  thresholds — a reader of an escalation has to be able to see that a severity was changed.
  A stored override for a rule the catalogue no longer declares is dropped on load, never
  carried onto whichever rule takes that id next.
- **A pair rule runs only on a pair that was observed.** `check_segment_pair` compares the
  last *sampled* segment with the current one, and those are not always adjacent: a rung
  sampled every Nth segment never produces an adjacent pair, and a full rung misses one
  whenever a segment rolls out of the live window between polls. Every rule that asserts
  where one segment ends against where the **next** begins — the PTS gap, overlap, reset and
  rollover-split checks — is gated on `current.msn == previous.msn + 1`, because across a
  skip the missing segment's own duration reads as a gap of exactly that length. The skipped
  boundary is reported as `INFO-005` with the count, never dropped. A config-change check is
  not gated: a change observed across a skip is still a change.
- **A ladder is compared with itself one round at a time.** `LadderPoller`
  (`app/analysis/collectors/playlist_poller.py`) requests every rendition of a layer in the
  same round, and the cross-variant checks (SEQ-008 to SEQ-012, AV-003) run once per round on
  that round's snapshots — never on whatever each rendition fetched last, which was seconds
  apart and reported a packager publishing one rung before the next as a ladder that disagrees.
  A cross-variant finding is recorded only after `cross_variant_confirm_rounds` consecutive
  rounds. Per-rendition transitions allow what the time between polls explains: SEQ-007 the
  discontinuities that rolled off, SEQ-003 the advance `elapsed / target duration` accounts for,
  and a segment is matched by `uri_path` because CDNs re-sign the query on every response.
  The Realtime "MSN = out of sync (n)" / "DSN = out of sync (n)" badge, the banner above Child
  playlists and the pink `#EXT-X-MEDIA-SEQUENCE` / `#EXT-X-DISCONTINUITY-SEQUENCE` line are
  that same measurement, never a second comparison: `sequence.ladder_sync()` (live-edge MSN of
  the video rungs, `EXT-X-DISCONTINUITY-SEQUENCE` of every rendition, the most common value as
  the reference) is what SEQ-008 judges, the engine keeps each layer's latest round on
  `LayerContext.ladder_sync`, `/manifests` returns it, and the page marks a rung only once the
  spread has held for `cross_variant_confirm_rounds` — the thresholds are Settings', MSN ≥
  `cross_variant_msn_error_spread`, DSN > `cross_variant_dsn_tolerance`.
- **An ad break is followed from CUE-OUT to CUE-IN across polls, never judged one window at a
  time.** A 120 s break outlasts a five-segment window, so `app/analysis/ad_breaks.py`
  (`AdBreakTracker`, one per rendition on `LayerContext.ad_breaks`) keeps every segment seen by
  media sequence number and walks each once. `#EXT-X-CUE-OUT-CONT` is its own tag
  (`Segment.cue_out_cont`) and never opens a break; it once matched `startswith("#EXT-X-CUE-OUT")`
  and every window of CONT lines read as a new break. ADS-005 is judged only when the CUE-OUT and
  every segment to the CUE-IN were seen (the CUE-IN segment is content and not counted); a break
  the run joined mid-way is measured from its CONT's `ElapsedTime` for ADS-010 and never judged
  for duration. ADS-003 fires only where the segment source (host, or directory with numbers
  generalised) changes at a cue without EXT-X-DISCONTINUITY: cue tags around one encode are
  markers and need none, and a timestamp jump without one is SEG-008 / SEG-010. ADS-007 / 008 / 009
  compare in-band SCTE-35 with every ad marker (CUE-*, SCTE-35 DATERANGE, EXT-OATCLS-SCTE35,
  EXT-X-SCTE35, EXT-X-SPLICEPOINT-SCTE35) within `ad_cue_match_segments`, and only once every
  segment in the span was listed (007) or sampled and read (008). The tolerance is
  `ad_break_duration_tolerance_s`.
- **A rule judges the stream, not the sampler.** Anything sampled independently per rendition —
  every Nth segment, a trimmed index, a decrypt that failed, the end of the run — is excluded
  from a comparison rather than counted as absent: VID-007 compares MSNs every rung sampled,
  AUD-007 is the skew change across matched pairs, AUD-006 skips pending and unread segments,
  and the buffer model plays back only renditions sampled in full and stops where the sample
  budget did. `docs/FALSE_POSITIVE_AUDIT.md` lists every rule's standing.
- **A demuxed rung is not a rung missing its audio.** `app/analysis/layout.py` reads each
  variant's packaging off the master once, at bootstrap, and `LayerContext.layout` carries it
  to every check that asks what a segment is supposed to contain. A variant is demuxed only
  when its `AUDIO` group resolves to an `EXT-X-MEDIA:TYPE=AUDIO` entry **with a `URI`**: an
  entry without one is RFC 8216's spelling for audio riding in the video segments, so the
  attribute alone does not make a rung demuxed. `AUD-003` therefore asks the ladder, not the
  segment, and still fires on a muxed rung with nowhere else to carry its audio; a rung that
  is demuxed *and* carries audio itself is `AUD-010`, once per rung.
  On such a ladder no segment holds both tracks, so `app/analysis/av_pairing.py` pairs a video
  segment with the audio segment covering it — by **absolute media sequence number**, never by
  position in a sampled list, because one missed segment shifts every later position by one
  and reads as a skew of exactly one segment duration. A pair is measured only once the two
  overlap in time — by at least `av_pair_min_overlap_fraction` of the video segment's own
  length, because the segment *before* the right one touches it at its boundary and shares
  milliseconds; measuring against that one reported a skew of exactly one segment duration on
  a stream in step. **A missing number is not evidence that the two playlists number
  differently**, only that a segment was not sampled: the time fallback, and `INFO-006`, are
  licensed solely by a number both playlists carry for moments that do not overlap. A video
  segment whose audio never arrives produces no pair at all, and `AUD-006` reports it. `AUD-006` and
  `AUD-007` run once at the end over everything sampled.
- **Outside `local`, nothing under `/streamlens/` is served without a valid SMS login.**
  StreamLens has no login of its own; it opens from SMS, whose sign-in leaves the `cnamet`
  cookie (a JWT). nginx asks `GET /api/auth/verify` before the page, its assets, the API and
  the WebSockets (`auth_request`); `/streamlens/healthz` alone is open. `app/auth.py` asks SMS
  (`POST /sms/v1/auth/isAuthenticated` with that cookie plus the same token in `X-Access-Token`
  and `Menu: Login`, without which SMS answers 403 to a valid token; never SMS's own login
  APIs) **once per
  token** and trusts a Pass until the token's own `exp` — about four hours — so a signed-in
  user's clicks never reach SMS; a token whose `exp` has passed is refused without a call, a
  refusal is remembered for a minute, and an SMS that cannot answer is never remembered and
  never lets anyone in (it fails closed). The cache holds the token's SHA-256, never the token,
  and the token is never logged; every refusal logs its reason. The Cookie header is split by
  hand, never `SimpleCookie`, which silently stops at the first malformed cookie and loses
  `cnamet` behind it. An SMS logout does not revoke a token, so trusting it until
  `exp` is what SMS itself does. `cnamet` has no `SameSite` and no `HttpOnly`, so any API call
  other than GET/HEAD/OPTIONS whose `Origin` (else `Referer`) is not this deployment's is
  refused with 403 before SMS is asked (`auth.cross_site`); a caller sending neither header is
  left to the cookie check. `auth_request` accepts only 2xx/401/403, so the endpoint spells
  "SMS cannot answer" as 403 and the template turns it into 503; 401 redirects a page to the SMS
  sign-in page (`X-Login-URL`) and answers an API call with 401 JSON naming it, which
  `src/api/client.ts` follows. `AuthMiddleware` applies the same check to `/api` and `/ws`
  reaching the backend directly (exempt: the check itself, `/api/health*`, `/api/metrics`), and
  a WebSocket from another origin is refused. The rail's health poll runs once an hour
  (`HEALTH_POLL_MS`) and on focus.
- **A valid SMS login is not enough: StreamLens is for SMS users holding the `Settings` menu.**
  After `isAuthenticated` passes, `app/auth.py::_ask_roles` asks `GET /sms/v1/roles/getUserRoles`
  with the same token and headers and lets the user in only when `Result.headers[].headerName`
  lists `RBA_SMS_REQUIRED_HEADER` (default `Settings`; a service named Settings under another
  header is not it). Without it the verdict is `FORBIDDEN`: remembered like a refusal (a
  minute, so a role granted in SMS takes effect), answered by `/api/auth/verify` as 403 with
  `X-StreamLens-Denied: role` and `X-SMS-Home`, which the nginx template reads
  (`auth_request_set $sl_denied` / `$sl_home`) to tell it from "SMS cannot answer" (403 without
  them, shown as 503): a page gets an "Access Denied" page that returns to the SMS home after
  five seconds, an API call 403 JSON with `access_denied` / `home_url`, which `src/api/client.ts`
  covers with the same message before leaving. A role lookup that cannot answer lets nobody in
  and is never remembered. The SMS home is `settings.home_url` (`RBA_SMS_HOME_PATH`,
  `/portalOptions`, on the environment's SMS origin). `PageHeader` carries `UserMenu` at the top
  right of every page: Home and the profile (knox ID on hover, Logout), both to that home, from
  `GET /api/auth/me`.
- **StreamLens lives under `/streamlens/`, never at `/`.** The frontend machine serves other
  things, so the UI, the API and the WebSockets are `/streamlens/`, `/streamlens/api/…` and
  `/streamlens/ws/…`, plus `/streamlens/health` (the backend's health) and
  `/streamlens/healthz` (nginx liveness). The prefix belongs to nginx alone: the backend keeps
  `/api` and `/ws` and never learns it. `frontend/nginx/streamlens-locations.conf.template` is
  the one set of locations, strips the prefix in every `proxy_pass`, and takes the backend as
  `${STREAMLENS_BACKEND}`, so it serves one machine or two. Bare metal renders it to
  `/etc/nginx/snippets/streamlens.conf` and Docker through the nginx image's templates. The
  bundle is built with `base` = `VITE_BASE_PATH` (default `/streamlens/`), and the Vite dev and
  preview proxies strip the prefix as nginx does. A URL the backend hands to the page goes
  through `publicPath()` in `src/api/client.ts`. A URI inside a proxied playlist is relative
  (`proxy?u=…`) and resolves under whatever prefix served the playlist. Redirects are
  relative (`absolute_redirect off`), since behind TLS termination or a mapped port nginx
  does not see the scheme and port the browser used.
- Thresholds are never inlined. They live in `app/config.py` (`Thresholds`), are editable
  in the Settings tab, and are persisted in the DB.
- **The User-Agent is a measurement condition, not a constant.** A CDN and a packager both
  answer per User-Agent, so the profile a run went out as is part of what the run measured.
  `USER_AGENT_PROFILE_TABLE` in `app/config.py` is the one table — id, label, exact device
  string — and no other copy exists: the picker reads `ua_profiles` from `GET /api/settings`.
  A default is never a literal in a caller. `default_ua_profile()` is the single resolver,
  read by `api/schemas.py`, `jobs/manager.py`, `api/proxy.py` and `net/fetcher.py`, and the
  proxy's cached `Fetcher` is rebuilt when the setting changes rather than pinned for the
  life of the process. A stored default the table no longer declares falls back, exactly as a
  stale rule-severity override does. Every result carries both `ua_profile` and the full
  `user_agent`, and the report appendix and the evidence `README.txt` state them, because
  evidence that cannot be replayed under the same conditions is not evidence. The catalogue,
  CASCADA and the licence server keep their own User-Agent.
- **The Virtual Player Buffer models Plus Player, not a generic player.** `app/analysis/vpb.py`
  carries the buffering configuration from section 3 of the TV Plus player document: a
  profile picked from the tallest rung in the ladder (1080p → FHD, 2160p → UHD), a 15 s time
  cap, and the multiqueue watermarks 1% low / 33% startup / 66% resume. The documented byte
  caps (3 MB FHD, 60 MB UHD) are implemented behind `vpb_apply_byte_caps`, off by default
  because applied literally they call an on-time 1080p channel a continuous rebuffer; section
  2 lists `OutputMgr` as the separate download queue. A change here needs a number from the
  player document or from the player team, never a guess.
- **The database holds the records; files go to object storage.** Jobs, findings, incidents,
  samples, the poll log and settings live in the database; the analyzer host keeps no state,
  so a second instance serves a report it did not render. `RBA_REPORT_STORAGE=auto` (the
  default) sends report bytes to object storage outside `local` — megabytes of HTML per report
  do not belong in MySQL — and keeps them in `reports.content` on a developer's machine;
  `python -m app.cli move-reports` moves existing ones out. `findings.evidence` keeps at most
  five samples per finding; `playlist_snapshots` is no longer written (the poll log replaced
  it). `/api/health` reports the database size by table (`database_size`, cached ten
  minutes). With S3, a finished run's recording never stays on the host: the retention pass
  uploads or removes any leftover. Bulk archives and evidence bundles are built in memory and
  streamed. A schema change needs an Alembic revision in `backend/alembic/versions/`.
- **The database is reconciled at startup and never altered behind an operator.**
  `create_all` adds a table that is missing and never touches one that is there, so a
  revision adding a column does nothing until somebody runs it — and until then the code
  writes a column the server rejects, once per request and once per batch of samples.
  `db/session.py::schema_drift()` compares the models against the live tables and the drift
  is stated at startup, degrades `/api/health` and reaches the rail, naming the columns and
  the command (`make migrate`, `rba.cmd migrate`, `alembic upgrade head`). It is reported,
  not repaired: Alembic owns the schema. The answer is cached for a minute so running the
  migration clears the badge without a restart. A string column narrower in the database than
  in the model is drift too, named with both widths: SQLite never enforces a VARCHAR length, so
  `batch_items.status` at 16 refused `INSUFFICIENT_DATA` (17) with MySQL 1406 and failed a
  whole batch with every test green. The other direction is a bug too: a model changed without
  a revision is drift `migrate` can never clear, so the operator is told to migrate after
  migrating. `tests/test_schema_drift.py` builds a database from the revisions alone and
  requires it to match the models exactly, and a revision that alters a column does so on
  SQLite as well (`batch_alter_table`) so that comparison holds.
- **Every playlist poll is written down, and a finding names the poll it fired on.**
  `app/jobs/manifest_log.py` numbers every playlist fetch of a run (`seq`, across every
  rendition and the master) and writes it to `manifest_polls` — URL, final URL, status, full
  response headers, the redirect chain, the timing split — with the body in `manifest_bodies`,
  zlib-compressed and stored once per distinct content per job. It runs for every job,
  realtime included, independent of `record_evidence`; the poller's in-memory history (400
  polls) is for its own comparisons only and is never the record. The engine sets the poll
  being handled in a per-task `ContextVar`, and `_record` stamps it into each evidence sample
  as `poll`, so a finding from hour three of an aging run opens on the window as it stood
  then. When a run ends, the polls a finding names and every poll inside an incident window
  (±30 s) are pinned; both follow the retention (below), a running job is never purged, and
  orphaned bodies go with the
  last poll that carried them. `GET /api/jobs/{id}/files/network-log` streams every poll as a
  file, `polls.csv` and a HAR 1.2 (playlists and segment fetches) from a spooled temp file.
- **Everything is kept 30 days, and nothing longer.** `RBA_RETENTION_DAYS` (Settings →
  Preferences outranks it, `retention.retention_days()`) bounds every run — job, findings,
  incidents, samples, poll log, reports with their bytes, its storage folder — and batches and
  the CASCADA sample tables; `RBA_SAMPLE_RETENTION_DAYS` / `RBA_PINNED_RETENTION_DAYS` are
  optional, shorter overrides. `app/jobs/retention.py` runs ten minutes after startup and then
  hourly, on one instance (a conditional UPDATE on the `retention_pass` settings row), never on
  a running job, and deletes through `app/db/chunked.py`: a chunk of primary keys per short
  transaction, because one statement over a day-long run's samples held a pooled connection
  and row locks long enough to fail every request behind it. `purge.purge_job` (the Delete
  button) deletes the same way and never reads a report's bytes. The S3 lifecycle rule expires
  `channels/` after the same 30 days and is only a backstop. Kept: settings, schedules,
  acknowledgements and finding feedback.
- **A request never outlasts the shared load balancer.** StreamLens sits behind SMS's ALB, whose
  idle timeout is 60 s, and nginx turns a backend that stops answering into 503. A Delete waits
  at most `purge.REQUEST_BUDGET_S` (10 s) for its chunked purge and answers 202 while the rest
  runs in the background (`purge.deleting()` hides the run from every listing meanwhile). A
  finished run's network log missing from storage is rebuilt inline only up to
  `PREPARE_ABOVE_POLLS`; a larger one is prepared in the background, filed in storage, and
  answered 202 with `Retry-After` — `DownloadLink` asks `?check=true` and waits before
  downloading. The archive writer yields to the event loop every 50 polls so the login check
  keeps answering while it compresses. Load on the ALB is kept down by design: polling only
  while work runs (`LIVE_POLL_MS`, 10 s), health once an hour, and the preview player playing
  straight from the CDN (below), capped to its own size with a short buffer.
- **The preview plays straight from the CDN; `/api/proxy` is its fallback, never its path.**
  Only the Realtime preview ever used the proxy — the analysis fetches the stream from the
  backend and never crosses the ALB — and every byte it carries crosses SMS's ALB. At session
  start `app/preview.py` asks the master, the first rendition and its first segment as a
  browser on this deployment would (`Origin: site_origin`, every redirect hop must allow it,
  no `http://` media on an `https://` page) and returns `preview` with the session:
  `delivery`, the reason, and the `host:port`s that refused. `lib/previewLoader.ts` wraps
  hls.js's loader: a refused host goes through the proxy from its first request, any other
  host that answers a browser 0/401/403 is retried through the proxy and stays there for the
  session (never a 404, which is the stream's own answer), a child of a proxied playlist is
  still tried directly, and each switch is a `delivery_fallback` player event the engine turns
  into a `preview_delivery` feed event. `preview_delivery` (Settings → Preferences, else
  `RBA_PREVIEW_DELIVERY`) is `direct-first`, `direct-only` (the proxy is never used; the
  reason replaces the picture) or `proxy` (the old behaviour). No chart depends on it: the
  three player charts come from hls.js in the browser wherever the bytes came from, and
  `PLAYER_METRICS_NOTE` says "This browser".
- **A run's files are downloaded from the Reports tab, through this server, and nowhere else.**
  **No download address ends in a file extension.** SMS's shared load balancer answers every
  path ending in `.zip` itself with 503, so the page asks `GET /api/jobs/{id}/files/<kind>`
  (`network-log`, `evidence`, `recording`, `escalation?owner=`) and the bulk bundle at
  `/api/bulk/jobs/{id}/files/reports`; the filename arrives in `Content-Disposition`. The old
  `.zip` routes stay for direct use and are never linked from the page.
  A realtime or aging run files its HTML and PDF report when it ends (`artifacts.finish_run`,
  `RBA_AUTO_REPORTS`), because a report renders only from the result the running process
  holds; its evidence, network log and recording are filed to storage in the same background
  step. The Reports library lists one row per run, and opening it offers Download HTML, PDF,
  Evidences, Network log and Recordings (when recorded), from `GET /api/jobs/{id}/downloads`.
  Analysed channels, Realtime and Aging offer no downloads. Every download is read from storage
  and streamed by the backend (`artifacts.stored_response`): the browser never sees an S3 or
  CloudFront address, and a redirect to CloudFront happens only with `RBA_CDN_DOWNLOADS=true`.
  While a run's files are still being written (`artifacts.archiving`), a download answers 202
  "being prepared"; a finished run's recording is never built inside a request — one left on
  the host is moved to storage in the background — because joining every segment on the event
  loop stalled the login check and nginx answered 503. Bulk analysis is hidden from users
  (`BULK_ENABLED` in `src/lib/constants.ts`), CASCADA's hand-off to it included.
- **Every form control has an id or a name, and ids are unique on the page.** Tabs stay mounted,
  so a component rendered in two tabs (`UrlForm` in Realtime and Aging) derives its ids from
  React `useId`; Chrome's autofill audit lists a duplicate id, a control with neither id nor
  name, and a label pointing at nothing.
- **A listing sorts keys, never rows.** MySQL's filesort packs every selected column into
  `sort_buffer_size`, and a `jobs` row carries two JSON columns and five TEXT ones, so
  `select(Model).order_by(...)` over a table with history fails with error 1038, "Out of sort
  memory" — for everyone, at once. `app/db/paging.py::newest_rows` sorts a projection of the
  primary key and then fetches those rows by key, and every newest-first listing goes through
  it. A child table read whole is no different: `sorted_rows` does the same without a limit,
  and a batch's channels, its log and a bulk job's rows are read through it — a historical
  batch whose channels each carried a week of spike windows in `correlation` failed its report
  with 1038 on `ORDER BY batch_items.average_pct` before it was. A column a listing orders by carries an index: `jobs.created_at`, `batches.created_at`,
  and `(job_id, ts)` on the sample tables, which `(job_id, variant, ts)` cannot serve because
  it orders by rung first.
- Every rule needs a positive and a negative test driven by the fault-injecting fixture
  server in `tests/fixtures/`.
- **The analyzer never fails silently.** A handler that raises is logged with its traceback
  and counted on the poller, never swallowed. A measurement that produced nothing carries
  the reason it produced nothing: `AnalysisSession.sampling_state()` explains a session that
  sampled no segment, the reason rides the progress metric, and the UI renders it in place
  of an empty chart. `python -m app.cli diagnose <url>` prints the same account per
  rendition.
- Frontend: React 18 + Vite + TypeScript, Tailwind, ECharts via `echarts-for-react`,
  Zustand + TanStack Query. `MSN_GAP_TOLERANCE = 5` is shared from `src/lib/constants.ts`.
- Design system — **Signal Clarity**. White is the dominant ground; a collapsible dark rail
  (`#0D1430`) anchors navigation. The palette is Samsung blue `#1428A0`, violet `#7B2CBF`
  and TV Plus pink `#FF2D55`, plus one green `#12864C` for a clean result; the gradient
  `#1428A0 → #7B2CBF → #FF2D55` is reserved for the executive verdict and the report header.
  No colour outside that range enters the product, charts and report templates included.
  Severity runs green → blue → violet → pink → filled pink, and colour is never the only
  signal: every severity also carries its word.
- Typography: One UI Sans → SamsungOne → Inter → Arial for the interface; JetBrains Mono →
  Roboto Mono for machine evidence only — manifests, URLs, timestamps, HTTP information,
  identifiers and measured numbers. Never monospace for navigation, headings or prose.
- Tokens live in `frontend/tailwind.config.js`; component classes in `src/theme/index.css`;
  primitives in `src/components/ui/`. The rail and page header are in `src/components/layout/`.
  The same tokens are mirrored in `backend/app/reports/templates/` so a report looks like the
  screen it came from.
- **A tab polls only what is in flight.** A list of finished work — analysed channels, reports,
  a completed job — changes when a run finishes, and the tab that finishes it invalidates the
  query. `isTerminal()` and `LIVE_POLL_MS` in `src/lib/constants.ts` are the one rule: a
  `refetchInterval` returns `false` once every job it watches has stopped. Only `/api/health`
  polls unconditionally, for the rail badge.
- **A job outlives the tab that started it.** Bulk batches run on the backend and are written
  to `jobs` and `bulk_items`, so `GET /api/bulk/jobs` reads the database as well as the
  in-process registry and the tab reattaches to a batch still running after a reload. A job
  listing that only reads memory is a bug.
- Results panels are hidden with CSS, never unmounted, so video element refs survive. There
  is no router, so a channel sent from All channels into Realtime or Aging travels as state:
  `src/lib/prefill.ts` seeds the target tab's form once per send and every field stays
  editable. Nothing auto-starts.
- **CASCADA is the field metric and is measured in percent.** `app/cascada/` reads a
  per-minute `rebuffering_ratio` per channel. A response carries the requested window tagged
  `origin` and the week before it tagged `comparison`; every stated figure comes from `origin`
  alone, and `comparison` exists only for the previous-week overlay. The unit is `%`, so its
  threshold is `cascada_rebuffering_threshold_pct` and never `rebuffer_ratio_threshold`, which
  is a fraction. A channel qualifies as a rebuffering channel on its average, never on one
  minute, and a null minute is a gap rather than a zero. The session is an operator's, pasted
  in Settings and held server-side: a browser cannot hand its CASCADA cookies to another
  origin, and the value is never returned to a page or written to a log.
- **CASCADA error data is the same call with `target_metrics[]=error_count`, answered under
  `errors`.** The row key is not the requested name, so `series.Metric` lists every key a value
  can arrive under and a response carrying none of them is refused, never drawn as gaps.
  `errors` is a count per minute (`times`), so it is summed as well as averaged and its
  threshold, `cascada_error_threshold_per_min`, is 0 — no threshold, no verdict — until a team
  sets one. Error windows live in `cascada_error_samples`, never in `cascada_samples`, which
  the batch pipeline reads as the rebuffering record. Both CASCADA charts draw the comparison
  week seven days late with a second, top axis naming its dates over the same range, and the
  tooltip reads the raw minute under the pointer, never the `lttb` point kept for drawing.
- **Rebuffering has two CASCADA sources and every average names its own.** `realtime` is the
  per-minute window to now (`client.window_for`, unchanged); `historical` is one value per UTC
  day for the last seven complete days, today excluded (`app/cascada/historical.py`, POST,
  `to` = 00:00 UTC yesterday, both ends inclusive). The switch lives in
  `sources.get_channel_rebuffering` and `service.start_scan(source=)` only, and both produce a
  `ChannelWindow`, so selection, reports and the Bulk hand-off are shared. The historical
  request needs each channel's `provider_name`, read from CASCADA's channel-group list:
  entries with the exact group "Master Group - Local Channel Included" **and** `on_service`
  true, joined on `channel_id`, never a name; an ambiguous id takes the first provider by name
  and is listed, a missing one is "provider not found" and listed. CASCADA answers `{}` for
  channels it holds no day for; that is a successful call with no rows, so such a channel is
  measured as zero days, never filed as a call that failed. Fewer than
  `cascada_historical_min_days` days of data is insufficient data — never flagged, never
  passed. Historical windows live in `cascada_daily_samples`. A batch records its source in
  `settings_snapshot["data_source"]`; scheduled runs default to `scheduled_data_source`
  (historical). A batch's spike correlation reads the aging runs the **previous** batch
  started, because those watched the week this batch measured, from realtime per-minute data
  read at report time; an aging run that started before that window is stated, not correlated.
- **The batch report is written for the content partner.** Its `Issues` and `Analysis
  Summary` columns (`app/batch/summary.py`) carry ERROR and CRITICAL findings only, one issue
  per rule however many renditions it fired on. `Issues` is one `Issue N - <title>` line each;
  `Analysis Summary` is root cause + detail of the worst occurrence under the same number.
  Rule identifiers are scrubbed from both, the rules in `report_excluded_rules` (batch
  settings, default MED-004 / MED-014 / MED-016) are left out, and nothing about spikes,
  aging or correlation enters them. The correlation stays on the item and in its own sheet.
- **Viewership is CASCADA's third metric and never decides a verdict.** Realtime is the same
  GET with `target_metrics[]=view_time_in_sec`, answered under `viewing_time` in seconds and
  restated in hours (`viewership.in_hours`, a stored window included), so both sources read in
  hours and 11,535,334 s is 3,204 h, "3K"; historical is the daily POST with `target_metrics: ["viewing_time"]`
  over fourteen complete days, split into this week and last week (`app/cascada/viewership.py`,
  hours per day). Windows live in `cascada_viewership_samples`. `viewership.change()` reads
  within ±`viewership_constant_band_pct` (10) as "Constant", else "Dropped|Increased <compact>
  (<pct>%)"; `compact()` rounds down to K/M/B and the page's `lib/viewership.ts` uses the same
  rule. A batch measures viewership and "High RR last week?" for the channels above threshold
  after selection (`app/batch/viewership.py`, `batch_items.viewership`): realtime from the
  comparison week the scan already holds, historical by one more POST for the previous seven
  days. The four columns sit right after Avg Rebuffering Ratio. A failure is recorded on the
  item and never fails the batch.
- **No dashes as punctuation on screen or in a report.** An empty value reads `n/a` (or stays
  blank in a spreadsheet cell), a title separates with `:` or `|`, and verdict names are
  `REBUFFERING: STREAM DEFECT` / `REBUFFERING RISK: STREAM DEFECT`; `verdictName()` and
  `_verdict_tone` still read the older dashed spelling. Help text under a form field uses
  `.field-hint` (11px), smaller than the value it explains, and stays to one short line.
- **A batch calls the engines, it does not reimplement them.** `app/batch/` composes what
  already exists: `app.cascada.service` for the country listing, the scan and the averaging,
  `app.analysis` through `job_manager.submit()` for every analysis and aging run. A second
  scan loop or a second selection rule in `app/batch/` is a bug. A batch freezes its settings
  in `batches.settings_snapshot` at the moment it starts — including the CASCADA threshold and
  window, which live with the analysis thresholds and are copied in rather than duplicated —
  so a Settings edit never disturbs a running batch and the report states what it used. The
  weekly firing is a `batch_schedules` row read by a loop, never an in-process timer: a
  restart on a Sunday evening must not miss Monday. A skipped firing records its reason, since
  a schedule that skips silently is indistinguishable from one that is broken. Aging follows a
  scheduled batch only; a manual batch starts none.
- **A protected channel is analysed like a clear one, and nothing about DRM is per channel.**
  The playback URL goes into Realtime, Aging, Bulk or a batch exactly as a clear one does;
  the backend detects the protection, obtains the key and decrypts. The key identifier comes
  from the track's own `tenc` box first, because a ladder encrypts video and audio under
  different keys — the playlist's `KEYID`, the `pssh` box (including the one inlined in an
  `EXT-X-SESSION-KEY` data URI) and the master's declaration are the fallbacks. One
  `DrmContext` per run, shared by every layer and rung, so `KeyStore` asks KeyOS once per key
  identifier however many segments want it. The decrypt is `app/drm/cenc.py`, in process:
  CENC is length-preserving and only the encrypted subsample ranges are rewritten, so what
  reaches `media.analyse()` is the packager's own bitstream and every existing rule runs
  unchanged. Only `cenc` (AES-CTR) is decrypted; `cbcs` is a different cipher and is named,
  never attempted. A rendition whose payload was not read says which of the reasons applied,
  through `INFO-001` and the report's protection table — a protected channel must never read
  as one that passed every bitstream check.
- **An evidence bundle carries the media it was collected for.** `app/analysis/evidence.py`
  holds the sampled segment bytes in memory for the life of a run that was asked to record
  evidence, and `reports/service.py::_write_segments` streams them into the archive:
  `segments/` for a clear rung, `encrypted/` for a protected one as it was served, and —
  only when `decrypt_evidence` is on in Settings → DRM — `decrypted/video|audio/` with each
  segment's initialisation segment in front of it and a `decrypted/manifest.json` naming its
  source URI, media sequence number and rendition. The store is bounded by
  `evidence_max_bytes` and `evidence_segments_per_rendition`, and a segment sampled while an
  incident was open is evicted last. **The budget is per job and aging records evidence by
  default**, so the host's worst case is `evidence_max_bytes × rba_max_concurrent_jobs` —
  480 MB at the defaults; raising either is a decision about the memory the host has.
  `README.txt` always states what is there and what is
  not: evidence recording off, decryption off, the key server's reason, or `cbcs` without
  `mp4decrypt` — a bundle that is short of something never leaves a reader guessing.
  `cbcs` is decrypted only by Bento4's `mp4decrypt`, reported by `/api/health`; `cenc` stays
  in process. No key, private key or credential reaches a bundle.
- **Files live in object storage, one folder per channel.** `app/storage/` is one interface with
  two backends: `local` (`RBA_STORAGE_DIR`, development) and `s3` (`RBA_S3_BUCKET`, the host's
  IAM role, never a key in `.env`). A run's folder is
  `channels/<slug>-<hash of the URL without query>/<day>/<job>/`, fixed on `jobs.storage_prefix`
  when first used. When a run ends, `app/reports/artifacts.py` files its reports and writes
  `archives/network-log.zip`,
  `archives/evidence.zip` (with the session's segment bytes, while they are still in memory)
  and `recording/<full|clips>/` there in the background, and the recording leaves the host.
  `RBA_REPORT_STORAGE=storage` puts report bytes there too, the row being the index. Every
  object carries a `retention` tag (`standard` 30 d, `pinned` 180 d, `keep`) that the bucket's
  lifecycle rules act on; local storage purges by the same classes. A download asks storage
  first and answers with a signed CloudFront URL (`RBA_CDN_*`) or a stream, and builds the
  file on request only for a run still going or one archived before this existed. A download is
  streamed by the server, never redirected to CloudFront unless `RBA_CDN_DOWNLOADS`. Deleting a
  run deletes its folder. Tests set `RBA_STORAGE_DIR` and `RBA_RECORDINGS_DIR` to a temporary
  directory in `conftest.py`; S3 is tested against moto, never AWS.
- **Several instances share one database, and a job runs on exactly one.** `app/jobs/lease.py`:
  the owner holds `jobs.lease_owner` / `lease_expires_at`, renewed every `RBA_JOB_LEASE_S / 3`
  with the job's progress; a lapsed lease is taken over by one conditional UPDATE, so exactly
  one instance resumes the job, and every instance looks for lapsed jobs once per lease period.
  A stop asked of any instance is `jobs.stop_requested`, read by the owner on renewal. An
  owner whose lease was taken while it stalled stops its copy and writes nothing
  (`JobHandle.lease_lost`). The batch scheduler claims each firing with a conditional UPDATE.
  Realtime runs are pinned to their instance by the load balancer's sticky sessions.
- **Operations.** The DB pool is sized by `RBA_DB_POOL_SIZE` / `RBA_DB_MAX_OVERFLOW`.
  `GET /api/metrics` is Prometheus text read from memory only. `app/secret_store.py` encrypts
  the CASCADA session and the alert webhook with `RBA_SECRETS_KEY` before they reach the
  settings table; an unsealed value reads as it was. `deploy/backup.sh` dumps MySQL.
  `docs/PRODUCTION_DEPLOYMENT.md` and `docs/INFRA_REQUEST.md` describe production.
- **A recording is written on the analyzer host while its run writes it.** "Record stream" on a run starts
  `app/analysis/recorder.py`: a worker per rendition downloads every segment its playlist lists
  (reusing the bytes the sampler already fetched), writes it under
  `RBA_RECORDINGS_DIR/<job>/`, and — for a protected rung whose key the run holds — a decrypted
  copy through the run's `DrmContext`. It is queued from the poll handler and never waits on a
  download. Realtime records `full`; aging records `incidents`: a rolling pre-roll
  (`recording_preroll_s`) is deleted as it ages unless an incident spans it, and an incident
  keeps the pre-roll before it and the post-roll after it. Every recorder shares one byte count
  against `rba_recordings_quota_gb` and stops with a stated reason at the quota. The purge
  removes full recordings with the samples and incident clips with the pinned retention, never
  a running job's. `GET /api/jobs/{id}/files/recording` streams each rendition joined into one
  playable file per clip, the decrypted copy, audio and video joined by ffmpeg when installed,
  and the clip's own network log. An evidence download for a run no longer in memory is built
  from the database and the poll log and says that the session's segment bytes went with it.
- **A run states whether the analyzer kept its own time.** `app/analysis/self_check.py`
  measures how late the session's one-second supervisor wakes (event-loop lag) and how long each
  playlist poll takes to handle against its poll interval, because a late poll reads as a late
  stream. Past `selfcheck_loop_lag_ms`, or a handler outlasting its interval, raises `INFO-007`
  with the measured delay; the result's `self_check` and the report appendix state it either way.
- **A finished run can be re-analysed from what it stored.** `POST /api/jobs/{id}/replay` starts
  a new job (`parent_job_id`, `options.replay_of`) whose `ReplayFetcher` (`app/analysis/replay.py`)
  answers every playlist from the poll log at the offset the original received it, at 1x, and
  every segment from its recording with the timing the original sampler measured — or none, so
  the delivery checks do not run on it. A request the original never stored is a `replay_gap`:
  `check_http` reads nothing into it. DNS and TLS are not re-measured, a licence POST goes out
  live, a replay never alerts, and `INFO-008` states what was served and what was not.
- **Engineers' verdicts and accepted behaviours are data, not code.** `app/analysis/review.py`
  stores confirmed / false-positive feedback per finding (summed into per-rule precision in the
  rule catalogue) and per-channel acknowledgements with an expiry. An acknowledged finding is
  still measured and shown, marked; it is excluded from alerts, escalation packs and the report's
  owner sections. Alerts (`app/alerts.py`) post the first occurrence of each issue per run to a
  webhook held server-side and reported to a page as set or not set, never returned.
- **Across runs.** `app/api/insights.py` searches findings over a projection of findings and jobs
  (never the evidence JSON) and compares two runs grouped by rule and layer.
- **EME needs a secure context, and that is the page's origin, not the stream.**
  `navigator.requestMediaKeySystemAccess` is undefined on a plain `http://` origin that is not
  localhost, and hls.js turns that into `keySystemNoAccess` — a message naming nothing
  actionable. `Player.tsx` checks `window.isSecureContext` and the method itself before
  constructing hls.js on a protected stream and states the origin and the three remedies;
  `explainDrm` turns every other DRM error into its own cause. The licence lifecycle —
  `KEY_LOADED`, the first `FRAG_DECRYPTED`, the element's `encrypted` event — is sent as a
  `drm` player event so it lands in the run's event log. Robustness is named
  (`SW_SECURE_CRYPTO`) rather than left at hls.js's `''`. `license_request_path` chooses
  where the challenge is posted: `relay` (the default) through `/api/drm/license`, which
  works whatever the licence server's CORS policy is and keeps its address off the page, or
  `direct` from the browser, which is the only case where that URL reaches a page and only
  because a deployment asked for it.
- **DRM credentials are a location, never key material.** `cpix_client_cert`,
  `cpix_client_key` and `cpix_server_cert` are a path on the analyzer host or an HTTPS URL,
  configured once in Settings → DRM or in `backend/.env`; `.env.example` carries the names
  with empty values. Nothing logs a key, a private key or a decrypted content key, and the
  settings endpoint reports each credential as set or not set, never its value. The licence
  server is reached only by `POST /api/drm/license`: a browser has no route to it and it
  sends no CORS headers, so the page is configured with this application's own relay path.
- The channel catalogue is fetched by the backend, never the browser: it sends no CORS
  headers, and the country/environment to `dbconnect` mapping belongs in one place,
  `app/tvplus/catalogue.py`. The tab reads the country list from `/api/catalogue/countries`
  rather than holding a second copy.
- **There are two catalogues, and `app/tvplus/sources.py` is the only switch.** `osb`
  (default) or `dataplus`, chosen by the `catalogue_source` preference (read from the
  settings table on every call, so every instance agrees), else `RBA_CATALOGUE_SOURCE`.
  All channels, the CASCADA scan and the batch read through it. Each `Country` names the
  sources that serve it, and `cat.served_by()` refuses the rest. OSB (`app/tvplus/osb.py`)
  takes a fresh `atoken` from the token service on every read, then
  `all_content_list?country=<CC>` (US or EU host by group), which names schedule zips; the one
  with the latest `starttime` holds `rsp.providers[].channel[]`. A channel is its
  `service_id`, `name`, the **first** `content[].content_uri` (one per programme, same stream,
  `|COMPONENT=HLS` removed) and that entry's `drm` (`{}` clear, a `type` / `license_url`
  protected; the licence URL is never kept). The list is cached for five minutes and only the
  Search button reads afresh; a search (service id or name) and the DRM filter run on the
  server over the whole list before paging, so a match on the last page is found from the
  first. Dataplus walks every page once for a search and reports no DRM (`drm` is null).
  `RBA_OSB_SERVICE_KEY` lives in `backend/.env` only; neither it nor the token is logged, put
  in a URL the page sees, or repeated in an error. An earlier build called OSB "ORB": `orb`
  as a stored preference or `RBA_CATALOGUE_SOURCE`, and `RBA_ORB_SERVICE_KEY`, still mean OSB.
- Stopping a realtime session ends it: the player element is stopped and emptied, the store
  is reset, and the run is filed under Analysed channels. The Realtime tab returns to the
  state it was in before the analysis so the next one starts clean.
- The brand mark, the favicon and the report masthead all come from
  `frontend/public/tvplus-logo.png` and `backend/app/reports/assets/`, generated from the
  Samsung TV Plus icon. Assets are served locally, never hotlinked: the deployment host has
  no route to the internet.

## Deployment

`RBA_ENV` in `backend/.env` names the environment — `local` (the default, 127.0.0.1, no
login), `dev` (`https://dev-sridce.samsungcloud.tv`), `stg` (`https://stg-sridce.samsungcloud.tv`)
or `prd` (`https://sridtvplus-sms.samsungcloud.tv`) — from one table, `ENVIRONMENTS` in
`app/config.py`. Backend (uvicorn) on **8010**, bound to `RBA_HOST` (127.0.0.1 beside nginx,
0.0.0.0 only for `--role backend`), frontend (nginx) on **8080**, UI at `/streamlens/`. No
deployment address is written into the repository. Frontend and backend may run on separate machines: then only TCP 8010 from
the frontend machine to the backend machine is opened between them
(`docs/INFRA_REQUEST.md` §0).
Port **8001 is reserved by the existing Metanalyser backend and is never used.**
Check with `ss -ltnp` before binding; if a port is taken, take the next free one and record
it in `README.md` and `backend/.env`.
