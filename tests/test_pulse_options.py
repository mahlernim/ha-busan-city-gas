"""Pulse correction is opt-in per source, independent of entity names."""

import copy
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.helpers import entity_registry as er
from test_ha import CONTRACT, entry, make_runtime

from custom_components.busan_city_gas.config_flow import (
    GasConfigFlow,
    GasOptionsFlow,
    pulse_schema,
)
from custom_components.busan_city_gas.coordinator import AccountCoordinator
from custom_components.busan_city_gas.model import pulse_volume

KEY = CONTRACT.key
METER = "sensor.example_meter"
SECOND = "sensor.another_meter"
OLD_NAME = "sensor.gas_meter"


def add_counter(hass, entity_id):
    hass.states.async_set(
        entity_id, "10", {"unit_of_measurement": "m³", "state_class": "total_increasing"}
    )


@pytest.fixture
def meters(hass):
    for name in (METER, SECOND, OLD_NAME):
        add_counter(hass, name)
    with patch.object(er, "async_get", return_value=SimpleNamespace(async_get=lambda _: None)):
        yield


async def test_pulse_step_only_for_selected_sensor(hass, meters):
    flow = GasConfigFlow()
    flow.hass = hass
    flow.context = {"source": "user"}
    flow.selected = [CONTRACT]
    result = await flow.async_step_source({"source_entity": METER})
    assert result["step_id"] == "pulse"
    assert result["description_placeholders"] == {"sensor": METER}
    assert result["data_schema"]({})["pulse_m3"] == "0"
    assert (await flow.async_step_pulse({"pulse_m3": "0.01"}))["step_id"] == "anchor"
    assert flow.current["pulse_m3"] == "0.01"
    assert (await flow.async_step_source({}))["step_id"] == "anchor"
    assert flow.current["pulse_m3"] == "0"


async def test_options_keep_resolution_for_same_source_only(hass, meters):
    item = entry(
        {
            "source_entity": METER,
            "pulse_m3": "0.01",
            "automatic_submission": True,
            "automatic_submission_confirmed": False,
        }
    )
    hass.config_entries._entries[item.entry_id] = item
    flow = GasOptionsFlow()
    flow.hass, flow.handler, flow.key = hass, item.entry_id, KEY
    result = await flow.async_step_source({"source_entity": METER})
    assert result["data_schema"]({})["pulse_m3"] == "0.01"
    result = await flow.async_step_source({"source_entity": SECOND})
    assert result["data_schema"]({})["pulse_m3"] == "0"
    settings = (await flow.async_step_pulse({"pulse_m3": "0.1"}))["data"]["contracts"][KEY]
    assert settings["pulse_m3"] == "0.1" and settings["source_entity"] == SECOND
    assert not settings["automatic_submission_confirmed"]
    removed = (await flow.async_step_source({}))["data"]["contracts"][KEY]
    assert removed["pulse_m3"] == "0" and not removed["source_entity"]


@pytest.mark.parametrize("size", ["0.001", "0.01", "0.1", "1"])
async def test_configured_resolution_preserves_anchor_and_counts_pulses(hass, meters, size):
    assert pulse_schema()({"pulse_m3": size})["pulse_m3"] == size
    r = await make_runtime(hass, {"source_entity": METER, "pulse_m3": size})
    try:
        anchor = Decimal("37.0013")
        await r.calibrate(KEY, str(anchor))
        step = Decimal(size)
        raw = Decimal("10") + 3 * step - Decimal("0.000001")
        hass.states.async_set(METER, str(raw))
        await hass.async_block_till_done()
        assert Decimal(r.view(KEY)["reading"]) == anchor + 3 * step
        assert Decimal(r.estimates[KEY].actual) == anchor
        assert Decimal(r.estimates[KEY].source_last) == raw
        assert pulse_volume(step * Decimal("0.6"), step) == step * Decimal("0.6")
        assert pulse_volume(Decimal("0.000001"), step) == Decimal("0.000001")
    finally:
        await r.shutdown()


@pytest.mark.parametrize("sensor,size", [(OLD_NAME, None), (METER, "0"), (METER, "bad")])
async def test_upgrade_does_not_infer_volume_or_modify_existing_values(hass, meters, sensor, size):
    settings = {"source_entity": sensor}
    if size is not None:
        settings["pulse_m3"] = size
    r = await make_runtime(hass, settings)
    try:
        await r.calibrate(KEY, "50.99")
        hass.states.async_set(sensor, "10.009999")
        await hass.async_block_till_done()
        assert r.view(KEY)["submission_value"] == 50
        data = copy.deepcopy(r.dump())
    finally:
        await r.shutdown()
    config = entry(settings)
    if size is None:
        config.options["contracts"][KEY].pop("pulse_m3")
    restored = AccountCoordinator(hass, config)
    restored.store.async_load = AsyncMock(return_value=data)
    restored.store.async_save = AsyncMock()
    await restored.initialize()
    try:
        assert Decimal(restored.estimates[KEY].value) == Decimal("50.999999")
        assert restored.view(KEY)["pulse_m3"] == "0"
        assert not restored.options(KEY)["automatic_submission"]
    finally:
        await restored.shutdown()


@pytest.mark.parametrize("size", ["-1", "0.03", "NaN", "abc", ""])
def test_unsupported_steps_are_rejected(size):
    with pytest.raises(vol.Invalid):
        pulse_schema()({"pulse_m3": size})
