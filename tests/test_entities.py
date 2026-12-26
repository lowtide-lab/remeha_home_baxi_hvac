"""Climate, water heater and number entities, and the errors their actions raise."""

import pytest

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import APPLIANCE, DOMAIN, HOT_WATER, LIVING, UPSTAIRS, refresh

ON = "climate.living"
OFF = "climate.upstairs"
HEATER = "water_heater.hot_water"
COMFORT = "number.hot_water_comfort_temperature"
ECO = "number.hot_water_eco_temperature"


async def call(hass, domain: str, service: str, entity_id: str, **data) -> None:
    """Call an entity action."""
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )


async def test_climate_state(hass, coordinator) -> None:
    """Temperatures and the HVAC action come through."""
    living = hass.states.get(ON)
    assert living.attributes["temperature"] == 21.0
    assert living.attributes["current_temperature"] == 19.5
    assert living.attributes["hvac_action"] == "heating"
    upstairs = hass.states.get(OFF)
    assert upstairs.state == "off"
    assert upstairs.attributes["temperature"] is None
    assert upstairs.attributes["hvac_action"] == "off"


@pytest.mark.parametrize(
    ("demand", "mode", "action"),
    [
        ("Idle", "Manual", "idle"),
        ("RequestingHeat", "Manual", "heating"),
        ("ProducingCold", "Manual", "cooling"),
        ("SomethingNew", "Manual", None),
        (None, "Manual", None),
        ("SomethingNew", "FrostProtection", "off"),
        ("ProducingHeat", "FrostProtection", "heating"),
    ],
)
async def test_hvac_action(hass, cloud, coordinator, demand, mode, action) -> None:
    """An unknown status is never reported as heating."""
    cloud.living.update(activeComfortDemand=demand, zoneMode=mode)
    await refresh(hass, coordinator)
    assert hass.states.get(ON).attributes.get("hvac_action") == action


async def test_set_temperature_on_off_zone_is_refused(hass, cloud, coordinator) -> None:
    """The caller is told, instead of nothing happening."""
    with pytest.raises(ServiceValidationError, match="is off"):
        await call(hass, "climate", "set_temperature", OFF, temperature=21)
    assert cloud.writes == []


async def test_set_temperature_with_hvac_mode(hass, cloud, coordinator) -> None:
    """hvac_mode turns the zone on first."""
    await call(hass, "climate", "set_temperature", OFF, temperature=21, hvac_mode="heat")
    assert cloud.writes == [
        (f"/climate-zones/{UPSTAIRS}/modes/schedule", {"heatingProgramId": 1}),
        (f"/climate-zones/{UPSTAIRS}/modes/manual", {"roomTemperatureSetPoint": 21.0}),
    ]


async def test_turn_off(hass, cloud, coordinator) -> None:
    """Turning a zone off puts it in frost protection."""
    await call(hass, "climate", "turn_off", ON)
    assert cloud.writes == [(f"/climate-zones/{LIVING}/modes/anti-frost", None)]


async def test_turn_off_leaves_an_off_appliance_alone(hass, cloud, coordinator) -> None:
    """Any zone command would make the cloud switch the whole system on."""
    cloud.appliance["operatingMode"] = "Off"
    await refresh(hass, coordinator)
    await call(hass, "climate", "turn_off", ON)
    assert cloud.writes == []
    with pytest.raises(ServiceValidationError, match="switched off"):
        await call(hass, "climate", "set_preset_mode", ON, preset_mode="schedule1")
    assert cloud.writes == []


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (500, "HTTP 500"),
        (400, "HTTP 400"),
        (TimeoutError(), "did not answer in time"),
    ],
)
async def test_failed_write_raises_a_readable_error(
    hass, cloud, coordinator, failure, message
) -> None:
    """Users see a Home Assistant error, not an aiohttp one."""
    cloud.fail["/modes/"] = failure
    with pytest.raises(HomeAssistantError, match=message):
        await call(hass, "climate", "set_temperature", ON, temperature=20)
    for mode in ("Scheduled", "Comfort", "Eco"):
        with pytest.raises(HomeAssistantError, match=message):
            await call(
                hass, "water_heater", "set_operation_mode", HEATER, operation_mode=mode
            )


async def test_failed_schedule_read_raises_a_readable_error(
    hass, cloud, coordinator
) -> None:
    """Response actions translate errors too."""
    cloud.fail["/time-programs/"] = 503
    with pytest.raises(HomeAssistantError, match="HTTP 503"):
        await hass.services.async_call(
            DOMAIN, "get_schedule", {"entity_id": ON}, blocking=True, return_response=True
        )


async def test_water_heater(hass, cloud, coordinator) -> None:
    """The active mode's temperature is shown and changed."""
    state = hass.states.get(HEATER)
    assert state.state == "Comfort"
    assert state.attributes["temperature"] == 50.0
    assert state.attributes["current_temperature"] == 51.0
    await call(hass, "water_heater", "set_temperature", HEATER, temperature=55)
    assert cloud.writes == [
        (f"/hot-water-zones/{HOT_WATER}/comfort-setpoint", {"comfortSetpoint": 55.0})
    ]


async def test_water_heater_temperature_in_scheduled_mode(
    hass, cloud, coordinator
) -> None:
    """The error points to the numbers that do work."""
    cloud.hot_water["dhwZoneMode"] = "Scheduling"
    await refresh(hass, coordinator)
    with pytest.raises(ServiceValidationError, match="Comfort Temperature"):
        await call(hass, "water_heater", "set_temperature", HEATER, temperature=55)
    assert cloud.writes == []


@pytest.mark.parametrize("mode", ["Scheduling", "ContinuousComfort", "Off"])
async def test_hot_water_setpoint_numbers(hass, cloud, coordinator, mode) -> None:
    """Both setpoints can be changed in every mode, within the API's limits."""
    cloud.hot_water["dhwZoneMode"] = mode
    await refresh(hass, coordinator)
    comfort, eco = hass.states.get(COMFORT), hass.states.get(ECO)
    assert (comfort.state, comfort.attributes["min"], comfort.attributes["max"]) == ("50.0", 40, 65)
    assert (eco.state, eco.attributes["min"], eco.attributes["max"]) == ("10.0", 10, 60)

    await call(hass, "number", "set_value", COMFORT, value=48)
    await call(hass, "number", "set_value", ECO, value=35)
    assert cloud.writes == [
        (f"/hot-water-zones/{HOT_WATER}/comfort-setpoint", {"comfortSetpoint": 48.0}),
        (f"/hot-water-zones/{HOT_WATER}/reduced-setpoint", {"reducedSetpoint": 35.0}),
    ]


async def test_operating_mode_select(hass, cloud, coordinator) -> None:
    """The select switches the whole appliance."""
    entity = next(
        s.entity_id
        for s in hass.states.async_all("select")
        if "api_operating_mode" in s.attributes
    )
    await call(hass, "select", "select_option", entity, option="off")
    assert cloud.writes == [
        (f"/appliances/{APPLIANCE}/operatingmode", {"operatingMode": "Off"})
    ]


async def test_holiday_restores_what_it_changed(hass, cloud, coordinator) -> None:
    """Clearing a holiday re-sends the saved modes."""
    await hass.services.async_call(
        DOMAIN,
        "set_holiday",
        {"start_date": "2099-01-01", "end_date": "2099-01-05"},
        blocking=True,
    )
    cloud.writes.clear()
    await hass.services.async_call(DOMAIN, "clear_holiday", {}, blocking=True)
    assert [path for path, _ in cloud.writes] == [
        f"/appliances/{APPLIANCE}/holidayschedule",
        f"/climate-zones/{LIVING}/modes/manual",
        f"/climate-zones/{UPSTAIRS}/modes/anti-frost",
        f"/hot-water-zones/{HOT_WATER}/modes/continuous-comfort",
    ]
