/**
 * The batch configuration: what an automated batch does, and when it does it by itself.
 *
 * These are not analysis thresholds, so they are not on the Settings save bar. They have
 * their own endpoints, their own defaults and their own save, for the same reason the CASCADA
 * session does: a schedule is a row that a running loop reads every minute, and a half-edited
 * one would fire.
 *
 * A batch already running is untouched by anything saved here. It froze its settings when it
 * started, and its report states the values it used.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { endpoints, type BatchSchedule, type BatchSettings } from '../api/client'
import { Card, CardHeader, Field, InlineAlert, cx } from '../components/ui'
import { IconCheck, IconTrash } from '../components/ui/icons'
import { localDateTime, utcTitle } from '../lib/format'

/** Monday is 0, matching the backend and the `batch_schedules` row. */
const WEEKDAYS = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
]

/** Every editable batch setting. */
const FIELDS: {
  key: keyof BatchSettings
  label: string
  hint?: string
  min: number
  max: number
}[] = [
  {
    key: 'analysis_duration_minutes',
    label: 'Analysis duration per channel (minutes)',
    min: 1,
    max: 240,
  },
  {
    key: 'analysis_concurrency',
    label: 'Channels analysed in parallel',
    min: 1,
    max: 16,
  },
  {
    key: 'max_runtime_minutes',
    label: 'Maximum batch runtime (minutes)',
    min: 10,
    max: 1440,
  },
  {
    key: 'aging_duration_days',
    label: 'Aging duration (days)',
    min: 1,
    max: 30,
  },
  {
    key: 'aging_max_concurrent',
    label: 'Aging runs held at once',
    min: 1,
    max: 50,
  },
  {
    key: 'correlation_tolerance_s',
    label: 'Spike-to-event tolerance (seconds)',
    min: 0,
    max: 3600,
  },
  {
    key: 'spike_min_minutes',
    label: 'Minutes to make a spike',
    min: 1,
    max: 120,
  },
  {
    key: 'retention_per_country',
    label: 'Batches kept per country',
    hint: '0 keeps every batch',
    min: 0,
    max: 500,
  },
]

export function BatchSettingsPanel() {
  const queryClient = useQueryClient()
  const { data } = useQuery({ queryKey: ['batch-settings'], queryFn: endpoints.batchSettings })

  const [draft, setDraft] = useState<BatchSettings | null>(null)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (data) setDraft(data.settings)
  }, [data])

  const save = useMutation({
    mutationFn: (body: BatchSettings) => endpoints.saveBatchSettings(body),
    onSuccess: () => {
      setError(null)
      setSaved(true)
      window.setTimeout(() => setSaved(false), 2500)
      void queryClient.invalidateQueries({ queryKey: ['batch-settings'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  if (!data || !draft) {
    return (
      <Card>
        <CardHeader title="Automated batches" />
      </Card>
    )
  }

  const effective = data.effective as Record<string, number>
  const edited = FIELDS.some((field) => draft[field.key] !== data.settings[field.key])
  const agingEdited = draft.aging_enabled !== data.settings.aging_enabled
  const sourceEdited = draft.scheduled_data_source !== data.settings.scheduled_data_source
  const excludedEdited =
    draft.report_excluded_rules.join(',') !== data.settings.report_excluded_rules.join(',')
  const dirty = edited || agingEdited || sourceEdited || excludedEdited
  const offDefault = (key: keyof BatchSettings) =>
    JSON.stringify(draft[key]) !== JSON.stringify(data.defaults[key])

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader
          title="Automated batches"
          actions={
            dirty ? <span className="chip-violet">unsaved</span> : <span className="chip-clean">Saved</span>
          }
        />

        <div className="px-5 pb-4">
          <InlineAlert tone="info">
            Window <span className="font-mono">{effective.window_days}</span> days · threshold{' '}
            <span className="font-mono">{effective.threshold_pct}%</span> (set on the CASCADA tab)
          </InlineAlert>
        </div>

        <div className="grid gap-4 px-5 pb-5 md:grid-cols-2 xl:grid-cols-3">
          {FIELDS.map((field) => (
            <Field
              key={field.key}
              label={field.label}
              htmlFor={`batch-${field.key}`}
              hint={field.hint}
            >
              <input
                id={`batch-${field.key}`}
                className={cx('input-mono', offDefault(field.key) && 'border-violet-300')}
                type="number"
                min={field.min}
                max={field.max}
                value={Number(draft[field.key])}
                onChange={(e) =>
                  setDraft({ ...draft, [field.key]: Number(e.target.value) })
                }
              />
              <p className="mt-1 font-mono text-[10px] text-ink-faint">
                {field.key}
                {offDefault(field.key) && ` · default ${String(data.defaults[field.key])}`}
              </p>
            </Field>
          ))}

          <Field
            label="Aging after a scheduled batch"
            htmlFor="batch-aging-enabled"
            hint="Scheduled batches only"
          >
            <label className="flex items-center gap-2 pt-1 text-small text-ink-soft">
              <input
                id="batch-aging-enabled"
                type="checkbox"
                className="h-4 w-4 accent-brand-600"
                checked={draft.aging_enabled}
                onChange={(e) => setDraft({ ...draft, aging_enabled: e.target.checked })}
              />
              {draft.aging_enabled
                ? 'Above-threshold channels age for the week that follows'
                : 'No aging run is started'}
            </label>
            <p className="mt-1 font-mono text-[10px] text-ink-faint">aging_enabled</p>
          </Field>

          <Field
            label="Default data source for scheduled/automated batches"
            htmlFor="batch-scheduled-source"
          >
            <select
              id="batch-scheduled-source"
              className={cx('input', offDefault('scheduled_data_source') && 'border-violet-300')}
              value={draft.scheduled_data_source}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  scheduled_data_source: e.target.value as BatchSettings['scheduled_data_source'],
                })
              }
            >
              <option value="historical">historical</option>
              <option value="realtime">realtime</option>
            </select>
            <p className="mt-1 font-mono text-[10px] text-ink-faint">
              scheduled_data_source
              {offDefault('scheduled_data_source') &&
                ` · default ${String(data.defaults.scheduled_data_source)}`}
            </p>
          </Field>

          <Field
            label="Rules left out of the partner report"
            htmlFor="batch-report-excluded"
            hint="Rule ids, comma separated. Still measured and shown in the analysis."
          >
            <ExcludedRulesInput
              value={draft.report_excluded_rules}
              highlighted={offDefault('report_excluded_rules')}
              onChange={(rules) => setDraft({ ...draft, report_excluded_rules: rules })}
            />
            <p className="mt-1 font-mono text-[10px] text-ink-faint">
              report_excluded_rules
              {offDefault('report_excluded_rules') &&
                ` · default ${data.defaults.report_excluded_rules.join(', ')}`}
            </p>
          </Field>
        </div>

        <div className="flex flex-wrap items-center gap-3 card-divider px-5 py-3">
          <button
            type="button"
            className="btn-primary"
            onClick={() => save.mutate(draft)}
            disabled={save.isPending || !dirty}
          >
            {save.isPending ? 'Saving' : 'Save batch settings'}
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => setDraft(data.defaults)}
            disabled={save.isPending}
          >
            Restore defaults
          </button>
          {saved && (
            <span className="chip-clean">
              <IconCheck size={12} />
              Saved
            </span>
          )}
          <span className="ml-auto max-w-lg text-micro leading-snug text-ink-muted">
            A batch that is already running keeps the settings it started with, and its report
            states them.
          </span>
        </div>

        {error && (
          <div className="px-5 pb-4">
            <InlineAlert tone="error">{error}</InlineAlert>
          </div>
        )}
      </Card>

      <ScheduleTable />
    </div>
  )
}

/**
 * The rule ids as typed. The text is kept as typed while it is edited, so a trailing comma
 * does not vanish under the cursor; the list it stands for goes to the draft on every change.
 */
function ExcludedRulesInput({
  value,
  highlighted,
  onChange,
}: {
  value: string[]
  highlighted: boolean
  onChange: (rules: string[]) => void
}) {
  const [text, setText] = useState(value.join(', '))

  useEffect(() => {
    const parsed = text
      .split(',')
      .map((rule) => rule.trim().toUpperCase())
      .filter(Boolean)
    if (parsed.join(',') !== value.join(',')) setText(value.join(', '))
    // Only an outside change (load, Restore defaults) rewrites the text.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value])

  return (
    <input
      id="batch-report-excluded"
      className={cx('input-mono', highlighted && 'border-violet-300')}
      type="text"
      value={text}
      placeholder="MED-004, MED-014, MED-016"
      onChange={(e) => {
        setText(e.target.value)
        onChange(
          e.target.value
            .split(',')
            .map((rule) => rule.trim().toUpperCase())
            .filter(Boolean),
        )
      }}
    />
  )
}

/** The weekly firings: one row per country, each one a `batch_schedules` row. */
function ScheduleTable() {
  const queryClient = useQueryClient()
  const { data } = useQuery({ queryKey: ['batch-schedules'], queryFn: endpoints.batchSchedules })
  const { data: catalogue } = useQuery({
    queryKey: ['catalogue-countries'],
    queryFn: endpoints.catalogueCountries,
  })

  const [adding, setAdding] = useState('')
  const [error, setError] = useState<string | null>(null)

  const invalidate = () => {
    setError(null)
    void queryClient.invalidateQueries({ queryKey: ['batch-schedules'] })
  }

  const save = useMutation({
    mutationFn: (body: Partial<BatchSchedule> & { country: string }) =>
      endpoints.saveBatchSchedule(body),
    onSuccess: invalidate,
    onError: (err: Error) => setError(err.message),
  })
  const remove = useMutation({
    mutationFn: (country: string) => endpoints.deleteBatchSchedule(country),
    onSuccess: invalidate,
    onError: (err: Error) => setError(err.message),
  })

  const schedules = data?.schedules ?? []
  const gap = data?.min_days_between_runs ?? 7
  const countries = catalogue?.countries ?? []
  const configured = new Set(schedules.map((row) => row.country))
  const available = countries.filter((country) => !configured.has(country.code))

  const patch = (row: BatchSchedule, change: Partial<BatchSchedule>) =>
    save.mutate({
      country: row.country,
      enabled: row.enabled,
      weekday: row.weekday,
      hour_utc: row.hour_utc,
      minute_utc: row.minute_utc,
      overrides: row.overrides,
      ...change,
    })

  return (
    <Card>
      <CardHeader
        title="Weekly firing"
        subtitle={`A country fires on its weekday and time, and is skipped with a recorded reason when a batch for it is still running or fewer than ${gap} days have passed since its last success.`}
        actions={
          available.length > 0 && (
            <div className="flex items-center gap-2">
              <select
                className="input max-w-[220px]"
                aria-label="Country to schedule"
                name="schedule_country"
                value={adding}
                onChange={(e) => setAdding(e.target.value)}
              >
                <option value="">Add a country…</option>
                {available.map((country) => (
                  <option key={country.code} value={country.code}>
                    {country.name} ({country.code})
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn"
                disabled={!adding || save.isPending}
                onClick={() => {
                  save.mutate({
                    country: adding,
                    enabled: true,
                    weekday: 0,
                    hour_utc: 2,
                    minute_utc: 0,
                  })
                  setAdding('')
                }}
              >
                Add
              </button>
            </div>
          )
        }
      />

      {error && (
        <div className="px-5 pb-3">
          <InlineAlert tone="error">{error}</InlineAlert>
        </div>
      )}

      {schedules.length === 0 ? (
        <p className="px-5 pb-5 text-small text-ink-muted">
          No schedules.
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>Country</th>
                <th>Enabled</th>
                <th>Weekday</th>
                <th>Time (UTC)</th>
                <th>Last fired</th>
                <th>Last success</th>
                <th>Last reason</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {schedules.map((row) => (
                <tr key={row.country}>
                  <td className="font-mono text-micro text-ink">{row.country}</td>
                  <td>
                    <label className="flex items-center gap-2 text-micro text-ink-soft">
                      <input
                        type="checkbox"
                        className="h-4 w-4 accent-brand-600"
                        checked={row.enabled}
                        aria-label={`Weekly firing for ${row.country}`}
                        name={`schedule_enabled_${row.country}`}
                        onChange={(e) => patch(row, { enabled: e.target.checked })}
                      />
                      {row.enabled ? 'On' : 'Off'}
                    </label>
                  </td>
                  <td>
                    <select
                      className="input max-w-[150px]"
                      aria-label={`Weekday for ${row.country}`}
                      name={`schedule_weekday_${row.country}`}
                      value={row.weekday}
                      onChange={(e) => patch(row, { weekday: Number(e.target.value) })}
                    >
                      {WEEKDAYS.map((day, index) => (
                        <option key={day} value={index}>
                          {day}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <div className="flex items-center gap-1">
                      <input
                        className="input-mono w-[68px]"
                        type="number"
                        min={0}
                        max={23}
                        aria-label={`Hour for ${row.country}`}
                        name={`schedule_hour_${row.country}`}
                        value={row.hour_utc}
                        onChange={(e) => patch(row, { hour_utc: Number(e.target.value) })}
                      />
                      <span className="text-ink-faint">:</span>
                      <input
                        className="input-mono w-[68px]"
                        type="number"
                        min={0}
                        max={59}
                        aria-label={`Minute for ${row.country}`}
                        name={`schedule_minute_${row.country}`}
                        value={row.minute_utc}
                        onChange={(e) => patch(row, { minute_utc: Number(e.target.value) })}
                      />
                    </div>
                  </td>
                  <td
                    className="font-mono text-micro text-ink-soft"
                    title={utcTitle(row.last_fired_at)}
                  >
                    {row.last_fired_at ? localDateTime(row.last_fired_at) : '—'}
                  </td>
                  <td
                    className="font-mono text-micro text-ink-soft"
                    title={utcTitle(row.last_success_at)}
                  >
                    {row.last_success_at ? localDateTime(row.last_success_at) : '—'}
                  </td>
                  <td className="max-w-[320px] text-micro text-ink-muted">
                    {row.last_reason ?? '—'}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn-quiet text-pink-600 hover:bg-pink-50"
                      aria-label={`Remove the schedule for ${row.country}`}
                      disabled={remove.isPending}
                      onClick={() => remove.mutate(row.country)}
                    >
                      <IconTrash size={14} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}
