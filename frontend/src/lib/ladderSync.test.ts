import { describe, expect, it } from 'vitest'
import { alertForLine, syncBadges, variantAlert, type CounterSync, type LadderSync } from './ladderSync'

function counter(overrides: Partial<CounterSync> = {}): CounterSync {
  return {
    by_variant: { low: 105, high: 105 },
    reference: 105,
    spread: 0,
    tolerance: 5,
    out_of_sync: false,
    delta: { low: 0, high: 0 },
    deviating: [],
    rounds: 0,
    confirmed: false,
    ...overrides,
  }
}

function layer(msn: Partial<CounterSync> = {}, dsn: Partial<CounterSync> = {}, name = 'PLAYBACK'): LadderSync {
  return {
    layer: name,
    round: 4,
    at: '2026-12-09T10:00:00Z',
    confirm_rounds: 2,
    msn: counter(msn),
    dsn: counter({ tolerance: 2, ...dsn }),
  }
}

const lagging = {
  by_variant: { low: 105, mid: 98, high: 105 },
  spread: 7,
  out_of_sync: true,
  delta: { low: 0, mid: -7, high: 0 },
  deviating: ['mid'],
  rounds: 3,
  confirmed: true,
}

describe('syncBadges', () => {
  it('shows nothing while the ladder is in sync', () => {
    expect(syncBadges([layer()])).toEqual([])
    expect(syncBadges([])).toEqual([])
  })

  it('names the counter and the spread once confirmed', () => {
    const [badge] = syncBadges([layer(lagging)])
    expect(badge.text).toBe('MSN = out of sync (7)')
    expect(badge.pending).toBe(false)
    expect(badge.title).toContain('mid 98 (-7)')
  })

  it('reads "checking" before the rule has the rounds it needs', () => {
    const [badge] = syncBadges([layer({ ...lagging, rounds: 1, confirmed: false })])
    expect(badge.text).toBe('MSN checking (7)')
    expect(badge.pending).toBe(true)
  })

  it('lists DSN beside MSN and names the layer when the run watches several', () => {
    const texts = syncBadges([
      layer(lagging, { spread: 3, out_of_sync: true, confirmed: true, rounds: 2 }),
      layer({}, {}, 'CDN'),
    ]).map((b) => b.text)
    expect(texts).toEqual(['PLAYBACK · MSN = out of sync (7)', 'PLAYBACK · DSN = out of sync (3)'])
  })
})

describe('marking the playlist line', () => {
  const sync = [layer(lagging)]

  it('marks EXT-X-MEDIA-SEQUENCE on the rendition that is off, and only there', () => {
    const mid = variantAlert(sync, 'PLAYBACK', 'mid')
    expect(alertForLine('#EXT-X-MEDIA-SEQUENCE:93', mid)).toBe('MSN out of sync (-7)')
    expect(alertForLine('#EXT-X-DISCONTINUITY-SEQUENCE:0', mid)).toBeNull()
    expect(alertForLine('#EXTINF:6.0,', mid)).toBeNull()

    const low = variantAlert(sync, 'PLAYBACK', 'low')
    expect(alertForLine('#EXT-X-MEDIA-SEQUENCE:100', low)).toBeNull()
  })

  it('marks EXT-X-DISCONTINUITY-SEQUENCE when the DSN is off', () => {
    const dsn = [
      layer({}, { by_variant: { a: 0, b: 3 }, spread: 3, out_of_sync: true, confirmed: true, delta: { a: 0, b: 3 }, deviating: ['b'], rounds: 2 }),
    ]
    expect(alertForLine('#EXT-X-DISCONTINUITY-SEQUENCE:3', variantAlert(dsn, 'PLAYBACK', 'b'))).toBe(
      'DSN out of sync (+3)',
    )
  })

  it('marks nothing until the out-of-sync is confirmed', () => {
    const unconfirmed = [layer({ ...lagging, confirmed: false, rounds: 1 })]
    expect(variantAlert(unconfirmed, 'PLAYBACK', 'mid')).toEqual({ msn: null, dsn: null })
  })
})
