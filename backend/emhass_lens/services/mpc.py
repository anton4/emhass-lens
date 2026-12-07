"""The quarter-hourly MPC job, and the publish job.

Modes:
- off      the payload is built and checked every quarter (shadow), EMHASS isn't called;
- dry_run  the same, plus every pre-flight check a live run would do (EMHASS reachable, config OK,
           nobody else driving EMHASS);
- live     the payload is sent; the plan is read back and verified. With Auto MPC off, scheduled
           runs stay shadow builds and only manual runs are sent.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from emhass_lens.core.clock import iso, parse_iso
from emhass_lens.core.slots import slot_floor
from emhass_lens.domain.issues import Issue, errors
from emhass_lens.domain.mpc import solver_budget as budget
from emhass_lens.domain.mpc.anchor import anchor_slot, hazard_wait
from emhass_lens.domain.mpc.compare import costfun_of
from emhass_lens.domain.mpc.ml_refusal import ml_model_missing, ml_refused
from emhass_lens.domain.mpc.model_steps import short_model
from emhass_lens.domain.mpc.payload import BuildResult, build
from emhass_lens.domain.mpc.validate import validate
from emhass_lens.runs.recorder import RunRefused
from emhass_lens.scheduler.core import JobContext
from emhass_lens.services.inputs import describe
from emhass_lens.settings.model import Settings

if TYPE_CHECKING:
    from emhass_lens.container import Container

log = logging.getLogger("emhass_lens.mpc")

LIVE_RESULT_KEY = "mpc.live_result"
SAVED_PLAN_KEY = "mpc.saved_plan"


@dataclass
class Shadow:
    """The last build of each quarter, kept for parity checks."""

    built_at: datetime
    anchor: datetime
    result: BuildResult
    compat: BuildResult | None
    run_id: int | None


@dataclass
class Built:
    """A payload built and checked for this quarter, with what the run recorded about it."""

    now: datetime
    anchor: datetime
    result: BuildResult
    issues: list[Issue]
    horizon: str
    warn_note: str

    @property
    def blocking(self) -> list[Issue]:
        return errors(self.issues)


def describe_horizon(slots: int, anchor: datetime, tz: Any) -> str:
    """e.g. "125 slots, Fri 17:45 → Sat 01:00" in local time."""
    if not slots:
        return "no slots"
    start = anchor.astimezone(tz)
    end = (anchor + timedelta(minutes=15 * slots)).astimezone(tz)
    if start.date() == end.date():
        return f"{slots} slots, {start:%H:%M} → {end:%H:%M}"
    return f"{slots} slots, {start:%a %H:%M} → {end:%a %H:%M}"


class MpcService:
    def __init__(self, c: Container) -> None:
        self.c = c
        self.last_shadow: Shadow | None = None
        self.last_live_run_id: int | None = None
        self.last_success_at: datetime | None = None
        # when the App became the driver (live mode with Auto MPC on); health counts the first run's grace from here
        self.live_since: datetime | None = c.started_at if self._driving(c.settings.current) else None
        self._replan: asyncio.Task[None] | None = None
        self._kv_cache: dict[str, Any] = {}

    # --- what EMHASS holds after the last live run (kept across restarts) ---------------------------------
    def _kv(self, key: str) -> Any:
        if key not in self._kv_cache:
            self._kv_cache[key] = self.c.kv_get(key)
        return self._kv_cache[key]

    async def _kv_put(self, key: str, value: Any) -> None:
        self._kv_cache[key] = value
        await self.c.app_db.run(self.c.kv_set, key, value)

    @property
    def live_result(self) -> dict[str, Any] | None:
        """{ok, run_id, at, why} of the last live send. Not ok means EMHASS's latest result is no plan publish-data
        can publish (a failed optimisation replaces it). None until the first live send that recorded it."""
        return self._kv(LIVE_RESULT_KEY)

    @property
    def saved_plan(self) -> dict[str, Any] | None:
        """{at, run_id, generated_at} of the last good live plan whose entities EMHASS saved (entity_save). A failed
        optimisation doesn't touch them, so publish-data with publish_prefix "all" posts this plan."""
        return self._kv(SAVED_PLAN_KEY)

    @property
    def mode(self) -> str:
        return "off" if self.c.boot.safe_mode else self.c.settings.current.emhass.mode

    def _driving(self, settings: Settings) -> bool:
        return not self.c.boot.safe_mode and settings.emhass.mode == "live" and settings.emhass.mpc.auto

    def note_driver_change(self, old: Settings, new: Settings, paths: list[str]) -> None:
        """Settings changed: remember the moment live mode with Auto MPC came on (Take over, or by hand)."""
        if self._driving(new) and not self._driving(old):
            self.live_since = self.c.clock.now()

    def legacy_driving(self) -> bool:
        """True while the HACS integration's Auto MPC switch is on."""
        switch = self.c.settings.current.parity.legacy_auto_mpc_switch
        state = self.c.extras["ha"].state(switch) if switch else None
        return bool(state and state.get("state") == "on")

    def driver(self) -> str:
        legacy = self.legacy_driving()
        ours = self.mode == "live" and self.c.settings.current.emhass.mpc.auto
        if legacy and ours:
            return "both"
        if legacy:
            return "legacy"
        return "app" if ours else "none"

    async def run(self, ctx: JobContext) -> None:
        assert ctx.run is not None
        settings = self.c.settings.current
        mode = self.mode
        # a market session doesn't stop the planning: only the publish and the inverter wait for its end, which then
        # hands the inverter back to a plan at most a slot old
        external = self.c.extras.get("external")
        held = external is not None and external.holding
        send = mode == "live" and (settings.emhass.mpc.auto or ctx.trigger == "manual")

        built = await self.build_now(ctx, send=send if mode != "off" else None)
        blocking, horizon, warn_note = built.blocking, built.horizon, built.warn_note

        if not send:
            why = {"off": "mode Off", "dry_run": "dry run", "live": "Auto MPC is off"}[mode]
            if blocking:
                ctx.run.outcome = "refused" if mode == "dry_run" else "shadow"
                ctx.run.summary = f"Would refuse ({why}): " + "; ".join(i.message for i in blocking)
            else:
                ctx.run.outcome = "dry_run" if mode == "dry_run" else "shadow"
                ctx.run.summary = f"Built {horizon}, not sent ({why}){warn_note}"
            return

        if blocking:
            raise RunRefused("; ".join(i.message for i in blocking))
        costfun = self.c.extras.get("costfun")
        if settings.emhass.mpc.compare_costfuns and costfun is not None and costfun.cannot_run() is None:
            await costfun.compare_then_send(ctx, built)
        else:
            await self.send(ctx, built.result, horizon, warn_note)
        if held and external is not None:
            if ctx.run.outcome == "ok":
                ctx.run.summary = (
                    f"{ctx.run.summary}; not published while a market session holds the inverter "
                    f"({external.hold_text()})"
                )
            return  # no fit during a session: it would block the runs, and the re-plan when the session ends
        await self.c.extras["ml"].after_mpc_run()  # a nightly fit, or one because the model can't serve the runs

    async def build_now(self, ctx: JobContext, *, send: bool | None) -> Built:
        """Build and check this quarter's payload the way a run does, recording inputs, request, explain and
        validation on the run. `send` None skips the pre-flight checks (mode Off); otherwise they are added."""
        assert ctx.run is not None
        settings = self.c.settings.current
        emhass = self.c.extras["emhass"]
        rounding = emhass.method_ts_round()

        now = self.c.clock.now()
        if send is not None:
            wait = hazard_wait(now, rounding, emhass.version_tuple, settings.emhass.mpc.hazard_guard_s)
            if wait > 0:
                log.info("Waiting %.0f s: too close to a slot boundary for EMHASS %s", wait, emhass.version or "?")
                await asyncio.sleep(wait)
                now = self.c.clock.now()

        await self.c.extras["charger"].refresh_load_profile()
        inputs = self.c.extras["inputs"].snapshot(now)
        anchor = anchor_slot(now, rounding)
        result = build(
            inputs,
            anchor,
            slot_floor(now),
            settings,
            emhass_version=emhass.version_tuple,
            emhass_config=emhass.config,
            model_steps=self.c.extras["ml"].model_steps(now),
        )
        issues = validate(result, inputs, settings)
        compat = None
        if settings.parity.enabled:
            compat_inputs = self.c.extras["inputs"].snapshot(now, legacy_compat=True)
            compat = build(compat_inputs, anchor, slot_floor(now), settings, compat=True)
        self.last_shadow = Shadow(now, anchor, result, compat, ctx.run.id)

        if send is not None:
            issues += self._preflight(send)

        ctx.run.artifact("inputs", describe(inputs))
        ctx.run.artifact("request", result.payload)
        ctx.run.artifact(
            "explain",
            {
                "anchor": iso(anchor),
                "rounding": rounding,
                "submitted_at": iso(now),
                "derived": result.derived.__dict__,
                "ev_reserve": inputs.ev_reserve.summary() if inputs.ev_reserve is not None else None,
                "slots": result.explain,
            },
        )
        ctx.run.artifact("validation", [i.as_dict() for i in issues])

        horizon = describe_horizon(result.horizon, anchor, self.c.extras["prices"].tz)
        warn_note = (
            f"; {sum(1 for i in issues if i.level == 'warning')} warning(s)"
            if any(i.level == "warning" for i in issues)
            else ""
        )
        return Built(now, anchor, result, issues, horizon, warn_note)

    def _preflight(self, send: bool) -> list[Issue]:
        emhass = self.c.extras["emhass"]
        issues: list[Issue] = []
        if emhass.reachable is not True:
            issues.append(
                Issue("error", "emhass_unreachable", f"EMHASS is not reachable ({emhass.last_error or 'unknown'})")
            )
        if emhass.checks and not emhass.config_ok():
            bad = [c.title for c in emhass.checks if c.status == "error"]
            issues.append(
                Issue(
                    "error",
                    "emhass_config",
                    "EMHASS configuration problem: " + ", ".join(bad),
                    hint="See Health → EMHASS configuration.",
                )
            )
        if self.legacy_driving():
            issues.append(
                Issue(
                    "error",
                    "double_driver",
                    "The HACS integration's Auto MPC is still on; only one may drive EMHASS",
                    hint="Use 'Take over' on the Health page.",
                )
            )
        if self.c.extras.get("ml_running"):
            issues.append(Issue("error", "ml_fit_running", "An ML model fit is running in EMHASS"))
        return issues

    def solver_deadline(self) -> datetime | None:
        """When the plan must be ready (the next publish), or None when EMHASS keeps its own time limit."""
        settings = self.c.settings.current
        if settings.emhass.mpc.solver_budget != "auto" or "lp_solver_timeout" in settings.emhass.extra_runtime_params:
            return None
        return budget.deadline(self.c.clock.now(), settings.emhass.publish.slot_offset_s)

    async def _attempt(
        self, ctx: JobContext, payload: dict[str, Any], suffix: str = ""
    ) -> tuple[Any, dict[str, Any] | None, datetime]:
        """One naive-mpc-optim: EMHASS's answer, its last-run record (None when the request itself failed), and when
        it was sent. Recorded as response / emhass_last_run artifacts (with `suffix` for a retry)."""
        assert ctx.run is not None
        emhass = self.c.extras["emhass"]
        limit = payload.get("lp_solver_timeout")
        sent_at = self.c.clock.now()
        timeout = budget.http_timeout(limit, self.c.settings.current.emhass.timeouts.mpc)
        response = await emhass.act("naive-mpc-optim", payload, timeout)
        ctx.run.artifact(
            f"response{suffix}",
            {
                "sent_at": iso(sent_at),
                "http_status": response.http_status,
                "duration_ms": response.duration_ms,
                "error": response.error,
                "error_lines": response.error_lines[-50:],
                "body": response.body[:20000],
                "lp_solver_timeout": limit,
                "lp_solver_mip_rel_gap": payload.get("lp_solver_mip_rel_gap"),
                "entity_save": payload.get("entity_save"),
            },
        )
        if response.error and response.http_status is None:
            return response, None, sent_at
        try:
            last_run = await emhass.client.last_run()
        except Exception as exc:
            last_run = {"status": "unknown", "error_message": str(exc)}
        ctx.run.artifact(f"emhass_last_run{suffix}", last_run)
        return response, last_run, sent_at

    async def send(
        self, ctx: JobContext, result: BuildResult, horizon: str, warn_note: str, *, locked: bool = False
    ) -> None:
        """Send the payload, read the plan back and store it. `locked` when the caller already holds the EMHASS
        action lock (a cost-function comparison keeps it for its whole sequence). With the solver budget on, the
        solve gets a time limit from the time left before the publish, and a solve that stopped at it is retried
        once with a looser MIP gap (domain/mpc/solver_budget.py). Whatever happens, remember whether EMHASS now
        holds a plan publish-data can publish (`live_result`)."""
        assert ctx.run is not None
        try:
            await self._send(ctx, result, horizon, warn_note, locked=locked)
        finally:
            await self._kv_put(
                LIVE_RESULT_KEY,
                {
                    "ok": ctx.run.outcome == "ok",
                    "run_id": ctx.run.id,
                    "at": iso(self.c.clock.now()),
                    "why": None if ctx.run.outcome == "ok" else ctx.run.error or ctx.run.summary,
                },
            )

    async def _send(self, ctx: JobContext, result: BuildResult, horizon: str, warn_note: str, *, locked: bool) -> None:
        assert ctx.run is not None
        emhass = self.c.extras["emhass"]
        mpc = self.c.settings.current.emhass.mpc
        until = self.solver_deadline()
        limit = budget.limit_for(self.c.clock.now(), until, budget.LIVE_SHARE) if until else None
        # EMHASS saves the entities of a plan it can publish (a failed run leaves them be), so the publish can post the
        # last good plan again while the optimisations fail. Unless extra runtime parameters say otherwise.
        payload = {"entity_save": True, **result.payload}
        if limit:
            payload["lp_solver_timeout"] = limit
        retried: tuple[int, str] | None = None  # (first limit, why) when the first solve stopped at its limit
        async with contextlib.nullcontext() if locked else emhass.action_lock:
            response, last_run, sent_at = await self._attempt(ctx, payload)
            fresh_first = _fresh(last_run, sent_at)
            # EMHASS ≤ 0.18.4 answers a solve that stopped at its limit with HTTP 200, 0.18.5 with 400
            if until and limit and fresh_first and budget.timed_out(last_run, limit, response.body):
                why = budget.explain_error(last_run, limit, response.body)
                retry_limit = budget.limit_for(self.c.clock.now(), until, 1.0)
                if retry_limit:
                    log.warning("%s; retrying with a %g %% MIP gap and %d s", why, mpc.retry_mip_gap * 100, retry_limit)
                    retry = {**payload, "lp_solver_timeout": retry_limit, "lp_solver_mip_rel_gap": mpc.retry_mip_gap}
                    ctx.run.artifact("request_retry", retry)
                    retried = (limit, why)
                    payload = retry
                    response, last_run, sent_at = await self._attempt(ctx, retry, "_retry")
                else:
                    log.warning("%s; no time left for a retry before the publish", why)
            # EMHASS ≥ 0.18.8 refuses its ML load forecast from history it can't trust, and EMHASS ≥ 0.20 has no model
            # it can use after the update when the old one was in a shared data_path or isn't signed. Either fails the
            # whole run: plan again with the naive one (yesterday's load) so there is a plan (domain/mpc/ml_refusal.py)
            refused: str | None = None
            missing: str | None = None
            ml_used = payload.get("load_forecast_method") != "naive"
            if response.error and retried is None and ml_used:
                refused = ml_refused(response.error_lines)
                missing = None if refused else ml_model_missing(response.error_lines)
            ml = self.c.extras["ml"]
            if refused or missing:
                if refused:
                    log.warning("EMHASS refused its ML load forecast (%s); planning again with the naive one", refused)
                else:
                    log.warning("EMHASS has no usable ML load model (%s); planning again with the naive one", missing)
                naive = {**payload, "load_forecast_method": "naive"}
                ctx.run.artifact("request_retry", naive)
                payload = naive
                response, last_run, sent_at = await self._attempt(ctx, naive, "_retry")
                if refused:
                    await ml.note_refused(refused, ctx.run.id)
                else:
                    await ml.note_model_missing(str(missing), ctx.run.id)
            elif payload.get("load_forecast_method") == "mlforecaster" and not response.error:
                await ml.clear_model_missing()  # EMHASS forecast with its model, fitted here or elsewhere
        fallback = _fallback(refused, missing)
        if last_run is None:
            ctx.run.outcome, ctx.run.error = ("timeout" if "timed out" in response.error else "error"), response.error
            if fallback:
                ctx.run.error = _naive_failed(fallback, response.error)
            return
        status = last_run.get("status")
        fresh = _fresh(last_run, sent_at)
        used_limit = payload.get("lp_solver_timeout")
        if response.error and not (fresh and budget.timed_out(last_run, used_limit, response.body)):
            ctx.run.outcome = "error"
            ctx.run.error = response.error
            if retried is not None:
                ctx.run.error = (
                    f"{retried[1]}; the retry with a {mpc.retry_mip_gap * 100:g} % MIP gap failed: {response.error}"
                )
            if fallback:
                ctx.run.error = _naive_failed(fallback, response.error)
            await self.on_short_model(ctx, response.body)
            return
        if not fresh:  # anything EMHASS reports about an older run says nothing about this request
            ctx.run.outcome = "error"
            ctx.run.error = (
                f"EMHASS answered, but its last run ({last_run.get('timestamp')}) is older than this request"
            )
            return
        if status == "error":
            ctx.run.outcome = "error"
            error = budget.explain_error(last_run, used_limit, response.body)
            if retried is not None:
                error = f"{retried[1]}; the retry with a {mpc.retry_mip_gap * 100:g} % MIP gap failed too: {error}"
            if fallback:
                error = _naive_failed(fallback, error)
            ctx.run.error = error
            return
        if status == "infeasible":
            ctx.run.outcome = "infeasible"
            ctx.run.summary = f"EMHASS found no feasible plan for {horizon}; the previous plan stays in place"
            return
        await emhass.watch_plan(ctx, driver="app", run_id=ctx.run.id)
        # the plan watch job may have stored this plan first (as someone else's): claim it, then make sure it exists
        stored = await emhass.claim_plan(str(last_run.get("timestamp")), ctx.run.id)
        if not stored:
            ctx.run.outcome = "error"
            ctx.run.error = "EMHASS made a plan, but reading it back from /api/v1/plan failed"
            return
        self.last_live_run_id = ctx.run.id
        self.last_success_at = self.c.clock.now()
        if payload.get("entity_save"):
            await self._kv_put(
                SAVED_PLAN_KEY,
                {"at": iso(self.last_success_at), "run_id": ctx.run.id, "generated_at": last_run.get("timestamp")},
            )
        costfun = self.c.extras.get("costfun")
        if costfun is not None:
            await costfun.clear_leftover()  # EMHASS holds a live plan again
        ctx.run.outcome = "ok"
        ctx.run.error = None
        ctx.run.summary = f"Planned {horizon} in {response.duration_ms / 1000:.1f} s{warn_note}"
        if retried is not None:
            ctx.run.summary += (
                f" after a retry with a {mpc.retry_mip_gap * 100:g} % MIP gap (the first solve hit its {retried[0]} s "
                "limit)"
            )
        if refused:
            ctx.run.summary += f" with the naive load forecast (EMHASS refused the ML one: {refused})"
        elif missing:
            ctx.run.summary += f" with the naive load forecast (EMHASS has no usable ML load model: {missing})"
        ctx.run.summary += await self._anchor_note(result, ctx.run.id)
        ctx.run.summary += await self._costfun_note(result)
        self.c.bus.publish("plan.updated", {"run_id": ctx.run.id})
        outputs = self.c.extras.get("outputs")
        if outputs is not None:
            try:
                await outputs.refresh()
            except Exception as exc:  # MQTT trouble mustn't turn a good plan into a failed run
                log.warning("Refreshing the MQTT entities failed: %s", exc)

    async def on_short_model(self, ctx: JobContext, body: str) -> bool:
        """When EMHASS refused the run because its (tuned) load model forecasts fewer slots than the horizon: learn
        how many, say so, and plan again at once with the horizon cut to that. True when that was the reason."""
        assert ctx.run is not None
        short = short_model(body)
        if short is None:
            return False
        steps, wanted = short
        await self.c.extras["ml"].learn_steps(steps, wanted)
        ctx.run.outcome = "error"
        ctx.run.error = (
            f"EMHASS's load model covers only {steps} of {wanted} slots (a tuned model forecasts as far as the lag "
            f"count it picked)"
        )
        if ctx.params.get("replan"):
            ctx.run.summary = "Failed again with the shorter horizon; run Fit under Health → ML load forecast"
            return True
        ctx.run.summary = f"{ctx.run.error}; planning again with {steps} slots"
        trigger = "manual" if ctx.trigger == "manual" else "event"
        self._replan = asyncio.create_task(self._replan_after(trigger), name="mpc:replan")
        return True

    async def _replan_after(self, trigger: str) -> None:
        job = self.c.scheduler.jobs["emhass.mpc"]
        async with job.lock:  # this run still holds the job; MPC runs don't queue a rerun, so wait for it to end
            pass
        self.c.scheduler.run_now("emhass.mpc", {"replan": True}, trigger=trigger)

    async def _anchor_note(self, result: BuildResult, run_id: int) -> str:
        """Did EMHASS start the plan at the slot the lists were built for? They're positional, so a plan that starts
        elsewhere has every price and forecast shifted (EMHASS's own advice for positional inputs since 0.18.6)."""
        plan = await self.c.extras["emhass"].plan_of_run(run_id)
        rows = (plan or {}).get("plan") or []
        first = parse_iso(str(rows[0].get("timestamp"))) if rows else None
        if first is None or first == result.anchor:
            return ""
        shift = int((first - result.anchor) / timedelta(minutes=15))
        tz = self.c.extras["prices"].tz
        note = (
            f"EMHASS started the plan at {first.astimezone(tz):%H:%M}, not at {result.anchor.astimezone(tz):%H:%M}: "
            f"every price and forecast is {abs(shift)} slot(s) {'late' if shift > 0 else 'early'} in it"
        )
        log.warning("%s", note)
        return f"; {note}"

    async def _costfun_note(self, result: BuildResult) -> str:
        """Did EMHASS use the cost function the payload asked for? Health warns while it doesn't."""
        requested = result.payload.get("costfun")
        costfun = self.c.extras.get("costfun")
        if not requested or costfun is None:
            return ""
        plans = await self.c.extras["emhass"].plans(1)
        used = costfun_of(plans[0]["plan"]) if plans else None
        if used is None or used == requested:
            costfun.ignored = None
            return ""
        costfun.ignored = (
            f"EMHASS {self.c.extras['emhass'].version or '?'} made the plan with {used} although "
            f"{requested} was requested"
        )
        return f"; EMHASS used {used}, not {requested}"

    def status(self) -> dict[str, Any]:
        shadow = self.last_shadow
        external = self.c.extras.get("external")
        return {
            "mode": self.mode,
            "auto": self.c.settings.current.emhass.mpc.auto,
            "driver": self.driver(),
            "legacy_driving": self.legacy_driving(),
            "held": external is not None and external.holding,
            "hold": external.status() if external is not None else None,
            "last_success_at": iso(self.last_success_at),
            "last_build": None
            if shadow is None
            else {
                "built_at": iso(shadow.built_at),
                "anchor": iso(shadow.anchor),
                "horizon": shadow.result.horizon,
                "run_id": shadow.run_id,
            },
        }


def _fresh(last_run: dict[str, Any] | None, sent_at: datetime) -> bool:
    """EMHASS's last-run record is about this request, not an older one."""
    stamp = parse_iso(str(last_run.get("timestamp"))) if last_run and last_run.get("timestamp") else None
    return stamp is not None and stamp >= sent_at.replace(microsecond=0)


def _fallback(refused: str | None, missing: str | None) -> str | None:
    """Why the run was planned again with the naive load forecast, in words, or None."""
    if refused:
        return f"EMHASS refused its ML load forecast ({refused})"
    if missing:
        return f"EMHASS has no usable ML load model ({missing})"
    return None


def _naive_failed(fallback: str, error: str) -> str:
    return f"{fallback}; the retry with the naive one failed: {error}"
