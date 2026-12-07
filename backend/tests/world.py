"""A fake outside world for tests: Nord Pool, eupowerprices.com, EMHASS, Supervisor and HA REST."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from tests.fixtures.loader import load_json, nordpool

TZ = ZoneInfo("Europe/Tallinn")
EMHASS_URL = "http://emhass.test:5000"
HA_URL = "http://ha.test"


def solcast_day(day_start_local: datetime, kw: float = 3.0) -> dict[str, Any]:
    return {
        "detailedForecast": [
            {
                "period_start": (day_start_local + timedelta(minutes=30 * i)).isoformat(),
                "pv_estimate": round(kw * max(0.0, 1 - abs(i - 26) / 12), 4),
                "pv_estimate10": 0.1,
                "pv_estimate90": kw,
            }
            for i in range(48)
        ]
    }


@dataclass
class World:
    nordpool_days: dict[str, Any] = field(
        default_factory=lambda: {
            "2026-10-08": nordpool("2026-10-08"),
            "2026-10-09": nordpool("2026-10-09"),
            "2026-10-10": nordpool("2026-10-10"),
        }
    )
    nordpool_calls: list[str] = field(default_factory=list)
    ee_forecast: dict[str, Any] | None = None
    ee_calls: int = 0
    ee_status: int = 200
    emhass_config: dict[str, Any] = field(
        default_factory=lambda: {
            **load_json("emhass", "emhass_get_config.json"),
            "time_zone": "Europe/Tallinn",
        }
    )
    emhass_version: str = "0.18.3"
    emhass_up: bool = True
    emhass_last_run: dict[str, Any] = field(default_factory=lambda: {"status": "no-run", "timestamp": None})
    emhass_plan: dict[str, Any] = field(default_factory=lambda: {"status": "no-run", "plan": None})
    emhass_actions: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    action_status: str = "ok"
    ha_states: dict[str, dict[str, Any]] = field(default_factory=dict)
    ha_services: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    ha_events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    failing_services: set[str] = field(default_factory=set)  # "domain/service" calls that answer 500
    # recorder history per entity: (changed at, state), the way /api/history/period answers it
    ha_history: dict[str, list[tuple[datetime, str]]] = field(default_factory=dict)
    history_calls: list[tuple[datetime, datetime, list[str]]] = field(default_factory=list)
    ha_history_status: int = 200  # 404 when the history integration isn't loaded
    clock_now: Any = None  # callable returning "now" for EMHASS timestamps
    supervisor_lists_addons: bool = False  # the default App role may not list Apps
    supervisor_lists_backups: bool = True  # hassio_role: backup
    supervisor_backups: list[dict[str, Any]] = field(default_factory=list)
    emhass_ignores_costfun: bool = False  # an EMHASS too old for the costfun runtime parameter
    github_version: str = "0.3.16"  # emhass_lens/config.yaml on main
    ghcr_tags: set[str] = field(default_factory=set)  # image tags in the registry
    ghcr_heads: list[str] = field(default_factory=list)  # manifest lookups made
    supervisor_self: dict[str, Any] = field(
        default_factory=lambda: {"slug": "local_emhass_lens", "state": "started"}
    )  # /addons/self/info (version, version_latest, update_available ...)
    emhass_model_steps: int | None = None  # a tuned load model: runs with a longer horizon fail (fit resets it)
    emhass_ml_refuses: bool = False  # 0.18.8+: the ML load forecast is refused (stale house load history)
    # 0.20+: no load model it can use, "missing" (none in /data) or "untrusted" (unsigned or another install's); a fit
    # makes one
    emhass_model_missing: str | None = None
    emhass_health_timeout: bool = False  # /healthz doesn't answer in time (EMHASS busy computing)
    emhass_fail_live: bool = False  # optimisations without a costfun parameter (the live one) end in an error
    # a slow solver: seconds a cost function needs at EMHASS's usual 1 % gap; a payload limit below that times out
    # (EMHASS records an error with no message after the limit and its relaxed retry), a 5 % gap always finishes
    emhass_solve_s: dict[str, float] = field(default_factory=dict)
    emhass_solver_stuck: bool = False  # even the looser gap times out
    emhass_timeout_http: int = 400  # how EMHASS answers a solve that stopped at its limit: 400 in 0.18.5, 200 before
    # what publish-data can post: whether EMHASS's latest result is a plan (a failed optimisation replaces it), and the
    # last good plan whose entities EMHASS saved (entity_save), which publish_prefix "all" posts
    emhass_result_ok: bool = True
    emhass_saved_entities: str | None = None
    emhass_token: str | None = None  # 0.18.10+: every route but /healthz needs "Authorization: Bearer <token>"
    emhass_busy: int = 0  # 0.18.9+: answer this many next actions with 429 (another optimisation is running)
    emhass_plan_shift: int = 0  # slots EMHASS's plan starts after the anchor EMHASS Lens assumed (clock disagreement)

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        host, path = url.host, url.path
        if host == "dataportal-api.nordpoolgroup.com":
            day = url.params.get("date")
            self.nordpool_calls.append(day)
            body = self.nordpool_days.get(day)
            return httpx.Response(200, json=body) if body else httpx.Response(204)
        if host == "api.eupowerprices.com":
            self.ee_calls += 1
            if self.ee_status != 200:
                return httpx.Response(self.ee_status, json={"detail": "nope"})
            return httpx.Response(200, json=self.ee_forecast or {"series": []})
        if host == "raw.githubusercontent.com":
            text = f'name: EMHASS Lens\nversion: "{self.github_version}"\nimage: ghcr.io/anton4/emhass-lens-{{arch}}\n'
            return httpx.Response(200, text=text)
        if host == "ghcr.io":
            if path == "/token":
                return httpx.Response(200, json={"token": "anonymous"})
            tag = path.rsplit("/", 1)[-1]
            self.ghcr_heads.append(path)
            return httpx.Response(200 if tag in self.ghcr_tags else 404)
        if host in ("emhass.test", "5b918bf2-emhass"):
            return self._emhass(request, path)
        if host == "supervisor":
            if path == "/addons":
                if not self.supervisor_lists_addons:
                    return httpx.Response(403, json={"result": "error", "message": "Access not allowed for this App"})
                return httpx.Response(200, json={"result": "ok", "data": {"addons": [{"slug": "5b918bf2_emhass"}]}})
            if path == "/addons/self/info":
                return httpx.Response(200, json={"result": "ok", "data": self.supervisor_self})
            if path == "/backups":
                if not self.supervisor_lists_backups:
                    return httpx.Response(403, json={"result": "error", "message": "Access not allowed for this App"})
                return httpx.Response(200, json={"result": "ok", "data": {"backups": self.supervisor_backups}})
            if path == "/addons/5b918bf2_emhass/info":
                return httpx.Response(
                    200,
                    json={
                        "result": "ok",
                        "data": {"slug": "5b918bf2_emhass", "state": "started", "network": {"5000/tcp": 5001}},
                    },
                )
            return httpx.Response(404, json={"result": "error", "message": "not found"})
        if host == "ha.test":
            return self._ha(request, path)
        return httpx.Response(599, text=f"unexpected request {request.method} {url}")

    def _emhass(self, request: httpx.Request, path: str) -> httpx.Response:
        if not self.emhass_up:
            raise httpx.ConnectError("connection refused", request=request)
        if path == "/healthz":
            if self.emhass_health_timeout:
                raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(
                200,
                json={"status": "ok", "boot_ts": "2026-10-09T00:00:00Z", "versions": {"emhass": self.emhass_version}},
            )
        if self.emhass_token is not None and request.headers.get("authorization") != f"Bearer {self.emhass_token}":
            return httpx.Response(401, headers={"WWW-Authenticate": "Bearer"}, json={"error": "unauthorized"})
        if path.startswith("/action/") and self.emhass_busy > 0:
            self.emhass_busy -= 1
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "an optimization is running"})
        if path == "/get-config":
            return httpx.Response(200, json=self.emhass_config)
        if path == "/api/v1/last-run":
            return httpx.Response(200, json=self.emhass_last_run)
        if path == "/api/v1/plan":
            return httpx.Response(200, json=self.emhass_plan)
        if path.startswith("/action/"):
            name = path.removeprefix("/action/")
            payload = json.loads(request.content or b"{}")
            self.emhass_actions.append((name, payload))
            if name == "forecast-model-fit":
                self.emhass_model_steps = None  # a fitted model forecasts num_lags slots again
                self.emhass_model_missing = None
            steps = self.emhass_model_steps
            if name == "naive-mpc-optim" and steps is not None and payload["prediction_horizon"] > steps:
                return httpx.Response(400, json=short_model_log(steps, payload["prediction_horizon"]))
            if (
                name == "naive-mpc-optim"
                and self.emhass_model_missing
                and payload.get("load_forecast_method") == "mlforecaster"
            ):
                now = self.clock_now() if self.clock_now else datetime.now(UTC)
                stamp = now.astimezone(UTC).isoformat()
                self.emhass_last_run = {"status": "error", "timestamp": stamp, "error_message": "load forecast failed"}
                self.emhass_result_ok = False
                return httpx.Response(400, json=model_missing_log(self.emhass_model_missing))
            if name == "naive-mpc-optim" and self.emhass_ml_refuses and payload.get("load_forecast_method") != "naive":
                now = self.clock_now() if self.clock_now else datetime.now(UTC)
                stamp = now.astimezone(UTC).isoformat()
                self.emhass_last_run = {"status": "error", "timestamp": stamp, "error_message": "load forecast failed"}
                self.emhass_result_ok = False
                return httpx.Response(400, json=ml_refused_log())
            if name == "naive-mpc-optim":
                now = self.clock_now() if self.clock_now else datetime.now(UTC)
                stamp = now.astimezone(UTC).isoformat()
                method = payload.get("costfun") or self.emhass_config.get("costfun", "profit")
                limit = payload.get("lp_solver_timeout")
                loose = float(payload.get("lp_solver_mip_rel_gap") or 0.01) >= 0.05 and not self.emhass_solver_stuck
                if limit and self.emhass_solve_s.get(method, 0) > limit and not loose:
                    self.emhass_last_run = {
                        "status": "error",
                        "timestamp": stamp,
                        "action": "naive-mpc-optim",
                        "stage_times": {"optim_solve.solve": 2 * limit},
                        "error_message": None,
                    }
                    self.emhass_result_ok = False
                    if self.emhass_timeout_http == 200:
                        return httpx.Response(200, text="EMHASS >> Action naive-mpc-optim executed... \n")
                    return httpx.Response(
                        self.emhass_timeout_http, json=timed_out_log(bool(payload.get("entity_save")))
                    )
                if self.emhass_fail_live and not payload.get("costfun"):
                    # EMHASS records the failed run in last-run; /api/v1/plan keeps the last good plan
                    self.emhass_last_run = {"status": "error", "timestamp": stamp, "error_message": "solver timed out"}
                    self.emhass_result_ok = False
                    return httpx.Response(400, json=["ERROR - emhass.web_server - solver timed out"])
                if self.action_status == "error":
                    self.emhass_last_run = {"status": "error", "timestamp": stamp, "error_message": "solver failed"}
                    self.emhass_result_ok = False
                    return httpx.Response(400, text="ERROR - solver failed\n")
                self.emhass_last_run = {"status": self.action_status, "timestamp": stamp}
                self.emhass_result_ok = self.action_status == "ok"
                if self.action_status == "ok":
                    configured = self.emhass_config.get("costfun", "profit")
                    costfun = configured if self.emhass_ignores_costfun else payload.get("costfun") or configured
                    self.emhass_plan = make_plan(now, payload, costfun=costfun, shift=self.emhass_plan_shift)
                    if payload.get("entity_save"):
                        self.emhass_saved_entities = self.emhass_plan["generated_at"]
            saved = payload.get("publish_prefix") == "all" and self.emhass_saved_entities
            if name == "publish-data" and not saved and not self.emhass_result_ok:
                return httpx.Response(400, json=[NOTHING_TO_PUBLISH])
            return httpx.Response(200, text=f"EMHASS >> Action {name} executed... \n")
        return httpx.Response(404)

    def _ha(self, request: httpx.Request, path: str) -> httpx.Response:
        if path.startswith("/api/history/period/"):
            return self._history(request, path)
        if path.startswith("/api/states/"):
            state = self.ha_states.get(path.removeprefix("/api/states/"))
            if state is None:
                return httpx.Response(404, json={"message": "Entity not found."})
            return httpx.Response(200, json=state)
        if path == "/api/states":
            return httpx.Response(200, json=list(self.ha_states.values()))
        if path.startswith("/api/services/"):
            body = json.loads(request.content or b"{}")
            self.ha_services.append((path.removeprefix("/api/services/"), body))
            domain_service = path.removeprefix("/api/services/")
            entity = body.get("entity_id")
            if domain_service in self.failing_services:
                return httpx.Response(500, text="service failed")
            if domain_service in ("number/set_value", "input_number/set_value") and entity:
                self.set_state(entity, float(body["value"]))
            if domain_service == "button/press" and entity:
                now = self.clock_now() if self.clock_now else datetime.now(UTC)
                self.set_state(entity, now.isoformat(), updated=now)  # a button's state is the time of its last press
            if domain_service == "input_select/select_option" and entity:
                self.set_state(entity, body["option"])
            toggles = ("switch/turn_off", "switch/turn_on", "input_boolean/turn_off", "input_boolean/turn_on")
            if domain_service in toggles:
                entity = body.get("entity_id")
                if entity in self.ha_states:
                    self.ha_states[entity]["state"] = "off" if domain_service.endswith("off") else "on"
            return httpx.Response(200, json=[])
        if path.startswith("/api/events/"):
            self.ha_events.append((path.removeprefix("/api/events/"), json.loads(request.content or b"{}")))
            return httpx.Response(200, json={"message": "Event fired."})
        return httpx.Response(404)

    def _history(self, request: httpx.Request, path: str) -> httpx.Response:
        """HA's minimal_response shape: per entity the state in force at the start (a full state), then
        the changes inside the window as {state, last_changed}; entities without any state are left out."""
        if self.ha_history_status != 200:
            return httpx.Response(self.ha_history_status, text=f"{self.ha_history_status}: Not Found")
        start = datetime.fromisoformat(path.removeprefix("/api/history/period/"))
        end = datetime.fromisoformat(request.url.params["end_time"])
        ids = [e for e in request.url.params.get("filter_entity_id", "").split(",") if e]
        self.history_calls.append((start, end, ids))
        out: list[list[dict[str, Any]]] = []
        for entity_id in ids:
            changes = sorted(self.ha_history.get(entity_id, []))
            before = [c for c in changes if c[0] <= start]
            inside = [c for c in changes if start < c[0] < end]
            items: list[dict[str, Any]] = []
            if before:
                at, state = before[-1]
                items.append({"entity_id": entity_id, "state": state, "last_changed": at.isoformat(), "attributes": {}})
            for at, state in inside:
                if items:
                    items.append({"state": state, "last_changed": at.isoformat()})
                else:
                    items.append(
                        {"entity_id": entity_id, "state": state, "last_changed": at.isoformat(), "attributes": {}}
                    )
            if items:
                out.append(items)
        return httpx.Response(200, json=out)

    def set_state(
        self, entity_id: str, state: Any, attributes: dict[str, Any] | None = None, updated: datetime | None = None
    ) -> dict[str, Any]:
        stamp = (updated or datetime(2026, 10, 9, 11, 0, tzinfo=UTC)).isoformat()
        value = {
            "entity_id": entity_id,
            "state": str(state),
            "attributes": attributes or {},
            "last_updated": stamp,
            "last_changed": stamp,
        }
        self.ha_states[entity_id] = value
        return value

    def standard_entities(self, day_start_local: datetime) -> None:
        self.set_state("sensor.ev6_battery_soc", 62, {"unit_of_measurement": "%"})
        self.set_state("input_number.emhass_target_soc", 80)
        self.set_state("input_boolean.ev_charging_enabled", "off")
        self.set_state("sensor.ev_operating_hours", 0)
        self.set_state("sensor.ev_charging_timesteps", 0)
        self.set_state("input_boolean.ev_force_continuous_charging", "off")
        self.set_state("select.solcast_pv_forecast_use_forecast_field", "estimate")
        for i, suffix in enumerate(("today", "tomorrow", "day_3", "day_4", "day_5", "day_6", "day_7")):
            self.set_state(
                f"sensor.solcast_pv_forecast_forecast_{suffix}", 10, solcast_day(day_start_local + timedelta(days=i))
            )

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


NOTHING_TO_PUBLISH = (
    "ERROR - emhass.web_server - Optimization result is incomplete (status: User_Limit); nothing to publish. Run a "
    "successful optimization before publishing."
)


def timed_out_log(entity_save: bool) -> list[str]:
    """EMHASS 0.18.5's answer (HTTP 400) when the solve and its relaxed retry stopped at the time limit (run 2405);
    with entity_save the saving publish adds its own complaint."""
    lines = [
        "INFO - emhass.web_server -  >> Performing naive-mpc-optim...",
        "WARNING - emhass.web_server - Optimization failed with status: 'user_limit'. Retrying with relaxed "
        "constraints (Continuous LP)...",
        "INFO - emhass.web_server - Solving relaxed problem (LP)...",
        "ERROR - emhass.web_server - Relaxed optimization also failed with status: user_limit",
        "WARNING - emhass.web_server - Cost function cannot be evaluated or Infeasible/Unbounded",
    ]
    return [*lines, NOTHING_TO_PUBLISH] if entity_save else lines


ML_REFUSAL = (
    "ML load history is missing, stale or irregular: sensor.house_power_without_deferrable was unavailable or "
    "unknown during 3 of the last 288 samples, which would be interpolated into the model's input. Refusing to "
    "forecast from invented observations."
)


def ml_refused_log() -> list[str]:
    """EMHASS 0.18.8's answer when it refuses its ML load forecast."""
    return [
        "INFO - emhass.web_server - Setting up needed data",
        "INFO - emhass.web_server - Retrieving weather forecast data using method = list",
        f"ERROR - emhass.web_server - {ML_REFUSAL}",
        "ERROR - emhass.web_server - Unable to get sensor power photovoltaics, or sensor power load no var loads. "
        "Check HA sensors and their daily data",
    ]


MODEL_NOT_FOUND = "The ML forecaster file was not found, please run a model fit method before this predict method"
MODEL_UNTRUSTED = (
    "load_forecast_mlf.pkl was not loaded: it is not signed by this EMHASS, and it is not in EMHASS's private folder. "
    "Run forecast-model-fit to fit it again"
)


def model_missing_log(kind: str) -> list[str]:
    """EMHASS 0.20.0's answer when it has no load model it can use: none in /data (a shared data_path before the
    update), or one it doesn't trust."""
    return [
        "INFO - emhass.web_server - Setting up needed data",
        "INFO - emhass.web_server - Retrieving data from hass for load forecast using method = mlforecaster",
        f"ERROR - emhass.web_server - {MODEL_NOT_FOUND if kind == 'missing' else MODEL_UNTRUSTED}",
        "ERROR - emhass.web_server - Unable to get sensor power photovoltaics, or sensor power load no var loads. "
        "Check HA sensors and their daily data",
    ]


def short_model_log(steps: int, wanted: int) -> list[str]:
    """EMHASS 0.18.5's answer when its tuned load model forecasts fewer slots than the run asks for (run 755)."""
    return [
        "INFO - emhass.web_server -  >> Setting input data dict",
        "INFO - emhass.web_server - Retrieving data from hass for load forecast using method = mlforecaster",
        f"DEBUG - emhass.web_server - Number of ML predict forcast data generated (lags_opt): {steps}",
        f"DEBUG - emhass.web_server - Number of forcast dates obtained (prediction_horizon): {wanted}",
        f"ERROR - emhass.web_server - Unable to obtain: {wanted} lags_opt values from sensor: power load no var "
        "loads, check optimization_time_step/freq and historic_days_to_retrieve/days_to_retrieve parameters",
        "DEBUG - emhass.web_server - Stage [load_forecast] completed in 1.896s",
    ]


COSTFUN_COLUMN = {"profit": "cost_fun_profit", "cost": "cost_fun_cost", "self-consumption": "cost_fun_selfcons"}


def make_plan(now: datetime, payload: dict[str, Any], costfun: str = "profit", shift: int = 0) -> dict[str, Any]:
    """A plan shaped like EMHASS's /api/v1/plan, anchored where EMHASS would anchor it ('nearest'), `shift` slots
    later. The cost function shapes the battery a little (cost never discharges into the grid) and names the
    cost_fun_* column."""
    ts = now.astimezone(UTC).timestamp()
    start = datetime.fromtimestamp(round(ts / 900) * 900, UTC) + timedelta(minutes=15 * shift)
    rows = []
    soc = payload.get("soc_init") or 0.5
    for i, cost in enumerate(payload.get("load_cost_forecast") or []):
        p_batt = -3000.0 if cost < 0.15 else 2000.0
        if costfun == "cost":
            p_batt = min(p_batt, 1500.0)  # never more than the house needs
        if costfun == "self-consumption":
            p_batt = -float(payload["pv_power_forecast"][i]) if payload["pv_power_forecast"][i] else p_batt
        soc = min(1.0, max(0.05, soc - p_batt / 74000 / 4))
        p_grid = 1500.0 - payload["pv_power_forecast"][i] - p_batt
        prod = payload["prod_price_forecast"][i]
        cost_profit = -0.001 * 0.25 * (cost * max(p_grid, 0.0) + prod * min(p_grid, 0.0))
        row = {
            "timestamp": (start + timedelta(minutes=15 * i)).isoformat().replace("+00:00", "Z"),
            "P_PV": float(payload["pv_power_forecast"][i]),
            "P_Load": 1500.0,
            "P_batt": p_batt,
            "P_grid": p_grid,
            "SOC_opt": round(soc, 4),
            "P_deferrable0": 0.0,
            "P_PV_curtailment": 0.0,
            "unit_load_cost": cost,
            "unit_prod_price": prod,
            "cost_profit": cost_profit,
        }
        row[COSTFUN_COLUMN[costfun]] = cost_profit if costfun != "cost" else -0.001 * 0.25 * cost * max(p_grid, 0.0)
        rows.append(row)
    return {"status": "ok", "generated_at": now.astimezone(UTC).isoformat(), "emhass_schema_version": "1", "plan": rows}
