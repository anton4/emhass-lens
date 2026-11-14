import { useMemo } from 'react'
import type { PlanHistoryResponse, PlanResponse, PlanRow } from '../../api/types'
import { pastEnd, timeGrid } from '../../lib/planHistory'
import { planFlows, priceSeries, socSeries } from '../../lib/planSeries'
import type { TileKey } from '../../lib/planTiles'

export interface TileSeries {
  x: number[]
  values: (number | null)[]
  /** A line through the points rather than steps (the state of charge). */
  line?: boolean
}

/** Each tile's series on the charts' time grid: measured left of now, the plan right of it. */
export function useTileSeries(
  data: PlanResponse | undefined,
  history: PlanHistoryResponse | undefined,
  /** The start of the slot in progress (unix s): the series change with the slot, not with every tick. */
  slotS: number,
): { series: Partial<Record<TileKey, TileSeries>>; bounds: [number, number] | null; split: number } {
  const currentRows = data?.current?.rows
  const columns = data?.columns
  const planPrices = data?.prices
  return useMemo(() => {
    const rows = (currentRows ?? []) as PlanRow[]
    const past = history?.slots ?? []
    const split = pastEnd(past, slotS)
    const x = timeGrid(past, rows)
    const first = x[0]
    const last = x[x.length - 1]
    const bounds: [number, number] | null = first !== undefined && last !== undefined && last > first ? [first, last] : null
    const flows = planFlows(x, past, rows, split, columns ?? [])
    const soc = socSeries(x, past, rows, [], split, columns ?? [])
    const prices = priceSeries(history?.prices ?? [], planPrices ?? [])
    const series: Partial<Record<TileKey, TileSeries>> = {}
    if (flows.grid) series.grid = { x, values: flows.grid }
    if (flows.pv) series.pv = { x, values: flows.pv }
    if (flows.battery) series.batt = { x, values: flows.battery }
    if (flows.load) series.load = { x, values: flows.load }
    if (flows.deferrable) series.ev = { x, values: flows.deferrable }
    if (soc?.[0]) series.soc = { x, values: soc[0].values, line: true }
    if (prices?.series[0]) series.import = { x: prices.x, values: prices.series[0].values }
    return { series, bounds, split }
  }, [currentRows, columns, planPrices, history, slotS])
}

