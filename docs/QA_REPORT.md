# QA report — PRD readiness

Date: 2026-12-01 · Branch `claude/prompt-task-8rxjv6` · Harness: `qa/` (see `qa/README.md`)

## What was tested, and how

A full stack, built and configured as a deployed instance:

| Part | As tested |
|---|---|
| nginx | 1.30.7, the shipped `streamlens-locations.conf.template` and `deploy/rba-frontend.nginx.conf`, rendered as `install.sh` renders them |
| Bundle | `vite build` with `VITE_BASE_PATH=/streamlens/` |
| Backend | uvicorn, `RBA_ENV=dev` (login required), report storage `auto` |
| Database | MySQL 8.0, migrated with `alembic upgrade head` from empty, **`sort_buffer_size` 256 KB** so a listing that sorts whole rows fails here rather than in PRD |
| SMS | stub `POST /sms/v1/auth/isAuthenticated`, requiring the cookie, `X-Access-Token` and `Menu: Login` |
| OSB | stub token service, `all_content_list` and schedule zip; 233 channels, one protected |
| Channels | fixture HLS origin: a clean 2-rung channel, and a copy with its first segment missing (404) |
| Browser | Chromium (Playwright), 1440×900, every tab |

Not covered by this run: the real SMS, OSB, CASCADA and KeyOS services; S3 and CloudFront (covered
by unit tests against moto only); Widevine playback in a browser; two instances sharing one
database; the shared ALB itself.

## Results: 41 / 41 end-to-end checks pass

| Area | Check | Result | Evidence |
|---|---|---|---|
| Edge | `/streamlens/healthz` is open, answered by nginx | PASS | 200 |
| Edge | `/streamlens` without the slash redirects to `/streamlens/` | PASS | 301 → `/streamlens/` (the ALB rule must forward bare `/streamlens`; see below) |
| Login | a page without an SMS login goes to the SMS sign-in page | PASS | 302 → SMS `/` |
| Login | a refused token goes to the sign-in page | PASS | 302 |
| Login | an API call without a login answers 401 naming the sign-in page | PASS | 401 `{"login_url": …}` |
| Login | a valid login reaches the page and the API | PASS | 200 / 200 |
| Login | `/streamlens/health` is behind the login | PASS | 401 — a load-balancer probe must use `healthz` |
| Security | a state-changing call from another site is refused (CSRF) | PASS | 403 |
| Load | SMS is asked once per token | PASS | 0 SMS calls for 25 requests on a checked token; **8 calls for the whole run** |
| Database | `/api/health` states the MySQL size by table | PASS | 5.3 MB after the run; largest table `manifest_polls` |
| Database | no drift between migrations and models | PASS | none |
| All channels | OSB lists every channel of a country | PASS | 233 channels, 3 pages |
| All channels | a search finds a channel on the last page from page 1 | PASS | `QA9000229` found, total 1 |
| All channels | the DRM filter returns only protected channels | PASS | `QA0000003`, widevine |
| All channels | `\|COMPONENT=HLS` is removed from playback URLs | PASS | |
| Realtime | a session starts and samples segments | PASS | RUNNING, 12 segment samples in MySQL |
| Realtime | stopping files the run under Analysed channels | PASS | listed |
| Reports | an HTML report renders and downloads | PASS | 1.1 MB |
| Reports | outside local, report bytes go to storage, not MySQL | PASS | `content IS NULL`, `storage_key` set |
| Network log | the network log downloads | PASS | `?check=true` → ready, then a ZIP |
| Aging | a 1-minute run on a channel missing a segment names it | PASS | COMPLETED, `HTTP-005` among 15 findings |
| Delete | deleting an analysed channel is fast and complete | PASS | 200 in 127 ms, gone from the list |
| Delete | deleting an aging job removes its rows | PASS | 0 rows left in `jobs`, `manifest_polls`, `samples_segment` |
| Bulk | a 2-channel snapshot batch finishes | PASS | COMPLETED |
| Settings | the retention preference saves and is reported | PASS | 30 days |
| UI | the app loads under `/streamlens/` | PASS | |
| UI | each of the 9 tabs renders without a page error | PASS ×9 | |
| UI | All channels search, DRM column and filter in the page | PASS | one row, DRM "Yes" |
| UI | no console error across every tab | PASS | none |
| UI | form fields: no duplicate id, every control named, every label bound | PASS | 248 controls, 0 / 0 / 0 |
| Load | an idle page makes no API request for 60 s | PASS | 0 requests |
| Load | the page asks `/api/health` once on load | PASS | 1 (then hourly) |

Also run against the same MySQL:

| Check | Result |
|---|---|
| `python -m app.cli move-reports` moves report bytes out of MySQL | PASS — 0 rows with bytes left |
| `python -m app.cli retention` deletes runs past 30 days with their reports and files | PASS — 9 aged runs, 6 reports, 18 files removed; recent rows untouched |
| Backend suite (pytest) | PASS — 0 failures |
| Frontend (vitest, eslint, tsc) | PASS — 97 tests |

## Defects found by this QA, and fixed

| # | Defect | Severity | Fix |
|---|---|---|---|
| 1 | `network_log_archive(check=…)` called from code took the `Query` object as its default, which is truthy, and answered "ready" JSON instead of the ZIP | Major | `Annotated[bool, Query()] = False` |
| 2 | Controls with neither `id` nor `name` that only render with data (batch search, sort, review notes, chart toggles, row checkboxes) — the source of Chrome's "form field should have an id or name" issue | Minor | named; a static scan of every `.tsx` now finds none |
| 3 | `UrlForm` rendered in Realtime and Aging with fixed ids (`playback-url`, `channel-name`, …) — Chrome's "duplicate form field id" | Minor | ids from React `useId` |
| 4 | The key-pair inputs had no label | Minor | `aria-label` |
| 5 | `move-reports` / `retention` printed "Event loop is closed" on exit on MySQL | Cosmetic | the engine is disposed inside the loop |

Found and fixed earlier in this round (Phases B–D), each with tests: retention beyond 30 days
for everything but raw samples; Delete in one transaction (the 30 s 500); the network log built
whole before its first byte (the 503); report bytes in MySQL; health checked by the ALB through
the login.

## Watch items for PRD (not defects)

1. **`manifest_polls` is the largest table.** Every playlist poll stores its full response
   headers, redirect hops and timings. A 24-hour aging run of a 6-rung ladder polls roughly
   100,000 times. The 30-day retention bounds it; `/api/health` → `database_size` shows it.
   Watch it after the first week of scheduled batches.
2. **An HTML report is about 1 MB.** With `RBA_REPORT_STORAGE=auto` it goes to storage
   outside `local`; run `move-reports` once on DEV to move existing ones out of MySQL.
3. **The preview player streams video through the ALB** (`/api/proxy`). It is now capped to
   its own size with a short buffer; leaving a Realtime tab playing for hours is still the
   largest single load on the ALB.
4. **The first retention pass runs ten minutes after startup** and deletes everything older
   than 30 days. On DEV, run `python -m app.cli retention` once by hand to see what goes.

## PRD readiness verdict

**Ready for STG once the infra items below are in place; ready for PRD after a week on STG.**
No end-to-end check fails, and every issue raised for DEV (retention, large files in the
database, the 503 download, the 500 delete, the health polling, the console issues) is fixed
and covered by tests. What remains is not in the code:

| Item | Owner | Why |
|---|---|---|
| ALB listener rule: paths `/streamlens` **and** `/streamlens/*` | Infra | bare `/streamlens` otherwise gets the default target's 404 |
| ALB health check: `GET /streamlens/healthz`, 30 s | Infra | `/streamlens/health` needs a login and reaches the backend and database |
| S3 lifecycle: `channels/` expires after 30 days, noncurrent versions after 1 day | Infra | backstop for the retention pass; versioning otherwise keeps every expired object |
| `RBA_ENV=stg` / `prd`, `RBA_STORAGE_BACKEND=s3`, `RBA_S3_BUCKET` in `.env` | Us | report and recording bytes off the host and out of MySQL |
| CloudFront in front of the bucket (`RBA_CDN_*`), optional | Infra | downloads bypass the ALB |
| `RBA_OSB_SERVICE_KEY` renamed from `RBA_ORB_SERVICE_KEY`, optional | Us | the old name still works |
| One week on STG with the weekly batch | Us | the real SMS, OSB and CASCADA, and `manifest_polls` growth under real load |
