/**
 * Aging tab.
 *
 * Jobs run server-side and survive the browser closing and a backend restart. Opening a job
 * shows the verdict issued from its stored samples, and opening a finding inside it shows the
 * same investigation the Realtime tab does.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, endpoints, type JobSummary } from '../api/client'
import { DownloadLink } from '../components/DownloadLink'
import { AgingAnalytics } from '../components/AgingAnalytics'
import { FindingsList } from '../components/FindingCard'
import { groupFindings } from '../lib/findingGroups'
import { FindingInvestigation } from '../components/FindingInvestigation'
import { PageBody, PageHeader } from '../components/layout/PageHeader'
import { SessionVerdict } from '../components/SessionVerdict'
import { UrlForm, emptyForm, toPayload, type UrlFormValue } from '../components/UrlForm'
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
  SegmentedControl,
  SeverityChip,
  cx,
} from '../components/ui'
import {
  IconClose,
  IconDownload,
  IconFile,
  IconPulse,
  IconSearch,
  IconStop,
  IconTrash,
} from '../components/ui/icons'
import {
  AGING_PRESETS,
  LIVE_POLL_MS,
  REBUFFER_RATIO_THRESHOLD_DEFAULT,
  isTerminal,
  type Severity,
} from '../lib/constants'
import { duration, localDateTime, utcTitle } from '../lib/format'
import { usePaged } from '../lib/paging'
import { usePrefill, type ChannelPrefill } from '../lib/prefill'
import type { FindingData, VerdictData } from '../ws/messages'

const ACTIVE = new Set(['PENDING', 'RUNNING', 'CANCELLING'])

const STATUS_CHIP: Record<string, string> = {
  RUNNING: 'chip-blue',
  PENDING: 'chip-violet',
  CANCELLING: 'chip-violet',
  COMPLETED: 'chip-clean',
  FAILED: 'chip-pink',
  CANCELLED: 'chip-neutral',
}

function JobStatusChip({ status }: { status: string }) {
  return <span className={STATUS_CHIP[status] ?? 'chip-neutral'}>{status}</span>
}

interface Props {
  thresholds: Record<string, number>
  /** A channel sent from All channels. It seeds the form; it never starts the job. */
  prefill?: ChannelPrefill | null
}

export function AgingTab({ thresholds, prefill = null }: Props) {
  const [form, setForm] = useState<UrlFormValue>(emptyForm(true))
  usePrefill(prefill, setForm, true)
  const [durationMinutes, setDurationMinutes] = useState(60)
  const [custom, setCustom] = useState('')
  const [openJob, setOpenJob] = useState<JobSummary | null>(null)
  const [openFinding, setOpenFinding] = useState<FindingData | null>(null)
  const [openSiblings, setOpenSiblings] = useState<FindingData[]>([])
  const [error, setError] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [confirming, setConfirming] = useState<string | null>(null)
  const queryClient = useQueryClient()

  const jobsQuery = useQuery({
    queryKey: ['aging-jobs'],
    queryFn: endpoints.listAging,
    // A list of finished jobs does not change on its own; only a running one does.
    refetchInterval: (query) =>
      ((query.state.data as { jobs?: JobSummary[] } | undefined)?.jobs ?? []).some(
        (job) => !isTerminal(job.status),
      )
        ? LIVE_POLL_MS
        : false,
  })

  const create = useMutation({
    mutationFn: () =>
      endpoints.createAging({
        ...toPayload(form),
        duration_minutes: custom ? Number(custom) : durationMinutes,
      }),
    onSuccess: () => {
      setError(null)
      setForm(emptyForm(true))
      void queryClient.invalidateQueries({ queryKey: ['aging-jobs'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  const cancel = useMutation({
    mutationFn: (id: string) => endpoints.cancelAging(id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['aging-jobs'] }),
  })

  // Deleting removes the run and everything it wrote; it appears under Analysed channels and
  // Reports too, so both are refreshed with this list.
  const remove = useMutation({
    mutationFn: (id: string) => endpoints.deleteAging(id),
    onSuccess: (_data, id) => {
      setError(null)
      setConfirming(null)
      if (openJob?.id === id) setOpenJob(null)
      void queryClient.invalidateQueries({ queryKey: ['aging-jobs'] })
      void queryClient.invalidateQueries({ queryKey: ['channels'] })
      void queryClient.invalidateQueries({ queryKey: ['reports'] })
    },
    onError: (err: Error) => setError(err.message),
  })

  const jobs = jobsQuery.data?.jobs ?? []
  const active = jobs.filter((job) => ACTIVE.has(job.status))
  const needle = search.trim().toLowerCase()
  const matching = needle
    ? jobs.filter((job) =>
        [job.channel_name, job.id, job.status, (job.verdict as VerdictData | null)?.status]
          .filter(Boolean)
          .join(' ')
          .toLowerCase()
          .includes(needle),
      )
    : jobs
  const paged = usePaged(matching, needle)

  if (openFinding && openJob) {
    return (
      <>
        <PageHeader
          title={openFinding.title}
          subtitle={`${openFinding.rule_id} · ${openJob.channel_name}`}
          onBack={() => setOpenFinding(null)}
          backLabel="Back to job"
          status={<SeverityChip severity={openFinding.severity as Severity} />}
        />
        <PageBody>
          <FindingInvestigation finding={openFinding} findings={openSiblings} jobId={openJob.id} />
        </PageBody>
      </>
    )
  }

  if (openJob) {
    return (
      <>
        <PageHeader
          title={openJob.channel_name}
          subtitle={`Aging job · ${duration(openJob.elapsed_s)} elapsed`}
          onBack={() => setOpenJob(null)}
          backLabel="Back to jobs"
          status={<JobStatusChip status={openJob.status} />}
          actions={
            !ACTIVE.has(openJob.status) && (
              <>
                <a
                  className="btn-ghost btn-sm"
                  href={api.url(`/aging/jobs/${openJob.id}/report.html`)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <IconFile size={14} />
                  HTML report
                </a>
                <a
                  className="btn-ghost btn-sm"
                  href={api.url(`/aging/jobs/${openJob.id}/report.pdf`)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <IconDownload size={14} />
                  PDF report
                </a>
              </>
            )
          }
        />
        <PageBody>
          <JobDetail
            jobId={openJob.id}
            status={openJob.status}
            threshold={thresholds.rebuffer_ratio_threshold ?? REBUFFER_RATIO_THRESHOLD_DEFAULT}
            thresholds={thresholds}
            onOpenFinding={(finding, siblings) => {
              setOpenSiblings(siblings)
              setOpenFinding(finding)
            }}
          />
        </PageBody>
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Aging analysis"
        status={
          <span className={active.length > 0 ? 'chip-blue' : 'chip-neutral'}>
            {active.length} running
          </span>
        }
      />

      <PageBody>
        {/* Jobs still running in this process are listed whatever the database says, so a
            read that failed would otherwise look like a deployment with no history. */}
        {jobsQuery.data?.stored_error && (
          <InlineAlert tone="error">
            Jobs from before this process started could not be read, so only the runs this
            process is holding are listed. {jobsQuery.data.stored_error}
          </InlineAlert>
        )}

        <Card>
          <div className="px-5 pb-4 pt-4">
            <UrlForm
              value={form}
              onChange={setForm}
              disabled={create.isPending}
              recordLabel="Record incident clips — every rendition around each incident"
            />

            <div className="mt-4 grid gap-3 border-t border-surface-line pt-4 lg:grid-cols-[1fr_160px]">
              <Field label="Duration">
                <SegmentedControl
                  ariaLabel="Job duration"
                  value={custom ? -1 : durationMinutes}
                  onChange={(minutes) => {
                    setDurationMinutes(minutes)
                    setCustom('')
                  }}
                  options={AGING_PRESETS.map((preset) => ({
                    value: preset.minutes,
                    label: preset.label,
                  }))}
                />
              </Field>
              <Field label="Custom minutes" htmlFor="custom-minutes">
                <input
                  id="custom-minutes"
                  className="input"
                  type="number"
                  min={1}
                  max={1440}
                  placeholder="minutes"
                  value={custom}
                  onChange={(e) => setCustom(e.target.value)}
                />
              </Field>
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-primary"
                onClick={() => create.mutate()}
                disabled={create.isPending || form.playback_url.trim().length < 8}
              >
                <IconPulse size={15} />
                Start aging run
              </button>
            </div>

            {error && (
              <div className="mt-3">
                <InlineAlert tone="error">{error}</InlineAlert>
              </div>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader
            title="Jobs"
            actions={
              <div className="flex flex-wrap items-center gap-2">
                <label className="relative">
                  <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-faint">
                    <IconSearch size={14} />
                  </span>
                  <input
                    className="input max-w-[240px] pl-8"
                    placeholder="Search jobs"
                    aria-label="Search aging jobs"
                    name="aging_search"
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                  />
                </label>
                <span className="chip-neutral">
                  {matching.length === jobs.length
                    ? jobs.length
                    : `${matching.length} of ${jobs.length}`}
                </span>
              </div>
            }
          />
          {matching.length === 0 ? (
            <EmptyState title={jobs.length === 0 ? 'No aging jobs yet' : 'No job matches the search'} />
          ) : (
            <>
              <Pagination
                className="border-b border-surface-line px-5 py-2.5"
                label={paged.label}
                hasPrevious={paged.hasPrevious}
                hasNext={paged.hasNext}
                onPrevious={paged.previous}
                onNext={paged.next}
              />
              <div className="overflow-x-auto">
                <table className="table table-hover">
                  <thead>
                    <tr>
                      <th>Channel</th>
                      <th>Status</th>
                      <th className="w-52">Progress</th>
                      <th>Remaining</th>
                      <th>Severity counts</th>
                      <th>Verdict</th>
                      <th>Started</th>
                      <th className="text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {paged.rows.map((job) => (
                      <JobRow
                        key={job.id}
                        job={job}
                        onCancel={() => cancel.mutate(job.id)}
                        onOpen={() => setOpenJob(job)}
                        confirming={confirming === job.id}
                        deleting={remove.isPending}
                        onAskDelete={() => setConfirming(job.id)}
                        onCancelDelete={() => setConfirming(null)}
                        onConfirmDelete={() => remove.mutate(job.id)}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
              {paged.pages > 1 && (
                <Pagination
                  className="border-t border-surface-line px-5 py-2.5"
                  label={paged.label}
                  hasPrevious={paged.hasPrevious}
                  hasNext={paged.hasNext}
                  onPrevious={paged.previous}
                  onNext={paged.next}
                />
              )}
            </>
          )}
        </Card>
      </PageBody>
    </>
  )
}

function JobRow({
  job,
  onCancel,
  onOpen,
  confirming,
  deleting,
  onAskDelete,
  onCancelDelete,
  onConfirmDelete,
}: {
  job: JobSummary
  onCancel: () => void
  onOpen: () => void
  confirming: boolean
  deleting: boolean
  onAskDelete: () => void
  onCancelDelete: () => void
  onConfirmDelete: () => void
}) {
  const verdict = job.verdict as VerdictData | null
  const counts = Object.entries(job.counts ?? {}).filter(([, count]) => count > 0)

  return (
    <tr>
      <td>
        <button
          type="button"
          onClick={onOpen}
          className="text-left text-body font-semibold text-ink hover:text-brand-600 hover:underline"
        >
          {job.channel_name}
        </button>
        <p className="font-mono text-[11px] text-ink-faint">{job.id}</p>
      </td>
      <td>
        <JobStatusChip status={job.status} />
      </td>
      <td>
        <ProgressBar value={job.progress} />
        <span className="mt-1 block font-mono text-[11px] text-ink-faint">
          {duration(job.elapsed_s)} elapsed
        </span>
      </td>
      <td className="font-mono text-micro text-ink-soft">{duration(job.remaining_s)}</td>
      <td>
        <div className="flex flex-wrap gap-1">
          {counts.length === 0 && <span className="text-micro text-ink-faint">—</span>}
          {counts.map(([severity, count]) => (
            <SeverityCount key={severity} severity={severity} count={count} />
          ))}
        </div>
      </td>
      <td className="text-micro text-ink-soft">{verdict?.status ?? '—'}</td>
      <td className="font-mono text-micro text-ink-soft" title={utcTitle(job.started_at)}>
        {localDateTime(job.started_at)}
      </td>
      <td>
        <div className="flex flex-wrap justify-end gap-1.5">
          <button type="button" className="btn-ghost btn-sm" onClick={onOpen}>
            Open
          </button>
          {ACTIVE.has(job.status) ? (
            <button type="button" className="btn-accent btn-sm" onClick={onCancel}>
              <IconStop size={12} />
              Cancel
            </button>
          ) : (
            <a className="btn-ghost btn-sm" href={endpoints.evidenceUrl(job.id)}>
              Evidence
            </a>
          )}
          <DownloadLink className="btn-ghost btn-sm" href={endpoints.networkLogUrl(job.id)}>
            Network log
          </DownloadLink>
          {Boolean(job.options?.record_stream) && !ACTIVE.has(job.status) && (
            <a className="btn-ghost btn-sm" href={endpoints.recordingUrl(job.id)}>
              Clips
            </a>
          )}
          {/* A running job is stopped first; only a finished one is deleted. */}
          {!ACTIVE.has(job.status) &&
            (confirming ? (
              <>
                <button
                  type="button"
                  className="btn-accent btn-sm"
                  onClick={onConfirmDelete}
                  disabled={deleting}
                >
                  Delete for good
                </button>
                <button
                  type="button"
                  className="btn-ghost btn-sm"
                  onClick={onCancelDelete}
                  aria-label="Keep this job"
                >
                  <IconClose size={12} />
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn-ghost btn-sm text-pink-600"
                onClick={onAskDelete}
              >
                <IconTrash size={12} />
                Delete
              </button>
            ))}
        </div>
      </td>
    </tr>
  )
}

function SeverityCount({ severity, count }: { severity: string; count: number }) {
  const tone =
    severity === 'CRITICAL' || severity === 'ERROR'
      ? 'chip-pink'
      : severity === 'WARN'
        ? 'chip-violet'
        : severity === 'INFO'
          ? 'chip-blue'
          : 'chip-clean'
  return (
    <span className={cx(tone, 'tabular')}>
      {severity} {count}
    </span>
  )
}

function JobDetail({
  jobId,
  status,
  threshold,
  thresholds,
  onOpenFinding,
}: {
  jobId: string
  status: string
  threshold: number
  thresholds: Record<string, number>
  onOpenFinding: (finding: FindingData, siblings: FindingData[]) => void
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: ['aging-result', jobId],
    queryFn: () => api.get<Record<string, unknown>>(`/aging/jobs/${jobId}/result`),
    // A finished job's result is final, so it is read once and left alone.
    refetchInterval: isTerminal(status) ? false : 8000,
  })

  if (isLoading) {
    return (
      <Card>
        <EmptyState title="Loading…" />
      </Card>
    )
  }
  if (error) {
    return <InlineAlert tone="error">{error instanceof Error ? error.message : String(error)}</InlineAlert>
  }

  const verdict = (data?.verdict as VerdictData | null) ?? null
  const findings = (data?.findings as FindingData[]) ?? []
  const vpb = (data?.vpb as Record<string, { series?: { at: string; level_s: number }[] }>) ?? {}
  const active = findings.filter((finding) => finding.severity !== 'PASS')
  /* Samples are written when the job settles, so a running job reports its live counts only. */
  const settled = !ACTIVE.has(status)

  return (
    <div className="space-y-4">
      <SessionVerdict
        verdict={verdict}
        threshold={threshold}
        elapsed={verdict?.window_seconds ?? 0}
      />

      <MetricRow>
        <MetricTile
          label="Active findings"
          value={active.length}
          tone={active.length > 0 ? 'pink' : 'clean'}
        />
        <MetricTile
          label="Incidents"
          value={verdict?.incident_count ?? 0}
          note={duration(verdict?.incident_seconds ?? 0)}
        />
        <MetricTile
          label="Playlists checked"
          value={verdict?.playlists_checked ?? 0}
        />
        <MetricTile
          label="Segments checked"
          value={verdict?.segments_checked ?? 0}
        />
        <MetricTile
          label="Virtual buffer"
          value={Object.keys(vpb).length}
        />
        <MetricTile
          label="Window"
          value={duration(verdict?.window_seconds ?? 0)}
          note={verdict?.worst_variant}
        />
      </MetricRow>

      <Card>
        <CardHeader
          title="Findings"
          actions={<span className="chip-neutral">{groupFindings(findings).length}</span>}
        />
        <div className="px-4 pb-4">
          <FindingsList
            jobId={jobId}
            findings={findings}
            onOpen={(finding) => onOpenFinding(finding, findings)}
            emptyTitle={settled ? 'No findings' : 'No findings yet'}
          />
        </div>
      </Card>

      {/*
        The charts Realtime draws live, drawn here from the samples this run stored. An aging
        run has no socket anyone was watching, so until now its measurement was readable only
        as findings and counts.
      */}
      <AgingAnalytics jobId={jobId} thresholds={thresholds} />

      {Object.keys(vpb).length > 0 && (
        <Card>
          <CardHeader
            title="Virtual Player Buffer"
          />
          <div className="overflow-x-auto">
            <table className="table table-hover">
              <thead>
                <tr>
                  <th>Rendition</th>
                  <th>Samples</th>
                  <th>Lowest level</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(vpb).map(([variant, series]) => {
                  const levels = (series.series ?? []).map((point) => point.level_s)
                  return (
                    <tr key={variant}>
                      <td className="font-mono text-micro text-ink">{variant}</td>
                      <td className="font-mono text-micro tabular-nums text-ink-soft">
                        {series.series?.length ?? 0}
                      </td>
                      <td className="font-mono text-micro tabular-nums text-ink-soft">
                        {levels.length > 0 ? `${Math.min(...levels).toFixed(1)} s` : '—'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  )
}
