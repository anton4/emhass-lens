import { useState } from 'react'
import type { ChargerNow, PlanRow } from '../../api/types'
import { deferrableColumns } from '../../lib/plan'
import type { NowByKey } from '../../lib/planNow'
import {
  agreement,
  flowHeadline,
  measuredValues,
  planValues,
  steadyHeadline,
  type Agreement,
  type FlowValues,
  type SteadyHeadline,
} from '../../lib/slotFlow'

// a read this long after the one before starts the steady headline over (back from the Previous slot tab)
const STALE_READ_MS = 30_000

export interface SlotStatus {
  planned: FlowValues
  measured: FlowValues
  /** What is measured where there is a sensor, else the plan. */
  shown: FlowValues
  anyMeasured: boolean
  withDeferrable: boolean
  /** What happens, in a line; what is measured now changes its wording only once two reads in a row agree. */
  headline: string
  /** The same for the plan alone. */
  planHeadline: string
  agree: Agreement | null
}

/** A slot in words: what flows where (measured where it can be, else planned), what the plan meant, and whether the
 *  two agree. The Plan page's status line and the flow under it both read it. */
export function useSlotStatus({
  row,
  columns,
  quantities,
  past = false,
  charger,
  slotStart,
  fetchedAt,
}: {
  row: PlanRow
  columns: string[]
  /** What is measured: now, or for a slot that has ended (`past`) the quarter-hour means. None for the next slot. */
  quantities?: NowByKey
  past?: boolean
  charger?: ChargerNow | null
  slotStart: string
  fetchedAt: number
}): SlotStatus {
  const withDeferrable = deferrableColumns(columns).length > 0
  const planned = planValues(row, columns)
  const measured = measuredValues(quantities, past ? null : charger)
  const shown = { ...planned }
  for (const key of Object.keys(measured) as (keyof typeof measured)[]) shown[key] = measured[key] ?? planned[key]
  const anyMeasured = Object.values(measured).some((v) => v !== null)
  const users = charger ? 'the EV' : 'the deferrable load'
  const live = !past && anyMeasured
  const said = flowHeadline(shown, users)
  const [steady, setSteady] = useState<{ slot: string; read: number; state: SteadyHeadline } | null>(null)
  if (live && (steady?.slot !== slotStart || steady.read !== fetchedAt)) {
    const fresh = steady?.slot === slotStart && fetchedAt - steady.read < STALE_READ_MS
    setSteady({ slot: slotStart, read: fetchedAt, state: steadyHeadline(fresh ? steady.state : null, said) })
  }
  const headline = live && steady?.slot === slotStart && steady.read === fetchedAt ? steady.state.shown : said
  return {
    planned,
    measured,
    shown,
    anyMeasured,
    withDeferrable,
    headline,
    planHeadline: flowHeadline(planned, users),
    agree: agreement(quantities, planned, measured),
  }
}
