// The plan as a schedule: the quarter-hours from now on, grouped into steps that do the same thing, each with a line
// that says what happens, when, how much and at what price ("10:00 to 13:45 · Charge the battery from the grid,
// 31 → 100 %"). Pure: the Plan page's schedule panel, the Mode lane over the charts and the phone's Next strip all
// read these steps.

import type { PlanPrice, PlanRow } from '../api/types'
import type { ChartLane } from '../components/charts/TimeChart'
import { num, rowTime, SLOT_S, socOf } from './plan'
import { POWER_W } from './planNow'
import { IDLE_W } from './planSummary'
import { isForecast } from './prices'
import { planValues, type FlowValues } from './slotFlow'
import { formatPower } from './units'

export type StepKind = 'charge-grid' | 'charge-pv' | 'sell' | 'battery' | 'pv-export' | 'pv' | 'grid' | 'idle'

interface KindSpec {
  /** The step's name on the Mode lane and in the panel. */
  title: string
  /** The lane's shortest name, where the title doesn't fit. */
  short: string
  /** CSS custom properties: the step's fill and the text on it. */
  color: string
  ink: string
}

export const STEP_KINDS: Record<StepKind, KindSpec> = {
  'charge-grid': { title: 'Charge from the grid', short: 'Charge', color: '--mode-force-charge', ink: '--on-mode-force-charge' },
  'charge-pv': { title: 'Charge from PV', short: 'PV charge', color: '--mode-pv-export', ink: '--on-mode-pv-export' },
  sell: { title: 'Sell from the battery', short: 'Sell', color: '--mode-force-discharge', ink: '--on-mode-force-discharge' },
  battery: { title: 'Battery covers', short: 'Battery', color: '--mode-self-use', ink: '--on-mode-self-use' },
  'pv-export': { title: 'PV export', short: 'PV export', color: '--mode-pv-export', ink: '--on-mode-pv-export' },
  pv: { title: 'PV covers', short: 'PV', color: '--mode-self-use', ink: '--on-mode-self-use' },
  grid: { title: 'Grid covers', short: 'Grid', color: '--mode-grid-only', ink: '--on-mode-grid-only' },
  idle: { title: 'Nothing flows', short: 'Idle', color: '--mode-grid-only', ink: '--on-mode-grid-only' },
}

/** The kinds that are only what is left when the battery does nothing special: a single quarter-hour of one between
 *  two steps of the same kind joins them. */
const PASSIVE: readonly StepKind[] = ['battery', 'pv-export', 'pv', 'grid', 'idle']

const pos = (w: number | null) => w !== null && w >= IDLE_W
const neg = (w: number | null) => w !== null && w <= -IDLE_W

/** What a quarter-hour does, from its powers (EMHASS's signs: P_batt > 0 discharges, P_grid > 0 imports). PV feeds
 *  the house first, so the grid charges the battery only with what PV's surplus doesn't cover. */
export function stepKind(v: FlowValues): StepKind {
  const imported = Math.max(0, v.grid ?? 0)
  const exported = Math.max(0, -(v.grid ?? 0))
  if (neg(v.batt)) {
    const charge = -(v.batt ?? 0) + Math.max(0, v.ev ?? 0)
    const fromPv = Math.min(charge, Math.max(0, (v.pv ?? 0) - (v.load ?? 0)))
    const fromGrid = Math.min(imported, charge - fromPv)
    return fromGrid >= POWER_W && fromGrid > fromPv ? 'charge-grid' : 'charge-pv'
  }
  if (pos(v.batt)) return exported >= POWER_W ? 'sell' : 'battery'
  if (pos(v.pv) && exported >= POWER_W) return 'pv-export'
  if (pos(v.pv) && (v.pv ?? 0) >= imported) return 'pv'
  if (pos(v.grid)) return 'grid'
  if (neg(v.grid)) return 'pv-export'
  return 'idle'
}

export interface ScheduleStep {
  kind: StepKind
  /** Unix seconds: the first slot's start and the last slot's end. */
  from: number
  to: number
  slots: number
  /** The slot in progress is in this step. */
  current: boolean
  /** "Charge from the grid" */
  title: string
  /** "Charge the battery from the grid, 31 → 100 %" */
  text: string
  /** "17.50 kW", "about 62 kWh", "import 0.104–0.112 €/kWh", "on forecast prices" */
  facts: string[]
  /** Some of its prices are a forecast, not yet from Nord Pool. */
  forecast: boolean
}

interface Slot {
  t: number
  v: FlowValues
  kind: StepKind
  soc: number | null
  socBefore: number | null
  importPrice: number | null
  exportPrice: number | null
  forecast: boolean
}

const mean = (values: number[]) => (values.length ? values.reduce((a, b) => a + b, 0) / values.length : 0)

function priceRange(prices: (number | null)[]): string | null {
  const known = prices.filter((p): p is number => p !== null)
  if (known.length === 0) return null
  const lo = Math.min(...known)
  const hi = Math.max(...known)
  return lo.toFixed(3) === hi.toFixed(3) ? `${lo.toFixed(3)} €/kWh` : `${lo.toFixed(3)}–${hi.toFixed(3)} €/kWh`
}

function kwh(watts: number[]): string {
  const energy = (watts.reduce((a, b) => a + Math.abs(b), 0) * SLOT_S) / 3600 / 1000
  return `about ${energy >= 10 ? Math.round(energy) : energy.toFixed(1)} kWh`
}

const pct = (fraction: number) => Math.round(fraction * 100)

/** ", 31 → 100 %" when the step moves the state of charge by a point or more, else "". */
function socMove(slots: Slot[]): string {
  const from = slots[0]?.socBefore ?? null
  const to = slots[slots.length - 1]?.soc ?? null
  if (from === null || to === null || pct(from) === pct(to)) return ''
  return `, ${pct(from)} → ${pct(to)} %`
}

/** "battery at 31 %" for a step that leaves the battery alone. */
function socRest(slots: Slot[]): string | null {
  const to = slots[slots.length - 1]?.soc ?? null
  return to === null ? null : `battery at ${pct(to)} %`
}

function describe(kind: StepKind, slots: Slot[], clock: (t: number) => string): Pick<ScheduleStep, 'text' | 'facts'> {
  const withEv = slots.filter((s) => pos(s.v.ev))
  const evAll = withEv.length === slots.length
  const users = withEv.length > 0 ? 'the house and the EV' : 'the house'
  const lastEv = withEv[withEv.length - 1]
  const evUntil = lastEv && !evAll ? `EV until ${clock(lastEv.t + SLOT_S)}` : null
  const imports = priceRange(slots.map((s) => s.importPrice))
  const exports = priceRange(slots.map((s) => s.exportPrice))
  const forecast = slots.some((s) => s.forecast) ? 'on forecast prices' : null
  const facts = (...items: (string | null)[]) => items.filter((f): f is string => Boolean(f))
  const batt = slots.map((s) => s.v.batt ?? 0)
  const grid = slots.map((s) => s.v.grid ?? 0)
  switch (kind) {
    case 'charge-grid':
      return {
        text: `Charge the battery from the grid${socMove(slots)}`,
        facts: facts(formatPower(Math.abs(mean(batt))), kwh(batt), imports && `import ${imports}`, evUntil, forecast),
      }
    case 'charge-pv':
      return {
        // the grid adds to it where PV's surplus falls short, as the page's headline says for the slot
        text: `Charge the battery from PV${mean(grid) >= POWER_W ? ' and the grid' : ''}${socMove(slots)}`,
        facts: facts(formatPower(Math.abs(mean(batt))), kwh(batt), evUntil),
      }
    case 'sell':
      return {
        text: `Discharge the battery to the grid${socMove(slots)}`,
        facts: facts(
          `${formatPower(Math.abs(mean(grid)))} to the grid`,
          kwh(grid),
          exports && `export ${exports}`,
          forecast,
        ),
      }
    case 'battery':
      return { text: `The battery covers ${users}${socMove(slots)}`, facts: facts(formatPower(mean(batt)), evUntil) }
    case 'pv-export':
      return {
        text: `PV covers ${users}, exporting the rest`,
        facts: facts(`${formatPower(Math.abs(mean(grid)))} to the grid`, exports && `export ${exports}`, evUntil, forecast),
      }
    case 'pv':
      return { text: `PV covers ${users}`, facts: facts(socRest(slots), evUntil) }
    case 'grid':
      return {
        text: `The grid covers ${users}`,
        facts: facts(imports && `import ${imports}`, socRest(slots), evUntil, forecast),
      }
    default:
      return { text: 'Nothing flows', facts: facts(socRest(slots)) }
  }
}

/** The plan from the slot in progress on, as steps. `clock` formats a moment as the page shows times ("08:15"). */
export function planSchedule(
  rows: PlanRow[],
  columns: string[],
  nowS: number,
  prices: PlanPrice[] = [],
  clock: (t: number) => string = (t) => new Date(t * 1000).toISOString().slice(11, 16),
): ScheduleStep[] {
  const origin = new Map(prices.map((p) => [Date.parse(p.start) / 1000, p.origin]))
  const slots: Slot[] = []
  rows.forEach((row, i) => {
    const t = rowTime(row)
    if (t === null || t + SLOT_S <= nowS) return
    const v = planValues(row, columns)
    if (v.batt === null && v.grid === null) return
    slots.push({
      t,
      v,
      kind: stepKind(v),
      soc: socOf(row),
      socBefore: socOf(rows[i - 1]) ?? socOf(row),
      importPrice: num(row, 'unit_load_cost'),
      exportPrice: num(row, 'unit_prod_price'),
      forecast: isForecast(origin.get(t) ?? ''),
    })
  })
  // a lone passive quarter-hour between two steps of one kind joins them
  slots.forEach((slot, i) => {
    const before = slots[i - 1]
    const after = slots[i + 1]
    if (!before || !after || before.kind !== after.kind || slot.kind === before.kind) return
    if (PASSIVE.includes(slot.kind) && before.t + SLOT_S === slot.t && slot.t + SLOT_S === after.t) slot.kind = before.kind
  })
  const steps: ScheduleStep[] = []
  let run: Slot[] = []
  const close = () => {
    const first = run[0]
    const last = run[run.length - 1]
    if (!first || !last) return
    steps.push({
      kind: first.kind,
      from: first.t,
      to: last.t + SLOT_S,
      slots: run.length,
      current: first.t <= nowS && nowS < last.t + SLOT_S,
      title: STEP_KINDS[first.kind].title,
      forecast: run.some((s) => s.forecast),
      ...describe(first.kind, run, clock),
    })
    run = []
  }
  for (const slot of slots) {
    const last = run[run.length - 1]
    if (last && (last.kind !== slot.kind || last.t + SLOT_S !== slot.t)) close()
    run.push(slot)
  }
  close()
  return steps
}

/** The step after the one in progress, or the first one when none is in progress. */
export function nextStep(steps: ScheduleStep[]): ScheduleStep | null {
  const at = steps.findIndex((s) => s.current)
  return steps[at + 1] ?? (at < 0 ? (steps[0] ?? null) : null)
}

/** The steps as a lane over the charts: each one a span in its kind's colour, named where the name fits. */
export function scheduleLane(steps: ScheduleStep[]): ChartLane {
  return {
    label: 'Mode',
    spans: steps.map((s) => ({
      from: s.from,
      to: s.to,
      color: STEP_KINDS[s.kind].color,
      ink: STEP_KINDS[s.kind].ink,
      text: STEP_KINDS[s.kind].short,
      long: s.title,
    })),
  }
}

/** "Now to 10:00", "10:00 to 13:45", "20:15 to Sun 10:15": `day` names a moment's weekday when it isn't today. */
export function stepWhen(step: ScheduleStep, clock: (t: number) => string, day: (t: number) => string | null): string {
  const at = (t: number, withDay: boolean) => {
    const name = withDay ? day(t) : null
    return name ? `${name} ${clock(t)}` : clock(t)
  }
  const fromDay = day(step.from)
  const toDay = day(step.to)
  if (step.current) return `Now to ${at(step.to, true)}`
  return `${at(step.from, true)} to ${at(step.to, toDay !== fromDay)}`
}
