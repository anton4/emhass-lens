"""Checks a built payload before it may be sent. Errors refuse the run; warnings are recorded."""

from emhass_lens.domain.issues import Issue
from emhass_lens.domain.mpc.inputs import MpcInputs
from emhass_lens.domain.mpc.payload import BuildResult, is_finite_list
from emhass_lens.settings.model import Settings


def validate(result: BuildResult, inputs: MpcInputs, settings: Settings) -> list[Issue]:
    issues = list(inputs.issues) + list(result.issues)
    p = result.payload
    mpc = settings.emhass.mpc

    if result.horizon < mpc.min_horizon:
        issues.append(
            Issue(
                "error",
                "horizon_too_short",
                f"Only {result.horizon} future slot(s) have prices; at least {mpc.min_horizon} are needed",
                hint="Check the Nord Pool fetch on the Inputs page.",
            )
        )
    lists = ["load_cost_forecast", "prod_price_forecast", "pv_power_forecast"]
    if isinstance(p.get("maximum_power_to_grid"), list):  # a wrong length makes EMHASS use the first value everywhere
        lists.append("maximum_power_to_grid")
    for key in lists:
        values = p.get(key) or []
        if len(values) != result.horizon:
            issues.append(
                Issue("error", "length_mismatch", f"{key} has {len(values)} values, horizon is {result.horizon}")
            )
        elif not is_finite_list(values):
            issues.append(Issue("error", "not_finite", f"{key} contains a value that is not a finite number"))

    for reading, label in ((inputs.soc_init, "Battery SOC now"), (inputs.soc_final, "Battery SOC at the end")):
        if reading.value is None:
            issues.append(
                Issue(
                    "error",
                    "soc_unavailable",
                    f"{label}: {reading.issue or 'no value'}",
                    hint="Fix the entity, or choose 'Use the default' under Settings → Inputs.",
                )
            )
        elif not 0.0 <= float(reading.value) <= 1.0:
            issues.append(
                Issue(
                    "error",
                    "soc_out_of_range",
                    f"{label} is {reading.value} (must be 0–1); check the 'Multiply by' setting",
                )
            )
        elif reading.issue:
            issues.append(Issue("warning", "soc_default", f"{label}: {reading.issue}"))

    for i, end in enumerate(p.get("end_timesteps_of_each_deferrable_load") or []):
        if end > result.horizon:
            name = inputs.deferrables[i].name if i < len(inputs.deferrables) else f"load {i}"
            issues.append(
                Issue(
                    "warning",
                    "deadline_beyond_horizon",
                    f"{name}: deadline step {end} is beyond the horizon ({result.horizon}); EMHASS will ignore it",
                )
            )

    cap_issue = _ev_power_above_cap(inputs, settings)
    if cap_issue is not None:
        issues.append(cap_issue)
    return issues


def _ev_power_above_cap(inputs: MpcInputs, settings: Settings) -> Issue | None:
    """The charger follows p_deferrable0 but never goes above its maximum current. If load 0's power is more than
    that current can draw, EMHASS plans with energy, grid and battery flows that won't happen."""
    cap = inputs.ev_current_cap
    if cap is None or not inputs.deferrables or not isinstance(cap.value, float) or cap.issue:
        return None
    ev = inputs.deferrables[0]
    if ev.enabled.value is not True:
        return None
    limits = settings.charger.limits
    amps = min(round(cap.value), limits.max_current_a)
    reachable_w = amps * limits.w_per_amp
    if ev.nominal_power_w <= reachable_w + limits.w_per_amp / 2:  # within the rounding to whole amps
        return None
    return Issue(
        "warning",
        "ev_power_above_cap",
        f"{ev.name}: the plan assumes {ev.nominal_power_w / 1000:.1f} kW, but the charger is capped at {amps} A "
        f"≈ {reachable_w / 1000:.1f} kW, so the car gets less energy than EMHASS plans",
        hint=f"Raise {cap.source} or set {ev.name}'s power under Settings → Inputs to {reachable_w} W.",
    )
