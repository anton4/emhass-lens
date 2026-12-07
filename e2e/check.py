"""End-to-end checks of EMHASS Lens against a real Home Assistant, Mosquitto and EMHASS (see up.sh).

Starts EMHASS Lens (port 18101, fresh data), then walks the whole chain and prints PASS/FAIL per step.
Exit code 0 when everything passed.
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import websockets

HERE = Path(__file__).resolve().parent
RUNTIME = HERE / ".runtime"
LENS = "http://localhost:18101"
HA = "http://localhost:18123"
EMHASS = "http://localhost:15000"
EMHASS_TOKEN = "e2e-emhass-api-token-0123456789abcdef"  # the emhass_api_token up.sh gives EMHASS (0.18.10+)
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: Any = "") -> bool:
    results.append((name, ok, str(detail)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""), flush=True)
    return ok


def wait_for(fn: Callable[[], Any], timeout: float = 60, every: float = 1) -> Any:
    end = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:
            last = exc
        time.sleep(every)
    return last


def run_job(http: httpx.Client, job: str, timeout: float = 90) -> dict[str, Any]:
    run_id = None
    for _ in range(20):
        run_id = http.post(f"/api/jobs/{job}/run").json().get("run_id")
        if run_id:
            break
        time.sleep(1)
    return wait_for(lambda: (r := http.get(f"/api/runs/{run_id}").json())["outcome"] != "running" and r, timeout)


def patch(http: httpx.Client, changes: dict[str, Any], comment: str) -> dict[str, Any]:
    rev = http.get("/api/settings").json()["revision"]
    return http.patch("/api/settings", json={"base_revision": rev, "changes": changes, "comment": comment}).json()


async def ha_ws(token: str, commands: list[dict[str, Any]]) -> list[Any]:
    async with websockets.connect("ws://localhost:18123/api/websocket") as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        await ws.recv()
        out = []
        for i, cmd in enumerate(commands, 1):
            await ws.send(json.dumps({"id": i, **cmd}))
            out.append(json.loads(await ws.recv()).get("result"))
        return out


async def publish_and_catch_event(token: str, http: httpx.Client) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    async with websockets.connect("ws://localhost:18123/api/websocket") as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        await ws.recv()
        await ws.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "emhass_lens_plan_published"}))
        await ws.recv()
        run = await asyncio.to_thread(run_job, http, "emhass.publish")
        try:
            async with asyncio.timeout(15):
                while True:
                    msg = json.loads(await ws.recv())
                    if msg.get("type") == "event":
                        return msg["event"]["data"], run
        except TimeoutError:
            return None, run


def lens_notes(token: str) -> list[dict[str, Any]]:
    """EMHASS Lens's own persistent notifications in Home Assistant (HA raises its own too, e.g. failing updates)."""
    notes = asyncio.run(ha_ws(token, [{"type": "persistent_notification/get"}]))[0] or []
    return [n for n in notes if n.get("notification_id") == "emhass_lens_problems"]


def main() -> int:
    token = json.loads((RUNTIME / "ha_token.json").read_text())["token"]
    legacy = (RUNTIME / "ha" / "custom_components" / "nordpool_ee_scraper").is_dir()
    data = RUNTIME / "lens-data"
    env = {
        **os.environ,
        "HA_URL": HA,
        "HA_TOKEN": token,
        "EMHASS_LENS_DATA_DIR": str(data),
        "EMHASS_LENS_PORT": "18101",
        "TZ": "Europe/Tallinn",
    }
    log = open(RUNTIME / "lens.log", "w")  # noqa: SIM115
    proc = subprocess.Popen([sys.executable, "-m", "emhass_lens"], env=env, stdout=log, stderr=subprocess.STDOUT)
    ha_headers = {"Authorization": f"Bearer {token}"}
    try:
        with httpx.Client(base_url=LENS, timeout=30) as http, httpx.Client(base_url=HA, headers=ha_headers) as ha:
            wait_for(lambda: http.get("/api/health/live").status_code == 200, 30)
            status = wait_for(
                lambda: (s := http.get("/api/status").json())["components"]["home_assistant"]["status"] == "ok" and s,
                30,
            )
            check(
                "connects to Home Assistant over the WebSocket",
                bool(status),
                status and status["components"]["home_assistant"]["detail"],
            )

            inputs = http.get("/api/inputs").json()["snapshot"]
            check(
                "reads the battery SOC with provenance",
                inputs["soc_init"]["value"] == 0.62,
                inputs["soc_init"]["explain"],
            )

            prices = run_job(http, "nordpool.poll")
            slots = http.get("/api/prices", params={"days_back": 0}).json()["slots"]
            check(
                "fetches Nord Pool prices",
                prices["outcome"] in ("ok", "noop") and len(slots) >= 92,
                f"{prices['summary']}; {len(slots)} slots",
            )

            if legacy:
                wait_for(lambda: ha.get("/api/states/sensor.nordpool_ee_prices_import_cost").status_code == 200, 60)

                def legacy_has_pv() -> bool:  # the integration refreshes once a minute; wait for the seeded PV
                    state = ha.get("/api/states/sensor.nordpool_ee_prices_solcast_forecast_15min").json()
                    return any(v > 0 for v in (state.get("attributes") or {}).get("values", []))

                wait_for(legacy_has_pv, 90, every=3)
                parity = run_job(http, "parity.check")
                check("matches the HACS integration (parity)", parity["outcome"] == "ok", parity["summary"])

            patch(http, {"emhass": {"base_url": EMHASS, "mode": "dry_run"}}, "e2e: EMHASS")
            run_job(http, "emhass.health")
            tokenless = run_job(http, "emhass.config_check")
            emhass = http.get("/api/emhass").json()
            version = tuple(int(p) for p in re.findall(r"\d+", str(emhass["version"]))[:3])
            if version >= (0, 18, 10):
                token_check = next((c for c in emhass["checks"] if c["key"] == "api_token"), None)
                check(
                    "names the missing EMHASS API token (0.18.10+)",
                    token_check is not None and token_check["status"] == "error",
                    tokenless["summary"],
                )
            patch(http, {"emhass": {"api_token": EMHASS_TOKEN}}, "e2e: EMHASS API token")
            check_run = run_job(http, "emhass.config_check")
            emhass = http.get("/api/emhass").json()
            bad = [c["title"] for c in emhass["checks"] if c["status"] == "error"]
            check(
                "reads EMHASS's configuration and checks it",
                emhass["reachable"] and not bad,
                f"EMHASS {emhass['version']}; {check_run['summary']}",
            )

            dry = run_job(http, "emhass.mpc")
            check("builds and validates the MPC payload (dry run)", dry["outcome"] == "dry_run", dry["summary"])

            patch(
                http,
                {
                    "emhass": {
                        "mode": "live",
                        "mpc": {"auto": False},
                        "extra_runtime_params": {"load_power_forecast": [1500] * 800},
                    }
                },
                "e2e: live",
            )
            live = run_job(http, "emhass.mpc")
            explain = http.get(f"/api/runs/{live['id']}/artifacts/explain").json()
            plan = http.get("/api/plan").json()
            first = plan["current"]["rows"][0]["timestamp"] if plan.get("current") else None
            anchored = first is not None and first.replace("Z", "+00:00")[:19] == explain["anchor"][:19]
            check(
                "runs EMHASS live and reads back a plan aligned to the anchor slot",
                live["outcome"] == "ok" and anchored,
                f"{live['summary']}; first row {first}, anchor {explain['anchor']}",
            )
            request = http.get(f"/api/runs/{live['id']}/artifacts/request").json()
            pv_sent = request.get("pv_power_forecast")
            check(
                "sends the chosen PV forecast and no P10 estimate",
                isinstance(pv_sent, list)
                and len(pv_sent) == request["prediction_horizon"]
                and "pv_power_forecast_p10" not in request,
                f"{len(pv_sent) if isinstance(pv_sent, list) else 'no'} PV values "
                f"for {request['prediction_horizon']} slots",
            )

            def exported_w(rows: list[dict[str, Any]]) -> float:
                values = [float(r.get("P_grid_neg", min(0.0, float(r.get("P_grid") or 0)))) for r in rows]
                return max(0.0, -min(values, default=0.0))

            exported_before = exported_w(plan["current"]["rows"]) if plan.get("current") else 0.0
            patch(http, {"emhass": {"mpc": {"no_export_at_or_below": 1.0}}}, "e2e: no export at all")
            # EMHASS stamps a plan to the second and EMHASS Lens stores one plan per stamp: two runs finishing within
            # the same second keep the first plan
            time.sleep(1.1)
            blocked = run_job(http, "emhass.mpc")
            sent = http.get(f"/api/runs/{blocked['id']}/artifacts/request").json().get("maximum_power_to_grid")
            no_export = http.get("/api/plan").json()
            rows = no_export["current"]["rows"] if no_export.get("current") else []
            check(
                "plans no export where the price is at or below 'No export at or below' (per-slot limit, curtailment)",
                blocked["outcome"] == "ok"
                and isinstance(sent, list)
                and set(sent) == {0}
                and len(sent) == len(rows)
                and exported_w(rows) < 1,
                f"{blocked['summary']}; limit sent for {len(sent) if isinstance(sent, list) else 0} slots; "
                f"largest export {exported_w(rows):.0f} W (before: {exported_before:.0f} W)",
            )
            patch(http, {"emhass": {"mpc": {"no_export_at_or_below": None}}}, "e2e: export allowed again")
            live = run_job(http, "emhass.mpc")

            event, pub = asyncio.run(publish_and_catch_event(token, http))
            batt = ha.get("/api/states/sensor.p_batt_forecast").json().get("state")
            same = event is not None and abs(float(batt) - float(event["current"].get("p_batt_w", 0))) < 0.01
            check(
                "publishes the plan and fires the event with the sensor values",
                pub["outcome"] == "ok" and same,
                f"{pub['summary']}; sensor.p_batt_forecast={batt}",
            )

            # a solve that stops at its limit: EMHASS ≥ 0.18.7 keeps the feasible plan it found by then ("Optimal
            # (Incumbent)"); older versions fail the run and replace EMHASS's latest result (run 2405)
            version = tuple(int(p) for p in re.findall(r"\d+", str(emhass["version"]))[:3])
            load = {"load_power_forecast": [1500] * 800}
            patch(http, {"emhass": {"extra_runtime_params": {**load, "lp_solver_timeout": 0.001}}}, "e2e: time limit")
            limited = run_job(http, "emhass.mpc")
            if (0, 18, 7) <= version < (0, 19, 0):
                check(
                    "keeps the plan EMHASS found before its time limit (a feasible incumbent)",
                    limited["outcome"] == "ok",
                    limited["summary"] or limited["error"],
                )
            elif version >= (0, 19, 0):
                # 0.19 no longer warm-starts HiGHS from the cached plan (#1364), so 1 ms finds no incumbent any more
                check(
                    "names the time limit when EMHASS finds no plan within it",
                    limited["outcome"] == "error" and "time limit" in (limited["error"] or ""),
                    limited["summary"] or limited["error"],
                )
            if version >= (0, 18, 7):
                # fail a live run another way: a load list shorter than the horizon is refused before solving
                short = {"load_power_forecast": [1500] * 4, "lp_solver_timeout": 180}
                patch(http, {"emhass": {"extra_runtime_params": short}}, "e2e: short load list")
                failed = run_job(http, "emhass.mpc")
                failed_ok = failed["outcome"] == "error"
            else:
                failed = limited
                failed_ok = failed["outcome"] == "error" and "time limit" in (failed["error"] or "")
            # a plain publish-data would post the failed run (run 2406); the publish posts the entities EMHASS saved
            # for the last good live plan instead
            event, pub = asyncio.run(publish_and_catch_event(token, http))
            sent = http.get(f"/api/runs/{pub['id']}/artifacts/response").json()
            batt = ha.get("/api/states/sensor.p_batt_forecast").json().get("state")
            same = event is not None and abs(float(batt) - float(event["current"].get("p_batt_w", 0))) < 0.01
            saved = subprocess.run(
                ["docker", "exec", "el-emhass", "ls", "/data/entities"], capture_output=True, text=True
            ).stdout.split()
            check(
                "after a failed live run, publishes the last good plan from EMHASS's saved entities",
                failed_ok
                and pub["outcome"] == "ok"
                and sent.get("payload") == {"publish_prefix": "all"}
                and sent.get("http_status") == 200
                and event is not None
                and bool(event.get("republished_because"))
                and same
                and "sensor.p_batt_forecast.json" in saved,
                f"{failed['error']}; {pub['summary']}; {len(saved)} saved entity files",
            )
            # a patch merges into extra_runtime_params and can't drop a key: back to EMHASS's own default limit
            patch(http, {"emhass": {"extra_runtime_params": {**load, "lp_solver_timeout": 180}}}, "e2e: 180 s limit")
            live = run_job(http, "emhass.mpc")
            pub = run_job(http, "emhass.publish")
            sent = http.get(f"/api/runs/{pub['id']}/artifacts/response").json()
            check(
                "publishes normally again once a live run succeeds",
                live["outcome"] == "ok" and pub["outcome"] == "ok" and sent.get("payload") == {},
                pub["summary"],
            )

            # fractional operating hours (the EV's 3.35 h is 13.4 quarter-hours): EMHASS 0.18.10+ plans whole slots at
            # the nominal power plus one remainder slot; the energy is hours × nominal power either way
            def ev_hours(value: float) -> None:
                ha.post(
                    "/api/services/input_number/set_value",
                    json={"entity_id": "input_number.ev_operating_hours_helper", "value": value},
                )
                wait_for(lambda: ha.get("/api/states/sensor.ev_operating_hours").json().get("state") == str(value))

            ev_switches = ["input_boolean.ev_charging_enabled", "input_boolean.ev_force_continuous_charging"]
            ha.post("/api/services/input_boolean/turn_on", json={"entity_id": ev_switches})
            wait_for(lambda: ha.get(f"/api/states/{ev_switches[1]}").json().get("state") == "on")
            ev_hours(3.35)
            fractional = run_job(http, "emhass.mpc")
            request = http.get(f"/api/runs/{fractional['id']}/artifacts/request").json()
            rows = (http.get("/api/plan").json().get("current") or {}).get("rows") or []
            nominal = float((request.get("nominal_power_of_deferrable_loads") or [0])[0])
            ev_kwh = sum(float(r.get("P_deferrable0") or 0) for r in rows) * 0.25 / 1000
            partial = [
                float(r.get("P_deferrable0") or 0) for r in rows if 1 < float(r.get("P_deferrable0") or 0) < nominal - 1
            ]
            check(
                "plans fractional EV hours as their energy (3.35 h, one continuous block)",
                fractional["outcome"] == "ok"
                and request.get("operating_hours_of_each_deferrable_load", [None])[0] == 3.35
                and abs(ev_kwh - 3.35 * nominal / 1000) < 0.05,
                f"{fractional['summary']}; {ev_kwh:.2f} kWh at {nominal:.0f} W, partial slots {partial}",
            )
            ev_hours(3.0)
            ha.post("/api/services/input_boolean/turn_off", json={"entity_id": ev_switches})
            wait_for(lambda: ha.get(f"/api/states/{ev_switches[1]}").json().get("state") == "off")

            compared = run_job(http, "emhass.costfun_compare", timeout=300)
            costfun = http.get("/api/plan/costfun").json()
            columns = sorted(
                (r["totals"] or {}).get("emhass_objective_column") or f"none ({r['problem']})"
                for r in costfun["results"]
            )
            after = http.get("/api/plan").json()
            live_plan_ok = after.get("current") is not None and after["current"]["run_id"] == compared["id"]
            check(
                "compares the three cost functions and leaves EMHASS with the plan of the one in use",
                compared["outcome"] == "ok"
                and columns == ["cost_fun_cost", "cost_fun_profit", "cost_fun_selfcons"]
                and live_plan_ok,
                f"{compared['summary']}; columns {columns}",
            )

            patch(http, {"measurements": {"pv": {"entity": ""}, "backfill_days": 1}}, "e2e: measurements")
            filled = run_job(http, "measure.backfill")
            history = http.get("/api/plan/history", params={"hours": 6}).json()
            configured = sorted(q["quantity"] for q in history["measurements"]["configured"])
            check(
                "reads measured history from the recorder for the Plan page",
                filled["outcome"] in ("ok", "noop")
                and len(history["slots"]) == 24
                and configured == ["load", "soc"]
                and history["measurements"]["last_error"] is None,
                f"{filled['summary']}; {configured}",
            )

            if legacy:
                switch = "switch.nordpool_ee_prices_emhass_auto_mpc"
                ha.post("/api/services/switch/turn_on", json={"entity_id": switch})
                wait_for(lambda: http.get("/api/status").json()["driver"] in ("legacy", "both"), 15)
                rev = http.get("/api/settings").json()["revision"]
                took = http.post("/api/driver/take-over", json={"base_revision": rev}).json()
                check(
                    "takes over from the HACS integration (its Auto MPC switch turns off)",
                    bool(took.get("ok")) and ha.get(f"/api/states/{switch}").json()["state"] == "off",
                    took,
                )
                back = http.post("/api/driver/hand-back", json={}).json()
                check(
                    "hands back to the HACS integration",
                    bool(back.get("ok")) and ha.get(f"/api/states/{switch}").json()["state"] == "on",
                    back,
                )
                ha.post("/api/services/switch/turn_off", json={"entity_id": switch})
                patch(http, {"emhass": {"mode": "live"}}, "e2e: live again")

            for entity, value in {
                "select.sofar_charger_use_mode": "Passive Mode",
                "input_boolean.emhass_automation": "on",
                "input_select.emhass_passive_state": "Self-use battery or PV",
                "number.sofar_passive_mode_grid_power": "0",
                "number.sofar_passive_mode_battery_power_max": "20000",
                "number.sofar_passive_mode_battery_power_min": "-20000",
                "number.sofar_feedin_max_power": "15500",
            }.items():
                ha.post(f"/api/states/{entity}", json={"state": value})
            patch(http, {"inverter": {"mode": "dry_run"}}, "e2e: inverter dry run")
            time.sleep(1)
            decided = run_job(http, "inverter.decide")
            check(
                "decides the inverter settings in dry run from EMHASS's published sensors",
                decided["outcome"] == "dry_run",
                decided["summary"],
            )
            patch(http, {"inverter": {"mode": "off"}}, "e2e: inverter off")

            for entity, value in {
                "input_select.ev_charge_mode": "EMHASS",
                "sensor.abb_terra_ac_charger_charging_state_raw": "1",
                "number.abb_terra_ac_charger_charging_current_limit": "0",
                "sensor.model_3_usable_battery_level": "50",
                "input_number.ev_target_soc": "80",
                "input_number.ev_max_solar_current": "16",
                "sensor.sofar_pv_power_total_watt": "0",
                "sensor.potential_pv_power_advanced": "0",
                "sensor.sofar_active_power_load_sys_watt": "500",
            }.items():
                ha.post(f"/api/states/{entity}", json={"state": value})
            patch(http, {"charger": {"mode": "dry_run"}}, "e2e: charger dry run")
            time.sleep(1)
            charged = run_job(http, "charger.decide")
            artifact = http.get(f"/api/runs/{charged.get('id')}/artifacts/charger_decision")
            check(
                "decides for the EV charger in dry run from the plan's EV power",
                charged["outcome"] in ("dry_run", "noop") and artifact.status_code == 200,
                charged["summary"],
            )
            patch(http, {"charger": {"mode": "off"}}, "e2e: charger off")

            for entity, value in {
                "sensor.qw_source": "kratt",
                "sensor.qw_mode": "none",
                "sensor.qw_powerlimit": "0",
                "sensor.sofar_battery_capacity_1": "55",
                "sensor.sofar_pv_power_total_watt": "0",
                "input_boolean.qilowatt_automation": "on",
                "input_select.qilowatt_session_state": "none",
            }.items():
                ha.post(f"/api/states/{entity}", json={"state": value})
            grid_meter = "sensor.e2e_grid_power"  # + import, − export, like EMHASS's P_grid
            ha.post(f"/api/states/{grid_meter}", json={"state": "300"})
            shadow = {"market": {"mode": "shadow"}, "measurements": {"grid": {"entity": grid_meter}}}
            patch(http, shadow, "e2e: market shadow")
            time.sleep(1)
            market_runs = http.get("/api/runs", params={"job": "market.reconcile"}).json()
            market_before = max((r["id"] for r in market_runs), default=0)
            sell_since = time.time()
            # REST state posts emit state_changed, so the WebSocket listener and the settle time run for real
            ha.post("/api/states/sensor.qw_powerlimit", json={"state": "5000"})
            ha.post("/api/states/sensor.qw_mode", json={"state": "mfrrup"})
            ha.post(f"/api/states/{grid_meter}", json={"state": "-4900"})

            def sell_decision() -> dict[str, Any] | None:
                runs = http.get("/api/runs", params={"job": "market.reconcile"}).json()
                return next(
                    (
                        r
                        for r in runs
                        if r["id"] > market_before and r["trigger"] == "event" and "sell 5000W" in (r["summary"] or "")
                    ),
                    None,
                )

            decided = wait_for(sell_decision, 30)
            check(
                "decides a market session in shadow mode after a Qilowatt command change",
                isinstance(decided, dict) and decided["outcome"] == "dry_run",
                decided["summary"] if isinstance(decided, dict) else decided,
            )
            check(
                "shadow mode never writes to the inverter",
                ha.get("/api/states/number.sofar_passive_mode_grid_power").json()["state"] == "0",
            )
            time.sleep(max(0.0, sell_since + 8 - time.time()))  # a command shorter than 5 s isn't measured
            ha.post("/api/states/sensor.qw_mode", json={"state": "none"})
            ha.post(f"/api/states/{grid_meter}", json={"state": "200"})
            since = datetime.fromtimestamp(sell_since - 600, UTC).isoformat()

            def delivered() -> tuple[dict[str, Any], list[Any], dict[str, Any]] | None:
                spans = http.get("/api/market/commands", params={"since": since}).json()["spans"]
                done = [s for s in spans if not s["open"] and s["measured_w"] is not None]
                detail = http.get("/api/measurements/grid", params={"since": since}).json()
                values = [p["w"] for p in detail["points"]]
                # the hour still going is read again after 30 s, so the meter's last value can take that long
                return (done[-1], values, detail) if done and values[-1:] == [200] else None

            measured = wait_for(delivered, 45)
            span, values, detail = measured if isinstance(measured, tuple) else ({}, [], {})
            got = span.get("measured_w")
            check(
                "measures the grid power over a market command, finer than the quarter-hours",
                got is not None
                and -4900 <= got < -2000
                and detail.get("error") is None
                and detail.get("step_s") is None
                and values[-3:] == [300, -4900, 200],
                f"sell 5000 W delivered {got} W; the meter's last points {values[-5:]}",
            )
            patch(http, {"market": {"mode": "off"}, "measurements": {"grid": {"entity": ""}}}, "e2e: market off")

            cleaned = run_job(http, "maintenance.retention")
            storage = http.get("/api/storage").json()
            check(
                "cleans up storage and reports both databases",
                cleaned["outcome"] == "ok"
                and [d["name"] for d in storage["databases"]] == ["app.db", "runs.db"]
                and storage["last_cleanup"]["summary"] == cleaned["summary"]
                and storage["dbstat"] is True,
                cleaned["summary"],
            )

            pre = subprocess.run(
                [sys.executable, "-m", "emhass_lens.backup_pre"],
                env={**env, "EMHASS_LENS_VERSION": "e2e"},
                capture_output=True,
                text=True,
                cwd=HERE.parent / "backend",
            )
            marker_path = data / "backup-marker.json"
            marker = json.loads(marker_path.read_text()) if marker_path.exists() else {}
            check(
                "prepares app.db for a backup (checkpoint, integrity check, marker)",
                pre.returncode == 0 and marker.get("quick_check") == "ok" and marker.get("revision"),
                (pre.stdout + pre.stderr).strip(),
            )

            # a Supervisor-style backup tar of the App, then the restore drill on it
            drill_dir = RUNTIME / "drill"
            drill_dir.mkdir(exist_ok=True)
            inner = drill_dir / "local_emhass_lens.tar.gz"
            with tarfile.open(inner, "w:gz") as tar:
                tar.add(data / "app.db", arcname="data/app.db")
                tar.add(marker_path, arcname="data/backup-marker.json")
            (drill_dir / "backup.json").write_text(
                json.dumps(
                    {
                        "slug": "e2e0001",
                        "name": "e2e backup",
                        "date": "2026-10-10T10:00:00+00:00",
                        "type": "partial",
                        "protected": False,
                        "addons": [{"slug": "local_emhass_lens", "name": "EMHASS Lens", "version": "e2e", "size": 1}],
                    }
                )
            )
            backup_tar = drill_dir / "backup.tar"
            with tarfile.open(backup_tar, "w") as tar:
                tar.add(drill_dir / "backup.json", arcname="./backup.json")
                tar.add(inner, arcname="./local_emhass_lens.tar.gz")
            drill = subprocess.run(
                ["bash", str(HERE.parent / "scripts" / "restore-drill.sh"), str(backup_tar)],
                capture_output=True,
                text=True,
                env={**os.environ, "PATH": os.environ.get("PATH", "")},
                timeout=180,
            )
            check(
                "the restore drill brings the App up on a backup copy of app.db",
                drill.returncode == 0 and "drill ok" in drill.stdout and "settings: revision" in drill.stdout,
                (drill.stdout.strip().splitlines() or [drill.stderr.strip()[-300:]])[-2:],
            )

            patch(
                http, {"outputs": {"mqtt_enabled": True, "broker": {"host": "localhost", "port": 11883}}}, "e2e: MQTT"
            )
            entity = wait_for(
                lambda: (r := ha.get("/api/states/sensor.emhass_lens_import_price")).status_code == 200 and r.json(),
                20,
            )
            check(
                "creates the MQTT entities in Home Assistant",
                isinstance(entity, dict),
                entity.get("state") if isinstance(entity, dict) else entity,
            )
            ha.post("/api/services/switch/turn_on", json={"entity_id": "switch.emhass_lens_auto_mpc"})
            flipped = wait_for(lambda: http.get("/api/settings").json()["settings"]["emhass"]["mpc"]["auto"], 10)
            check("the Auto MPC switch in Home Assistant changes the App's settings", flipped is True)

            patch(
                http,
                {
                    "notifications": {"persistent": True},
                    "health": {"problem_grace_min": 0},
                    "inputs": {"soc_init": {"entity": "sensor.does_not_exist"}},
                },
                "e2e: break SOC",
            )
            run_job(http, "health.evaluate")
            notes = wait_for(lambda: lens_notes(token), 10)
            check(
                "raises a Home Assistant notification for an error",
                bool(notes),
                notes[0]["message"].splitlines()[0] if notes else notes,
            )
            patch(http, {"inputs": {"soc_init": {"entity": "sensor.ev6_battery_soc"}}}, "e2e: fix SOC")
            cleared = wait_for(lambda: not lens_notes(token), 10)
            check("dismisses the notification when the problem is gone", cleared is True)
    finally:
        proc.terminate()
        proc.wait(10)
        log.close()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed; EMHASS Lens log: {RUNTIME / 'lens.log'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
