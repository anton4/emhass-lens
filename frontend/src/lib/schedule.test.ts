import { describe, expect, it } from 'vitest'
import type { PlanPrice, PlanRow } from '../api/types'
import { nextStep, planSchedule, scheduleLane, stepKind, stepWhen } from './schedule'

const T0 = Date.parse('2026-11-14T06:00:00Z') / 1000 // 08:00 in Tallinn
const COLUMNS = ['P_PV', 'P_Load', 'P_batt', 'P_grid', 'P_deferrable0', 'SOC_opt', 'unit_load_cost', 'unit_prod_price']
const clock = (t: number) =>
  new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Tallinn' }).format(t * 1000)

interface Slot {
  pv?: number
  load?: number
  batt?: number
  grid?: number
  ev?: number
  soc?: number
  buy?: number
  sell?: number
}

function plan(slots: Slot[]): PlanRow[] {
  return slots.map((s, i) => ({
    timestamp: new Date((T0 + i * 900) * 1000).toISOString(),
    P_PV: s.pv ?? 0,
    P_Load: s.load ?? 1000,
    P_batt: s.batt ?? 0,
    P_grid: s.grid ?? 1000,
    P_deferrable0: s.ev ?? 0,
    SOC_opt: s.soc ?? 0.31,
    unit_load_cost: s.buy ?? 0.137,
    unit_prod_price: s.sell ?? 0.051,
  }))
}

const times = (n: number, slot: Slot): Slot[] => Array.from({ length: n }, () => slot)

describe('stepKind', () => {
  const v = (o: Partial<Record<'pv' | 'grid' | 'batt' | 'load' | 'ev', number>>) => ({
    pv: o.pv ?? 0,
    grid: o.grid ?? 0,
    batt: o.batt ?? 0,
    load: o.load ?? 1000,
    ev: o.ev ?? null,
  })

  it('names the grid when it pays for the charge, PV when its surplus does', () => {
    expect(stepKind(v({ batt: -17500, grid: 18500 }))).toBe('charge-grid')
    expect(stepKind(v({ batt: -2000, pv: 3200, grid: -200 }))).toBe('charge-pv')
    // PV covers the house and 500 W of the charge; the grid the other 2.5 kW
    expect(stepKind(v({ batt: -3000, pv: 1500, grid: 2500 }))).toBe('charge-grid')
  })

  it('tells selling from covering the house, and PV from the grid', () => {
    expect(stepKind(v({ batt: 17000, grid: -15500 }))).toBe('sell')
    expect(stepKind(v({ batt: 1000, grid: 0 }))).toBe('battery')
    expect(stepKind(v({ pv: 4000, grid: -3000 }))).toBe('pv-export')
    expect(stepKind(v({ pv: 900, grid: 100 }))).toBe('pv')
    expect(stepKind(v({ grid: 1000 }))).toBe('grid')
    expect(stepKind(v({ grid: 20, load: 20 }))).toBe('idle')
  })
})

describe('planSchedule', () => {
  const rows = plan([
    { grid: 12000, ev: 11000, soc: 0.31 }, // 08:00, the EV finishes at 08:15
    ...times(7, { soc: 0.31 }), // to 10:00
    ...times(4, { batt: -17500, grid: 18500, soc: 0.5, buy: 0.104 }),
    ...times(3, { batt: -17500, grid: 18500, soc: 1, buy: 0.112 }), // 10:00 to 11:45
    ...times(2, { soc: 1 }), // to 12:15
    ...times(4, { batt: 17000, grid: -15500, soc: 0.2, sell: 0.159 }), // 12:15 to 13:15
  ])

  it('groups the quarter-hours into steps that say what, how much and at what price', () => {
    const steps = planSchedule(rows, COLUMNS, T0 + 180, [], clock)
    expect(steps.map((s) => [s.kind, clock(s.from), clock(s.to)])).toEqual([
      ['grid', '08:00', '10:00'],
      ['charge-grid', '10:00', '11:45'],
      ['grid', '11:45', '12:15'],
      ['sell', '12:15', '13:15'],
    ])
    expect(steps[0]).toMatchObject({ current: true, text: 'The grid covers the house and the EV' })
    expect(steps[0]!.facts).toEqual(['import 0.137 €/kWh', 'battery at 31 %', 'EV until 08:15'])
    expect(steps[1]).toMatchObject({ current: false, title: 'Charge from the grid' })
    expect(steps[1]!.text).toBe('Charge the battery from the grid, 31 → 100 %')
    expect(steps[1]!.facts.slice(1)).toEqual(['about 31 kWh', 'import 0.104–0.112 €/kWh'])
    expect(steps[3]!.text).toBe('Discharge the battery to the grid, 100 → 20 %')
    expect(steps[3]!.facts.slice(1)).toEqual(['about 16 kWh', 'export 0.159 €/kWh'])
  })

  it('starts at the slot in progress and leaves out what has ended', () => {
    const steps = planSchedule(rows, COLUMNS, T0 + 8 * 900 + 60, [], clock) // 10:01
    expect(steps[0]).toMatchObject({ kind: 'charge-grid', current: true })
    expect(nextStep(steps)?.kind).toBe('grid')
  })

  it('lets a lone passive quarter-hour join the steps around it, but never a charge or a sale', () => {
    const blip = plan([
      ...times(2, { batt: -5000, grid: 6000 }),
      { grid: 1000 },
      ...times(2, { batt: -5000, grid: 6000 }),
      { batt: 8000, grid: -7000 },
      ...times(2, { batt: -5000, grid: 6000 }),
    ])
    expect(planSchedule(blip, COLUMNS, T0, [], clock).map((s) => [s.kind, s.slots])).toEqual([
      ['charge-grid', 5],
      ['sell', 1],
      ['charge-grid', 2],
    ])
  })

  it('says when a step runs on forecast prices', () => {
    const prices: PlanPrice[] = rows.map((r, i) => ({
      start: String(r.timestamp),
      import_price: 0.1,
      export_price: 0.05,
      origin: i >= 17 ? 'forecast:ee_eupowerprices' : 'nordpool',
    }))
    const steps = planSchedule(rows, COLUMNS, T0, prices, clock)
    expect(steps.map((s) => s.forecast)).toEqual([false, false, false, true])
    expect(steps[3]!.facts).toContain('on forecast prices')
  })
})

describe('a charge from PV', () => {
  it('names the grid too where it adds to PV’s surplus', () => {
    const mostlyPv = plan(times(4, { pv: 6000, load: 1500, batt: -6000, grid: 1500 }))
    const pvOnly = plan(times(4, { pv: 6000, load: 1500, batt: -4500, grid: 0 }))
    expect(planSchedule(mostlyPv, COLUMNS, T0, [], clock)[0]).toMatchObject({
      kind: 'charge-pv',
      text: 'Charge the battery from PV and the grid',
    })
    expect(planSchedule(pvOnly, COLUMNS, T0, [], clock)[0]!.text).toBe('Charge the battery from PV')
  })
})

describe('scheduleLane and stepWhen', () => {
  const rows = plan([...times(2, {}), ...times(100, { batt: -5000, grid: 6000 })])
  const steps = planSchedule(rows, COLUMNS, T0, [], clock)

  it('gives the charts a Mode lane', () => {
    const lane = scheduleLane(steps)
    expect(lane.label).toBe('Mode')
    expect(lane.spans.map((s) => [s.text, s.color])).toEqual([
      ['Grid', '--mode-grid-only'],
      ['Charge', '--mode-force-charge'],
    ])
  })

  it('names the day only where it changes', () => {
    const day = (t: number) => (t >= T0 + 16 * 3600 ? 'Sun' : null)
    expect(stepWhen(steps[0]!, clock, day)).toBe('Now to 08:30')
    expect(stepWhen(steps[1]!, clock, day)).toBe('08:30 to Sun 09:30')
  })
})
