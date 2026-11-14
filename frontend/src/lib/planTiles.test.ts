import { describe, expect, it } from 'vitest'
import type { NowQuantity, PlanEntity, PlanRow } from '../api/types'
import { byKey } from './planNow'
import { planTiles, tileEntities } from './planTiles'

const COLUMNS = ['P_PV', 'P_Load', 'P_batt', 'P_grid', 'P_deferrable0', 'SOC_opt', 'unit_load_cost', 'unit_prod_price']
const row: PlanRow = {
  timestamp: '2026-11-14T06:00:00Z',
  P_PV: 64,
  P_Load: 1290,
  P_batt: 0,
  P_grid: 12230,
  P_deferrable0: 11000,
  SOC_opt: 0.31,
  unit_load_cost: 0.1372,
  unit_prod_price: 0.0508,
}
const q = (key: string, o: Partial<NowQuantity>): NowQuantity => ({ key, sign_hint: false, ...o })

describe('planTiles', () => {
  it('shows what is measured with the plan under it', () => {
    const now = byKey([
      q('grid', { measured: 11370, plan: 12230, entity: 'sensor.grid_w', age_s: 3, differs: false }),
      q('pv', { measured: 0, entity: 'sensor.pv_w' }),
      q('batt', { measured: 0, differs: false }),
      q('load', { measured: 1070 }),
      q('soc', { measured: 0.31, expected: 0.305, differs: false, age_s: 1260 }),
    ])
    const charger = { state_raw: 4, current_limit_a: 16, power_w: 11040, age_s: 300 }
    const tiles = planTiles({ row, columns: COLUMNS, now, charger })
    expect(tiles.map((t) => [t.key, `${t.value} ${t.unit}`, t.sub])).toEqual([
      ['grid', '11.37 kW', 'importing · plan 12.23 kW'],
      ['pv', '0 W', 'not producing · forecast 64 W'],
      ['batt', '0 W', 'idle · plan 0 W'],
      ['load', '1.07 kW', 'forecast 1.29 kW'],
      ['ev', '11.04 kW', 'charging at 16 A · plan 11.00 kW'],
      ['soc', '31.0 %', 'plan 31 %'],
      ['import', '0.1372 €/kWh', 'export 0.0508'],
    ])
    expect(tiles[0]).toMatchObject({ measured: true, tag: null, ageS: 3, differs: false })
    expect(tiles[4]).toMatchObject({ label: 'EV', ageS: 300 })
  })

  it('falls back to the plan where no sensor is named, and marks what differs', () => {
    const now = byKey([q('batt', { measured: -4000, plan: 0, differs: true })])
    const tiles = planTiles({ row, columns: COLUMNS, now })
    expect(tiles.find((t) => t.key === 'grid')).toMatchObject({ measured: false, tag: 'plan', sub: 'importing' })
    expect(tiles.find((t) => t.key === 'pv')).toMatchObject({ tag: 'forecast', sub: 'not producing' })
    expect(tiles.find((t) => t.key === 'batt')).toMatchObject({ value: '4.00', differs: true, sub: 'charging · plan 0 W' })
    expect(tiles.find((t) => t.key === 'ev')).toMatchObject({ label: 'Deferrable', sub: 'charging' })
    expect(tiles.find((t) => t.key === 'soc')).toMatchObject({ value: '31', sub: 'at the end of the slot', tag: 'plan' })
  })

  it('leaves out what the plan has no column for', () => {
    const tiles = planTiles({ row: { timestamp: row.timestamp, P_grid: 500 }, columns: ['P_grid'], now: undefined })
    expect(tiles.map((t) => t.key)).toEqual(['grid'])
  })
})

describe('tileEntities', () => {
  const e = (key: string, role: string, entity_id: string): PlanEntity => ({ key, role, entity_id, note: '' })
  const all = [
    e('grid', 'plan', 'sensor.p_grid_forecast'),
    e('grid', 'measured', 'sensor.grid_w'),
    e('export', 'plan', 'sensor.unit_prod_price'),
    e('import', 'compare', 'sensor.nordpool_import'),
    e('import', 'plan', 'sensor.unit_load_cost'),
  ]

  it('puts the sensor the value is read from first', () => {
    expect(tileEntities(all, 'grid').map((x) => x.entity_id)).toEqual(['sensor.grid_w', 'sensor.p_grid_forecast'])
  })

  it('gives the price tile the export entities after its own', () => {
    expect(tileEntities(all, 'import').map((x) => x.entity_id)).toEqual([
      'sensor.unit_load_cost',
      'sensor.nordpool_import',
      'sensor.unit_prod_price',
    ])
    expect(tileEntities(undefined, 'soc')).toEqual([])
  })
})
