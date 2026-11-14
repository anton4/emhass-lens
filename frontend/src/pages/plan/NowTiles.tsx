import { useMemo } from 'react'
import { Icon } from '../../components/Icon'
import { Lamp } from '../../components/Lamp'
import { viewRange, type ViewHours } from '../../lib/planHistory'
import type { PlanTile, TileKey } from '../../lib/planTiles'
import { shortAge } from '../../lib/slotFlow'
import { sparkPaths, type Spark } from '../../lib/sparkline'
import type { TileSeries } from './useTileSeries'

const SPARK = { width: 120, height: 34, pad: 3 }

function Sparkline({ spark, color }: { spark: Spark; color: string }) {
  return (
    <svg
      className="tile-spark"
      viewBox={`0 0 ${SPARK.width} ${SPARK.height}`}
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      {spark.at !== null && <path className="tile-spark-now" d={`M${spark.at} 0V${SPARK.height}`} />}
      <path d={spark.before} style={{ stroke: `var(${color})` }} />
      <path d={spark.after} style={{ stroke: `var(${color})` }} data-plan />
    </svg>
  )
}

/** The values now as a row of tiles: the number, what the plan says under it, and how it moves across the window the
 *  charts show (measured left of the now line, the plan right of it). A tile opens the entities behind it. */
export function NowTiles({
  tiles,
  series,
  bounds,
  split,
  view,
  nowS,
  active,
  onOpen,
}: {
  tiles: PlanTile[]
  series: Partial<Record<TileKey, TileSeries>>
  bounds: [number, number] | null
  split: number
  view: ViewHours
  nowS: number
  /** The tile whose entities are open. */
  active: TileKey | null
  onOpen: (key: TileKey) => void
}) {
  const window = useMemo(() => (bounds ? viewRange(view, nowS, bounds) : null), [bounds, view, nowS])
  if (tiles.length === 0) return null
  return (
    <div className="tiles" role="group" aria-label="The values now. A tile opens the entities behind it.">
      {tiles.map((tile) => {
        const s = series[tile.key]
        const spark = s && window ? sparkPaths(s.x, s.values, window, split, { ...SPARK, step: !s.line }) : null
        return (
          <button
            key={tile.key}
            type="button"
            className="tile"
            aria-expanded={active === tile.key}
            aria-label={`${tile.label}: ${tile.value} ${tile.unit}${tile.sub ? `, ${tile.sub}` : ''}. Open its entities`}
            data-differs={tile.differs || undefined}
            onClick={() => onOpen(tile.key)}
          >
            <span className="tile-head">
              <span className="swatch" style={{ background: `var(${tile.color})` }} aria-hidden="true" />
              <span className="tile-name">{tile.label}</span>
              {tile.differs && <Lamp color="amber" label="differs from what is expected" />}
              {tile.ageS !== null && <span className="tile-age">{shortAge(tile.ageS)}</span>}
              {tile.tag && <span className="tile-tag">{tile.tag}</span>}
              <span className="tile-go">
                <Icon name="external" size={13} />
              </span>
            </span>
            <span className="tile-value">
              {tile.value} <span className="tile-unit">{tile.unit}</span>
            </span>
            <span className="tile-sub" title={tile.sub || undefined}>
              {tile.sub || ' '}
            </span>
            {spark ? <Sparkline spark={spark} color={tile.color} /> : <span className="tile-spark" aria-hidden="true" />}
          </button>
        )
      })}
    </div>
  )
}
