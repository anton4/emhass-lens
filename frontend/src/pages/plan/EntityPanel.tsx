import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router'
import type { PlanEntity } from '../../api/types'
import { Icon } from '../../components/Icon'
import { cursorTimeLabel, dayTimeLabel } from '../../lib/chartTime'
import { findHa, historyUrl } from '../../lib/haLink'
import { ROLE_LABELS, type PlanTile } from '../../lib/planTiles'
import { shortAge } from '../../lib/slotFlow'
import { sparkPaths } from '../../lib/sparkline'
import { formatPower } from '../../lib/units'
import type { TileSeries } from './useTileSeries'

const BOX = { width: 320, height: 96, pad: 6 }

/** Where a role's entity is chosen, when it is one of the App's settings. */
const SETTINGS: Record<string, { to: string; text: string }> = {
  measured: { to: '/settings?section=measurements', text: 'Change the sensor' },
  compare: { to: '/settings?section=prices', text: 'Change the sensor' },
}

function scaleText(key: PlanTile['key'], v: number): string {
  if (key === 'soc') return `${v.toFixed(0)} %`
  if (key === 'import') return `${v.toFixed(3)} €`
  return formatPower(v)
}

function Chart({
  tile,
  series,
  window,
  split,
  tz,
}: {
  tile: PlanTile
  series: TileSeries
  window: [number, number]
  split: number
  tz: string
}) {
  const spark = useMemo(
    () => sparkPaths(series.x, series.values, window, split, { ...BOX, step: !series.line }),
    [series, window, split],
  )
  const range = useMemo(() => {
    const inside = series.values.filter((v, i): v is number => {
      const t = series.x[i] ?? 0
      return v !== null && Number.isFinite(v) && (series.x[i + 1] ?? t) > window[0] && t < window[1]
    })
    return inside.length ? { lo: Math.min(...inside), hi: Math.max(...inside) } : null
  }, [series, window])
  if (!spark || !range) return null
  return (
    <figure className="entity-chart">
      <figcaption>
        <span>
          {dayTimeLabel(window[0], tz)} to {dayTimeLabel(window[1], tz)}
        </span>
        <span className="muted">solid: measured · lighter: plan</span>
      </figcaption>
      <div className="entity-chart-plot">
        <svg viewBox={`0 0 ${BOX.width} ${BOX.height}`} preserveAspectRatio="none" role="img" aria-label={`${tile.label} over the window the charts show, from ${scaleText(tile.key, range.lo)} to ${scaleText(tile.key, range.hi)}`}>
          {spark.at !== null && <path className="tile-spark-now" d={`M${spark.at} 0V${BOX.height}`} />}
          <path d={spark.before} style={{ stroke: `var(${tile.color})` }} />
          <path d={spark.after} style={{ stroke: `var(${tile.color})` }} data-plan />
        </svg>
        <span className="entity-chart-hi">{scaleText(tile.key, range.hi)}</span>
        <span className="entity-chart-lo">{scaleText(tile.key, range.lo)}</span>
        {spark.at !== null && (
          <span className="entity-chart-now" style={{ left: `${(spark.at / BOX.width) * 100}%` }}>
            now {cursorTimeLabel(split, tz, false)}
          </span>
        )}
      </div>
    </figure>
  )
}

function EntityRow({ entity, tileKey, ha }: { entity: PlanEntity; tileKey: string; ha: ReturnType<typeof findHa> }) {
  const [copied, setCopied] = useState(false)
  const copy = () => {
    navigator.clipboard
      ?.writeText(entity.entity_id)
      .then(() => {
        setCopied(true)
        window.setTimeout(() => setCopied(false), 1500)
      })
      .catch(() => undefined)
  }
  const settings = SETTINGS[entity.role]
  const role = ROLE_LABELS[entity.role] ?? entity.role
  return (
    <li className="entity-row">
      <div className="entity-role">
        {entity.key !== tileKey && entity.key === 'export' ? `Export · ${role}` : role}
        <span className="muted">{entity.note}</span>
      </div>
      <div className="entity-id">
        <code>{entity.entity_id}</code>
        <button type="button" className="icon-button" aria-label={`Copy ${entity.entity_id}`} title="Copy the entity ID" onClick={copy}>
          <Icon name="copy" size={15} />
        </button>
        <span className="entity-copied" role="status">
          {copied ? 'Copied' : ''}
        </span>
      </div>
      {(ha || settings) && (
        <div className="entity-actions">
          {ha && (
          <>
            <button type="button" className="primary" onClick={() => ha.moreInfo(entity.entity_id)}>
              Open in Home Assistant
            </button>
            <a className="button" href={historyUrl(ha.origin, entity.entity_id)} target="_top" rel="noopener">
              History <Icon name="external" size={13} />
            </a>
          </>
        )}
          {settings && (
            <Link className="quiet-link" to={settings.to}>
              {settings.text}
            </Link>
          )}
        </div>
      )}
    </li>
  )
}

/** The entities behind a tile: a drawer at the right on a wide screen, a sheet from the bottom on a phone. It names
 *  each Home Assistant entity the value comes from, shows the value across the charts' window, and opens the entity
 *  in Home Assistant (its more-info dialog over the App, or its history) when the App runs inside Home Assistant. */
export function EntityPanel({
  tile,
  entities,
  series,
  window: range,
  split,
  tz,
  onClose,
}: {
  /** The tile opened, or null while the panel is closed. */
  tile: PlanTile | null
  entities: PlanEntity[]
  series: TileSeries | undefined
  window: [number, number] | null
  split: number
  tz: string
  onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const open = tile !== null
  // looked up when the panel opens: the frame around the page doesn't change while it is shown
  const ha = useMemo(() => (open ? findHa() : null), [open])
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) dialog.close()
  }, [open])
  return (
    <dialog
      ref={ref}
      className="entity-panel"
      aria-labelledby={titleId}
      onClose={onClose}
      onCancel={onClose}
      // a click on the backdrop lands on the dialog itself
      onClick={(event) => event.target === event.currentTarget && onClose()}
    >
      {tile && (
        <div className="entity-panel-inner">
          <header className="entity-head">
            <div>
              <div className="entity-kicker">
                <span className="swatch" style={{ background: `var(${tile.color})` }} aria-hidden="true" />
                {tile.measured ? 'Measured now' : tile.tag === 'forecast' ? 'The forecast for this quarter-hour' : 'From the plan for this quarter-hour'}
                {tile.ageS !== null && ` · read ${shortAge(tile.ageS)} ago`}
              </div>
              <h2 id={titleId}>{tile.label}</h2>
            </div>
            <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
              <Icon name="close" size={18} />
            </button>
          </header>
          <div className="entity-body">
            <div className="entity-value">
              <span>
                {tile.value} <span className="tile-unit">{tile.unit}</span>
              </span>
              {tile.sub && <span className="entity-sub">{tile.sub}</span>}
            </div>
            {series && range && <Chart tile={tile} series={series} window={range} split={split} tz={tz} />}
            <h3>Entities in Home Assistant</h3>
            {entities.length > 0 ? (
              <ul className="entity-rows">
                {entities.map((e) => (
                  <EntityRow key={`${e.key}-${e.role}-${e.entity_id}`} entity={e} tileKey={tile.key} ha={ha} />
                ))}
              </ul>
            ) : (
              <p className="muted">No entity is known for this value.</p>
            )}
            {!ha && (
              <p className="chart-note">
                Open EMHASS Lens from the Home Assistant sidebar to jump from here to an entity's dialog or history.
              </p>
            )}
          </div>
        </div>
      )}
    </dialog>
  )
}
