/**
 * Viewership Data: how much one channel was watched this week, and the week before.
 *
 * The same panel as Error Data, over viewing time. Realtime reads one value a minute
 * (`target_metrics[]=view_time_in_sec`); Historical reads one a UTC day
 * (`"target_metrics": ["viewing_time"]`) for this week and last week. Values read in K and M.
 */

import {
  type CascadaChannelQuery,
  type CascadaViewershipChannel,
  type DataSource,
  endpoints,
} from '../api/client'
import { compact, withUnit } from '../lib/viewership'
import { CHART_HEIGHT, CascadaChart, WeekAxesNote } from './CascadaChart'
import { CascadaLoading, CascadaModalFrame } from './CascadaModal'
import { SOURCE_OPTIONS, localTitle, utcLabel } from './RebufferingModal'
import { InlineAlert, MetricRow, MetricTile, SegmentedControl } from './ui'
import { IconAging, IconDownload, IconPulse } from './ui/icons'

interface Props {
  query: CascadaChannelQuery
  source: DataSource
  onSourceChange: (next: DataSource) => void
  channel: CascadaViewershipChannel | null
  loading: boolean
  error: string | null
  showComparison: boolean
  onToggleComparison: (next: boolean) => void
  onClose: () => void
  onAnalyse: (target: 'realtime' | 'aging') => void
  analysable: boolean
}

const VERDICT_TONE = {
  Dropped: 'pink',
  Increased: 'clean',
  Constant: 'default',
  '': 'default',
} as const

export function ViewershipModal({
  query,
  source,
  onSourceChange,
  channel,
  loading,
  error,
  showComparison,
  onToggleComparison,
  onClose,
  onAnalyse,
  analysable,
}: Props) {
  const daily = channel?.granularity === 'day'
  const per = daily ? 'day' : 'min'
  const unit = channel?.unit ?? ''
  const tooltip = (value: number) => withUnit(value, unit)
  const moved = channel?.change

  return (
    <CascadaModalFrame
      label={`Viewership data for ${query.channel_name}`}
      title={query.channel_name}
      subtitle={
        channel ? (
          <span title={localTitle(channel.window.start)}>
            <span className="font-mono">{query.service_id}</span>
            {query.country && ` · ${query.country}`} ·{' '}
            <span className="font-mono">
              {utcLabel(channel.window.start)} to {utcLabel(channel.window.end)} UTC
            </span>
          </span>
        ) : (
          <span className="font-mono">{query.service_id}</span>
        )
      }
      status={
        moved?.verdict ? (
          <span
            className={
              moved.verdict === 'Dropped'
                ? 'chip-pink'
                : moved.verdict === 'Increased'
                  ? 'chip-clean'
                  : 'chip-neutral'
            }
          >
            {moved.text}
          </span>
        ) : null
      }
      onClose={onClose}
    >
      <div className="flex flex-wrap items-center gap-3">
        <SegmentedControl
          options={SOURCE_OPTIONS}
          value={source}
          onChange={onSourceChange}
          ariaLabel="Data source"
        />
      </div>

      {error && <InlineAlert tone="error">{error}</InlineAlert>}

      {loading && !channel && (
        <CascadaLoading
          what={source === 'historical' ? 'historical viewership' : 'viewership data'}
          channel={query.channel_name}
        />
      )}

      {channel && (
        <>
          {channel.truncated && (
            <InlineAlert tone="warn">
              Partial window: {channel.points_counted} points measured.
            </InlineAlert>
          )}

          <MetricRow>
            <MetricTile
              label={`This week / ${per}`}
              value={compact(channel.average) || 'n/a'}
              note={unit}
            />
            <MetricTile
              label={`Last week / ${per}`}
              value={compact(channel.previous_average) || 'n/a'}
              note={unit}
            />
            <MetricTile
              label="Week on week"
              value={moved?.verdict || 'n/a'}
              tone={VERDICT_TONE[moved?.verdict ?? '']}
              note={
                moved?.verdict && moved.verdict !== 'Constant' && moved.percent !== null
                  ? `${moved.percent > 0 ? '+' : ''}${moved.percent.toFixed(0)}%`
                  : `within ±${channel.constant_band_pct}%`
              }
            />
            <MetricTile
              label={`Peak / ${per}`}
              value={compact(channel.max) || 'n/a'}
              tone="violet"
              note={utcLabel(channel.max_at)}
            />
          </MetricRow>

          <div className="card">
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 pb-1 pt-3.5">
              <h3 className="text-body font-semibold text-ink">
                Viewing time per {daily ? 'day' : 'minute'}
              </h3>
              <label className="flex items-center gap-2 text-small text-ink-soft">
                <input
                  name="viewership_show_comparison"
                  type="checkbox"
                  className="h-4 w-4 accent-brand-600"
                  checked={showComparison}
                  onChange={(e) => onToggleComparison(e.target.checked)}
                  disabled={channel.comparison.length === 0}
                />
                Previous week overlay
              </label>
            </div>
            <div className="px-1.5 pb-2">
              {channel.origin.length === 0 ? (
                <p
                  className="flex items-center justify-center px-4 text-center text-small text-ink-muted"
                  style={{ height: CHART_HEIGHT }}
                >
                  No data in this window.
                </p>
              ) : (
                <CascadaChart
                  origin={channel.origin}
                  comparison={channel.comparison}
                  showComparison={showComparison}
                  threshold={null}
                  yName={`viewing time (${unit})`}
                  formatValue={tooltip}
                  formatAxis={compact}
                  granularity={daily ? 'day' : 'minute'}
                  seriesName="Viewing time"
                />
              )}
            </div>
            <p className="px-4 pb-3 text-micro text-ink-faint">
              <WeekAxesNote showComparison={showComparison && channel.comparison.length > 0} />
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <a
              className="btn-ghost btn-sm"
              href={endpoints.cascadaViewershipReportUrl(query, source, 'csv')}
            >
              <IconDownload size={13} />
              Download CSV
            </a>
            <a
              className="btn-ghost btn-sm"
              href={endpoints.cascadaViewershipReportUrl(query, source, 'xlsx')}
            >
              <IconDownload size={13} />
              Download XLSX
            </a>
            <span className="flex-1" />
            <button
              type="button"
              className="btn-ghost btn-sm"
              disabled={!analysable}
              title={analysable ? 'Open Realtime with this channel' : 'No playback URL'}
              onClick={() => onAnalyse('realtime')}
            >
              <IconPulse size={13} />
              Realtime
            </button>
            <button
              type="button"
              className="btn-ghost btn-sm"
              disabled={!analysable}
              title={analysable ? 'Open Aging with this channel' : 'No playback URL'}
              onClick={() => onAnalyse('aging')}
            >
              <IconAging size={13} />
              Aging
            </button>
          </div>

          <p className="text-micro text-ink-faint">
            Measured <span className="font-mono">{utcLabel(channel.fetched_at)}</span> UTC
            {channel.cached && ' · cached'}
          </p>
        </>
      )}
    </CascadaModalFrame>
  )
}
