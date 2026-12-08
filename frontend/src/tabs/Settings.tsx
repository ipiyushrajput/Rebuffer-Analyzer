/**
 * Settings tab: thresholds, User-Agent profile, concurrency limits and retention.
 *
 * A change applies to jobs started afterwards. Running jobs keep the thresholds they started
 * with, so a report always states the values its findings were measured against. The save bar
 * stays on screen and counts the edits, so nothing is changed without being committed.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { endpoints, type CatalogueSourceOption, type RulePrecision } from '../api/client'
import { BatchSettingsPanel } from '../components/BatchSettingsPanel'
import { CascadaSession, ProviderMapPanel } from '../components/CascadaSession'
import { AlertsPanel } from '../components/AlertsPanel'
import { DrmSettingsPanel } from '../components/DrmSettingsPanel'
import { PageBody, PageHeader } from '../components/layout/PageHeader'
import {
  Card,
  CardHeader,
  EmptyState,
  Field,
  InlineAlert,
  SeverityChip,
  Tabs,
  cx,
} from '../components/ui'
import { IconCheck, IconSearch } from '../components/ui/icons'
import { VPB_MODES, type Severity } from '../lib/constants'
import { useUaProfiles } from '../lib/uaProfiles'

interface SettingsPayload {
  thresholds: Record<string, number | string | boolean>
  defaults: Record<string, number | string | boolean>
  preferences: Record<string, number | boolean | string>
  ua_profiles: { id: string; label: string; user_agent: string }[]
  catalogue_sources?: CatalogueSourceOption[]
  preview_deliveries?: { id: string; label: string }[]
}

type GroupId =
  | 'profile'
  | 'rebuffering'
  | 'playlists'
  | 'delivery'
  | 'segments'
  | 'ladder'
  | 'incidents'
  | 'cascada'
  | 'batch'
  | 'drm'
  | 'alerts'
  | 'rules'

const GROUPS: { id: GroupId; title: string; keys: string[] }[] = [
  {
    id: 'rebuffering',
    title: 'Rebuffering',
    keys: [
      'rebuffer_ratio_threshold',
      'vpb_mode',
      'vpb_apply_byte_caps',
      'vpb_fhd_total_mb',
      'vpb_fhd_total_s',
      'vpb_uhd_total_mb',
      'vpb_uhd_total_s',
      'vpb_uhd_min_height',
      'vpb_startup_fraction',
      'vpb_resume_fraction',
      'vpb_low_watermark_fraction',
      'vpb_outage_threshold_s',
    ],
  },
  {
    id: 'playlists',
    title: 'Playlists and sequence numbers',
    keys: [
      'stale_playlist_factor',
      'cross_variant_msn_error_spread',
      'cross_variant_dsn_tolerance',
      // Renditions are polled together in rounds; a cross-variant finding is recorded once it
      // holds for this many rounds in a row.
      'cross_variant_confirm_rounds',
      'cross_variant_duration_tolerance_s',
      'cross_variant_pdt_tolerance_s',
      'min_live_window_multiple',
      'segment_extinf_max_ratio_to_td',
      'segment_extinf_absolute_max_s',
      'playlist_cache_max_age_factor',
      'master_repoll_interval_s',
    ],
  },
  {
    id: 'delivery',
    title: 'Delivery',
    keys: [
      'download_ratio_warn',
      'download_ratio_error',
      'ttfb_budget_ms',
      'request_timeout_s',
      'bandwidth_overshoot_tolerance',
    ],
  },
  {
    id: 'segments',
    title: 'Segments and bitstreams',
    keys: [
      'tiny_segment_bytes',
      'extinf_vs_actual_tolerance_s',
      'pts_gap_tolerance_ms',
      'av_skew_normal_ms',
      'av_skew_error_ms',
      'av_pts_delta_critical_ms',
      // Demuxed ladders only: how long a video segment waits for the audio segment covering
      // it, and how far apart the two may start and still be the same moment.
      'av_pair_defer_refreshes',
      'av_pair_min_overlap_fraction',
      // AUD-007: how far audio may move against video across a run of matched pairs.
      'av_drift_min_s',
      'av_drift_fraction',
    ],
  },
  {
    id: 'ladder',
    title: 'Ladder',
    keys: ['lowest_rung_max_kbps', 'max_adjacent_rung_ratio', 'bandwidth_variation_tolerance'],
  },
  {
    id: 'incidents',
    title: 'Incidents and sampling',
    keys: [
      'incident_open_s',
      'incident_clear_s',
      'nth_segment_sampling_other_rungs',
      'ladder_sweep_interval_s',
      'evidence_window_s',
      'evidence_max_bytes',
      'evidence_segments_per_rendition',
      'recording_preroll_s',
      'recording_postroll_s',
      'segment_retry_attempts',
      'segment_retry_backoff_s',
      // INFO-007: how late the analyzer's own one-second supervisor may wake before the run
      // states that its timings carry the host's delay.
      'selfcheck_loop_lag_ms',
    ],
  },
  {
    id: 'cascada',
    title: 'CASCADA',
    keys: [
      'cascada_rebuffering_threshold_pct',
      'cascada_error_threshold_per_min',
      'cascada_window_days',
      'cascada_scan_concurrency',
      'cascada_cache_ttl_minutes',
      'cascada_historical_min_days',
      'cascada_historical_batch_size',
      'cascada_provider_map_ttl_hours',
    ],
  },
]

const TABS: { id: GroupId; label: string }[] = [
  { id: 'profile', label: 'Fetch profile' },
  ...GROUPS.map((group) => ({ id: group.id, label: group.title })),
  { id: 'batch', label: 'Automated batches' },
  { id: 'drm', label: 'DRM' },
  { id: 'alerts', label: 'Alerts' },
  { id: 'rules', label: 'Rule catalogue' },
]

/** Threshold keys are the machine identifier; the sentence above them is the human one. */
function humanise(key: string): string {
  const text = key.replace(/_/g, ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

export function SettingsTab() {
  const queryClient = useQueryClient()
  const { data, isLoading } = useQuery({ queryKey: ['settings'], queryFn: endpoints.settings })
  const settings = data as SettingsPayload | undefined

  const uaProfiles = useUaProfiles()
  const [tab, setTab] = useState<GroupId>('profile')
  const [thresholds, setThresholds] = useState<Record<string, number | string | boolean>>({})
  const [preferences, setPreferences] = useState<Record<string, number | boolean | string>>({})
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (settings) {
      setThresholds(settings.thresholds)
      setPreferences(settings.preferences)
    }
  }, [settings])

  const save = useMutation({
    mutationFn: () => endpoints.saveSettings({ thresholds, preferences }),
    onSuccess: () => {
      setError(null)
      setSaved(true)
      window.setTimeout(() => setSaved(false), 2500)
      void queryClient.invalidateQueries({ queryKey: ['settings'] })
      // The country list is the chosen catalogue's: a changed source changes it everywhere.
      void queryClient.invalidateQueries({ queryKey: ['catalogue-countries'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  const edited = useMemo(() => {
    if (!settings) return []
    // A preference counts as a change like a threshold does, so changing only the User-Agent
    // profile or the catalogue source can be saved on its own.
    return [
      ...Object.keys(thresholds).filter(
        (key) => String(thresholds[key]) !== String(settings.thresholds[key]),
      ),
      ...Object.keys(preferences).filter(
        (key) => String(preferences[key]) !== String(settings.preferences[key]),
      ),
    ]
  }, [thresholds, preferences, settings])
  const catalogueSources = settings?.catalogue_sources ?? []
  const chosenCatalogue = catalogueSources.find(
    (option) => option.id === String(preferences.catalogue_source ?? ''),
  )

  if (isLoading || !settings) {
    return (
      <>
        <PageHeader title="Settings" />
        <PageBody>
          <Card>
            <EmptyState title="Loading…" />
          </Card>
        </PageBody>
      </>
    )
  }

  const offDefault = (key: string) => String(thresholds[key]) !== String(settings.defaults[key])
  const group = GROUPS.find((item) => item.id === tab)

  return (
    <div className="flex min-h-screen flex-col">
      <PageHeader
        title="Settings"
        status={
          edited.length > 0 ? (
            <span className="chip-violet">{edited.length} unsaved</span>
          ) : (
            <span className="chip-clean">Saved</span>
          )
        }
      />

      <PageBody className="flex-1">
        <Card>
          <div className="px-2 pt-1">
            <Tabs tabs={TABS} value={tab} onChange={setTab} />
          </div>

          {/* --- fetch profile ------------------------------------------------ */}
          <div className={tab === 'profile' ? '' : 'panel-hidden'}>
            <CardHeader
              title="Fetch profile and limits"
            />
            <div className="grid gap-4 px-5 pb-5 md:grid-cols-2 xl:grid-cols-4">
              <Field label="Default User-Agent profile" htmlFor="pref-ua">
                <select
                  id="pref-ua"
                  className="input"
                  value={String(preferences.ua_profile ?? uaProfiles[0]?.id ?? '')}
                  onChange={(e) => setPreferences({ ...preferences, ua_profile: e.target.value })}
                >
                  {uaProfiles.map((profile) => (
                    <option key={profile.id} value={profile.id}>
                      {profile.label}
                    </option>
                  ))}
                </select>
                {/*
                 * The label names a device; the string is what a CDN and a packager actually
                 * answer. Both are shown because an operator picking a profile is choosing a
                 * measurement condition, not a cosmetic setting.
                 */}
                <p className="mt-1 break-all font-mono text-[11px] leading-snug text-ink-muted">
                  {uaProfiles.find((p) => p.id === String(preferences.ua_profile ?? ''))
                    ?.user_agent ?? ''}
                </p>
              </Field>
              <Field label="Channel catalogue" htmlFor="pref-catalogue">
                <select
                  id="pref-catalogue"
                  className="input"
                  value={String(preferences.catalogue_source ?? catalogueSources[0]?.id ?? '')}
                  onChange={(e) =>
                    setPreferences({ ...preferences, catalogue_source: e.target.value })
                  }
                >
                  {catalogueSources.map((option) => (
                    <option key={option.id} value={option.id}>
                      {option.label}
                    </option>
                  ))}
                </select>
                {/*
                 * Where All channels, the CASCADA scan and automated batches read each country's
                 * channel list. OSB needs its service key on the server; the page is told only
                 * whether it is set.
                 */}
                <p className="mt-1 text-micro leading-snug text-ink-muted">
                  Used by All channels, CASCADA scans and automated batches.
                  {chosenCatalogue && !chosenCatalogue.configured && (
                    <span className="text-pink-600">
                      {' '}
                      The OSB service key is not set on the server (RBA_OSB_SERVICE_KEY in
                      backend/.env), so OSB requests fail until it is.
                    </span>
                  )}
                </p>
              </Field>
              <Field label="Preview delivery" htmlFor="pref-preview-delivery">
                <select
                  id="pref-preview-delivery"
                  className="input"
                  value={String(preferences.preview_delivery ?? 'direct-first')}
                  onChange={(e) =>
                    setPreferences({ ...preferences, preview_delivery: e.target.value })
                  }
                >
                  {(settings.preview_deliveries ?? []).map((option) => (
                    <option key={option.id} value={option.id}>
                      {option.label}
                    </option>
                  ))}
                </select>
                {/*
                 * Only the Realtime preview player is affected. Whatever it loads through
                 * StreamLens crosses the shared load balancer; the analysis itself is always
                 * fetched by the backend and never crosses it.
                 */}
                <p className="mt-1 text-micro leading-snug text-ink-muted">
                  Where the Realtime preview player loads the stream from. Anything it loads
                  through StreamLens crosses the shared load balancer; the analysis and every
                  chart are measured the same way in every mode.
                </p>
              </Field>
              <Field label="Maximum concurrent jobs" htmlFor="pref-jobs">
                <input
                  id="pref-jobs"
                  className="input-mono"
                  type="number"
                  min={1}
                  max={200}
                  value={Number(preferences.max_concurrent_jobs ?? 20)}
                  onChange={(e) =>
                    setPreferences({ ...preferences, max_concurrent_jobs: Number(e.target.value) })
                  }
                />
              </Field>
              <Field label="Default bulk concurrency" htmlFor="pref-bulk">
                <input
                  id="pref-bulk"
                  className="input-mono"
                  type="number"
                  min={1}
                  max={50}
                  value={Number(preferences.bulk_default_concurrency ?? 5)}
                  onChange={(e) =>
                    setPreferences({
                      ...preferences,
                      bulk_default_concurrency: Number(e.target.value),
                    })
                  }
                />
              </Field>
              {/* One retention for everything: runs, findings, reports, poll logs, recordings,
                  archives, batches and CASCADA samples, in the database and in storage. */}
              <Field
                label="Retention (days) — everything StreamLens keeps"
                htmlFor="pref-retention"
              >
                <input
                  id="pref-retention"
                  className="input-mono"
                  type="number"
                  min={1}
                  max={365}
                  value={Number(preferences.sample_retention_days ?? 30)}
                  onChange={(e) =>
                    setPreferences({ ...preferences, sample_retention_days: Number(e.target.value) })
                  }
                />
              </Field>
            </div>
          </div>

          {/* --- threshold groups --------------------------------------------- */}
          {group && (
            <div>
              <CardHeader title={group.title} />
              <div className="grid gap-4 px-5 pb-5 md:grid-cols-2 xl:grid-cols-3">
                {group.keys
                  .filter((key) => key in thresholds)
                  .map((key) => (
                    <div key={key}>
                      <label className="field-label flex flex-wrap items-baseline gap-2" htmlFor={`threshold-${key}`}>
                        <span>{humanise(key)}</span>
                        {offDefault(key) && (
                          <span className="font-mono text-[10px] normal-case text-violet-500">
                            default {String(settings.defaults[key])}
                          </span>
                        )}
                      </label>
                      {typeof thresholds[key] === 'boolean' ? (
                        /* A threshold that is on or off, not a quantity. */
                        <label className="flex items-center gap-2 pt-1 text-small text-ink-soft">
                          <input
                            id={`threshold-${key}`}
                            type="checkbox"
                            className="h-4 w-4 accent-brand-600"
                            checked={Boolean(thresholds[key])}
                            onChange={(e) =>
                              setThresholds({ ...thresholds, [key]: e.target.checked })
                            }
                          />
                          {thresholds[key] ? 'Applied' : 'Not applied'}
                        </label>
                      ) : key === 'vpb_mode' ? (
                        <select
                          id={`threshold-${key}`}
                          className="input"
                          value={String(thresholds[key])}
                          onChange={(e) => setThresholds({ ...thresholds, [key]: e.target.value })}
                        >
                          {VPB_MODES.map((mode) => (
                            <option key={mode.id} value={mode.id}>
                              {mode.label}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          id={`threshold-${key}`}
                          className={cx('input-mono', offDefault(key) && 'border-violet-300')}
                          type="number"
                          step="any"
                          value={Number(thresholds[key])}
                          onChange={(e) =>
                            setThresholds({ ...thresholds, [key]: Number(e.target.value) })
                          }
                        />
                      )}
                      <p className="mt-1 font-mono text-[10px] text-ink-faint">{key}</p>
                    </div>
                  ))}
              </div>
            </div>
          )}

          {/* --- automated batches ---------------------------------------------
              Batch settings and the weekly firing save through their own endpoints, so the
              panel carries its own save rather than the bar below. */}
          <div className={tab === 'batch' ? 'p-4 pt-2' : 'panel-hidden'}>
            <BatchSettingsPanel />
          </div>

          {/* --- DRM -----------------------------------------------------------
              Configured once per deployment, through its own endpoints, so the panel carries
              its own save rather than the bar below. */}
          <div className={tab === 'drm' ? 'p-4 pt-2' : 'panel-hidden'}>
            <DrmSettingsPanel />
          </div>

          {/* --- alerts: saved through their own endpoint, like DRM ------------- */}
          <div className={tab === 'alerts' ? 'p-4 pt-2' : 'panel-hidden'}>
            <AlertsPanel />
          </div>

          {/* --- rule catalogue ------------------------------------------------ */}
          <div className={tab === 'rules' ? '' : 'panel-hidden'}>
            <RuleCatalogue />
          </div>
        </Card>

        {/* The session is not a threshold: it is stored and validated on its own, outside
            the save bar, because pasting one has to take effect immediately. */}
        {tab === 'cascada' && (
          <div className="space-y-4">
            <CascadaSession />
            <ProviderMapPanel />
          </div>
        )}

        {error && <InlineAlert tone="error">{error}</InlineAlert>}
      </PageBody>

      {/* --- the save bar ----------------------------------------------------
          Hidden on the batch and DRM tabs: those panels save through their own endpoints and
          carry their own button, and a second Save on the same screen saves something else. */}
      <div
        className={cx(
          'sticky bottom-0 z-20 border-t border-rail-border bg-rail px-6 py-3',
          (tab === 'batch' || tab === 'drm' || tab === 'alerts') && 'hidden',
        )}
      >
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            className="btn-primary"
            onClick={() => save.mutate()}
            disabled={save.isPending || edited.length === 0}
          >
            {save.isPending
              ? 'Saving'
              : edited.length === 0
                ? 'Save changes'
                : `Save ${edited.length} change${edited.length === 1 ? '' : 's'}`}
          </button>
          <button
            type="button"
            className="btn border-rail-border bg-rail-hover text-rail-text hover:bg-rail-active"
            onClick={() => setThresholds(settings.defaults)}
          >
            Restore defaults
          </button>
          {saved && (
            <span className="chip-clean">
              <IconCheck size={12} />
              Saved
            </span>
          )}
        </div>
      </div>
    </div>
  )
}

/**
 * The rule catalogue, and the one thing about a rule a deployment may change.
 *
 * A team that has accepted a defect, or reads one more seriously than the product does,
 * reassigns its severity here. The catalogue's own declaration is never edited: it stays the
 * product's opinion and is shown beside the reassignment, so a report and this table can
 * never disagree without saying why. The change applies to jobs started afterwards.
 */
function RuleCatalogue() {
  const queryClient = useQueryClient()
  const { data } = useQuery({ queryKey: ['rules'], queryFn: endpoints.rules })
  // Engineers' verdicts on findings, per rule: the share of reviewed findings that were real.
  const precision = useQuery({ queryKey: ['rule-precision'], queryFn: endpoints.rulePrecision })
  const [filter, setFilter] = useState('')
  const [onlyChanged, setOnlyChanged] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const reassign = useMutation({
    mutationFn: ({ id, severity }: { id: string; severity: string | null }) =>
      endpoints.setRuleSeverity(id, severity),
    onSuccess: (next) => {
      setError(null)
      queryClient.setQueryData(['rules'], next)
    },
    onError: (err: Error) => setError(err.message),
  })

  const rules = data?.rules ?? []
  const severities = data?.severities ?? []

  const visible = rules.filter((rule) => {
    if (onlyChanged && !rule.overridden) return false
    return filter
      ? `${rule.id} ${rule.title} ${rule.layer} ${rule.owner_label}`
          .toLowerCase()
          .includes(filter.toLowerCase())
      : true
  })

  return (
    <div>
      <CardHeader
        title="Rule catalogue"
        subtitle={`${data?.count ?? 0} rules, each with the threshold it reads and the party that owns the fix. Changing a severity here changes what every job started afterwards reports.`}
        actions={
          <label className="relative">
            <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-faint">
              <IconSearch size={14} />
            </span>
            <input
              className="input max-w-[260px] pl-8"
              placeholder="Filter by id, title, layer or owner"
              name="rule_filter"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </label>
        }
      />

      <div className="flex flex-wrap items-center gap-3 px-5 pb-3">
        <label className="flex items-center gap-2 text-small text-ink-soft">
          <input
            type="checkbox"
            className="h-4 w-4 accent-brand-600"
            checked={onlyChanged}
            onChange={(e) => setOnlyChanged(e.target.checked)}
            name="rules_only_changed"
          />
          Only reassigned rules
        </label>
        <span className="chip-neutral">{data?.overridden_count ?? 0} reassigned</span>
        {(data?.overridden_count ?? 0) > 0 && (
          <button
            type="button"
            className="btn-quiet"
            disabled={reassign.isPending}
            onClick={() => {
              for (const rule of rules.filter((item) => item.overridden)) {
                reassign.mutate({ id: rule.id, severity: null })
              }
            }}
          >
            Restore every declared severity
          </button>
        )}
      </div>

      {error && (
        <div className="px-5 pb-3">
          <InlineAlert tone="error">{error}</InlineAlert>
        </div>
      )}
      {visible.length === 0 ? (
        <EmptyState title={onlyChanged ? 'No reassigned rules' : 'No rule matches the filter'} />
      ) : (
        <div className="max-h-[560px] overflow-auto">
          <table className="table table-hover">
            <thead className="sticky top-0">
              <tr>
                <th>ID</th>
                <th>Severity</th>
                <th>Owner</th>
                <th>Title, root cause and fix</th>
                <th>Thresholds</th>
                <th>Reviewed</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((rule) => (
                <tr key={rule.id}>
                  <td className="font-mono text-micro text-ink">{rule.id}</td>
                  <td>
                    <div className="flex flex-col gap-1">
                      <SeverityChip severity={rule.severity as Severity} />
                      <select
                        className="input max-w-[130px] py-1 text-micro"
                        aria-label={`Severity for ${rule.id}`}
                        name={`severity_${rule.id}`}
                        value={rule.severity}
                        disabled={reassign.isPending}
                        onChange={(e) =>
                          reassign.mutate({ id: rule.id, severity: e.target.value })
                        }
                      >
                        {severities.map((name) => (
                          <option key={name} value={name}>
                            {name}
                          </option>
                        ))}
                      </select>
                      {rule.overridden && (
                        <button
                          type="button"
                          className="text-left font-mono text-[10px] text-violet-500 hover:underline"
                          title={`Restore the declared severity, ${rule.declared_severity}`}
                          disabled={reassign.isPending}
                          onClick={() => reassign.mutate({ id: rule.id, severity: null })}
                        >
                          declared {rule.declared_severity} · restore
                        </button>
                      )}
                    </div>
                  </td>
                  <td className="text-micro text-ink-soft">{rule.owner_label}</td>
                  <td className="max-w-[560px]">
                    <p className="text-body font-semibold text-ink">{rule.title}</p>
                    <p className="mt-0.5 text-micro text-ink-muted">{rule.root_cause}</p>
                    <p className="text-micro text-ink-muted">Fix: {rule.fix}</p>
                  </td>
                  <td className="font-mono text-micro text-ink-soft">
                    {rule.thresholds.join(', ') || '—'}
                  </td>
                  <td className="whitespace-nowrap font-mono text-micro">
                    <PrecisionCell value={precision.data?.rules[rule.id]} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

/** Confirmed / false positive, and the share that were real; a dash before any review. */
function PrecisionCell({ value }: { value?: RulePrecision }) {
  if (!value || value.reviewed === 0) return <span className="text-ink-faint">—</span>
  const share = value.precision ?? 0
  return (
    <span
      className={share < 0.5 ? 'text-pink-600' : share < 0.8 ? 'text-violet-600' : 'text-clean-600'}
      title={`${value.confirmed} confirmed, ${value.false_positive} false positive`}
    >
      {Math.round(share * 100)}% real · {value.confirmed}✓ {value.false_positive}✗
    </span>
  )
}
