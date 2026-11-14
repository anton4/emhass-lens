import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { usePlan, usePlanHistory, usePlanNow, useStatus } from '../api/queries'
import type { PlanRow } from '../api/types'
import { Lamp } from '../components/Lamp'
import { Empty, ErrorNotice, PageHead } from '../components/PageHead'
import { useMediaQuery } from '../components/useMediaQuery'
import { cursorTimeLabel, dayDateLabel } from '../lib/chartTime'
import { useNow } from '../components/useNow'
import { formatEur } from '../lib/costfun'
import { formatDuration, formatSlot, formatSlotDate, formatTime } from '../lib/format'
import {
  costFunTotal,
  EXTERNAL_PLAN_NOTE,
  formatPlanCell,
  lastRunNote,
  num,
  planAge,
  planChanges,
  planColumnLabel,
  planColumnUnit,
  rowAt,
  SLOT_S,
  socOf,
  staleNote,
} from '../lib/plan'
import { byKey, controlFact } from '../lib/planNow'
import { planSummary } from '../lib/planSummary'
import {
  HORIZON_KEY,
  HORIZON_SLOTS,
  NARROW_VIEWS,
  VIEW_HOURS,
  VIEW_KEY,
  WIDE_VIEWS,
  loadPref,
  savePref,
  viewFor,
  viewHistory,
  viewRange,
  type HorizonSlots,
  type ViewHours,
} from '../lib/planHistory'
import { planTiles, tileEntities, type TileKey } from '../lib/planTiles'
import { planSchedule, type ScheduleStep } from '../lib/schedule'
import { formatPower, isNumber } from '../lib/units'
import { AccuracyCard } from './plan/AccuracyCard'
import { CostfunPanel } from './plan/CostfunPanel'
import { EntityPanel } from './plan/EntityPanel'
import { Fold } from './plan/Fold'
import { HistoryControls } from './plan/HistoryControls'
import { NowSlot } from './plan/NowSlot'
import { NowTiles } from './plan/NowTiles'
import { PlanCharts, type NowValues } from './plan/PlanCharts'
import { PlanSchedule } from './plan/PlanSchedule'
import { PlanStatus } from './plan/PlanStatus'
import { useTileSeries } from './plan/useTileSeries'

const DRIVERS: Record<string, string> = {
  app: 'EMHASS Lens',
  legacy: 'the HACS integration',
  external: 'someone else (not EMHASS Lens)',
}

/** The Plan page: the quarter-hour in progress in a line, the values now as tiles (each opens its Home Assistant
 *  entities), the timeline of power, state of charge and price with the plan as a schedule beside it, and the rest
 *  (the slot's flow, accuracy, changes, cost functions, the table) folded under them. */
export function PlanPage() {
  const plan = usePlan()
  const appStatus = useStatus()
  const planNow = usePlanNow() // shared with NowSlot
  const now = useNow(15_000)
  const nowS = now.getTime() / 1000
  const data = plan.data
  const currentRows = data?.current?.rows
  const previousRows = data?.previous?.rows
  const rows = useMemo(() => (currentRows ?? []) as PlanRow[], [currentRows])
  const changes = useMemo(() => planChanges(rows, (previousRows ?? []) as PlanRow[]), [rows, previousRows])
  // a phone gets its own windows (4 h, 24 h, 2 days) and charts; the schedule sits beside the charts where it fits
  const narrow = useMediaQuery('(max-width: 640px)')
  const beside = useMediaQuery('(min-width: 1180px)')
  const [chosenView, setView] = useState<ViewHours>(() => loadPref(VIEW_KEY, VIEW_HOURS, 8))
  const view = viewFor(chosenView, narrow)
  const [horizon, setHorizon] = useState<HorizonSlots>(() => loadPref(HORIZON_KEY, HORIZON_SLOTS, 0))
  const history = usePlanHistory(viewHistory(view), narrow ? 0 : horizon)
  // a window picked by zooming, scrolling or the overview (unix seconds); null follows now in `view`
  const [zoom, setZoom] = useState<[number, number] | null>(null)
  const chooseView = (v: ViewHours) => {
    setView(v)
    setZoom(null)
    savePref(VIEW_KEY, v)
  }
  const chooseHorizon = (h: HorizonSlots) => {
    setHorizon(h)
    savePref(HORIZON_KEY, h)
  }
  // the tile whose entities are open, and the schedule step shaded in the charts: under the pointer, or clicked
  const [openTile, setOpenTile] = useState<TileKey | null>(null)
  const [hovered, setHovered] = useState<ScheduleStep | null>(null)
  const [picked, setPicked] = useState<number | null>(null)
  const tz = data?.timezone ?? 'UTC'
  const columns = data?.columns
  const prices = data?.prices
  // the steps change with the slot in progress, not with every tick of the clock
  const slotS = Math.floor(nowS / SLOT_S) * SLOT_S
  const steps = useMemo(
    () => planSchedule(rows, columns ?? [], slotS, prices ?? [], (t) => cursorTimeLabel(t, tz, false)),
    [rows, columns, prices, slotS, tz],
  )
  const tileSeries = useTileSeries(data, history.data, slotS)

  if (plan.isLoading) return <PageHead title="Plan" />
  if (!data?.available || !data.current) {
    return (
      <>
        <PageHead title="Plan" intro="What EMHASS wants the battery, grid and loads to do in each quarter-hour." />
        <ErrorNotice error={plan.error} />
        <section className="panel">
          <Empty title="No EMHASS plan yet">
            In shadow mode EMHASS Lens shows the plans EMHASS makes for whoever drives it, for example the HACS
            integration. Check <Link to="/health">Health → EMHASS</Link> to see whether EMHASS is reachable.
          </Empty>
        </section>
      </>
    )
  }

  const current = data.current
  const lastRun = (current.last_run ?? {}) as Record<string, unknown>
  const status = typeof lastRun.status === 'string' ? lastRun.status : null
  const runNote = lastRunNote(lastRun, current.generated_at, now, tz)
  const age = planAge(current.generated_at, data.stale_after_s, nowS)
  const stale = age?.stale ? staleNote(current.generated_at, age.ageS, now, tz) : null
  const leftover = appStatus.data?.problems.find((p) => p.key === 'costfun.leftover')
  const duration = typeof lastRun.duration_total_seconds === 'number' ? lastRun.duration_total_seconds * 1000 : null
  const first = rows[0]?.timestamp
  const last = rows[rows.length - 1]?.timestamp

  const summary = planSummary(rows, nowS, tz)
  const costFun = costFunTotal(rows)
  const control = controlFact(planNow.data?.control, now, tz)

  // what is read now: the tiles, and the numbers the charts write at the now line
  const slot = planNow.data
  const measured = byKey(slot?.quantities)
  const slotRow = (slot?.row ?? rowAt(rows, nowS)) as PlanRow | null
  const tiles = planTiles({
    row: slotRow,
    columns: data.columns,
    now: measured,
    charger: slot?.charger,
    prices: data.prices,
    slotStart: slot?.slot_start,
    timeZone: tz,
  })
  const gridNow = measured.grid?.measured
  const socNow = isNumber(measured.soc?.measured) ? measured.soc.measured : socOf(slotRow)
  const nowValues: NowValues = {
    grid: isNumber(gridNow) ? gridNow : num(slotRow, 'P_grid'),
    soc: socNow === null ? null : socNow * 100,
    importPrice: num(slotRow, 'unit_load_cost'),
    exportPrice: num(slotRow, 'unit_prod_price'),
  }
  const tile = tiles.find((t) => t.key === openTile) ?? null
  const highlight = hovered ?? steps.find((s) => s.from === picked) ?? null
  const shownWindow = tileSeries.bounds ? viewRange(view, nowS, tileSeries.bounds) : null

  const schedule = (
    <PlanSchedule
      steps={steps}
      nowS={nowS}
      tz={tz}
      narrow={!beside}
      picked={picked}
      onHover={setHovered}
      onPick={(step) => setPicked((p) => (p === step.from ? null : step.from))}
    />
  )
  return (
    <div className="plan-page">
      <PlanStatus
        planNow={slot}
        fetchedAt={planNow.dataUpdatedAt}
        columns={data.columns}
        summary={summary}
        tz={tz}
        facts={
          <dl className="facts plan-facts">
            {control && (
              <div>
                <dt>Mode</dt>
                <dd title={control.title}>
                  <Lamp color={control.market ? 'amber' : 'green'} label={control.label} />{' '}
                  {control.market ? <Link to="/market">{control.label}</Link> : control.label}
                  {control.detail && <span className="muted"> · {control.detail}</span>}
                </dd>
              </div>
            )}
            <div>
              <dt>Planned at</dt>
              <dd>
                <span title={runNote ?? `EMHASS said: ${status ?? 'nothing'}`}>
                  <Lamp
                    color={status === 'ok' ? 'green' : status ? 'amber' : 'neutral'}
                    label={`EMHASS said: ${status ?? 'nothing'}`}
                  />
                </span>{' '}
                <time dateTime={current.generated_at}>{formatTime(current.generated_at, now, tz)}</time>
                {current.run_id && (
                  <>
                    {' · '}
                    <Link to={`/runs/${current.run_id}`}>run {current.run_id}</Link>
                  </>
                )}
                {current.driver === 'legacy' && (
                  <span
                    className="muted"
                    title="Requested by the HACS integration: its Auto MPC switch was on when EMHASS Lens picked this plan up"
                  >
                    {' '}
                    · by HACS
                  </span>
                )}
              </dd>
            </div>
            {duration !== null && (
              <div>
                <dt>Solve took</dt>
                <dd>{formatDuration(duration)}</dd>
              </div>
            )}
            <div>
              <dt>Horizon</dt>
              <dd>
                {rows.length} slots, {formatSlot(first ? String(first) : null, now, tz)} →{' '}
                {formatSlot(last ? String(last) : null, now, tz)}
              </dd>
            </div>
            {costFun && (
              <div>
                <dt>Total cost function</dt>
                <dd
                  title={`Σ ${costFun.column} over the ${rows.length} slots of this plan, which EMHASS publishes as sensor.total_cost_fun_value (positive is money in)`}
                >
                  {formatEur(costFun.value)} <span className="muted">{costFun.method}</span>
                </dd>
              </div>
            )}
          </dl>
        }
      />
      <ErrorNotice error={plan.error} />
      <ErrorNotice error={planNow.error} />
      {leftover && (
        <div className="notice" data-color="amber" role="note">
          <strong>{leftover.title}.</strong> {leftover.detail} {leftover.hint}
        </div>
      )}
      {stale && (
        <div className="notice" data-color="amber" role="note">
          {stale} <Link to="/runs?job=emhass.mpc">MPC runs</Link> show why.
        </div>
      )}
      {runNote && (
        <div className="notice" data-color="amber" role="note">
          {runNote} <Link to="/runs?job=emhass.mpc">MPC runs</Link> show what EMHASS Lens sent and EMHASS's full answer.
        </div>
      )}
      {current.driver !== 'app' && current.driver !== 'legacy' && (
        <div className="notice" data-color="amber" role="note">
          <strong>Requested by {DRIVERS[current.driver] ?? current.driver}.</strong> {EXTERNAL_PLAN_NOTE}{' '}
          <Link to="/runs?job=emhass.plan_watch">Plan watch runs</Link> show when it was picked up.
        </div>
      )}

      <NowTiles
        tiles={tiles}
        series={tileSeries.series}
        bounds={tileSeries.bounds}
        split={tileSeries.split}
        view={view}
        nowS={nowS}
        active={openTile}
        onOpen={setOpenTile}
      />

      {!beside && schedule}
      <div className="plan-main" data-beside={beside || undefined}>
        <section className="plan-card timeline">
          <div className="plan-card-head">
            <h2>
              Timeline
              {narrow && (
                <span className="timeline-now">
                  {dayDateLabel(nowS, tz)} · now {cursorTimeLabel(nowS, tz, false)}
                </span>
              )}
            </h2>
            <div className="timeline-controls" data-narrow={narrow || undefined}>
              <HistoryControls
                view={view}
                horizon={horizon}
                onView={chooseView}
                onHorizon={chooseHorizon}
                windows={narrow ? NARROW_VIEWS : WIDE_VIEWS}
                narrow={narrow}
              />
              <button
                type="button"
                className="follow-now"
                aria-pressed={zoom === null}
                title={zoom === null ? 'The charts follow the clock' : 'Show the window around now again'}
                onClick={() => setZoom(null)}
              >
                <span className="follow-dot" data-live={zoom === null || undefined} aria-hidden="true" />
                {zoom === null ? 'Following now' : 'Back to now'}
              </button>
            </div>
          </div>
          <PlanCharts
            data={data}
            history={history.data}
            nowS={nowS}
            view={view}
            horizon={narrow ? 0 : horizon}
            narrow={narrow}
            zoom={zoom}
            onZoom={setZoom}
            loading={history.isPlaceholderData}
            stale={age?.stale ?? false}
            steps={steps}
            highlight={highlight}
            nowValues={nowValues}
          />
        </section>
        {beside && schedule}
      </div>

      <div className="folds">
        <Fold id="slot" title="This quarter-hour as a flow" hint="where the power goes now, with the previous and the next slot">
          {() => <NowSlot columns={data.columns} prices={data.prices} tz={tz} now={now} facts={null} />}
        </Fold>
        <Fold
          id="accuracy"
          title="How accurate the plan has been"
          hint={
            history.data?.measurements.last_sample_at
              ? `measured until ${formatTime(history.data.measurements.last_sample_at, now, tz)}`
              : 'the plan against what was measured'
          }
        >
          {() => (
            <>
              <ErrorNotice error={history.error} />
              <AccuracyCard history={history.data} />
            </>
          )}
        </Fold>
        <Fold
          id="changes"
          title="Changes vs the previous plan"
          hint={
            !data.previous
              ? 'no earlier plan stored yet'
              : changes.length === 0
                ? 'no slot moved by more than 500 W'
                : `${changes.length} ${changes.length === 1 ? 'slot' : 'slots'} moved by more than 500 W · previous: ${formatTime(data.previous.generated_at, now, tz)}`
          }
        >
          {() =>
            !data.previous ? (
              <Empty title="No earlier plan stored yet" />
            ) : changes.length === 0 ? (
              <Empty title="No slot moved by more than 500 W">
                Battery and grid power are the same as in the previous plan.
              </Empty>
            ) : (
              <div className="table-wrap sticky-table">
                <table className="num-table">
                  <thead>
                    <tr>
                      <th>Slot</th>
                      <th className="r">Battery before</th>
                      <th className="r">now</th>
                      <th className="r">Grid before</th>
                      <th className="r">now</th>
                    </tr>
                  </thead>
                  <tbody>
                    {changes.slice(0, 96).map((c) => (
                      <tr key={c.time}>
                        <td className="num">{formatSlotDate(c.timestamp, tz, now)}</td>
                        <td className="num r">{formatPower(c.battBefore)}</td>
                        <td className="num r">{formatPower(c.battNow)}</td>
                        <td className="num r">{formatPower(c.gridBefore)}</td>
                        <td className="num r">{formatPower(c.gridNow)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          }
        </Fold>
        <Fold id="costfun" title="Cost functions" hint="Profit, Cost and Self-consumption on the same inputs">
          {() => <CostfunPanel nowS={nowS} now={now} />}
        </Fold>
        <Fold id="table" title="Every column of this plan" hint={`${rows.length} slots, as EMHASS returned them`}>
          {() => <PlanTable rows={rows} columns={data.columns} nowS={nowS} timeZone={tz} />}
        </Fold>
      </div>

      <EntityPanel
        tile={tile}
        entities={tile ? tileEntities(slot?.entities, tile.key) : []}
        series={tile ? tileSeries.series[tile.key] : undefined}
        window={shownWindow}
        split={tileSeries.split}
        tz={tz}
        onClose={() => setOpenTile(null)}
      />
    </div>
  )
}

function PlanTable({
  rows,
  columns,
  nowS,
  timeZone,
}: {
  rows: PlanRow[]
  columns: string[]
  nowS: number
  timeZone: string
}) {
  const shown = columns.filter((c) => !c.startsWith('cost_fun_'))
  const current = rowAt(rows, nowS)
  return (
    <div className="table-wrap sticky-table">
      <table className="num-table plan-table">
        <thead>
          <tr>
            <th>Slot</th>
            {shown.map((c) => (
              <th key={c} className="r" title={`EMHASS column ${c}`}>
                <div>{planColumnLabel(c)}</div>
                <div className="th-sub">
                  {planColumnUnit(c) && `${planColumnUnit(c)} · `}
                  {c}
                </div>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={String(row.timestamp)} data-current={row === current || undefined}>
              <td className="num">{formatSlotDate(String(row.timestamp), timeZone, new Date(nowS * 1000))}</td>
              {shown.map((c) => (
                <td key={c} className="num r">
                  {formatPlanCell(c, row[c])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
