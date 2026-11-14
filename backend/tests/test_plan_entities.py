"""The entities behind the Plan page's values."""

from emhass_lens.domain.plan_entities import plan_entities
from emhass_lens.settings.model import Settings


def by_key(entities: list[dict]) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for e in entities:
        out.setdefault(e["key"], []).append((e["role"], e["entity_id"]))
    return out


def test_measured_sensors_come_first_then_what_emhass_publishes():
    settings = Settings()
    settings.measurements.grid.entity = "sensor.grid_w"
    found = by_key(plan_entities(settings))
    assert found["grid"] == [("measured", "sensor.grid_w"), ("plan", "sensor.p_grid_forecast")]
    # no battery sensor named: only EMHASS's own entity is left
    assert found["batt"] == [("plan", "sensor.p_batt_forecast")]
    assert found["soc"][0] == ("measured", settings.measurements.soc.entity)
    assert found["soc"][-1] == ("plan", "sensor.soc_batt_forecast")


def test_the_ev_reads_the_charger_entity_and_emhass_deferrable_sensor():
    settings = Settings()
    assert by_key(plan_entities(settings))["ev"] == [("plan", "sensor.p_deferrable0")]
    found = by_key(plan_entities(settings, "sensor.charger_state"))
    assert found["ev"] == [("measured", "sensor.charger_state"), ("plan", "sensor.p_deferrable0")]
    settings.inputs.deferrable_loads[0].running_entity = "binary_sensor.ev_running"
    found = by_key(plan_entities(settings))
    assert found["ev"][0] == ("measured", "binary_sensor.ev_running")


def test_prices_name_the_mqtt_sensor_only_when_it_is_published():
    settings = Settings()
    found = by_key(plan_entities(settings))
    assert found["import"] == [("plan", "sensor.unit_load_cost"), ("compare", "sensor.nordpool_import")]
    settings.outputs.mqtt_enabled = True
    settings.prices.sensors.export_entity = ""
    found = by_key(plan_entities(settings))
    assert found["import"][0] == ("price", "sensor.emhass_lens_import_price")
    assert found["export"] == [("price", "sensor.emhass_lens_export_price"), ("plan", "sensor.unit_prod_price")]
