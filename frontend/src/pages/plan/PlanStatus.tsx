import type { ReactNode } from 'react'
import type { PlanNow } from '../../api/types'
import { Lamp } from '../../components/Lamp'
import { formatClock } from '../../lib/format'
import { modeTone } from '../../lib/inverter'
import { byKey, inverterMode } from '../../lib/planNow'
import { useSlotStatus } from './useSlotStatus'

/** The quarter-hour in progress in one line, at the top of the Plan page: the inverter's mode, what flows where,
 *  whether that is what the plan meant, and under it the plan in a sentence. The plan's facts sit beside it. */
export function PlanStatus({
  planNow,
  fetchedAt,
  columns,
  summary,
  facts,
  tz,
}: {
  planNow: PlanNow | undefined
  fetchedAt: number
  columns: string[]
  /** The plan in one line ("Battery idle until 10:00, then charging · SOC 31 %"). */
  summary: string | null
  facts: ReactNode
  tz: string
}) {
  const row = planNow?.row
  return (
    <section className="plan-status" aria-label="This quarter-hour">
      <div className="plan-status-main">
        <h1 className="visually-hidden">Plan</h1>
        {planNow && row ? (
          <SlotLine planNow={planNow} row={row} fetchedAt={fetchedAt} columns={columns} summary={summary} tz={tz} />
        ) : (
          <>
            <p className="plan-headline">{summary ?? 'Plan'}</p>
            {planNow && <p className="plan-status-line">No stored plan covers this quarter-hour.</p>}
          </>
        )}
      </div>
      <div className="plan-status-facts">{facts}</div>
    </section>
  )
}

function SlotLine({
  planNow,
  row,
  fetchedAt,
  columns,
  summary,
  tz,
}: {
  planNow: PlanNow
  row: NonNullable<PlanNow['row']>
  fetchedAt: number
  columns: string[]
  summary: string | null
  tz: string
}) {
  const { headline, planHeadline, anyMeasured, agree } = useSlotStatus({
    row,
    columns,
    quantities: byKey(planNow.quantities),
    charger: planNow.charger,
    slotStart: planNow.slot_start,
    fetchedAt,
  })
  const inverter = planNow.inverter
  const tone = inverter?.in_control && inverter.state ? modeTone(inverter.state) : null
  const lowerFirst = (text: string) => (/^[A-Z][a-z]/.test(text) ? `${text[0]!.toLowerCase()}${text.slice(1)}` : text)
  return (
    <>
      <div className="plan-status-tags">
        {tone && (
          <span className="slot-mode" title={`The inverter is set to ${inverter ? inverterMode(inverter) : tone.state}`}>
            <span className="slot-mode-swatch" style={{ background: tone.fill }} aria-hidden="true" />
            {tone.short}
          </span>
        )}
        {agree && (
          <span className="slot-agree" data-color={agree.color}>
            <Lamp color={agree.color} />
            {agree.text}
          </span>
        )}
        <span className="plan-status-when">
          {formatClock(planNow.slot_start, tz).slice(0, 5)}–{formatClock(planNow.slot_end, tz).slice(0, 5)}
        </span>
      </div>
      <p className="plan-headline">{headline}</p>
      <p className="plan-status-line">
        {anyMeasured && planHeadline !== headline && (
          <>
            <strong>Plan:</strong> {lowerFirst(planHeadline)}
            {summary && ' · '}
          </>
        )}
        {summary}
      </p>
    </>
  )
}
