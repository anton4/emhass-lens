from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from emhass_lens.core.slots import slot_floor
from emhass_lens.domain import nordpool
from emhass_lens.domain.mpc.anchor import anchor_slot, hazard_wait, parse_version
from emhass_lens.domain.mpc.inputs import DeferrableReading, MpcInputs, Reading, read_bool, read_match, read_number
from emhass_lens.domain.mpc.payload import build
from emhass_lens.domain.mpc.validate import validate
from emhass_lens.domain.pv_solcast import parse as parse_pv
from emhass_lens.domain.tariffs.engine import price_slot
from emhass_lens.settings.model import Settings
from tests.fixtures.loader import nordpool as np_fixture
from tests.legacy import legacy_math

TZ = ZoneInfo("Europe/Tallinn")


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    ("submit", "rule", "expected"),
    [
        (utc(2026, 10, 9, 11, 13, 0), "nearest", utc(2026, 10, 9, 11, 15)),
        (utc(2026, 10, 9, 11, 3, 0), "nearest", utc(2026, 10, 9, 11, 0)),
        (utc(2026, 10, 9, 11, 13, 0), "first", utc(2026, 10, 9, 11, 0)),
        (utc(2026, 10, 9, 11, 13, 0), "last", utc(2026, 10, 9, 11, 15)),
        (utc(2026, 10, 9, 11, 15, 0), "last", utc(2026, 10, 9, 11, 15)),
        (utc(2026, 10, 9, 11, 7, 30), "nearest", utc(2026, 10, 9, 11, 0)),  # tie, 11:00 is an even quarter
        (utc(2026, 10, 9, 11, 22, 30), "nearest", utc(2026, 10, 9, 11, 30)),  # tie, 11:30 is even
    ],
)
def test_anchor_slot(submit: datetime, rule: str, expected: datetime) -> None:
    assert anchor_slot(submit, rule) == expected


def test_hazard_wait_depends_on_version_and_rule() -> None:
    old, new = parse_version("0.17.9"), parse_version("v0.18.3")
    assert new == (0, 18, 3)
    at_13 = utc(2026, 10, 9, 11, 13, 0)
    assert hazard_wait(at_13, "nearest", new, 30) == 0
    near_flip = utc(2026, 10, 9, 11, 7, 20)  # 440 s into the slot, 10 s before nearest flips
    assert hazard_wait(near_flip, "nearest", new, 30) == 40
    near_start = utc(2026, 10, 9, 11, 14, 50)
    assert hazard_wait(near_start, "nearest", old, 30) == 40  # old EMHASS also floors
    assert hazard_wait(near_start, "nearest", new, 30) == 0


def prices() -> list:
    out = []
    for day in ("2026-10-09", "2026-10-10"):
        for e in nordpool.parse(np_fixture(day), date.fromisoformat(day), "EE").entries:
            out.append(price_slot(e.eur_mwh, e.start, e.end, Settings().prices.tariff, TZ, legacy_compat=True))
    return out


def pv_for(now_local: datetime):
    start = datetime(now_local.year, now_local.month, now_local.day, tzinfo=TZ)
    days = []
    for d in range(3):
        day_start = start + timedelta(days=d)
        days.append(
            {
                "detailedForecast": [
                    {
                        "period_start": (day_start + timedelta(minutes=30 * i)).isoformat(),
                        "pv_estimate": (i % 9) / 2,
                        "pv_estimate10": (i % 9) / 4,
                    }
                    for i in range(48)
                ]
            }
        )
    return days


def inputs_at(now: datetime, soc: str = "62", ev_on: bool = False, timesteps: str = "20") -> MpcInputs:
    attrs = pv_for(now.astimezone(TZ))
    pv = parse_pv({f"s{i}": {"attributes": a} for i, a in enumerate(attrs)}, "estimate")
    ev_state = {"state": "on" if ev_on else "off"}
    return MpcInputs(
        taken_at=now,
        prices=tuple(p for p in prices() if p.end > now),
        pv=pv,
        soc_init=read_number("soc_init", "sensor.ev6_battery_soc", {"state": soc}, now, 0.01),
        soc_final=read_number("soc_final", "input_number.emhass_target_soc", {"state": "80"}, now, 0.01, 0.8),
        deferrables=(
            DeferrableReading(
                name="EV",
                enabled=read_bool("enabled", "input_boolean.ev_charging_enabled", ev_state, now),
                nominal_power_w=11000,
                operating_hours=read_number("hours", "sensor.ev_operating_hours", {"state": "3"}, now),
                deadline_timesteps=read_number("deadline", "sensor.ev_charging_timesteps", {"state": timesteps}, now),
                single_constant=read_bool(
                    "single", "input_boolean.ev_force_continuous_charging", {"state": "off"}, now
                ),
            ),
        ),
        forecast_source="none",
        extend_days=1,
    )


@pytest.mark.parametrize("minute", [13, 3])
def test_payload_matches_legacy_at_run_times(minute: int) -> None:
    now = utc(2026, 10, 9, 11, minute, 0)
    settings = Settings()
    inputs = inputs_at(now)
    result = build(inputs, anchor_slot(now, "nearest"), slot_floor(now), settings)

    legacy_raw = []
    for day in ("2026-10-09", "2026-10-10"):
        legacy_raw += legacy_math.price_dict_from_response(np_fixture(day)).values()
    legacy_raw.sort(key=lambda p: p["start"])
    now_local = now.astimezone(TZ)
    from_now = legacy_math.prices_from_now(legacy_raw, legacy_math.LEGACY_DEFAULT_OPTS, now_local)
    pv = legacy_math.solcast_values(pv_for(now_local), "estimate", from_now["timestamps_left"], now_local)
    legacy = legacy_math.mpc_payload(from_now, pv, 0.62, 0.8, now_local, extend_days=0)

    assert result.payload["load_cost_forecast"] == legacy["load_cost_forecast"]
    assert result.payload["prod_price_forecast"] == legacy["prod_price_forecast"]
    assert result.payload["prediction_horizon"] == legacy["prediction_horizon"]
    assert result.payload["pv_power_forecast"] == legacy["pv_power_forecast"]
    for key in (
        "num_lags",
        "historic_days_to_retrieve",
        "delta_forecast_daily",
        "soc_init",
        "soc_final",
        "nominal_power_of_deferrable_loads",
        "set_deferrable_load_single_constant",
        "var_model",
        "load_forecast_method",
        "number_of_deferrable_loads",
    ):
        assert result.payload[key] == legacy[key], key
    assert result.explain[0]["start"] == anchor_slot(now, "nearest").isoformat()


def test_ev_deadline_is_counted_from_the_anchor_not_one_slot_late() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)  # anchor = next slot
    result = build(inputs_at(now, ev_on=True, timesteps="20"), anchor_slot(now, "nearest"), slot_floor(now), Settings())
    assert result.payload["end_timesteps_of_each_deferrable_load"] == [19]
    legacy = legacy_math.mpc_payload(
        {"import_prices": [0.1] * 50, "export_prices": [0.1] * 50, "timestamps_left": 50},
        [0] * 50,
        0.6,
        0.8,
        now.astimezone(TZ),
        0,
        {"enabled": True, "hours": 3, "timesteps": 20},
    )
    assert legacy["end_timesteps_of_each_deferrable_load"] == [20]  # the bug: not shifted with the lists
    assert result.payload["nominal_power_of_deferrable_loads"] == [11000]
    assert result.payload["operating_hours_of_each_deferrable_load"] == [3.0]


def test_unavailable_soc_refuses_instead_of_crashing() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = inputs_at(now, soc="unavailable")
    result = build(inputs, anchor_slot(now, "nearest"), slot_floor(now), Settings())
    issues = validate(result, inputs, Settings())
    codes = {i.code for i in issues if i.level == "error"}
    assert codes == {"soc_unavailable"}
    assert "entity is 'unavailable'" in next(i.message for i in issues if i.code == "soc_unavailable")


def test_short_horizon_and_out_of_range_soc_are_errors() -> None:
    now = utc(2026, 10, 10, 21, 40, 0)  # only ~5 slots of prices left
    inputs = inputs_at(now, soc="6200")
    result = build(inputs, anchor_slot(now, "nearest"), slot_floor(now), Settings())
    codes = {i.code for i in validate(result, inputs, Settings()) if i.level == "error"}
    assert codes == {"horizon_too_short", "soc_out_of_range"}


def test_reading_explains_itself() -> None:
    now = utc(2026, 10, 9, 11, 0)
    r = read_number("soc", "sensor.x", {"state": "62", "last_updated": "2026-10-09T10:59:26+00:00"}, now, 0.01)
    assert r.value == pytest.approx(0.62)
    assert r.explain() == "0.62 from sensor.x, state '62', × 0.01, 34 s old"
    fallback = read_number("soc", "sensor.x", None, now, 0.01, default=0.8)
    assert fallback.value == 0.8
    assert fallback.source == "default"
    assert isinstance(fallback, Reading)


def test_published_row_mirrors_emhass() -> None:
    from emhass_lens.domain.mpc.anchor import published_row

    rows = [utc(2026, 10, 9, 11, 15) + timedelta(minutes=15 * i) for i in range(4)]
    # a plan made at :13 starts at :15; publish at :13 shows the :15 row (nearest; 'first' falls back to it)
    for rule in ("nearest", "first", "last"):
        assert published_row(rows, utc(2026, 10, 9, 11, 13, 40), rule) == 0
    # past the plan's end 'last' falls back to the nearest row, the last one
    assert published_row(rows, utc(2026, 10, 9, 12, 20, 0), "last") == 3
    assert published_row([], utc(2026, 10, 9, 11, 13, 40), "first") is None
    # at the next slot start (+2 s) every rule shows that slot
    for rule in ("nearest", "first", "last"):
        assert published_row(rows, utc(2026, 10, 9, 11, 30, 2), rule) == 1
    # 8 minutes into a slot 'nearest' already shows the next one (why EMHASS Lens publishes at :00:02)
    assert published_row(rows, utc(2026, 10, 9, 11, 38, 0), "nearest") == 2
    # an exact tie (7.5 min can't happen with zeroed seconds, but 7:30 -> 7:00) stays deterministic
    assert published_row(rows, utc(2026, 10, 9, 11, 22, 30), "nearest") == 0


def test_only_the_chosen_pv_estimate_is_sent() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = inputs_at(now)
    anchor = anchor_slot(now, "nearest")
    p50 = build(inputs, anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    assert "pv_power_forecast_p10" not in p50.payload
    assert "pv_p10_w" not in p50.explain[0]
    assert not [i for i in validate(p50, inputs, Settings()) if i.level == "error"]

    states: dict[str, dict[str, Any] | None] = {
        f"s{i}": {"attributes": a} for i, a in enumerate(pv_for(now.astimezone(TZ)))
    }
    p10_inputs = replace(inputs, pv=parse_pv(states, "estimate10"))
    p10 = build(p10_inputs, anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    assert "pv_power_forecast_p10" not in p10.payload
    # the fixture's P10 is half of P50: choosing P10 as the estimate sends it as the forecast
    pairs = zip(p50.payload["pv_power_forecast"], p10.payload["pv_power_forecast"], strict=True)
    assert all(b == round(a / 2) for a, b in pairs)


def test_def_current_state_is_sent_only_when_a_running_entity_is_configured() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    anchor = anchor_slot(now, "nearest")
    plain = build(inputs_at(now, ev_on=True), anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    assert "def_current_state" not in plain.payload

    def with_running(state: str, ev_on: bool = True) -> MpcInputs:
        base = inputs_at(now, ev_on=ev_on)
        reading = read_match("running", "sensor.charger_state", {"state": state}, now, ["4", "Charging"])
        return replace(base, deferrables=(replace(base.deferrables[0], running=reading),))

    charging = build(with_running("4"), anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    assert charging.payload["def_current_state"] == [True]
    assert build(with_running("charging"), anchor, slot_floor(now), Settings()).payload["def_current_state"] == [True]
    idle = build(with_running("1"), anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    assert idle.payload["def_current_state"] == [False]
    disabled = build(with_running("4", ev_on=False), anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    assert disabled.payload["def_current_state"] == [False]  # a disabled load is never running
    compat = build(with_running("4"), anchor, slot_floor(now), Settings(), compat=True)
    assert "def_current_state" not in compat.payload  # the HACS integration never sent it

    missing = read_match("running", "sensor.charger_state", None, now, ["4"])
    assert missing.value is False
    assert "not found" in (missing.issue or "")


def test_the_ev_reserve_comes_out_of_the_pv_forecast_but_not_of_the_compat_build() -> None:
    from emhass_lens.domain.ev_reserve import EvReserve

    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = inputs_at(now)
    anchor = anchor_slot(now, "nearest")
    plain = build(inputs, anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    pv = plain.payload["pv_power_forecast"]
    first = next(i for i, v in enumerate(pv) if v >= 400)
    starts = [datetime.fromisoformat(r["start"]) for r in plain.explain]
    reserve = EvReserve(True, "Excess Solar", watts={starts[first]: 300.0, starts[first + 1]: 1_000_000.0})

    out = build(replace(inputs, ev_reserve=reserve), anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    sent = out.payload["pv_power_forecast"]
    assert sent[first] == pv[first] - 300
    assert sent[first + 1] == 0  # never below zero
    assert sent[:first] == pv[:first] and sent[first + 2 :] == pv[first + 2 :]
    assert out.explain[first]["ev_reserved_w"] == 300
    assert out.explain[first + 1]["ev_reserved_w"] == 1_000_000
    assert all(r["ev_reserved_w"] == 0 for r in out.explain if r["i"] not in (first, first + 1))
    assert not [i for i in validate(out, inputs, Settings()) if i.level == "error"]

    compat = build(replace(inputs, ev_reserve=reserve), anchor, slot_floor(now), Settings(), compat=True)
    assert compat.payload["pv_power_forecast"] == pv  # the parity build mirrors the HACS integration

    off = replace(reserve, active=False)
    same = build(replace(inputs, ev_reserve=off), anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    assert same.payload["pv_power_forecast"] == pv


def test_no_export_at_or_below_sends_a_per_slot_export_limit_emhass_can_use() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = inputs_at(now)
    anchor = anchor_slot(now, "nearest")
    plain = build(inputs, anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5))
    prices = plain.payload["prod_price_forecast"]
    threshold = sorted(prices)[len(prices) // 2]  # about half the slots are at or below
    settings = Settings.model_validate({"emhass": {"mpc": {"no_export_at_or_below": threshold}}})
    config = {"compute_curtailment": True, "maximum_power_to_grid": 15500}

    out = build(inputs, anchor, slot_floor(now), settings, emhass_version=(0, 18, 5), emhass_config=config)
    limits = out.payload["maximum_power_to_grid"]
    assert limits == [0 if p <= threshold else 15500 for p in prices]
    assert 0 in limits and 15500 in limits
    assert [r["export_max_w"] for r in out.explain] == limits
    assert out.payload["prod_price_forecast"] == prices  # the prices EMHASS sees stay the real ones
    assert not [i for i in validate(out, inputs, settings) if i.level == "error"]
    assert not out.issues

    listed = build(
        inputs, anchor, slot_floor(now), settings, emhass_version=(0, 18, 5),
        emhass_config={"compute_curtailment": True, "maximum_power_to_grid": [12000, 12000]},
    )  # fmt: skip
    assert max(listed.payload["maximum_power_to_grid"]) == 12000
    unset = build(inputs, anchor, slot_floor(now), settings, emhass_version=(0, 18, 5), emhass_config={
        "compute_curtailment": True})  # fmt: skip
    assert max(unset.payload["maximum_power_to_grid"]) == 9000  # EMHASS's own default

    for version, cfg, reason in (
        ((0, 15, 6), config, "0.16"),
        ((0, 18, 5), {"compute_curtailment": False}, "compute_curtailment"),
        ((0, 18, 5), None, "configuration"),
        (None, config, "version"),
    ):
        skipped = build(inputs, anchor, slot_floor(now), settings, emhass_version=version, emhass_config=cfg)
        assert "maximum_power_to_grid" not in skipped.payload
        assert [i.code for i in skipped.issues] == ["export_limit_unsupported"]
        assert reason in skipped.issues[0].message
        assert all(r["export_max_w"] is None for r in skipped.explain)

    compat = build(inputs, anchor, slot_floor(now), settings, emhass_version=(0, 18, 5), emhass_config=config,
                   compat=True)  # fmt: skip
    assert "maximum_power_to_grid" not in compat.payload and not compat.issues  # parity mirrors the integration
    assert "maximum_power_to_grid" not in plain.payload  # off by default

    override = Settings.model_validate(
        {
            "emhass": {
                "mpc": {"no_export_at_or_below": threshold},
                "extra_runtime_params": {"maximum_power_to_grid": 5000},
            }
        }
    )
    mine = build(inputs, anchor, slot_floor(now), override, emhass_version=(0, 18, 5), emhass_config=config)
    assert mine.payload["maximum_power_to_grid"] == 5000  # Extra runtime parameters win


def test_an_export_limit_of_the_wrong_length_is_refused() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = inputs_at(now)
    anchor = anchor_slot(now, "nearest")
    settings = Settings.model_validate({"emhass": {"extra_runtime_params": {"maximum_power_to_grid": [0, 0]}}})
    result = build(inputs, anchor, slot_floor(now), settings, emhass_version=(0, 18, 5))
    codes = [i.code for i in validate(result, inputs, settings) if i.level == "error"]
    assert "length_mismatch" in codes


def test_charge_power_derating_is_planned_without() -> None:
    """Run 2405: [[0.89, 0.5], [0.96, 0.14]] turned a 0.3 s solve into 20 s (over 2 min on the HA host)."""
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = inputs_at(now)
    anchor = anchor_slot(now, "nearest")
    derating = {"battery_charge_power_derating": [[0.89, 0.5], [0.96, 0.14]]}

    out = build(inputs, anchor, slot_floor(now), Settings(), emhass_version=(0, 18, 5), emhass_config=derating)
    assert out.payload["battery_charge_power_derating"] == []
    assert [(i.level, i.code) for i in out.issues] == [("info", "charge_derating_off")]
    assert not [i for i in validate(out, inputs, Settings()) if i.level != "info"]

    per_battery = {"battery_charge_power_derating": [[], [[0.9, 0.5]]]}
    assert (
        build(inputs, anchor, slot_floor(now), Settings(), emhass_config=per_battery).payload[
            "battery_charge_power_derating"
        ]
        == []
    )
    for config in ({"battery_charge_power_derating": []}, {"battery_charge_power_derating": [[], []]}, {}, None):
        plain = build(inputs, anchor, slot_floor(now), Settings(), emhass_config=config)
        assert "battery_charge_power_derating" not in plain.payload and not plain.issues
    compat = build(inputs, anchor, slot_floor(now), Settings(), emhass_config=derating, compat=True)
    assert "battery_charge_power_derating" not in compat.payload  # parity mirrors the integration

    keep = Settings.model_validate({"emhass": {"extra_runtime_params": derating}})
    mine = build(inputs, anchor, slot_floor(now), keep, emhass_config=derating)
    assert mine.payload["battery_charge_power_derating"] == [[0.89, 0.5], [0.96, 0.14]]  # Extra runtime parameters win


def _cap(state: str, now: datetime) -> Reading:
    return read_number("ev_current_cap", "input_number.ev_max_solar_current", {"state": state}, now)


@pytest.mark.parametrize(
    ("cap", "ev_on", "warned"),
    [
        ("11", True, True),  # 11 kW plan, 11 A ≈ 7.6 kW: the charger can't follow the plan
        ("16", True, False),  # 16 A ≈ 11.04 kW covers 11 kW
        ("11", False, False),  # the EV isn't in the plan
        ("unavailable", True, False),  # an unreadable cap isn't guessed at
    ],
)
def test_ev_power_above_the_charger_cap_is_a_warning(cap: str, ev_on: bool, warned: bool) -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = replace(inputs_at(now, ev_on=ev_on), ev_current_cap=_cap(cap, now))
    result = build(inputs, anchor_slot(now, "nearest"), slot_floor(now), Settings())
    issues = [i for i in validate(result, inputs, Settings()) if i.code == "ev_power_above_cap"]
    assert bool(issues) == warned
    if warned:
        assert issues[0].level == "warning"
        assert "11.0 kW" in issues[0].message and "11 A ≈ 7.6 kW" in issues[0].message
        assert issues[0].hint is not None and "7590 W" in issues[0].hint


def test_ev_cap_also_respects_the_never_set_more_than_limit() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = replace(inputs_at(now, ev_on=True), ev_current_cap=_cap("32", now))
    settings = Settings.model_validate({"charger": {"limits": {"max_current_a": 10}}})
    result = build(inputs, anchor_slot(now, "nearest"), slot_floor(now), settings)
    issues = [i for i in validate(result, inputs, settings) if i.code == "ev_power_above_cap"]
    assert len(issues) == 1 and "10 A" in issues[0].message


def test_no_ev_cap_check_while_charger_control_is_off() -> None:
    now = utc(2026, 10, 9, 11, 13, 0)
    inputs = inputs_at(now, ev_on=True)  # ev_current_cap is None
    result = build(inputs, anchor_slot(now, "nearest"), slot_floor(now), Settings())
    assert not [i for i in validate(result, inputs, Settings()) if i.code == "ev_power_above_cap"]
