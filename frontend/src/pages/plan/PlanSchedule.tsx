import { useMemo } from 'react'
import { Icon } from '../../components/Icon'
import { cursorTimeLabel } from '../../lib/chartTime'
import { dayKey } from '../../lib/format'
import { nextStep, STEP_KINDS, stepWhen, type ScheduleStep } from '../../lib/schedule'

const weekdays = new Map<string, Intl.DateTimeFormat>()
function weekday(t: number, timeZone: string): string {
  let fmt = weekdays.get(timeZone)
  if (!fmt) {
    fmt = new Intl.DateTimeFormat('en-GB', { timeZone, weekday: 'short' })
    weekdays.set(timeZone, fmt)
  }
  return fmt.format(new Date(t * 1000))
}

function Step({
  step,
  when,
  next,
  picked,
  onHover,
  onPick,
}: {
  step: ScheduleStep
  when: string
  next: boolean
  picked: boolean
  onHover: (step: ScheduleStep | null) => void
  onPick: (step: ScheduleStep) => void
}) {
  const spec = STEP_KINDS[step.kind]
  return (
    <li>
      <button
        type="button"
        className="step"
        aria-current={step.current ? 'step' : undefined}
        aria-pressed={picked}
        data-next={next || undefined}
        title="Shade these hours in the charts"
        onPointerEnter={() => onHover(step)}
        onPointerLeave={() => onHover(null)}
        onFocus={() => onHover(step)}
        onBlur={() => onHover(null)}
        onClick={() => onPick(step)}
      >
        <span className="step-rail" aria-hidden="true">
          <span className="step-dot" style={{ background: `var(${spec.color})` }} />
        </span>
        <span className="step-body">
          <span className="step-when">
            {when}
            <span className="step-mode">
              <span className="swatch" style={{ background: `var(${spec.color})` }} aria-hidden="true" />
              {step.title}
              {next && ' · next'}
            </span>
          </span>
          <span className="step-text">{step.text}</span>
          {step.facts.length > 0 && <span className="step-facts">{step.facts.join(' · ')}</span>}
        </span>
      </button>
    </li>
  )
}

/** The plan as a schedule: each step with its hours, what it does and at what price. Pointing at a step (or focusing
 *  it) shades its hours in the charts; a click keeps them shaded. On a phone the list folds behind the next step. */
export function PlanSchedule({
  steps,
  nowS,
  tz,
  narrow,
  picked,
  onHover,
  onPick,
}: {
  steps: ScheduleStep[]
  nowS: number
  tz: string
  narrow: boolean
  /** The step kept shaded in the charts (its start, unix s). */
  picked: number | null
  onHover: (step: ScheduleStep | null) => void
  onPick: (step: ScheduleStep) => void
}) {
  const today = dayKey(new Date(nowS * 1000), tz)
  const { clock, day } = useMemo(
    () => ({
      clock: (t: number) => cursorTimeLabel(t, tz, false),
      day: (t: number) => (dayKey(new Date(t * 1000), tz) === today ? null : weekday(t, tz)),
    }),
    [tz, today],
  )
  if (steps.length === 0) return null
  const upcoming = nextStep(steps)
  const list = (
    <ol className="steps">
      {steps.map((step) => (
        <Step
          key={step.from}
          step={step}
          when={stepWhen(step, clock, day)}
          next={step === upcoming}
          picked={picked === step.from}
          onHover={onHover}
          onPick={onPick}
        />
      ))}
    </ol>
  )
  if (!narrow) {
    return (
      <aside className="schedule" aria-label="The plan as a schedule">
        <div className="schedule-head">
          <h2>Schedule</h2>
          <span className="muted">a step shades its hours in the charts</span>
        </div>
        {list}
      </aside>
    )
  }
  const lead = upcoming ?? steps[0]!
  const spec = STEP_KINDS[lead.kind]
  return (
    <details className="schedule schedule-fold">
      <summary>
        <span className="schedule-next">
          <span className="schedule-next-top">
            <span className="swatch" style={{ background: `var(${spec.color})` }} aria-hidden="true" />
            {upcoming ? 'Next' : 'Now'} · {lead.title}
            <b>{stepWhen(lead, clock, day)}</b>
          </span>
          <span className="step-text">{lead.text}</span>
          <span className="step-facts">
            {[...lead.facts.slice(0, 2), steps.length > 1 ? `${steps.length} steps in the schedule` : null]
              .filter(Boolean)
              .join(' · ')}
          </span>
        </span>
        <Icon name="chevronDown" size={16} />
      </summary>
      {list}
    </details>
  )
}
