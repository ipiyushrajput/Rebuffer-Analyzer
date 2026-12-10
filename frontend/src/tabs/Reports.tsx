/**
 * Reports tab: every analysed run, searchable, openable in place, and the one place its files
 * are downloaded.
 *
 * A run files its HTML and PDF report when it ends; its evidence, network log and recording
 * are written to storage at the same time. The library lists one row per run, and opening it
 * offers every file the run has: Download HTML, PDF, Evidences, Network log and, when the run
 * was recorded, Recordings. Each comes through this server — the page never holds a storage
 * or CDN address.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { api, endpoints, type JobDownloads } from '../api/client'
import { DownloadLink } from '../components/DownloadLink'
import { PageBody, PageHeader } from '../components/layout/PageHeader'
import {
  Card,
  CardHeader,
  EmptyState,
  Field,
  MetricRow,
  MetricTile,
  Pagination,
  cx,
} from '../components/ui'
import { IconClose, IconDownload, IconSearch } from '../components/ui/icons'
import { OWNER_LABEL } from '../lib/constants'
import { bytes, localDateTime, utcTitle, verdictName } from '../lib/format'
import { usePaged } from '../lib/paging'

interface ReportRow {
  id: number
  job_id: string
  channel_name: string | null
  job_type: string
  format: string
  verdict_status: string | null
  owner: string | null
  risk_score: number | null
  size_bytes: number
  created_at: string
  url: string
  exists: boolean
}

/** One analysed run and every report file it filed (HTML, PDF, or a batch's archive). */
interface RunRow {
  job_id: string
  /** The report shown when the run is opened: the HTML one when there is one. */
  primary: ReportRow
  reports: ReportRow[]
  formats: string[]
  size_bytes: number
}

/** Reports grouped by run, newest run first, keeping the server's order. */
export function groupRuns(reports: ReportRow[]): RunRow[] {
  const runs = new Map<string, RunRow>()
  for (const report of reports) {
    const run = runs.get(report.job_id)
    if (!run) {
      runs.set(report.job_id, {
        job_id: report.job_id,
        primary: report,
        reports: [report],
        formats: [report.format],
        size_bytes: report.size_bytes,
      })
      continue
    }
    run.reports.push(report)
    if (!run.formats.includes(report.format)) run.formats.push(report.format)
    run.size_bytes += report.size_bytes
    if (report.format === 'html' && run.primary.format !== 'html') run.primary = report
  }
  return [...runs.values()]
}

const VERDICTS = [
  'REBUFFERING: STREAM DEFECT',
  'REBUFFERING RISK: STREAM DEFECT',
  'NO STREAM-SIDE DEFECT',
]

function verdictChip(status: string | null): string {
  if (status === 'NO STREAM-SIDE DEFECT') return 'chip-clean'
  if (verdictName(status) === 'REBUFFERING RISK: STREAM DEFECT') return 'chip-violet'
  if (status) return 'chip-pink'
  return 'chip-neutral'
}

export function ReportsTab() {
  const [channel, setChannel] = useState('')
  const [owner, setOwner] = useState('')
  const [verdict, setVerdict] = useState('')
  const [since, setSince] = useState('')
  const [openRun, setOpen] = useState<RunRow | null>(null)
  const open = openRun?.primary ?? null
  const queryClient = useQueryClient()

  const query = useMemo(() => {
    const params = new URLSearchParams()
    if (channel) params.set('channel', channel)
    if (owner) params.set('owner', owner)
    if (verdict) params.set('verdict', verdict)
    if (since) params.set('since', new Date(since).toISOString())
    const text = params.toString()
    return text ? `?${text}` : ''
  }, [channel, owner, verdict, since])

  /* A report appears when a run finishes, which invalidates this query; see Channels. */
  const reportsQuery = useQuery({
    queryKey: ['reports', query],
    queryFn: () => endpoints.listReports(query),
  })

  const remove = useMutation({
    // A run's row stands for all its files, so deleting it deletes each of them.
    mutationFn: async (ids: number[]) => {
      for (const id of ids) await endpoints.deleteReport(id)
    },
    onSuccess: () => {
      setOpen(null)
      void queryClient.invalidateQueries({ queryKey: ['reports'] })
    },
  })

  const reports = useMemo(
    () => (reportsQuery.data?.reports ?? []) as unknown as ReportRow[],
    [reportsQuery.data],
  )
  // The filters run on the server; a new filter starts on its first page.
  const runs = useMemo(() => groupRuns(reports), [reports])
  const paged = usePaged(runs, query)

  const defects = reports.filter(
    (report) => report.verdict_status && report.verdict_status !== 'NO STREAM-SIDE DEFECT',
  )
  const channels = new Set(reports.map((report) => report.channel_name ?? 'n/a')).size
  const totalBytes = reports.reduce((sum, report) => sum + report.size_bytes, 0)
  const highestRisk = reports.length
    ? Math.max(...reports.map((report) => report.risk_score ?? 0))
    : null

  /* --- one report ------------------------------------------------------------ */
  if (open && openRun) {
    const href = api.url(open.url.replace('/api', ''))
    /* The panel renders the document itself, so it asks for the inline disposition. */
    const inlineHref = `${href}?inline=1`
    return (
      <>
        <PageHeader
          title={open.channel_name ?? 'Report'}
          subtitle={`${open.job_type} report · generated ${localDateTime(open.created_at)}`}
          onBack={() => setOpen(null)}
          backLabel="Back to library"
          status={<span className={verdictChip(open.verdict_status)}>{verdictName(open.verdict_status) ?? 'No verdict'}</span>}
          actions={
            <>
              {open.format === 'html' && (
                <a className="btn-ghost btn-sm" href={inlineHref} target="_blank" rel="noreferrer">
                  Open in a new tab
                </a>
              )}
            </>
          }
        />
        <PageBody>
          <MetricRow>
            <MetricTile
              label="Risk score"
              value={open.risk_score ?? 'n/a'}
              suffix="/ 100"
              tone={(open.risk_score ?? 0) >= 70 ? 'pink' : 'blue'}
            />
            <MetricTile
              label="Responsible party"
              value={open.owner ? (OWNER_LABEL[open.owner] ?? open.owner) : 'n/a'}
            />
            <MetricTile label="Format" value={openRun.formats.join(' · ').toUpperCase()} />
            <MetricTile label="Size" value={bytes(openRun.size_bytes)} />
            <MetricTile label="Job type" value={open.job_type} />
            <MetricTile
              label="Job"
              value={<span className="text-body">{open.job_id.slice(0, 8)}</span>}
              note={open.job_id}
            />
          </MetricRow>

          <RunDownloads run={openRun} />

          <Card className="overflow-hidden">
            <CardHeader
              title="Report"
            />
            {open.exists && open.format === 'html' ? (
              <iframe
                title={`${open.channel_name ?? 'Report'} ${open.id}`}
                src={inlineHref}
                className="h-[72vh] w-full border-t border-surface-line bg-white"
              />
            ) : (
              <EmptyState
                title={
                  open.exists ? `${open.format.toUpperCase()} report. Open or download it` : 'No content stored'
                }
              />
            )}
          </Card>
        </PageBody>
      </>
    )
  }

  /* --- the library ----------------------------------------------------------- */
  return (
    <>
      <PageHeader
        title="Reports"
        status={<span className="chip-neutral">{runs.length} runs</span>}
      />

      <PageBody>
        <MetricRow>
          <MetricTile label="Reports" value={reports.length} />
          <MetricTile
            label="Channels"
            value={channels}
            tone="blue"
          />
          <MetricTile
            label="With a defect"
            value={defects.length}
            tone={defects.length > 0 ? 'pink' : 'clean'}
          />
          <MetricTile
            label="Highest risk"
            value={highestRisk ?? 'n/a'}
            suffix="/ 100"
            tone="pink"
          />
          <MetricTile label="Stored" value={bytes(totalBytes)} />
          <MetricTile
            label="Newest"
            value={
              <span className="text-body">
                {reports[0] ? localDateTime(reports[0].created_at) : 'n/a'}
              </span>
            }
          />
        </MetricRow>

        <Card className="card-pad">
          <div className="grid gap-3 md:grid-cols-4">
            <Field label="Channel" htmlFor="filter-channel">
              <div className="relative">
                <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-faint">
                  <IconSearch size={14} />
                </span>
                <input
                  id="filter-channel"
                  className="input pl-8"
                  placeholder="Channel name contains"
                  value={channel}
                  onChange={(e) => setChannel(e.target.value)}
                />
              </div>
            </Field>
            <Field label="Responsible party" htmlFor="filter-owner">
              <select
                id="filter-owner"
                className="input"
                value={owner}
                onChange={(e) => setOwner(e.target.value)}
              >
                <option value="">Any</option>
                {Object.entries(OWNER_LABEL).map(([id, label]) => (
                  <option key={id} value={id}>
                    {label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Verdict" htmlFor="filter-verdict">
              <select
                id="filter-verdict"
                className="input"
                value={verdict}
                onChange={(e) => setVerdict(e.target.value)}
              >
                <option value="">Any</option>
                {VERDICTS.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Generated since" htmlFor="filter-since">
              <input
                id="filter-since"
                className="input"
                type="date"
                value={since}
                onChange={(e) => setSince(e.target.value)}
              />
            </Field>
          </div>
          {(channel || owner || verdict || since) && (
            <button
              type="button"
              className="btn-quiet mt-3"
              onClick={() => {
                setChannel('')
                setOwner('')
                setVerdict('')
                setSince('')
              }}
            >
              <IconClose size={12} />
              Clear filters
            </button>
          )}
        </Card>

        <Card>
          <CardHeader
            title="Library"
            actions={<span className="chip-neutral">{runs.length}</span>}
          />
          {reports.length === 0 ? (
            <EmptyState title="No reports" />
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
                      <th>Type</th>
                      <th>Verdict</th>
                      <th>Responsible party</th>
                      <th>Risk</th>
                      <th>Format</th>
                      <th>Size</th>
                      <th>Generated</th>
                      <th className="text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {paged.rows.map(({ primary: report, ...run }) => (
                      <tr key={run.job_id} className={cx(!report.exists && 'opacity-60')}>
                        <td>
                          <button
                            type="button"
                            onClick={() => setOpen({ primary: report, ...run })}
                            className="text-left text-body font-semibold text-ink hover:text-brand-600 hover:underline"
                          >
                            {report.channel_name ?? 'n/a'}
                          </button>
                        </td>
                        <td className="text-micro capitalize text-ink-muted">{report.job_type}</td>
                        <td>
                          <span className={verdictChip(report.verdict_status)}>
                            {verdictName(report.verdict_status) ?? 'n/a'}
                          </span>
                        </td>
                        <td className="text-micro text-ink-soft">
                          {report.owner ? (OWNER_LABEL[report.owner] ?? report.owner) : 'n/a'}
                        </td>
                        <td
                          className={cx(
                            'font-mono text-body font-semibold tabular-nums',
                            (report.risk_score ?? 0) >= 70 ? 'text-pink-600' : 'text-ink',
                          )}
                        >
                          {report.risk_score ?? 'n/a'}
                        </td>
                        <td className="text-micro uppercase text-ink-muted">
                          {run.formats.join(' · ')}
                        </td>
                        <td className="font-mono text-micro tabular-nums text-ink-soft">
                          {bytes(run.size_bytes)}
                        </td>
                        <td
                          className="font-mono text-micro text-ink-soft"
                          title={utcTitle(report.created_at)}
                        >
                          {localDateTime(report.created_at)}
                        </td>
                        <td>
                          <div className="flex justify-end gap-1.5">
                            {report.exists ? (
                              <button
                                type="button"
                                className="btn-ghost btn-sm"
                                onClick={() => setOpen({ primary: report, ...run })}
                              >
                                Open
                              </button>
                            ) : (
                              <span className="chip-violet">No content</span>
                            )}
                            <button
                              type="button"
                              className="btn-accent btn-sm"
                              onClick={() => remove.mutate(run.reports.map((item) => item.id))}
                            >
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>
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

/**
 * Everything a run offers to download. HTML and PDF are the reports it filed; evidence, the
 * network log and the recording come from storage through this server, and a large one that
 * is still being written answers "Preparing…" until it is ready.
 */
function RunDownloads({ run }: { run: RunRow }) {
  const downloads = useQuery({
    queryKey: ['job-downloads', run.job_id],
    queryFn: () => endpoints.jobDownloads(run.job_id),
    // Polls only while the run's files are still being written; see LIVE_POLL_MS.
    refetchInterval: (query) =>
      (query.state.data as JobDownloads | undefined)?.preparing ? 5000 : false,
  })
  const data = downloads.data
  const isBatch = run.primary.job_type === 'bulk'
  const href = (path: string | null | undefined) => (path ? api.url(path.replace('/api', '')) : '')
  // A batch's own files (its summary and archive) are its reports; it has no evidence of its own.
  const batchFiles = run.reports.filter((report) => !['html', 'pdf'].includes(report.format))

  return (
    <Card>
      <CardHeader
        title="Downloads"
        subtitle={
          data?.preparing
            ? 'This run has just ended: its reports and files are being written.'
            : 'Every file of this run, from this server.'
        }
      />
      <div className="flex flex-wrap gap-2 px-5 pb-5">
        {downloads.isError && (
          <span className="text-small text-pink-600">The downloads could not be listed.</span>
        )}
        <ReportButton label="Download HTML" url={href(data?.html.url ?? fallback(run, 'html'))} />
        <ReportButton label="Download PDF" url={href(data?.pdf.url ?? fallback(run, 'pdf'))} />
        {batchFiles.map((report) => (
          <ReportButton
            key={report.id}
            label={`Download ${report.format.toUpperCase()}`}
            url={href(report.url)}
          />
        ))}
        {!isBatch && data && (
          <>
            <DownloadLink className="btn-ghost btn-sm" href={href(data.evidence.url)}>
              <IconDownload size={14} />
              Download Evidences
            </DownloadLink>
            {data.network_log.available && (
              <DownloadLink className="btn-ghost btn-sm" href={href(data.network_log.url)}>
                <IconDownload size={14} />
                Download Network log
              </DownloadLink>
            )}
            {data.recording.available && (
              <DownloadLink className="btn-ghost btn-sm" href={href(data.recording.url)}>
                <IconDownload size={14} />
                Download Recordings
              </DownloadLink>
            )}
          </>
        )}
      </div>
    </Card>
  )
}

function fallback(run: RunRow, format: string): string | null {
  return run.reports.find((report) => report.format === format)?.url ?? null
}

function ReportButton({ label, url }: { label: string; url: string }) {
  if (!url) {
    return (
      <span className="btn-ghost btn-sm pointer-events-none opacity-50" title="Not filed for this run">
        <IconDownload size={14} />
        {label}
      </span>
    )
  }
  return (
    <a className="btn-primary btn-sm" href={url} download>
      <IconDownload size={14} />
      {label}
    </a>
  )
}
