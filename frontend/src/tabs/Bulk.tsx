/**
 * Bulk tab.
 *
 * Three steps, stated as steps: choose the file, read the parsed rows and every row-level
 * error, then run the batch. Nothing starts until the operator has seen what will run.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, endpoints, type JobSummary } from '../api/client'
import { PageBody, PageHeader } from '../components/layout/PageHeader'
import {
  Card,
  CardHeader,
  EmptyState,
  Field,
  InlineAlert,
  MetricRow,
  MetricTile,
  Pagination,
  ProgressBar,
  Stepper,
  cx,
} from '../components/ui'
import {
  IconClose,
  IconDownload,
  IconSearch,
  IconStop,
  IconTrash,
  IconUpload,
} from '../components/ui/icons'
import { usePaged } from '../lib/paging'
import { AGING_PRESETS, LIVE_POLL_MS, isTerminal } from '../lib/constants'
import { ratio, verdictName } from '../lib/format'

interface ValidationRow {
  row_index: number
  channel_name: string
  playback_url: string
  origin_url: string | null
  cdn_url: string | null
  ssai_url: string | null
  country: string | null
  errors: string[]
  valid: boolean
}

interface BulkItem {
  row_index: number
  channel_name: string
  status: string
  verdict_status: string | null
  owner_label: string | null
  risk_score: number | null
  worst_ratio: number | null
  incident_count: number | null
  headline: string | null
  error: string | null
  child_job_id: string | null
}

type SortKey = 'risk_score' | 'channel_name' | 'status'

const STEPS = ['Choose a file', 'Review the rows', 'Run the batch']

function riskTone(score: number | null): string {
  if (score == null) return 'text-ink-faint'
  if (score >= 70) return 'text-pink-600'
  if (score >= 40) return 'text-violet-500'
  return 'text-clean-600'
}

/**
 * A set of channels sent here from another tab.
 *
 * It arrives as the same `File` an operator would have chosen, so every step below — the
 * validation, the row errors, the review and the run — behaves exactly as it always has.
 * The token rises on every send, which is what lets the same set be sent twice.
 */
export interface BulkPrefill {
  file: File
  token: number
}

export function BulkTab({ prefill }: { prefill?: BulkPrefill | null }) {
  const [file, setFile] = useState<File | null>(null)
  const [validation, setValidation] = useState<{
    rows: ValidationRow[]
    valid_count: number
    total: number
    column_mapping: Record<string, string>
  } | null>(null)
  const [mode, setMode] = useState<'snapshot' | 'aging'>('snapshot')
  const [durationMinutes, setDurationMinutes] = useState(60)
  const [concurrency, setConcurrency] = useState(5)
  const [jobId, setJobId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [sortKey, setSortKey] = useState<SortKey>('risk_score')
  const [filter, setFilter] = useState('')
  const [batchSearch, setBatchSearch] = useState('')
  const [confirming, setConfirming] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  /* Once a batch is running its results are the page; the setup folds away until asked for. */
  const [setupOpen, setSetupOpen] = useState(true)
  const queryClient = useQueryClient()

  const validate = useMutation({
    mutationFn: async (chosen: File) => {
      const form = new FormData()
      form.append('file', chosen)
      return endpoints.validateBulk(form)
    },
    onSuccess: (data) => {
      setError(null)
      setValidation(data as never)
    },
    onError: (err: Error) => {
      setValidation(null)
      setError(err.message)
    },
  })

  const start = useMutation({
    mutationFn: async () => {
      if (!file) throw new Error('Choose a file first')
      const form = new FormData()
      form.append('file', file)
      form.append('mode', mode)
      form.append('concurrency', String(concurrency))
      if (mode === 'aging') form.append('duration_minutes', String(durationMinutes))
      return endpoints.createBulk(form)
    },
    onSuccess: (job) => {
      setError(null)
      setJobId(job.id)
      setSetupOpen(false)
      void queryClient.invalidateQueries({ queryKey: ['bulk-job'] })
      void queryClient.invalidateQueries({ queryKey: ['bulk-jobs'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  const jobQuery = useQuery({
    queryKey: ['bulk-job', jobId],
    queryFn: () => endpoints.readBulk(jobId!),
    enabled: jobId != null,
    refetchInterval: (query) => {
      const status = (query.state.data as { status?: string } | undefined)?.status
      return isTerminal(status) ? false : LIVE_POLL_MS
    },
  })

  /*
   * Every batch this deployment knows about, running or finished.
   *
   * A batch runs on the backend, not in the tab. Reloading the page only lost the id of the
   * one being watched — the run itself carried on, its rows were being written, and its
   * report was filed at the end. The list is what the tab reattaches to, so a refresh, a new
   * browser or a second operator all find the batch that is in flight.
   */
  const batchesQuery = useQuery({
    queryKey: ['bulk-jobs'],
    queryFn: endpoints.listBulk,
    refetchInterval: (query) =>
      ((query.state.data as { jobs?: JobSummary[] } | undefined)?.jobs ?? []).some(
        (batch) => !isTerminal(batch.status),
      )
        ? LIVE_POLL_MS
        : false,
  })
  const batches = batchesQuery.data?.jobs ?? []
  const running = batches.filter((batch) => !isTerminal(batch.status))
  const batchNeedle = batchSearch.trim().toLowerCase()
  const matchingBatches = batchNeedle
    ? batches.filter((batch) =>
        [batch.channel_name, batch.id, batch.status]
          .filter(Boolean)
          .join(' ')
          .toLowerCase()
          .includes(batchNeedle),
      )
    : batches
  const pagedBatches = usePaged(matchingBatches, batchNeedle, 10)

  // Deleting a finished batch removes every channel run in it, its rows and its report.
  const removeBatch = useMutation({
    mutationFn: (id: string) => endpoints.deleteBulk(id),
    onSuccess: (_data, id) => {
      setError(null)
      setConfirming(null)
      if (jobId === id) setJobId(null)
      void queryClient.invalidateQueries({ queryKey: ['bulk-jobs'] })
      void queryClient.invalidateQueries({ queryKey: ['reports'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  /* Attach to a batch that is still running, once, when the tab opens with nothing chosen. */
  const attached = useRef(false)
  useEffect(() => {
    if (attached.current || jobId !== null || file !== null || running.length === 0) return
    attached.current = true
    setJobId(running[0].id)
    setSetupOpen(false)
  }, [running, jobId, file])

  const choose = useCallback(
    (chosen: File | null) => {
      setFile(chosen)
      setValidation(null)
      setJobId(null)
      setSetupOpen(true)
      // Choosing a file is a new batch; it must not be pulled back to the running one.
      attached.current = true
      if (chosen) validate.mutate(chosen)
    },
    [validate],
  )

  /** Open a batch the operator picked from the list, rather than the one auto-attached. */
  const openBatch = (id: string) => {
    attached.current = true
    setFile(null)
    setValidation(null)
    setJobId(id)
    setSetupOpen(false)
  }

  /* A set of channels sent from another tab is chosen for the operator; nothing auto-starts. */
  useEffect(() => {
    if (prefill) choose(prefill.file)
    // Only the token advances a send; the object identity changes on every render.
  }, [prefill?.token]) // eslint-disable-line react-hooks/exhaustive-deps

  const job = jobQuery.data as (typeof jobQuery.data & { items?: BulkItem[] }) | undefined
  const items = (job?.items ?? []) as BulkItem[]
  const visible = items
    .filter((item) =>
      filter
        ? item.channel_name.toLowerCase().includes(filter.toLowerCase()) ||
          (item.verdict_status ?? '').toLowerCase().includes(filter.toLowerCase()) ||
          (item.owner_label ?? '').toLowerCase().includes(filter.toLowerCase())
        : true,
    )
    .sort((a, b) => {
      if (sortKey === 'channel_name') return a.channel_name.localeCompare(b.channel_name)
      if (sortKey === 'status') return a.status.localeCompare(b.status)
      return (b.risk_score ?? -1) - (a.risk_score ?? -1)
    })
  // A filter or a new sort starts on the first page of what it matched.
  const pagedItems = usePaged(visible, `${jobId}|${filter}|${sortKey}`, 25)

  const step = job ? 2 : validation ? 1 : 0
  const invalidRows = validation ? validation.total - validation.valid_count : 0
  const defectCount = items.filter(
    (item) => item.verdict_status && item.verdict_status !== 'NO STREAM-SIDE DEFECT',
  ).length

  return (
    <>
      <PageHeader
        title="Bulk analysis"
        status={
          job ? (
            <span className={isTerminal(job.status) ? 'chip-clean' : 'chip-blue'}>
              {job.status}
            </span>
          ) : (
            <span className="chip-neutral">No batch running</span>
          )
        }
        actions={
          job && (
            <>
              <a
                className="btn-ghost btn-sm"
                href={api.url(`/bulk/jobs/${job.id}/report.html`)}
                target="_blank"
                rel="noreferrer"
              >
                Consolidated report
              </a>
              <a className="btn-ghost btn-sm" href={api.url(`/bulk/jobs/${job.id}/files/reports`)}>
                <IconDownload size={14} />
                All reports
              </a>
              {!isTerminal(job.status) && (
                <button
                  type="button"
                  className="btn-accent btn-sm"
                  onClick={() => endpoints.cancelBulk(job.id)}
                >
                  <IconStop size={12} />
                  Cancel
                </button>
              )}
            </>
          )
        }
      />

      <PageBody>
        {/* --- batches this deployment is running or has run --------------------- */}
        {batches.length > 0 && (
          <Card>
            <CardHeader
              title="Batches"
              actions={
                <div className="flex flex-wrap items-center gap-2">
                  <label className="relative">
                    <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-faint">
                      <IconSearch size={14} />
                    </span>
                    <input name="bulk_batch_search"
                      className="input max-w-[220px] pl-8"
                      placeholder="Search batches"
                      aria-label="Search bulk batches"
                      value={batchSearch}
                      onChange={(event) => setBatchSearch(event.target.value)}
                    />
                  </label>
                  {running.length > 0 ? (
                    <span className="chip-blue">{running.length} running</span>
                  ) : (
                    <span className="chip-neutral">none running</span>
                  )}
                </div>
              }
            />
            <Pagination
              className="border-b border-surface-line px-5 py-2.5"
              label={pagedBatches.label}
              hasPrevious={pagedBatches.hasPrevious}
              hasNext={pagedBatches.hasNext}
              onPrevious={pagedBatches.previous}
              onNext={pagedBatches.next}
            />
            <div className="overflow-x-auto">
              <table className="table table-hover">
                <thead>
                  <tr>
                    <th>Batch</th>
                    <th>Status</th>
                    <th className="text-right">Channels</th>
                    <th>Started</th>
                    <th className="text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {pagedBatches.rows.map((batch) => {
                    const done = Number((batch as unknown as { completed?: number }).completed ?? 0)
                    const total = Number((batch as unknown as { total?: number }).total ?? 0)
                    return (
                      <tr key={batch.id} className={batch.id === jobId ? 'bg-brand-50' : undefined}>
                        <td className="max-w-72 truncate font-medium text-ink" title={batch.channel_name}>
                          {batch.channel_name || batch.id.slice(0, 8)}
                        </td>
                        <td>
                          <span className={isTerminal(batch.status) ? 'chip-clean' : 'chip-blue'}>
                            {batch.status}
                          </span>
                        </td>
                        <td className="text-right font-mono text-small text-ink-soft">
                          {total > 0 ? `${done} / ${total}` : 'n/a'}
                        </td>
                        <td className="font-mono text-micro text-ink-muted">
                          {(batch.started_at ?? batch.created_at).replace('T', ' ').slice(0, 19)}
                        </td>
                        <td>
                          <div className="flex justify-end gap-1.5">
                            <button
                              type="button"
                              className="btn-ghost btn-sm"
                              disabled={batch.id === jobId}
                              onClick={() => openBatch(batch.id)}
                            >
                              Open
                            </button>
                            {/* A running batch is cancelled first; only a finished one is deleted. */}
                            {isTerminal(batch.status) &&
                              (confirming === batch.id ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn-accent btn-sm"
                                    disabled={removeBatch.isPending}
                                    onClick={() => removeBatch.mutate(batch.id)}
                                  >
                                    Delete for good
                                  </button>
                                  <button
                                    type="button"
                                    className="btn-ghost btn-sm"
                                    aria-label="Keep this batch"
                                    onClick={() => setConfirming(null)}
                                  >
                                    <IconClose size={12} />
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  className="btn-ghost btn-sm text-pink-600"
                                  onClick={() => setConfirming(batch.id)}
                                >
                                  <IconTrash size={12} />
                                  Delete
                                </button>
                              ))}
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            {pagedBatches.pages > 1 && (
              <Pagination
                className="border-t border-surface-line px-5 py-2.5"
                label={pagedBatches.label}
                hasPrevious={pagedBatches.hasPrevious}
                hasNext={pagedBatches.hasNext}
                onPrevious={pagedBatches.previous}
                onNext={pagedBatches.next}
              />
            )}
          </Card>
        )}

        <Card className="card-pad">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-[320px] flex-1">
              <Stepper steps={STEPS} current={step} />
            </div>
            {job && (
              <button
                type="button"
                className="btn-ghost btn-sm"
                onClick={() => setSetupOpen((open) => !open)}
              >
                {setupOpen ? 'Hide the setup' : 'Start another batch'}
              </button>
            )}
          </div>
        </Card>

        {/* --- step one: the file --------------------------------------------- */}
        <Card className={cx(!setupOpen && 'panel-hidden')}>
          <CardHeader
            title="Channel list"
            actions={(['csv', 'xlsx', 'json'] as const).map((fmt) => (
              <a
                key={fmt}
                className="btn-ghost btn-sm"
                href={api.url(`/bulk/template.${fmt}`)}
                download
              >
                Template .{fmt}
              </a>
            ))}
          />
          <div className="px-5 pb-5">
            <div
              onDragOver={(e) => {
                e.preventDefault()
                setDragging(true)
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault()
                setDragging(false)
                choose(e.dataTransfer.files?.[0] ?? null)
              }}
              className={cx(
                'rounded-card border-2 border-dashed px-4 py-9 text-center transition-colors duration-150',
                dragging
                  ? 'border-brand-600 bg-brand-50'
                  : 'border-surface-lineStrong bg-surface-raised',
              )}
            >
              <span className="mx-auto flex h-10 w-10 items-center justify-center rounded-full bg-brand-50 text-brand-600">
                <IconUpload size={18} />
              </span>
              <p className="mt-3 text-card text-ink">Drop a channel list here</p>
              <p className="mx-auto mt-1 max-w-xl text-small text-ink-muted">
                CSV, XLSX or JSON with <code className="font-mono">channel_name</code> and{' '}
                <code className="font-mono">playback_url</code>
              </p>
              <label className="btn-primary mt-4 cursor-pointer">
                Choose file
                <input
                  type="file"
                  name="bulk_file"
                  accept=".csv,.tsv,.xlsx,.xlsm,.json"
                  className="hidden"
                  onChange={(e) => choose(e.target.files?.[0] ?? null)}
                />
              </label>
              {file && (
                <p className="mt-3 font-mono text-micro text-ink-muted">
                  {file.name} · {(file.size / 1024).toFixed(1)} kB
                </p>
              )}
            </div>

            {error && (
              <div className="mt-3">
                <InlineAlert tone="error">{error}</InlineAlert>
              </div>
            )}
          </div>
        </Card>

        {/* --- step two: the rows --------------------------------------------- */}
        {validation && (
          <Card className={cx(!setupOpen && 'panel-hidden')}>
            <CardHeader
              title="Parsed rows"
              subtitle={invalidRows > 0 && `${invalidRows} skipped`}
              actions={
                <span className={invalidRows > 0 ? 'chip-pink' : 'chip-clean'}>
                  {validation.valid_count} / {validation.total} valid
                </span>
              }
            />

            <div className="max-h-72 overflow-auto border-y border-surface-line">
              <table className="table">
                <thead className="sticky top-0">
                  <tr>
                    <th>Row</th>
                    <th>Channel</th>
                    <th>Playback URL</th>
                    <th>Comparison layers</th>
                    <th>Errors</th>
                  </tr>
                </thead>
                <tbody>
                  {validation.rows.map((row) => (
                    <tr key={row.row_index} className={row.valid ? '' : 'bg-pink-50'}>
                      <td className="font-mono text-micro text-ink-faint">{row.row_index}</td>
                      <td className="text-body text-ink">{row.channel_name || 'n/a'}</td>
                      <td>
                        <span className="block max-w-[380px] truncate font-mono text-micro text-ink-soft">
                          {row.playback_url || 'n/a'}
                        </span>
                      </td>
                      <td className="text-micro text-ink-muted">
                        {[row.origin_url && 'origin', row.cdn_url && 'cdn', row.ssai_url && 'ssai']
                          .filter(Boolean)
                          .join(', ') || 'n/a'}
                      </td>
                      <td
                        className={cx(
                          'text-micro',
                          row.errors.length > 0 ? 'text-pink-600' : 'text-ink-faint',
                        )}
                      >
                        {row.errors.join('; ') || 'n/a'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* --- step three: the run ----------------------------------------- */}
            <div className="flex flex-wrap items-end gap-3 px-5 py-4">
              <Field label="Mode" htmlFor="bulk-mode" className="min-w-[280px]">
                <select
                  id="bulk-mode"
                  className="input"
                  value={mode}
                  onChange={(e) => setMode(e.target.value as 'snapshot' | 'aging')}
                >
                  <option value="snapshot">Snapshot: three minutes per channel</option>
                  <option value="aging">Aging: a chosen duration per channel</option>
                </select>
              </Field>
              {mode === 'aging' && (
                <Field label="Duration per channel" htmlFor="bulk-duration" className="min-w-[180px]">
                  <select
                    id="bulk-duration"
                    className="input"
                    value={durationMinutes}
                    onChange={(e) => setDurationMinutes(Number(e.target.value))}
                  >
                    {AGING_PRESETS.map((preset) => (
                      <option key={preset.minutes} value={preset.minutes}>
                        {preset.label}
                      </option>
                    ))}
                  </select>
                </Field>
              )}
              <Field label="Concurrency" htmlFor="bulk-concurrency" className="w-[120px]">
                <input
                  id="bulk-concurrency"
                  className="input"
                  type="number"
                  min={1}
                  max={50}
                  value={concurrency}
                  onChange={(e) => setConcurrency(Number(e.target.value))}
                />
              </Field>
              <button
                type="button"
                className="btn-primary"
                onClick={() => start.mutate()}
                disabled={start.isPending || validation.valid_count === 0}
              >
                Run {validation.valid_count} channels
              </button>
            </div>
          </Card>
        )}

        {/* --- results -------------------------------------------------------- */}
        {job && (
          <>
            <MetricRow>
              <MetricTile
                label="Channels"
                value={(job as { total?: number }).total ?? items.length}
                note="in this batch"
              />
              <MetricTile
                label="Analysed"
                value={(job as { completed?: number }).completed ?? 0}
                note={`${Math.round((job.progress ?? 0) * 100)}%`}
                tone="blue"
              />
              <MetricTile
                label="Channels with a defect"
                value={defectCount}
                tone={defectCount > 0 ? 'pink' : 'clean'}
              />
              <MetricTile
                label="Highest risk"
                value={
                  items.length > 0
                    ? Math.max(...items.map((item) => item.risk_score ?? 0))
                    : 'n/a'
                }
                suffix="/ 100"
                tone="pink"
              />
              <MetricTile
                label="Failed rows"
                value={items.filter((item) => item.error).length}
              />
              <MetricTile
                label="Mode"
                value={mode === 'aging' ? `${durationMinutes} min` : 'Snapshot'}
                note={`concurrency ${concurrency}`}
              />
            </MetricRow>

            <Card>
              <CardHeader
                title="Channel results"
                subtitle={`${(job as { completed?: number }).completed ?? 0} of ${
                  (job as { total?: number }).total ?? items.length
                } channels analysed · ${job.channel_name}`}
                actions={
                  <>
                    <label className="relative">
                      <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-faint">
                        <IconSearch size={14} />
                      </span>
                      <input
                        className="input max-w-[220px] pl-8"
                        placeholder="Filter channels"
                        name="bulk_filter"
                        value={filter}
                        onChange={(e) => setFilter(e.target.value)}
                      />
                    </label>
                    <select name="bulk_sort"
                      className="input max-w-[190px]"
                      value={sortKey}
                      onChange={(e) => setSortKey(e.target.value as SortKey)}
                      aria-label="Sort channels"
                    >
                      <option value="risk_score">Sort by risk score</option>
                      <option value="channel_name">Sort by channel</option>
                      <option value="status">Sort by status</option>
                    </select>
                  </>
                }
              />

              <div className="px-5 pb-3">
                <ProgressBar value={job.progress ?? 0} tone="spectrum" />
              </div>

              {visible.length === 0 ? (
                <EmptyState title="No channel matches the filter" />
              ) : (
                <>
                  <Pagination
                    className="border-b border-surface-line px-5 py-2.5"
                    label={pagedItems.label}
                    hasPrevious={pagedItems.hasPrevious}
                    hasNext={pagedItems.hasNext}
                    onPrevious={pagedItems.previous}
                    onNext={pagedItems.next}
                  />
                  <div className="overflow-x-auto">
                    <table className="table table-hover">
                      <thead>
                        <tr>
                          <th>#</th>
                          <th>Channel</th>
                          <th>Status</th>
                          <th>Verdict</th>
                          <th>Responsible party</th>
                          <th>Risk</th>
                          <th>Worst ratio</th>
                          <th>Incidents</th>
                          <th>Primary root cause</th>
                        </tr>
                      </thead>
                      <tbody>
                        {pagedItems.rows.map((item) => (
                          <tr key={item.row_index}>
                            <td className="font-mono text-micro text-ink-faint">{item.row_index}</td>
                            <td className="text-body font-semibold text-ink">{item.channel_name}</td>
                            <td className="text-micro text-ink-muted">{item.status}</td>
                            <td className="text-micro text-ink-soft">{verdictName(item.verdict_status) ?? 'n/a'}</td>
                            <td>
                              {item.owner_label ? (
                                <span className="chip-blue">{item.owner_label}</span>
                              ) : (
                                <span className="text-micro text-ink-faint">n/a</span>
                              )}
                            </td>
                            <td
                              className={cx(
                                'font-mono text-body font-semibold tabular-nums',
                                riskTone(item.risk_score),
                              )}
                            >
                              {item.risk_score ?? 'n/a'}
                            </td>
                            <td className="font-mono text-micro tabular-nums text-ink-soft">
                              {ratio(item.worst_ratio)}
                            </td>
                            <td className="font-mono text-micro tabular-nums text-ink-soft">
                              {item.incident_count ?? 'n/a'}
                            </td>
                            <td className="max-w-[420px] text-micro text-ink-muted">
                              {item.headline ?? item.error ?? 'n/a'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {pagedItems.pages > 1 && (
                    <Pagination
                      className="border-t border-surface-line px-5 py-2.5"
                      label={pagedItems.label}
                      hasPrevious={pagedItems.hasPrevious}
                      hasNext={pagedItems.hasNext}
                      onPrevious={pagedItems.previous}
                      onNext={pagedItems.next}
                    />
                  )}
                </>
              )}
            </Card>
          </>
        )}
      </PageBody>
    </>
  )
}
