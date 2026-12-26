"""The Remeha Home integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_entry_oauth2_flow, config_validation as cv

from .api import RemehaHomeAPI
from .config_flow import async_ensure_implementation
from .const import DOMAIN
from .coordinator import RemehaHomeUpdateCoordinator
from .energy_history_service import async_register_energy_history_service
from .holiday import async_get_manager as async_get_holiday_manager
from .signalr import RemehaHomeSignalR

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.WATER_HEATER,
]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up Remeha Home."""
    hass.data.setdefault(DOMAIN, {})
    await async_ensure_implementation(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Remeha Home from a config entry."""
    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )

    oauth_session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)
    api = RemehaHomeAPI(oauth_session)
    coordinator = RemehaHomeUpdateCoordinator(hass, entry, api)

    await coordinator.async_config_entry_first_refresh()
    coordinator.async_register_appliance_devices()

    hass.data[DOMAIN][entry.entry_id] = {
        "api": api,
        "coordinator": coordinator,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async_register_energy_history_service(hass)

    # Holiday services: restore the saved modes once a holiday is over.
    holiday = async_get_holiday_manager(hass)
    await holiday.async_load()
    entry_data = hass.data[DOMAIN][entry.entry_id]
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: holiday.async_check_ended(entry_data))
    )

    # Push updates: the background task is cancelled automatically on unload.
    signalr = RemehaHomeSignalR(hass, api, coordinator.async_request_refresh)
    hass.data[DOMAIN][entry.entry_id]["signalr"] = signalr
    entry.async_create_background_task(
        hass, signalr.async_run(), "remeha_home_signalr"
    )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok
