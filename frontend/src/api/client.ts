/** REST client. Paths are relative so the app works behind nginx and behind the Vite proxy. */

import type { LadderSync } from '../lib/ladderSync'
import type { PreviewDelivery } from '../lib/previewLoader'
import type { PlaylistSnapshotData, SegmentResultData } from '../ws/messages'

// The path the app is served under (`/streamlens/` by default, from VITE_BASE_PATH), without
// its trailing slash. The API and the WebSockets sit below it, so the page reaches them on its
// own origin wherever it is mounted.
const BASE_PATH = import.meta.env.BASE_URL.replace(/\/$/, '')
const API_BASE = import.meta.env.VITE_API_BASE || `${BASE_PATH}/api`

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly detail: unknown,
  ) {
    super(message)
  }
}

/**
 * The SMS login has lapsed or was never there: the server answered 401 and named the SMS
 * sign-in page. The whole page goes there, since nothing under /streamlens/ works without it.
 * Only an http(s) URL is followed, so a response cannot send the page anywhere else.
 */
export function loginRedirect(status: number, detail: unknown): string | null {
  if (status !== 401 || typeof detail !== 'object' || detail === null) return null
  const url = (detail as { login_url?: unknown }).login_url
  if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return null
  return url
}

/**
 * A signed-in SMS user without the StreamLens role: the server answered 403 with
 * `access_denied` and named the SMS home page. Only an http(s) URL is followed.
 */
export function accessDeniedHome(status: number, detail: unknown): string | null {
  if (status !== 403 || typeof detail !== 'object' || detail === null) return null
  const body = detail as { access_denied?: unknown; home_url?: unknown }
  if (body.access_denied !== true) return null
  const url = body.home_url
  if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return null
  return url
}

/** How long "Access Denied" stays on screen before the page returns to SMS. */
export const ACCESS_DENIED_REDIRECT_MS = 4000

/** Cover the page with "Access Denied", then go to the SMS home page. Shown once. */
export function showAccessDenied(home: string): void {
  if (typeof document === 'undefined' || document.getElementById('access-denied')) return
  const cover = document.createElement('div')
  cover.id = 'access-denied'
  cover.setAttribute('role', 'alertdialog')
  cover.setAttribute('aria-labelledby', 'access-denied-title')
  cover.className = 'fixed inset-0 z-[100] flex items-center justify-center bg-surface-sunken/95 px-4'
  const card = document.createElement('div')
  card.className = 'max-w-sm rounded-xl border border-surface-line bg-white px-8 py-7 text-center'
  const title = document.createElement('h1')
  title.id = 'access-denied-title'
  title.className = 'text-section text-pink-600'
  title.textContent = 'Access Denied'
  const text = document.createElement('p')
  text.className = 'mt-2 text-small text-ink-soft'
  text.textContent = 'Your SMS account does not have access to StreamLens. Returning to SMS.'
  const link = document.createElement('a')
  link.className = 'mt-4 inline-block text-small font-semibold text-brand-600'
  link.href = home
  link.textContent = 'Go to SMS now'
  card.append(title, text, link)
  cover.append(card)
  document.body.append(cover)
  window.setTimeout(() => window.location.assign(home), ACCESS_DENIED_REDIRECT_MS)
}

function redirectToLogin(status: number, detail: unknown): void {
  if (typeof window === 'undefined') return
  const url = loginRedirect(status, detail)
  if (url) {
    window.location.assign(url)
    return
  }
  const home = accessDeniedHome(status, detail)
  if (home) showAccessDenied(home)
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...init?.headers,
    },
  })
  if (!response.ok) {
    let detail: unknown = await response.text()
    try {
      detail = JSON.parse(detail as string)
    } catch {
      /* the body is not JSON; the text is the detail */
    }
    redirectToLogin(response.status, detail)
    const message =
      typeof detail === 'object' && detail !== null && 'detail' in detail
        ? String((detail as { detail: unknown }).detail)
        : `Request to ${path} returned HTTP ${response.status}`
    throw new ApiError(message, response.status, detail)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) }),
  put: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: 'PUT', body: body === undefined ? undefined : JSON.stringify(body) }),
  del: <T>(path: string) => request<T>(path, { method: 'DELETE' }),
  upload: <T>(path: string, form: FormData) =>
    request<T>(path, { method: 'POST', body: form }),
  url: (path: string) => `${API_BASE}${path}`,
}

/**
 * Where the page reaches a path the backend handed it. The backend names its own routes
 * (`/api/proxy?u=…`, `/api/drm/license`) and knows nothing of the prefix nginx serves it
 * under, so a backend path is re-rooted on this page's API base. An absolute URL — a licence
 * server in `direct` mode — is returned unchanged.
 */
export function publicPath(path: string): string {
  if (path === '/api' || path.startsWith('/api/') || path.startsWith('/api?')) {
    return `${API_BASE}${path.slice('/api'.length)}`
  }
  return path
}

export function wsUrl(path: string): string {
  const configured = import.meta.env.VITE_WS_BASE
  if (configured) return `${configured}${path.replace(/^\/ws/, '')}`
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${window.location.host}${BASE_PATH}${path}`
}

// --- typed endpoints --------------------------------------------------------

export interface JobSummary {
  id: string
  type: string
  status: string
  channel_name: string
  urls: Record<string, string | null>
  options: Record<string, unknown>
  progress: number
  elapsed_s: number
  remaining_s: number
  created_at: string
  started_at: string | null
  ends_at: string | null
  finished_at: string | null
  counts: Record<string, number>
  verdict: Record<string, unknown> | null
  error: string | null
  parent_job_id: string | null
}

/**
 * What the player needs for one channel, worked out by the backend.
 *
 * `license_path` is this application's own relay, never the licence server: the browser has
 * no route to that server and it sends no CORS headers. A clear channel comes back with empty
 * strings and the player is configured exactly as it was before DRM existed.
 */
export interface PlayerDrm {
  protected: boolean
  system: string
  system_label: string
  key_system: string
  license_path: string
  /**
   * 'relay' means `license_path` is this application's own relay endpoint; 'direct' means it
   * is the licence server's own URL and the browser posts to it, which a deployment chooses
   * in Settings -> DRM.
   */
  license_request_path: 'relay' | 'direct'
  configured: boolean
}

export interface RealtimeSession extends JobSummary {
  ws_url: string
  player_url: string
  player_drm: PlayerDrm
  /** Where the preview loads from (`app/preview.py`). */
  preview: PreviewDelivery
}

/** The deployment's DRM configuration. Credentials are reported as set or not set, never read back. */
export interface DrmSettings {
  enabled: boolean
  license_url: string
  cpix_content_id: string
  keys_configured: boolean
  playback_configured: boolean
  /** Whether an evidence bundle carries the decrypted media beside the encrypted bytes. */
  decrypt_evidence: boolean
  /** Where the browser sends the licence challenge: through this analyzer, or straight on. */
  license_request_path: 'relay' | 'direct'
  configured: boolean
  endpoint: string
  client_cert_set: boolean
  client_key_set: boolean
  server_cert_set: boolean
}

/** One report file stored against an analysed channel. */
export interface ChannelReport {
  id: number
  format: string
  size_bytes: number
  created_at: string
  url: string
  exists: boolean
}

/** A finished analysis, read back from the database rather than the job manager. */
export interface RecordingState {
  available: boolean
  mode?: 'full' | 'incidents' | 'unknown'
  segments?: number
  bytes?: number
  clips?: number
  decrypted?: number
  stopped_reason?: string
}

export interface AnalysedChannel extends JobSummary {
  reports: ChannelReport[]
  recording?: RecordingState
}

/** One country the channel catalogue serves, and the data set its channels come from. */
export interface CatalogueCountry {
  code: string
  name: string
  group: string
  /** The catalogue sources that serve it: 'osb', 'dataplus'. */
  sources: string[]
}

/** Which catalogue the backend reads, chosen in Settings. */
export type CatalogueSource = 'osb' | 'dataplus'

/** The countries the chosen catalogue serves. OSB has no environments to choose from. */
export interface CatalogueCountries {
  source: CatalogueSource
  source_label: string
  countries: CatalogueCountry[]
  environments: string[]
  page_size: number
}

/** One selectable catalogue in Settings, and whether the server holds what it needs. */
export interface CatalogueSourceOption {
  id: CatalogueSource
  label: string
  /** False for OSB when the service key is not set on the server. */
  configured: boolean
  countries: string[]
}

/** One channel as the catalogue lists it. `playback_url` already has the routing marker off. */
export interface CatalogueChannel {
  number: string
  service_id: string
  country: string
  name: string
  /** Empty when the catalogue lists the channel with no CNTN_URI. */
  playback_url: string
  /** False when there is no playback URL, so there is nothing to analyse. */
  analysable: boolean
  extra: string[]
  /** Whether the channel is protected; null when the catalogue does not say (Dataplus). */
  drm: boolean | null
  /** The DRM system, e.g. widevine; empty for a clear channel. */
  drm_system: string
}

/** all, DRM channels only, or clear channels only. */
export type DrmFilter = 'all' | 'yes' | 'no'

export interface CatalogueQuery {
  country: string
  env: string
  page: number
  today?: string
  /** Service id or channel name, matched across every page. */
  q?: string
  drm?: DrmFilter
  /** Read the catalogue afresh: the Search button. Paging and searching reuse the last read. */
  refresh?: boolean
}

/** The query string for one page of the catalogue. */
export function catalogueQuery(params: CatalogueQuery): string {
  const query = new URLSearchParams({
    country: params.country,
    env: params.env,
    page: String(params.page),
  })
  if (params.today) query.set('today', params.today)
  if (params.q?.trim()) query.set('q', params.q.trim())
  if (params.drm && params.drm !== 'all') query.set('drm', params.drm)
  if (params.refresh) query.set('refresh', 'true')
  return query.toString()
}

/** A run's downloadable files; each URL is this server's, never a storage or CDN address. */
export interface JobDownloads {
  job_id: string
  running: boolean
  /** Reports and archives are written when a run ends; true while that is under way. */
  preparing: boolean
  html: { report_id: number | null; url: string | null }
  pdf: { report_id: number | null; url: string | null }
  evidence: { available: boolean; url: string }
  network_log: { available: boolean; url: string }
  recording: { available: boolean; url: string }
}

export interface CataloguePage {
  channels: CatalogueChannel[]
  page: number
  page_size: number
  total: number | null
  total_pages: number | null
  has_next: boolean
  has_previous: boolean
  url: string
  today: string
  country: CatalogueCountry
  /** PRD or STG for Dataplus; empty for OSB. */
  environment: string
  source: CatalogueSource
  source_label: string
  /** The search this page answers, across every page; empty for none. */
  query: string
  drm_filter: DrmFilter
  /** False for Dataplus, which says nothing about DRM. */
  reports_drm: boolean
}

// --- CASCADA: the field rebuffering metric -----------------------------------

/** What the UI may know about the configured CASCADA session. Never the session itself. */
export interface CascadaSessionState {
  configured: boolean
  /** 'environment' for a host-configured session, 'stored' for one pasted in Settings. */
  source: string
  /** The last four characters of the sessionid, enough to tell two sessions apart. */
  masked: string
  last_validated_at: string | null
  valid: boolean | null
  detail: string
}

/** One minute of measurement. `value` is null for a minute CASCADA reported nothing for. */
export interface CascadaPoint {
  at: string
  value: number | null
}

/** Percentages of viewing time, computed from the current week's rows alone. */
export interface CascadaStats {
  average_pct: number | null
  max_pct: number | null
  max_at: string | null
  minutes_above: number
  minutes_counted: number
  minutes_missing: number
  percent_time_above: number | null
  previous_week_average_pct: number | null
  week_over_week_delta_pct: number | null
  threshold_pct: number
  above_threshold: boolean
}

export interface CascadaWindow {
  start: string
  end: string
  minutes: number
  days: number
}

/**
 * Where a rebuffering average came from. Realtime is one value per minute over the rolling
 * window; historical is one value per UTC day over the last seven complete days.
 */
export type DataSource = 'realtime' | 'historical'

/** A run of whole UTC days as the historical source states it. */
export interface CascadaDays {
  first_day: string
  last_day: string
  days: number
  label: string
}

/** One channel as the listing and the country report state it. */
export interface CascadaChannelRow extends CascadaStats {
  service_id: string
  channel_name: string
  country: string
  /** True when CASCADA returned fewer minutes than the window asked for. */
  truncated: boolean
  fetched_at: string
  cached: boolean
  source: DataSource
  /** 'minute' for realtime; 'day' for historical, where `minutes_*` count days. */
  granularity: 'minute' | 'day'
  // Historical only.
  days_with_data?: number
  days_expected?: number
  days_above?: number
  min_days?: number
  insufficient?: boolean
  requested_days?: CascadaDays
  returned_days?: CascadaDays
  provider_name?: string
  cascada_channel_name?: string
}

/** One channel with both series, as the Rebuffering Data modal reads it. */
export interface CascadaChannel extends CascadaChannelRow {
  window: CascadaWindow
  origin: CascadaPoint[]
  comparison: CascadaPoint[]
}

/**
 * One channel's playback errors, as the Error Data modal reads it.
 *
 * `errors` is a count per minute summed over every device, not a percentage, so the fields
 * are named for what they hold. `threshold_per_min` is null until one is set in Settings;
 * with none set no minute is marked and `above_threshold` is always false.
 */
export interface CascadaErrorChannel {
  metric: 'errors'
  /** The unit CASCADA stated for `errors`, which is 'times'. */
  unit: string
  service_id: string
  channel_name: string
  country: string
  average_per_min: number | null
  max_per_min: number | null
  max_at: string | null
  total: number | null
  minutes_counted: number
  minutes_missing: number
  previous_week_average_per_min: number | null
  week_over_week_delta_per_min: number | null
  week_over_week_change_pct: number | null
  threshold_per_min: number | null
  minutes_above: number
  percent_time_above: number | null
  above_threshold: boolean
  truncated: boolean
  fetched_at: string
  cached: boolean
  window: CascadaWindow
  origin: CascadaPoint[]
  comparison: CascadaPoint[]
}

/** One channel's viewing time this week and last week (`app/cascada/viewership.py`). */
export interface CascadaViewershipChannel {
  metric: 'viewership'
  source: DataSource
  granularity: 'minute' | 'day'
  /** The unit CASCADA stated for viewing time. */
  unit: string
  service_id: string
  channel_name: string
  country: string
  average: number | null
  previous_average: number | null
  max: number | null
  max_at: string | null
  points_counted: number
  points_missing: number
  change: { verdict: '' | 'Dropped' | 'Constant' | 'Increased'; amount: number | null; percent: number | null; text: string }
  constant_band_pct: number
  truncated: boolean
  fetched_at: string
  cached: boolean
  window: CascadaWindow
  origin: CascadaPoint[]
  comparison: CascadaPoint[]
}

export interface CascadaFailure {
  service_id: string
  channel_name: string
  reason: string
}

/** A channel a historical scan measured with too few days to judge. */
export interface CascadaInsufficient {
  service_id: string
  channel_name: string
  days_with_data: number
  days_expected: number
  average_pct: number | null
}

export interface CascadaScan {
  scan_id: string
  country: string
  source: DataSource
  /** The dates the averages cover, stated next to every average. */
  window_label: string
  insufficient: CascadaInsufficient[]
  insufficient_count: number
  no_provider: { service_id: string; channel_name: string; reason: string }[]
  ambiguous: { service_id: string; channel_name: string; chosen: string; candidates: string[] }[]
  status: string
  done: number
  total: number
  progress: number
  window: CascadaWindow
  threshold_pct: number
  above: CascadaChannelRow[]
  above_count: number
  measured_count: number
  below_count: number
  failures: CascadaFailure[]
  error: string | null
  complete: boolean
  started_at: string
  finished_at: string | null
}

/** What the cached channel → provider map holds. */
export interface CascadaProviders {
  loaded: boolean
  fetched_at?: string
  group?: string
  rows_read?: number
  rows_kept?: number
  channels?: number
  ambiguous_channels?: number
}

export interface CascadaChannelQuery {
  service_id: string
  channel_name: string
  country: string
}

function cascadaChannelQuery(params: CascadaChannelQuery & { refresh?: boolean }): string {
  const query = new URLSearchParams({
    service_id: params.service_id,
    channel_name: params.channel_name,
    country: params.country,
  })
  if (params.refresh) query.set('refresh', 'true')
  return query.toString()
}

/** One playlist fetch from the poll log, with the lines a finding points at. */
export interface PollData {
  seq: number
  at: string
  layer: string
  variant: string
  kind: string
  url: string
  final_url: string | null
  status: number
  error: string | null
  ttfb_ms: number | null
  total_ms: number
  bytes: number
  msn: number | null
  last_msn: number | null
  headers: Record<string, string>
  hops: { url: string; status: number; location: string | null }[]
  raw: string
  previous: (Omit<PollData, 'previous' | 'highlights' | 'curl' | 'exact'> & { raw: string }) | null
  highlights?: { line: number; reason: string }[]
  curl?: string
  exact?: boolean
}

export interface LocateRequest {
  seq?: number | null
  variant?: string | null
  at?: string | null
  evidence?: Record<string, unknown>
  text?: string
}

export interface FeedbackData {
  id: number
  job_id: string
  rule_id: string
  stream_layer: string
  variant: string | null
  verdict: 'confirmed' | 'false_positive'
  note: string | null
  created_at: string | null
}

export interface AcknowledgementData {
  id: number
  channel_key: string
  channel_name: string | null
  rule_id: string
  variant: string | null
  note: string
  created_at: string | null
  expires_at: string | null
}

export interface RulePrecision {
  confirmed: number
  false_positive: number
  reviewed: number
  precision: number | null
}

/** Who is signed in, and the SMS home page the header's Home and Logout lead to. */
export interface AuthMe {
  user: string
  login_required: boolean
  home_url: string
  logout_url: string
}

export const endpoints = {
  health: () => api.get<Record<string, unknown>>('/health'),
  authMe: () => api.get<AuthMe>('/auth/me'),

  createRealtime: (body: unknown) => api.post<RealtimeSession>('/realtime/sessions', body),

  drmSettings: () => api.get<{ drm: DrmSettings; endpoint_default: string }>('/drm/settings'),
  saveDrmSettings: (body: unknown) => api.put<{ drm: DrmSettings }>('/drm/settings', body),
  drmProbe: (url: string) =>
    api.get<Record<string, unknown> & { player: PlayerDrm }>(
      `/drm/probe?url=${encodeURIComponent(url)}`,
    ),
  stopRealtime: (id: string) => api.del<JobSummary>(`/realtime/sessions/${id}`),
  realtimeResult: (id: string) => api.get<Record<string, unknown>>(`/realtime/sessions/${id}/result`),
  realtimeManifests: (id: string) =>
    api.get<{
      manifests: { layer: string; variant: string; url: string; raw: string; at: string }[]
      /** The latest round's MSN / DSN agreement per layer (`sequence.ladder_sync`). */
      sync?: LadderSync[]
    }>(`/realtime/sessions/${id}/manifests`),
  realtimeSnapshot: (id: string, variant: string, at?: string) =>
    api.get<{
      variant: string
      at: string
      url: string
      raw: string
      diff: string[]
      available: string[]
      summary: Record<string, unknown>
    }>(`/realtime/sessions/${id}/snapshots?variant=${encodeURIComponent(variant)}${at ? `&at=${encodeURIComponent(at)}` : ''}`),

  createAging: (body: unknown) => api.post<JobSummary>('/aging/jobs', body),
  /** `stored_error` is set when the jobs from before this process started could not be read. */
  listAging: () =>
    api.get<{ jobs: JobSummary[]; stored_error?: string | null }>('/aging/jobs'),
  readAging: (id: string) => api.get<JobSummary>(`/aging/jobs/${id}`),
  cancelAging: (id: string) => api.del<JobSummary>(`/aging/jobs/${id}`),
  /** Delete a finished aging job and everything it wrote; a running one is refused (409). */
  deleteAging: (id: string) =>
    api.del<{ deleted: boolean; id: string }>(`/aging/jobs/${id}?purge=true`),

  createBulk: (form: FormData) => api.upload<JobSummary>('/bulk/jobs', form),
  readBulk: (id: string) =>
    api.get<JobSummary & { items: Record<string, unknown>[] }>(`/bulk/jobs/${id}`),
  listBulk: () => api.get<{ jobs: JobSummary[] }>('/bulk/jobs?limit=500'),
  cancelBulk: (id: string) => api.del<JobSummary>(`/bulk/jobs/${id}`),
  /** Delete a finished batch, every channel run in it and its report; refused while running. */
  deleteBulk: (id: string) =>
    api.del<{ deleted: boolean; id: string }>(`/bulk/jobs/${id}?purge=true`),
  validateBulk: (form: FormData) =>
    api.upload<{ rows: Record<string, unknown>[]; errors: Record<string, unknown>[] }>(
      '/bulk/validate',
      form,
    ),

  catalogueCountries: () =>
    api.get<CatalogueCountries>('/catalogue/countries'),
  catalogueChannels: (params: CatalogueQuery) =>
    api.get<CataloguePage>(`/catalogue/channels?${catalogueQuery(params)}`),

  cascadaSession: () => api.get<CascadaSessionState>('/cascada/session'),
  saveCascadaSession: (body: { cookie_header?: string; sessionid?: string; csrftoken?: string }) =>
    api.put<CascadaSessionState>('/cascada/session', body),
  validateCascadaSession: () => api.post<CascadaSessionState>('/cascada/session/validate'),
  forgetCascadaSession: () => api.del<CascadaSessionState>('/cascada/session'),

  cascadaChannel: (params: CascadaChannelQuery & { refresh?: boolean }) =>
    api.get<CascadaChannel>(`/cascada/channel?${cascadaChannelQuery(params)}`),
  cascadaChannelReportUrl: (params: CascadaChannelQuery, fmt: 'csv' | 'xlsx') =>
    api.url(`/cascada/channel/report.${fmt}?${cascadaChannelQuery(params)}`),
  cascadaHistorical: (params: CascadaChannelQuery & { refresh?: boolean }) =>
    api.get<CascadaChannel>(`/cascada/channel/historical?${cascadaChannelQuery(params)}`),
  cascadaHistoricalReportUrl: (params: CascadaChannelQuery, fmt: 'csv' | 'xlsx') =>
    api.url(`/cascada/channel/historical/report.${fmt}?${cascadaChannelQuery(params)}`),
  cascadaProviders: () => api.get<CascadaProviders>('/cascada/providers'),
  refreshCascadaProviders: () => api.post<CascadaProviders>('/cascada/providers/refresh'),
  cascadaErrors: (params: CascadaChannelQuery & { refresh?: boolean }) =>
    api.get<CascadaErrorChannel>(`/cascada/channel/errors?${cascadaChannelQuery(params)}`),
  cascadaErrorsReportUrl: (params: CascadaChannelQuery, fmt: 'csv' | 'xlsx') =>
    api.url(`/cascada/channel/errors/report.${fmt}?${cascadaChannelQuery(params)}`),

  cascadaViewership: (
    params: CascadaChannelQuery & { source: DataSource; refresh?: boolean },
  ) =>
    api.get<CascadaViewershipChannel>(
      `/cascada/channel/viewership?${cascadaChannelQuery(params)}&source=${params.source}`,
    ),
  cascadaViewershipReportUrl: (
    params: CascadaChannelQuery,
    source: DataSource,
    fmt: 'csv' | 'xlsx',
  ) =>
    api.url(
      `/cascada/channel/viewership/report.${fmt}?${cascadaChannelQuery(params)}&source=${source}`,
    ),

  startCascadaScan: (body: { country: string; concurrency?: number; source?: DataSource }) =>
    api.post<CascadaScan>('/cascada/scans', body),
  readCascadaScan: (id: string) => api.get<CascadaScan>(`/cascada/scans/${id}`),
  cancelCascadaScan: (id: string) => api.del<CascadaScan>(`/cascada/scans/${id}`),
  cascadaScanReportUrl: (id: string, fmt: 'csv' | 'xlsx') =>
    api.url(`/cascada/scans/${id}/report.${fmt}`),

  batchSettings: () =>
    api.get<{
      settings: BatchSettings
      defaults: BatchSettings
      effective: Record<string, unknown>
    }>('/batch/settings'),
  saveBatchSettings: (body: BatchSettings) =>
    api.put<{ settings: BatchSettings; defaults: BatchSettings }>('/batch/settings', body),
  batchSchedules: () =>
    api.get<{ schedules: BatchSchedule[]; min_days_between_runs: number }>('/batch/schedules'),
  saveBatchSchedule: (body: Partial<BatchSchedule> & { country: string }) =>
    api.put<BatchSchedule>('/batch/schedules', body),
  deleteBatchSchedule: (country: string) =>
    api.del<{ deleted: boolean }>(`/batch/schedules/${encodeURIComponent(country)}`),

  batchEstimate: (country: string) =>
    api.get<BatchEstimate>(`/batch/estimate?country=${encodeURIComponent(country)}`),
  startBatch: (country: string, source: DataSource) =>
    api.post<Batch>('/batch/batches', { country, source }),
  listBatches: () => api.get<{ batches: Batch[]; count: number }>('/batch/batches'),
  readBatch: (id: string) => api.get<Batch>(`/batch/batches/${id}`),
  cancelBatch: (id: string) => api.del<Batch>(`/batch/batches/${id}`),
  rerunBatch: (id: string) => api.post<Batch>(`/batch/batches/${id}/rerun`),
  batchLog: (id: string) => api.get<{ lines: BatchLogLine[] }>(`/batch/batches/${id}/log`),
  batchLogUrl: (id: string) => api.url(`/batch/batches/${id}/log?download=true`),
  /** Every playlist poll of a run as files, a HAR and a CSV. Read from the database. */
  /** What a run offers to download, for the Reports tab's per-run menu. */
  jobDownloads: (jobId: string) => api.get<JobDownloads>(`/jobs/${jobId}/downloads`),
  // No download address ends in `.zip`: SMS's load balancer answers those paths itself (503).
  networkLogUrl: (jobId: string) => api.url(`/jobs/${jobId}/files/network-log`),
  evidenceUrl: (jobId: string) => api.url(`/jobs/${jobId}/files/evidence`),
  /** Every recorded rendition joined per clip, decrypted copies, and the clip's network log. */
  recordingUrl: (jobId: string) => api.url(`/jobs/${jobId}/files/recording`),
  jobFeedback: (jobId: string) => api.get<{ feedback: FeedbackData[] }>(`/jobs/${jobId}/feedback`),
  giveFeedback: (
    jobId: string,
    body: { rule_id: string; stream_layer: string; variant: string | null; verdict: string; note?: string },
  ) => api.post<FeedbackData>(`/jobs/${jobId}/feedback`, body),
  rulePrecision: () => api.get<{ rules: Record<string, RulePrecision> }>('/rules/precision'),
  jobAcknowledged: (jobId: string) =>
    api.get<{ channel_key: string; acknowledgements: AcknowledgementData[] }>(`/jobs/${jobId}/acknowledged`),
  acknowledge: (body: {
    job_id?: string
    playback_url?: string
    rule_id: string
    variant: string | null
    note: string
    expires_days?: number | null
  }) => api.post<AcknowledgementData>('/acknowledgements', body),
  unacknowledge: (id: number) => api.del<{ deleted: boolean }>(`/acknowledgements/${id}`),
  /** One owner's escalation: text, findings, marked playlists and a cURL per request. */
  escalationPackUrl: (jobId: string, owner: string) =>
    api.url(`/jobs/${jobId}/files/escalation?owner=${encodeURIComponent(owner)}`),
  /** The poll a finding fired on (or the rendition's poll at a moment), lines marked. */
  locatePoll: (jobId: string, body: LocateRequest) =>
    api.post<PollData>(`/jobs/${jobId}/polls/locate`, body),
  batchReportUrl: (id: string, fmt: 'csv' | 'xlsx') =>
    api.url(`/batch/batches/${id}/report.${fmt}`),
  batchColumns: () =>
    api.get<{ columns: string[]; window_days: number; window_label: string }>('/batch/columns'),

  agingSamples: (id: string, params: { from?: string; to?: string; maxPoints?: number } = {}) => {
    const query = new URLSearchParams()
    if (params.from) query.set('from', params.from)
    if (params.to) query.set('to', params.to)
    if (params.maxPoints) query.set('max_points', String(params.maxPoints))
    const suffix = query.toString()
    return api.get<JobSamples>(`/aging/jobs/${id}/samples${suffix ? `?${suffix}` : ''}`)
  },

  listChannels: () => api.get<{ channels: AnalysedChannel[]; count: number }>('/channels'),
  readChannel: (id: string) =>
    api.get<AnalysedChannel & Record<string, unknown>>(`/channels/${id}`),
  deleteChannel: (id: string) =>
    api.del<{ deleted: boolean; reports_removed: number }>(`/channels/${id}`),

  listReports: (query = '') => api.get<{ reports: Record<string, unknown>[] }>(`/reports${query}`),
  deleteReport: (id: number) => api.del<{ deleted: boolean }>(`/reports/${id}`),

  settings: () => api.get<Record<string, unknown>>('/settings'),
  saveSettings: (body: unknown) => api.put<Record<string, unknown>>('/settings', body),
  rules: () => api.get<RuleCatalogue>('/settings/rules'),
  /** Reassign one rule's severity. `null` restores the one the catalogue declares. */
  setRuleSeverity: (ruleId: string, severity: string | null) =>
    api.put<RuleCatalogue>(`/settings/rules/${encodeURIComponent(ruleId)}`, { severity }),
}

/** One declared check, with what it reports today beside what the catalogue declares. */
export interface CatalogueRule {
  id: string
  layer: string
  /** What the rule reports today: the override when there is one, else the declaration. */
  severity: string
  declared_severity: string
  overridden: boolean
  owner: string
  owner_label: string
  title: string
  root_cause: string
  fix: string
  rebuffer_impact: string
  reference: string
  thresholds: string[]
}

export interface RuleCatalogue {
  count: number
  severities: string[]
  overridden_count: number
  rules: CatalogueRule[]
}

// --- Automated batches ------------------------------------------------------

/** What a batch was configured with. A running batch keeps the values it started with. */
export interface BatchSettings {
  analysis_duration_minutes: number
  analysis_concurrency: number
  max_runtime_minutes: number
  aging_enabled: boolean
  aging_duration_days: number
  aging_max_concurrent: number
  correlation_tolerance_s: number
  spike_min_minutes: number
  retention_per_country: number
  /** Where a scheduled batch reads rebuffering from. A batch started by hand names its own. */
  scheduled_data_source: DataSource
  /** Rules the report's Issues and Analysis Summary columns leave out, by rule id. */
  report_excluded_rules: string[]
}

export interface BatchItem {
  service_id: string
  channel_name: string
  country: string
  playback_url: string
  average_pct: number | null
  max_pct: number | null
  minutes_above: number
  status: string
  job_id: string | null
  aging_job_id: string | null
  error: string | null
  /** The report's Issues cell: one line per ERROR or CRITICAL issue. */
  issues: string | null
  /** The report's Analysis Summary cell: each issue explained under the same number. */
  summary: string | null
  correlation: Record<string, unknown>
  /** Viewing time this week and last, and last week's rebuffering (`app/batch/viewership.py`). */
  viewership?: BatchViewership | null
}

export interface BatchViewership {
  source?: DataSource
  unit?: string
  granularity?: 'minute' | 'day' | ''
  current?: number | null
  previous?: number | null
  change?: { verdict: string; text: string }
  previous_average_pct?: number | null
  high_rr_last_week?: boolean | null
  error?: string
}

export interface Batch {
  id: string
  country: string
  /** 'manual' when an operator started it, 'scheduled' when the weekly firing did. */
  kind: string
  status: string
  phase: string
  running: boolean
  channels_listed: number
  channels_scanned: number
  channels_above: number
  channels_analysed: number
  channels_failed: number
  /** The measurement window the averages cover, which the report labels its column from. */
  window_from: string | null
  window_to: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  error: string | null
  settings: Record<string, unknown>
  /** Which CASCADA source selected this batch's channels. */
  data_source: DataSource
  items?: BatchItem[]
}

export interface BatchSchedule {
  country: string
  enabled: boolean
  /** Monday is 0, matching the backend and `Date.getUTCDay()` shifted. */
  weekday: number
  hour_utc: number
  minute_utc: number
  overrides: Record<string, unknown>
  last_fired_at: string | null
  last_success_at: string | null
  last_reason: string | null
}

export interface BatchEstimate {
  country: string
  channels_listed: number
  analysis_duration_minutes: number
  analysis_concurrency: number
  max_runtime_minutes: number
  channels_within_runtime: number
  worst_case_runtime_minutes: number
  window_days: number
}

export interface BatchLogLine {
  at: string
  level: string
  message: string
}

/** One job's stored samples, already shaped for the Realtime chart components. */
export interface JobSamples {
  job_id: string
  range: {
    from: string | null
    to: string | null
    first_sample: string | null
    last_sample: string | null
  }
  counts: Record<string, number>
  max_points: number
  downsampled: boolean
  snapshots: PlaylistSnapshotData[]
  segments: SegmentResultData[]
  /** Declared BANDWIDTH per rung, in bit/s, or null for a rung that declares none. */
  declared: Record<string, number | null>
  player: Record<string, unknown>[]
  vpb: Record<string, { at: string; level_s: number; state: string }[]>
  /** Set when the run recorded no player samples, which an aging run never does. */
  player_note: string
}
