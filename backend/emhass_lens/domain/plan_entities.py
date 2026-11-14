"""Which Home Assistant entities stand behind what the Plan page draws: the sensor a measured value is read from,
the entity EMHASS publishes the plan's value for the slot to, and where the prices show up in Home Assistant.

Pure: reads only the settings. Whether an entity exists in Home Assistant isn't checked here."""

from dataclasses import asdict, dataclass
from typing import Any

from emhass_lens.settings.model import Settings

# what EMHASS's publish-data writes for the slot that just began (its default entity ids)
EMHASS_SENSORS = {
    "grid": "sensor.p_grid_forecast",
    "batt": "sensor.p_batt_forecast",
    "pv": "sensor.p_pv_forecast",
    "load": "sensor.p_load_forecast",
    "soc": "sensor.soc_batt_forecast",
}
EMHASS_PRICES = {"import": "sensor.unit_load_cost", "export": "sensor.unit_prod_price"}
# the Measurements field of each measured quantity, and what the Settings page calls it
MEASURED = {
    "grid": ("grid", "Grid power"),
    "batt": ("battery", "Battery power"),
    "pv": ("pv", "PV power"),
    "load": ("load", "House load"),
    "soc": ("soc", "Battery state of charge"),
}
# the MQTT device's price sensors (services/outputs.py: DEVICE_ID and the entity keys)
LENS_PRICES = {"import": "sensor.emhass_lens_import_price", "export": "sensor.emhass_lens_export_price"}


@dataclass(frozen=True)
class PlanEntity:
    key: str  # grid | batt | pv | load | soc | ev | import | export
    role: str  # measured | plan | price | compare
    entity_id: str
    note: str  # where it comes from, for the entity panel


def plan_entities(settings: Settings, charger_entity: str | None = None) -> list[dict[str, Any]]:
    """Every entity behind a value on the Plan page, the one the page reads first for each key.

    `charger_entity` is the charger entity the EV's power was last read from (None while the EV charger
    controller is off)."""
    out: list[PlanEntity] = []
    for key, (field, title) in MEASURED.items():
        entity = getattr(settings.measurements, field).entity
        if entity:
            out.append(PlanEntity(key, "measured", entity, f"Settings → Measurements → {title}"))
        out.append(PlanEntity(key, "plan", EMHASS_SENSORS[key], "EMHASS publishes the plan for the slot here"))
    if charger_entity:
        out.append(PlanEntity("ev", "measured", charger_entity, "Settings → EV charger control"))
    for load in settings.inputs.deferrable_loads[:1]:
        if load.running_entity and load.running_entity != charger_entity:
            out.append(PlanEntity("ev", "measured", load.running_entity, "Settings → Inputs → Deferrable loads"))
    deferrable = settings.charger.entities.deferrable_sensor or "sensor.p_deferrable0"
    out.append(PlanEntity("ev", "plan", deferrable, "EMHASS publishes the plan for the slot here"))
    for key in ("import", "export"):
        if settings.outputs.mqtt_enabled:
            out.append(PlanEntity(key, "price", LENS_PRICES[key], "EMHASS Lens publishes it over MQTT"))
        out.append(PlanEntity(key, "plan", EMHASS_PRICES[key], "EMHASS publishes the price it planned with here"))
        compared = getattr(settings.prices.sensors, f"{key}_entity")
        if compared:
            out.append(PlanEntity(key, "compare", compared, "Your price sensor, compared under Inputs"))
    return [asdict(e) for e in out]
