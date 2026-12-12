/**
 * Viewing time as a reader scans it: 54611 is 54K, 11539944 is 11.5M.
 *
 * Rounded down, so a figure never reads larger than it was. The backend writes the batch
 * report with the same rule (`app/cascada/viewership.py::compact`).
 */
export function compact(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return ''
  const sign = value < 0 ? '-' : ''
  const magnitude = Math.abs(value)
  const tenths = (scale: number) => Math.floor(magnitude / (scale / 10)) / 10
  if (magnitude >= 1e9) return `${sign}${tenths(1e9)}B`
  if (magnitude >= 1e6) return `${sign}${tenths(1e6)}M`
  if (magnitude >= 1e3) return `${sign}${Math.floor(magnitude / 1e3)}K`
  return `${sign}${Math.floor(magnitude)}`
}

/** A viewing time with its unit for a tile or a tooltip, or "n/a" when nothing was measured. */
export function withUnit(value: number | null | undefined, unit: string): string {
  const text = compact(value)
  if (!text) return 'n/a'
  return unit ? `${text} ${unit}` : text
}
