"""EMHASS 0.18.9+: the API token (0.18.10+) and one optimisation at a time (429 with Retry-After)."""

from datetime import datetime
from pathlib import Path

import pytest

from emhass_lens.core.clock import FakeClock
from emhass_lens.domain.emhass_checks import run_checks
from emhass_lens.settings.model import Settings
from tests.test_emhass_checks import BASE, by_key
from tests.test_phase1 import run_job
from tests.test_phase2 import LEGACY_SWITCH, START, live_client
from tests.world import EMHASS_URL, TZ, World

TOKEN = "a-test-token-of-32-characters-xx"


@pytest.fixture
def world() -> World:
    w = World()
    w.standard_entities(datetime(2026, 10, 9, tzinfo=TZ))
    w.set_state(LEGACY_SWITCH, "off")
    w.emhass_version = "0.18.11"
    w.emhass_token = TOKEN
    return w


def live(token: str) -> dict:
    return {"base_url": EMHASS_URL, "mode": "live", "mpc": {"auto": True}, "api_token": token}


def test_a_missing_token_is_named_and_the_token_is_sent_once_set(tmp_path: Path, world: World) -> None:
    client = live_client(tmp_path, world, FakeClock(START), emhass=live(""))
    try:
        checks = {c["key"]: c for c in client.get("/api/emhass").json()["checks"]}
        assert checks["api_token"]["status"] == "error"
        assert "Settings → EMHASS → API token" in checks["api_token"]["explanation"]
        run_job(client, "health.evaluate")
        problems = {p["key"] for p in client.get("/api/problems").json()["active"]}
        assert "emhass.check.api_token" in problems

        rev = client.get("/api/settings").json()["revision"]
        saved = client.patch("/api/settings", json={"base_revision": rev, "changes": {"emhass": {"api_token": TOKEN}}})
        assert saved.status_code == 200, saved.text
        assert TOKEN not in saved.text  # a secret: masked in API responses
        run_job(client, "emhass.config_check")
        checks = {c["key"]: c for c in client.get("/api/emhass").json()["checks"]}
        assert checks["api_token"]["status"] == "ok"
        run = run_job(client, "emhass.mpc")
        assert run["outcome"] == "ok", run
    finally:
        client.__exit__(None, None, None)


def test_a_wrong_token_is_reported_as_rejected(tmp_path: Path, world: World) -> None:
    client = live_client(tmp_path, world, FakeClock(START), emhass=live("not-the-right-token"))
    try:
        checks = {c["key"]: c for c in client.get("/api/emhass").json()["checks"]}
        assert checks["api_token"]["status"] == "error"
        assert "rejected" in checks["api_token"]["explanation"]
    finally:
        client.__exit__(None, None, None)


def test_a_busy_emhass_is_asked_again_after_retry_after(tmp_path: Path, world: World) -> None:
    client = live_client(tmp_path, world, FakeClock(START), emhass=live(TOKEN))
    try:
        world.emhass_busy = 1
        run = run_job(client, "emhass.mpc")
        assert run["outcome"] == "ok", run
        assert world.emhass_busy == 0
        assert [a[0] for a in world.emhass_actions].count("naive-mpc-optim") == 1
    finally:
        client.__exit__(None, None, None)


def test_version_advice_around_the_api_token() -> None:
    settings = Settings()
    before = by_key(run_checks(BASE, "0.18.9", settings, None))
    assert before["version"].status == "ok" and "0.18.11" in before["version"].explanation
    assert "api_token" not in before  # 0.18.9 needs no token
    broken_addon = by_key(run_checks(BASE, "0.18.10", settings, None))["version"]
    assert broken_addon.status == "info" and "0.18.11" in broken_addon.expected
    assert by_key(run_checks(BASE, "0.18.11", settings, None))["api_token"].status == "error"
    with_token = Settings.model_validate({"emhass": {"api_token": TOKEN}})
    assert by_key(run_checks(BASE, "0.18.11", with_token, None))["api_token"].status == "ok"
    refused = by_key(run_checks(None, "0.18.11", with_token, None, auth_error="rejected"))
    assert refused["api_token"].status == "error"
