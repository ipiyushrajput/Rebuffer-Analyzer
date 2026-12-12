import { describe, expect, it } from 'vitest'
import type { CascadaPoint } from '../api/client'
import { cascadaChartOption, tooltipLines } from '../components/CascadaChart'
import { compact, withUnit } from './viewership'

describe('compact', () => {
  it('writes viewing time in K and M, rounded down, as the report does', () => {
    expect(compact(54611)).toBe('54K')
    expect(compact(11539944.943)).toBe('11.5M')
    expect(compact(999.9)).toBe('999')
    expect(compact(2_500_000_000)).toBe('2.5B')
    expect(compact(-100_400)).toBe('-100K')
    expect(compact(null)).toBe('')
    expect(withUnit(545624, 'hours')).toBe('545K hours')
    expect(withUnit(null, 'hours')).toBe('n/a')
  })
})

describe('daily viewing time with last week', () => {
  const day = (iso: string, value: number | null): CascadaPoint => ({ at: `${iso}T00:00:00+00:00`, value })
  const origin = [day('2026-12-03', 398697), day('2026-12-04', 453634)]
  const comparison = [day('2026-11-26', 685011), day('2026-11-27', 545624)]

  it('draws the previous week on daily data when the call returned one', () => {
    const option = cascadaChartOption({
      origin,
      comparison,
      showComparison: true,
      threshold: null,
      yName: 'viewing time (hours)',
      formatValue: (v) => withUnit(v, 'hours'),
      formatAxis: compact,
      granularity: 'day',
      seriesName: 'Viewing time',
    }) as { series: { name: string }[]; xAxis: unknown[]; yAxis: { axisLabel: { formatter?: unknown } } }
    expect(option.series.map((s) => s.name)).toEqual(['Previous week', 'Viewing time'])
    expect(option.xAxis).toHaveLength(2)
    expect(option.yAxis.axisLabel.formatter).toBe(compact)
  })

  it('names the day and the same day a week earlier in the tooltip', () => {
    const at = Date.UTC(2026, 11, 3)
    const lines = tooltipLines({
      at,
      origin: new Map(origin.map((p) => [new Date(p.at).valueOf(), p.value])),
      comparison: new Map(comparison.map((p) => [new Date(p.at).valueOf(), p.value])),
      withComparison: true,
      threshold: null,
      formatValue: (v) => withUnit(v, 'hours'),
      granularity: 'day',
      seriesName: 'Viewing time',
    })
    expect(lines).toEqual([
      '2026-12-03 UTC',
      'Viewing time: 398K hours',
      'Previous week (2026-11-26): 685K hours',
    ])
  })
})
