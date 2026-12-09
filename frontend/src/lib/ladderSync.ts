/**
 * Whether a ladder's renditions agree on their media sequence (MSN) and discontinuity sequence
 * (DSN) numbers, as the backend measured it for one poll round (`sequence.ladder_sync`).
 *
 * Nothing here compares anything: the numbers, the thresholds and the confirmation are the
 * backend's, the same ones SEQ-008 and SEQ-009 judge, so the badge and the findings cannot
 * disagree. Comparing whatever each child playlist fetched last would read a packager
 * publishing one rung a moment before the next as a ladder out of sync.
 */

export interface CounterSync {
  by_variant: Record<string, number>
  reference: number | null
  spread: number
  tolerance: number
  out_of_sync: boolean
  delta: Record<string, number>
  deviating: string[]
  /** Consecutive rounds out of sync. */
  rounds: number
  /** Out of sync for as many rounds as the rule needs before it records a finding. */
  confirmed: boolean
  /** MSN only: the number each playlist states on its EXT-X-MEDIA-SEQUENCE line. */
  first_by_variant?: Record<string, number>
}

export interface LadderSync {
  layer: string
  round: number
  at: string
  confirm_rounds: number
  msn: CounterSync
  dsn: CounterSync
}

export interface SyncBadge {
  key: string
  text: string
  /** Out of sync, but not yet for as many rounds as the rule needs. */
  pending: boolean
  title: string
}

const LABEL = { msn: 'MSN', dsn: 'DSN' } as const

function signed(value: number): string {
  return value > 0 ? `+${value}` : String(value)
}

/** One line per rendition: its value and, when it is off, by how much. */
export function describe(counter: CounterSync): string {
  return Object.entries(counter.by_variant)
    .map(([variant, value]) => {
      const delta = counter.delta[variant] ?? 0
      return `${variant} ${value}${delta ? ` (${signed(delta)})` : ''}`
    })
    .join(', ')
}

/**
 * The badges beside the evidence tabs: one per counter out of sync, named "MSN = out of sync
 * (7)", the number being the spread. A layer is named only when the run watches more than one.
 * A counter out of sync for fewer rounds than the rule needs reads "checking".
 */
export function syncBadges(sync: LadderSync[]): SyncBadge[] {
  const named = sync.length > 1
  const badges: SyncBadge[] = []
  for (const layer of sync) {
    for (const name of ['msn', 'dsn'] as const) {
      const counter = layer[name]
      if (!counter.out_of_sync) continue
      const prefix = named ? `${layer.layer} · ` : ''
      const comparison = name === 'msn' ? '≥' : '>'
      badges.push({
        key: `${layer.layer}:${name}`,
        pending: !counter.confirmed,
        text: counter.confirmed
          ? `${prefix}${LABEL[name]} = out of sync (${counter.spread})`
          : `${prefix}${LABEL[name]} checking (${counter.spread})`,
        title:
          `${LABEL[name]} spread ${counter.spread} ${comparison} tolerance ${counter.tolerance}, ` +
          `${counter.rounds} of ${layer.confirm_rounds} round(s): ${describe(counter)}`,
      })
    }
  }
  return badges
}

/** What one rendition's viewer marks: the signed difference of each counter that is off. */
export interface VariantAlert {
  msn: number | null
  dsn: number | null
}

export function variantAlert(
  sync: LadderSync[],
  layer: string,
  variant: string,
): VariantAlert {
  const entry = sync.find((s) => s.layer === layer)
  const off = (counter: CounterSync | undefined) =>
    counter && counter.confirmed && counter.deviating.includes(variant)
      ? (counter.delta[variant] ?? 0)
      : null
  return { msn: off(entry?.msn), dsn: off(entry?.dsn) }
}

/** The label a playlist line is marked with, or null: the line where the number is stated. */
export function alertForLine(line: string, alert: VariantAlert): string | null {
  if (alert.msn !== null && line.startsWith('#EXT-X-MEDIA-SEQUENCE:')) {
    return `MSN out of sync (${signed(alert.msn)})`
  }
  if (alert.dsn !== null && line.startsWith('#EXT-X-DISCONTINUITY-SEQUENCE:')) {
    return `DSN out of sync (${signed(alert.dsn)})`
  }
  return null
}

export { signed }
