import { describe, expect, it } from 'vitest'
import { groupRuns } from './Reports'

const row = (id: number, job_id: string, format: string, size = 10) => ({
  id,
  job_id,
  channel_name: 'C',
  job_type: 'realtime',
  format,
  verdict_status: null,
  owner: null,
  risk_score: null,
  size_bytes: size,
  created_at: '2026-12-02T10:00:00Z',
  url: `/api/reports/${id}/download`,
  exists: true,
})

describe('the library lists one row per run', () => {
  it('groups a run’s HTML and PDF together and opens on the HTML one', () => {
    const runs = groupRuns([row(2, 'job-a', 'pdf', 5), row(1, 'job-a', 'html', 7), row(3, 'job-b', 'html')])
    expect(runs.map((run) => run.job_id)).toEqual(['job-a', 'job-b'])
    expect(runs[0].formats).toEqual(['pdf', 'html'])
    expect(runs[0].primary.format).toBe('html')
    expect(runs[0].size_bytes).toBe(12)
    expect(runs[0].reports.map((r) => r.id)).toEqual([2, 1])
  })

  it('keeps a run with a single file as it is', () => {
    const [run] = groupRuns([row(9, 'job-c', 'zip')])
    expect(run.primary.id).toBe(9)
    expect(run.formats).toEqual(['zip'])
  })
})
