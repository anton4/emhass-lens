// The Plan page's tiles: each value as it is now (measured where a sensor is named, else the plan's for the slot),
// with what the plan says under it, and the Home Assistant entities behind it.

import type { ChargerNow, PlanEntity, PlanPrice, PlanRow } from '../api/types'
import { num, socOf } from './plan'
import type { NowByKey } from './planNow'
import { direction, measuredValues, planValues, priceInDay, type FlowKey } from './slotFlow'
import { formatPower, isNumber } from './units'

export type TileKey = FlowKey | 'soc' | 'import'

export interface PlanTile {
  key: TileKey
  label: string
  /** CSS custom property: its colour on the charts. */
  color: string
  value: string
  unit: string
  /** Under the value: which way it flows and what the plan says. */
  sub: string
  /** Read from a sensor now, rather than taken from the plan. */
  measured: boolean
  /** Where the value comes from when no sensor is read: the plan, or a forecast (PV, the house load). */
  tag: 'plan' | 'forecast' | null
  /** Off what is expected by more than the page tolerates (the battery, the grid, the state of charge). */
  differs: boolean
  /** Seconds since the sensor last changed, when known. */
  ageS: number | null
}

const POWER: { key: FlowKey; label: string; color: string; planWord: string }[] = [
  { key: 'grid', label: 'Grid', color: '--q-grid', planWord: 'plan' },
  { key: 'pv', label: 'PV', color: '--q-pv', planWord: 'forecast' },
  { key: 'batt', label: 'Battery', color: '--q-batt', planWord: 'plan' },
  { key: 'load', label: 'House', color: '--q-load', planWord: 'forecast' },
  { key: 'ev', label: 'EV', color: '--q-ev', planWord: 'plan' },
]

/** "11.37 kW" as its number and its unit. */
function split(text: string): { value: string; unit: string } {
  const at = text.lastIndexOf(' ')
  return at < 0 ? { value: text, unit: '' } : { value: text.slice(0, at), unit: text.slice(at + 1) }
}

function chargerWord(charger: ChargerNow | null | undefined): string | null {
  const state = charger?.state_raw
  if (!charger || !isNumber(state) || state < 0) return null
  if (state === 0) return 'unplugged'
  if (state === 4) return isNumber(charger.current_limit_a) ? `charging at ${charger.current_limit_a} A` : 'charging'
  return 'plugged in'
}

export function planTiles(o: {
  row: PlanRow | null | undefined
  columns: string[]
  now: NowByKey | undefined
  charger?: ChargerNow | null
  prices?: PlanPrice[]
  slotStart?: string
  timeZone?: string
}): PlanTile[] {
  const planned = o.row ? planValues(o.row, o.columns) : null
  const measured = measuredValues(o.now, o.charger)
  const tiles: PlanTile[] = []
  for (const spec of POWER) {
    const p = planned?.[spec.key] ?? null
    const m = measured[spec.key]
    const value = m ?? p
    if (value === null) continue
    const q = spec.key === 'ev' ? undefined : o.now?.[spec.key]
    const way = (spec.key === 'ev' && m !== null ? chargerWord(o.charger) : null) ?? direction(spec.key, value)
    const planText = m === null || p === null ? null : `${spec.planWord} ${formatPower(Math.abs(p))}`
    tiles.push({
      key: spec.key,
      label: spec.key === 'ev' && !o.charger ? 'Deferrable' : spec.label,
      color: spec.color,
      ...split(formatPower(Math.abs(value))),
      sub: [way, planText].filter(Boolean).join(' · '),
      measured: m !== null,
      tag: m !== null ? null : (spec.planWord as 'plan' | 'forecast'),
      differs: q?.differs === true,
      ageS: spec.key === 'ev' ? (o.charger?.age_s ?? null) : (q?.age_s ?? null),
    })
  }
  const socNow = o.now?.soc
  const socMeasured = isNumber(socNow?.measured) ? socNow.measured : null
  const socPlan = socOf(o.row)
  const soc = socMeasured ?? socPlan
  if (soc !== null) {
    const expected = isNumber(socNow?.expected) ? socNow.expected : socPlan
    tiles.push({
      key: 'soc',
      label: 'State of charge',
      color: '--q-soc',
      value: (soc * 100).toFixed(socMeasured !== null ? 1 : 0),
      unit: '%',
      sub: socMeasured === null ? 'at the end of the slot' : expected === null ? '' : `plan ${Math.round(expected * 100)} %`,
      measured: socMeasured !== null,
      tag: socMeasured !== null ? null : 'plan',
      differs: socNow?.differs === true,
      ageS: socNow?.age_s ?? null,
    })
  }
  const importPrice = num(o.row, 'unit_load_cost')
  const exportPrice = num(o.row, 'unit_prod_price')
  if (importPrice !== null) {
    const day = o.slotStart ? priceInDay(o.prices ?? [], o.slotStart, importPrice, o.timeZone) : null
    tiles.push({
      key: 'import',
      label: 'Import price',
      color: '--q-import',
      value: importPrice.toFixed(4),
      unit: '€/kWh',
      sub: [exportPrice !== null ? `export ${exportPrice.toFixed(4)}` : null, day?.word].filter(Boolean).join(' · '),
      measured: false,
      tag: null,
      differs: false,
      ageS: null,
    })
  }
  return tiles
}

const ROLE_ORDER = ['measured', 'price', 'plan', 'compare']

/** The entities behind a tile, the one its value is read from first; the price tile takes the export's too. */
export function tileEntities(entities: PlanEntity[] | undefined, key: TileKey): PlanEntity[] {
  const mine = (entities ?? []).filter((e) => e.key === key || (key === 'import' && e.key === 'export'))
  return [...mine].sort(
    (a, b) =>
      Number(a.key !== key) - Number(b.key !== key) || ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role),
  )
}

export const ROLE_LABELS: Record<string, string> = {
  measured: 'Measured',
  plan: 'Plan',
  price: 'Price',
  compare: 'Your sensor',
}
