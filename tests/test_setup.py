"""Setup, polling and recovery from cloud errors."""

from datetime import timedelta
import time

from aiohttp import ClientError
import pytest

from custom_components.remeha_home.climate import RemehaHomeClimateEntity
from custom_components.remeha_home.water_heater import RemehaHomeWaterHeater
from homeassistant.components.climate import ClimateEntity
from homeassistant.components.water_heater import WaterHeaterEntity
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.helpers import device_registry as dr

from .conftest import APPLIANCE, DOMAIN, LIVING, get_coordinator, refresh, setup

CLIMATE = "climate.living"


async def test_fresh_install_reaches_login_form(hass) -> None:
    """The flow works before the integration was ever set up."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] == "form"


async def test_setup_and_unload(hass, cloud, entry) -> None:
    """All platforms load and unload."""
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(CLIMATE).state == "heat"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("entity", "base"),
    [
        (RemehaHomeClimateEntity, ClimateEntity),
        (RemehaHomeWaterHeater, WaterHeaterEntity),
    ],
)
def test_temperature_member_names(entity, base) -> None:
    """Home Assistant 2027.11 stops reading the names without native_."""
    old = {"current_temperature", "target_temperature", "_attr_temperature_unit"}
    new = {
        "native_current_temperature",
        "native_target_temperature",
        "_attr_native_temperature_unit",
    }
    is_new = hasattr(base, "native_temperature_unit")
    expected, unexpected = (new, old) if is_new else (old, new)
    assert expected <= vars(entity).keys()
    assert not unexpected & vars(entity).keys()


async def test_device_info_is_never_unpacked(hass, coordinator) -> None:
    """Home Assistant 2027.12 can't unpack a DeviceInfo, so plain dicts are kept."""
    assert coordinator.device_info
    assert all(type(fields) is dict for fields in coordinator.device_info.values())


@pytest.mark.parametrize("failure", [TimeoutError(), ClientError("reset"), 503])
async def test_short_outage_keeps_entities(hass, cloud, coordinator, failure) -> None:
    """One failed poll doesn't make entities unavailable; actions still arrive."""
    cloud.fail["/homes/dashboard"] = failure
    await refresh(hass, coordinator)
    assert hass.states.get(CLIMATE).state == "heat"
    assert coordinator.failed_polls == 1

    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": CLIMATE, "temperature": 20}, blocking=True
    )
    assert cloud.writes == [
        (f"/climate-zones/{LIVING}/modes/manual", {"roomTemperatureSetPoint": 20.0})
    ]


async def test_long_outage_makes_entities_unavailable(
    hass, cloud, coordinator, caplog
) -> None:
    """Old data isn't shown forever, and the log says what went wrong."""
    cloud.fail["/homes/dashboard"] = TimeoutError()
    coordinator._last_success = time.monotonic() - 200
    await refresh(hass, coordinator)
    assert hass.states.get(CLIMATE).state == "unavailable"
    assert "Could not fetch the dashboard: timed out" in caplog.text

    cloud.fail.clear()
    await refresh(hass, coordinator)
    assert hass.states.get(CLIMATE).state == "heat"
    assert coordinator.failed_polls == 0


async def test_rejected_token_starts_reauth_at_once(hass, cloud, coordinator) -> None:
    """A 401 is not treated as a short outage."""
    cloud.fail["/homes/dashboard"] = 401
    await refresh(hass, coordinator)
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_outage_at_startup_retries_setup(hass, cloud, entry) -> None:
    """Without any data yet, setup fails and is retried."""
    cloud.fail["/homes/dashboard"] = TimeoutError()
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_numbers_appear_after_zone_settings_recover(hass, cloud, entry) -> None:
    """Heating curve and activity numbers don't need a reload to show up."""
    cloud.fail = {"/heating-curve": 503, "/activities": TimeoutError()}
    await setup(hass, entry)
    before = len(hass.states.async_all("number"))

    cloud.fail.clear()
    coordinator = get_coordinator(hass, entry)
    await refresh(hass, coordinator)
    assert len(hass.states.async_all("number")) == before  # not hammering the cloud

    _expire(coordinator.zone_settings_next_update)
    await refresh(hass, coordinator)
    after = len(hass.states.async_all("number"))
    assert after > before

    await refresh(hass, coordinator)
    assert len(hass.states.async_all("number")) == after


async def test_technical_details_are_retried(hass, cloud, entry, caplog) -> None:
    """The devices get their real model once the request works."""
    cloud.fail["/technicaldetails"] = 503
    await setup(hass, entry)
    coordinator = get_coordinator(hass, entry)
    zone = _device(hass, entry, LIVING)
    assert zone.sw_version == "Unknown"
    parent = zone.via_device_id

    for _ in range(3):
        await refresh(hass, coordinator)
    assert "gateways" not in caplog.text
    assert sum("technicaldetails" in path for path in cloud.requests) == 1

    cloud.fail.clear()
    _expire(coordinator.technical_info_next_try)
    await refresh(hass, coordinator)
    zone = _device(hass, entry, LIVING)
    assert zone.sw_version == cloud.technical["internetConnectedGateways"][0]["softwareVersion"]
    assert zone.via_device_id == parent is not None
    appliance = _device(hass, entry, APPLIANCE)
    assert appliance.model == cloud.technical["applianceName"]


async def test_missing_gateway_is_logged_once(hass, cloud, entry, caplog) -> None:
    """An appliance without gateways doesn't fill the log."""
    cloud.technical["internetConnectedGateways"] = []
    await setup(hass, entry)
    for _ in range(3):
        await refresh(hass, get_coordinator(hass, entry))
    assert caplog.text.count("reports 0 gateways") == 1


def _expire(next_times: dict) -> None:
    for key in next_times:
        next_times[key] -= timedelta(hours=1)


def _device(hass, entry, item_id: str):
    return next(
        device
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if (DOMAIN, item_id) in device.identifiers
    )
