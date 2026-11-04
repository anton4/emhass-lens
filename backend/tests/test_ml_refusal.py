"""EMHASS 0.18.8 refuses its ML load forecast from house load history it can't trust: the run is sent again with the
naive load forecast, Health says so, and the horizon cap learnt from older versions no longer applies."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from emhass_lens.clients.emhass import body_lines
from emhass_lens.core.clock import FakeClock
from emhass_lens.domain.mpc.ml_refusal import MAX_LEN, ml_refused
from tests.test_model_steps import EMHASS, START, live, problem_keys, sent
from tests.test_model_steps import world as world  # the fixture
from tests.test_phase1 import run_job
from tests.test_phase2 import live_client
from tests.world import ML_REFUSAL, World, ml_refused_log, short_model_log, timed_out_log

# --- the parser ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        f"ERROR - emhass.web_server - {ML_REFUSAL}",
        "2026-11-04 14:00:03,120 - web_server - ERROR - Not enough load history to fill the ML forecaster's last "
        "window: the model needs 288 samples at 0:15:00 but only 200 were retrieved.",
        "ERROR - emhass.web_server - ML prediction timestamps/count do not match the optimization grid: expected 236",
        "ERROR - emhass.web_server - sensor.house_power_without_deferrable stopped reporting: last reported "
        "2026-11-04 11:20:00+00:00, but a fresh load history needs a report since 2026-11-04 11:45:00+00:00. The "
        "load history is rejected.",
    ],
)
def test_each_refusal_is_recognised_without_its_log_prefix(line: str) -> None:
    reason = ml_refused(["INFO - emhass.web_server - Setting up needed data", line])
    assert reason is not None
    assert "ERROR" not in reason and not reason.startswith("emhass.") and "web_server" not in reason
    assert len(reason) <= MAX_LEN


def test_other_errors_are_not_a_refusal() -> None:
    for log in (timed_out_log(True), short_model_log(144, 233), ["ERROR - solver failed"], []):
        assert ml_refused([line for line in log if "ERROR" in line]) is None


def test_the_refusal_reads_emhass_s_json_log() -> None:
    lines = [line for line in body_lines(json.dumps(ml_refused_log())) if "ERROR" in line]
    assert ml_refused(lines) == ML_REFUSAL


# --- the live path ------------------------------------------------------------------------------------------------


def _artifact(client: TestClient, run_id: int, kind: str) -> dict:
    return client.get(f"/api/runs/{run_id}/artifacts/{kind}").json()


def test_a_refused_ml_forecast_is_planned_again_with_the_naive_one(tmp_path: Path, world: World) -> None:
    clock = FakeClock(START)
    world.emhass_version = "0.18.8"
    world.emhass_ml_refuses = True
    client = live(tmp_path, world, clock)
    try:
        run = run_job(client, "emhass.mpc")
        assert run["outcome"] == "ok", run
        methods = [p["load_forecast_method"] for p in sent(world)]
        assert methods == ["mlforecaster", "naive"]
        assert run["summary"].startswith("Planned ")
        assert f"with the naive load forecast (EMHASS refused the ML one: {ML_REFUSAL})" in run["summary"]
        assert _artifact(client, run["id"], "request_retry")["load_forecast_method"] == "naive"
        assert _artifact(client, run["id"], "response")["http_status"] == 400
        assert _artifact(client, run["id"], "response_retry")["http_status"] == 200
        assert "ml.history_refused" in problem_keys(client)

        world.emhass_ml_refuses = False  # the history is fine again: the next run uses the ML forecast, no retry
        before = len(sent(world))
        again = run_job(client, "emhass.mpc")
        assert again["outcome"] == "ok" and "naive" not in again["summary"]
        assert [p["load_forecast_method"] for p in sent(world)[before:]] == ["mlforecaster"]
        ml = client.app.state.container.extras["ml"]  # type: ignore[attr-defined]
        assert ml.refused_info(clock.now() + timedelta(hours=3)) is None  # the warning ages out
    finally:
        client.__exit__(None, None, None)


def test_a_failing_naive_retry_names_both(tmp_path: Path, world: World) -> None:
    clock = FakeClock(START)
    world.emhass_version = "0.18.8"
    world.emhass_ml_refuses = True
    world.action_status = "error"  # the naive run fails too
    client = live(tmp_path, world, clock)
    try:
        run = run_job(client, "emhass.mpc")
        assert run["outcome"] == "error"
        assert run["error"].startswith(f"EMHASS refused its ML load forecast ({ML_REFUSAL}); the retry with the naive")
        assert "solver failed" in run["error"]
        assert len(sent(world)) == 2  # one retry, not a loop
    finally:
        client.__exit__(None, None, None)


def test_other_failures_are_not_retried_with_naive(tmp_path: Path, world: World) -> None:
    clock = FakeClock(START)
    world.emhass_version = "0.18.8"
    world.action_status = "error"
    client = live(tmp_path, world, clock)
    try:
        run = run_job(client, "emhass.mpc")
        assert run["outcome"] == "error"
        assert [p["load_forecast_method"] for p in sent(world)] == ["mlforecaster"]
        assert "ml.history_refused" not in problem_keys(client)
    finally:
        client.__exit__(None, None, None)


def test_a_comparison_stops_at_a_refusal_and_the_live_run_plans_naive(tmp_path: Path, world: World) -> None:
    clock = FakeClock(START)
    world.emhass_version = "0.18.8"
    world.emhass_ml_refuses = True
    client = live_client(
        tmp_path,
        world,
        clock,
        emhass={"base_url": EMHASS, "mode": "live", "mpc": {"auto": True, "compare_costfuns": True}},
    )
    try:
        run = run_job(client, "emhass.mpc")
        assert run["outcome"] == "ok", run
        # one alternative was refused, so the other was skipped; then the live method, refused, then naive
        methods = [(p.get("costfun") is not None, p["load_forecast_method"]) for p in sent(world)]
        assert methods[0] == (True, "mlforecaster")
        assert methods[-1][1] == "naive"
        assert len(methods) == 3
    finally:
        client.__exit__(None, None, None)


def test_the_horizon_cap_learnt_from_an_older_emhass_is_ignored_from_0_18_8(tmp_path: Path, world: World) -> None:
    clock = FakeClock(START)
    client = live_client(tmp_path, world, clock)
    try:
        container = client.app.state.container  # type: ignore[attr-defined]
        ml = container.extras["ml"]
        client.portal.call(ml.learn_steps, 40, 150)  # type: ignore[union-attr]
        assert ml.model_steps(clock.now()) == 40  # EMHASS 0.18.3 in the World
        world.emhass_version = "0.18.8"
        run_job(client, "emhass.health")
        assert container.extras["emhass"].version_tuple == (0, 18, 8)
        assert ml.model_steps(clock.now()) is None
        assert ml.short_info(clock.now()) is None
        assert "ml.model_short" not in problem_keys(client)
    finally:
        client.__exit__(None, None, None)
