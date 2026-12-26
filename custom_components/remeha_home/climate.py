"""Platform for Remeha Home climate integration."""

from __future__ import annotations
from datetime import timedelta
import logging
import time
from typing import Any

import voluptuous as vol

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_HALVES, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import RemehaHomeAPI
from .const import DOMAIN
from .coordinator import RemehaHomeUpdateCoordinator
from .schedule import async_register_climate_schedule_services

_LOGGER = logging.getLogger(__name__)

# Mappings for appliance operating mode ↔ HVAC mode
OPERATING_MODE_TO_HVAC_MODE = {
    "AutomaticHeating": HVACMode.HEAT,
    "AutomaticCoolingHeating": HVACMode.HEAT,
    "ForcedCooling": HVACMode.COOL,
    "FrostProtection": HVACMode.OFF,
}

HVAC_MODE_TO_OPERATING_MODE = {
    HVACMode.HEAT: "AutomaticCoolingHeating",
    HVACMode.COOL: "ForcedCooling",
}

# How long an optimistically shown HVAC mode is kept while waiting for the API to
# report the requested state, before falling back to what the API reports.
OPTIMISTIC_HVAC_MODE_TIMEOUT = 180

SERVICE_SET_TEMPORARY_OVERRIDE = "set_temporary_override"
ATTR_DURATION = "duration"
# The API documents no limit; one week matches the upstream port.
MIN_OVERRIDE_DURATION = timedelta(minutes=1)
MAX_OVERRIDE_DURATION = timedelta(days=7)
# The API reports "no override" as this date.
NO_OVERRIDE_PREFIX = "0001-01-01"

# Allowed preset modes
ALLOWED_PRESET_MODES = ["manual", "schedule1", "schedule2", "schedule3"]

# HVAC action mapping based on activeComfortDemand returned from the API
REMEHA_STATUS_TO_HVAC_ACTION = {
    "ProducingHeat": HVACAction.HEATING,
    "RequestingHeat": HVACAction.HEATING,
    "Idle": HVACAction.IDLE,
    "ProducingCold": HVACAction.COOLING,
    "RequestingCold": HVACAction.COOLING,
}

# Home Assistant 2026.11 renamed the temperature members of climate entities to
# native_* and stops reading the old names in 2027.11. Older versions only know
# the old names, so the entity provides whichever this version uses.
NATIVE_TEMPERATURE_MEMBERS = hasattr(ClimateEntity, "native_temperature_unit")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Remeha Home climate entity from a config entry."""
    api: RemehaHomeAPI = hass.data[DOMAIN][entry.entry_id]["api"]
    coordinator: RemehaHomeUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    entities = []
    for appliance in coordinator.data["appliances"]:
        appliance_id = appliance["applianceId"]
        for climate_zone in appliance["climateZones"]:
            climate_zone_id = climate_zone["climateZoneId"]
            entities.append(
                RemehaHomeClimateEntity(api, coordinator, appliance_id, climate_zone_id)
            )

    async_add_entities(entities)
    async_register_climate_schedule_services()

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SET_TEMPORARY_OVERRIDE,
        {
            vol.Required(ATTR_TEMPERATURE): vol.Coerce(float),
            vol.Required(ATTR_DURATION): vol.All(
                cv.time_period,
                vol.Range(min=MIN_OVERRIDE_DURATION, max=MAX_OVERRIDE_DURATION),
            ),
        },
        "async_set_temporary_override",
    )


class RemehaHomeClimateEntity(CoordinatorEntity, ClimateEntity):
    """Climate entity representing a Remeha Home climate zone."""

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    if NATIVE_TEMPERATURE_MEMBERS:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_HALVES
    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "remeha_home"

    def __init__(
        self,
        api: RemehaHomeAPI,
        coordinator: RemehaHomeUpdateCoordinator,
        appliance_id: str,
        climate_zone_id: str,
    ) -> None:
        """Create a Remeha Home climate entity."""
        super().__init__(coordinator)
        self.api = api
        self.coordinator = coordinator
        self.appliance_id = appliance_id
        self.climate_zone_id = climate_zone_id

        self._attr_unique_id = "_".join([DOMAIN, self.climate_zone_id])
        self._requested_hvac_mode: HVACMode | None = None
        self._requested_hvac_mode_expires = 0.0

    @property
    def _data(self) -> dict:
        """Return the climate zone information from the coordinator."""
        return self.coordinator.get_by_id(self.climate_zone_id)

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            super().available
            and self._data is not None
            and self.coordinator.get_by_id(self.appliance_id) is not None
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info for this device."""
        return self.coordinator.get_device_info(self.climate_zone_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the cloud zone mode and the end of a temporary override.

        A zone following its clock program and one with a temporary override
        both show a schedule preset; zone_mode tells them apart.
        """
        data = self._data or {}
        end = (data.get("temporaryOverride") or {}).get("endTime")
        parsed = (
            dt_util.parse_datetime(end)
            if isinstance(end, str) and not end.startswith(NO_OVERRIDE_PREFIX)
            else None
        )
        return {
            "zone_mode": data.get("zoneMode"),
            "override_end_time": (
                dt_util.as_local(parsed).isoformat()
                if parsed is not None and data.get("zoneMode") == "TemporaryOverride"
                else None
            ),
        }

    def _room_temperature(self) -> float | None:
        """Return the current temperature."""
        if self._data is None:
            return None
        return self._data.get("roomTemperature")

    def _setpoint(self) -> float | None:
        """Return the target temperature."""
        if self._data is None or self.hvac_mode == HVACMode.OFF:
            return None
        return self._data.get("setPoint")

    if NATIVE_TEMPERATURE_MEMBERS:
        native_current_temperature = property(_room_temperature)
        native_target_temperature = property(_setpoint)
    else:
        current_temperature = property(_room_temperature)
        target_temperature = property(_setpoint)

    @property
    def min_temp(self) -> float | None:
        """Return the minimum temperature."""
        if self._data is None:
            return None
        return self._data.get("setPointMin")

    @property
    def max_temp(self) -> float | None:
        """Return the maximum temperature."""
        if self._data is None:
            return None
        return self._data.get("setPointMax")

    def _reported_hvac_mode(self) -> HVACMode:
        """Return the HVAC mode as reported by the API."""
        zone_data = self._data
        if zone_data is None:
            return HVACMode.OFF

        # The true mode of the zone is reported in 'zoneMode'.
        # If it's 'FrostProtection', the zone is OFF regardless of appliance operatingMode.
        if zone_data.get("zoneMode") == "FrostProtection":
            return HVACMode.OFF

        # If the zone is active, determine HEAT or COOL from the appliance's operatingMode.
        appliance_data = self.coordinator.get_by_id(self.appliance_id)
        if appliance_data is None:
            return HVACMode.OFF
        operating_mode = appliance_data.get("operatingMode")

        if operating_mode is None:
            return HVACMode.OFF

        return OPERATING_MODE_TO_HVAC_MODE.get(operating_mode, HVACMode.OFF)

    @property
    def hvac_mode(self) -> HVACMode | str | None:
        """Return the current HVAC mode."""
        # Use the override if available (set optimistically after a user action)
        if (
            self._requested_hvac_mode is not None
            and time.monotonic() < self._requested_hvac_mode_expires
        ):
            return self._requested_hvac_mode

        return self._reported_hvac_mode()

    @property
    def hvac_modes(self) -> list[HVACMode] | list[str]:
        """Return the list of available HVAC modes."""
        return [HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF]

    @property
    def hvac_action(self) -> HVACAction | str | None:
        """Return HVAC action based on the activeComfortDemand field from the API."""
        if self._data is None:
            return None
        active_comfort = self._data.get("activeComfortDemand")
        action = REMEHA_STATUS_TO_HVAC_ACTION.get(active_comfort)
        # A zone that is off can still heat for frost protection; report that.
        if action in (HVACAction.HEATING, HVACAction.COOLING):
            return action
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if action is None:
            _LOGGER.debug("Unknown comfort demand: %s", active_comfort)
        return action

    @property
    def preset_mode(self) -> str | None:
        """Return the preset mode.

        'manual' when the zone is in manual mode.
        'schedule1/2/3' when in schedule mode, based on the active program number.
        """
        if self._data is None:
            return None
        zone_mode = self._data.get("zoneMode")
        if self.hvac_mode == HVACMode.OFF:
            return None

        if zone_mode == "Manual":
            return "manual"
        if zone_mode in ["Scheduling", "TemporaryOverride"]:
            program = self._data.get("activeHeatingClimateTimeProgramNumber")
            if program in [1, 2, 3]:
                return f"schedule{program}"
        return None

    @property
    def preset_modes(self) -> list[str]:
        """Return the list of available preset modes."""
        return ALLOWED_PRESET_MODES

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature, optionally together with an HVAC mode."""
        hvac_mode: HVACMode | None = kwargs.get(ATTR_HVAC_MODE)
        temperature = kwargs.get(ATTR_TEMPERATURE)

        if hvac_mode == HVACMode.OFF:
            raise ServiceValidationError(
                "A temperature can't be set together with HVAC mode off"
            )
        if hvac_mode is not None and hvac_mode != self.hvac_mode:
            await self.async_set_hvac_mode(hvac_mode)
        elif hvac_mode is None and self.hvac_mode == HVACMode.OFF:
            raise ServiceValidationError(
                f"{self.entity_id} is off. Turn it on first, or set hvac_mode "
                "together with the temperature."
            )

        if temperature is not None:
            _LOGGER.debug("Setting temperature to %s", temperature)
            await self.api.async_set_manual(self.climate_zone_id, temperature)
            await self.coordinator.async_request_refresh()

    async def async_set_temporary_override(
        self, temperature: float, duration: timedelta
    ) -> None:
        """Hold another temperature for a while, then return to the clock program.

        The appliance ends the override at the end time by itself, also when
        Home Assistant isn't running.
        """
        data = self._data or {}
        if data.get("capabilityTemporaryOverrideEndTime") is not True:
            raise ServiceValidationError(
                f"{self.entity_id} doesn't support a temporary temperature with an end time"
            )
        # Like every zone mode command, this would switch an Off appliance on.
        appliance_data = self.coordinator.get_by_id(self.appliance_id) or {}
        if appliance_data.get("operatingMode") == "Off":
            raise ServiceValidationError(
                "The appliance is switched off. Turn it on first; a temporary "
                "temperature now would switch the whole system on."
            )
        if data.get("zoneMode") not in ("Scheduling", "TemporaryOverride"):
            raise ServiceValidationError(
                f"A temporary temperature only works while {self.entity_id} follows "
                "a clock program. Choose a schedule preset first."
            )
        min_temp, max_temp = self.min_temp, self.max_temp
        if min_temp is not None and max_temp is not None and not (
            min_temp <= temperature <= max_temp
        ):
            raise ServiceValidationError(
                f"{temperature} °C is outside the zone's range ({min_temp} to {max_temp} °C)"
            )

        end_time = (dt_util.utcnow() + duration).replace(microsecond=0)
        _LOGGER.debug(
            "Setting temporary temperature %s until %s for %s",
            temperature,
            end_time,
            self.climate_zone_id,
        )
        await self.api.async_set_temporary_override(
            self.climate_zone_id, temperature, end_time
        )
        await self.coordinator.async_request_refresh()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new HVAC operating mode.

        For HEAT and COOL we use the operating mode API on the appliance.
        For OFF we use the anti-frost API on the zone.
        """
        _LOGGER.debug("Setting HVAC mode to %s", hvac_mode)
        if hvac_mode in (HVACMode.HEAT, HVACMode.COOL):
            mode_payload = HVAC_MODE_TO_OPERATING_MODE[hvac_mode]
            # Only change the appliance-wide operating mode (which affects every
            # zone) when it is not already in the requested heating/cooling mode.
            appliance_data = self.coordinator.get_by_id(self.appliance_id)
            if (
                appliance_data is None
                or OPERATING_MODE_TO_HVAC_MODE.get(appliance_data.get("operatingMode"))
                != hvac_mode
            ):
                await self.api.async_set_operating_mode(self.appliance_id, mode_payload)

            # The appliance operating mode does not take the zone out of
            # anti-frost, so resume the zone's schedule when it is turned off.
            zone_data = self._data
            if zone_data is not None and zone_data.get("zoneMode") == "FrostProtection":
                program = zone_data.get("activeHeatingClimateTimeProgramNumber")
                await self.api.async_set_schedule(
                    self.climate_zone_id, program if program in (1, 2, 3) else 1
                )
        elif hvac_mode == HVACMode.OFF:
            appliance_data = self.coordinator.get_by_id(self.appliance_id) or {}
            if appliance_data.get("operatingMode") == "Off":
                # The zone is off already, and any zone mode command makes the
                # cloud switch the whole appliance back on.
                _LOGGER.debug("Appliance is off, not sending a zone command")
                return
            await self.api.async_set_off(self.climate_zone_id)
        else:
            raise ServiceValidationError(f"Unsupported HVAC mode: {hvac_mode}")

        self._requested_hvac_mode = hvac_mode
        self._requested_hvac_mode_expires = (
            time.monotonic() + OPTIMISTIC_HVAC_MODE_TIMEOUT
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        """Turn the zone on, keeping the appliance's current heating/cooling mode."""
        appliance_data = self.coordinator.get_by_id(self.appliance_id) or {}
        hvac_mode = OPERATING_MODE_TO_HVAC_MODE.get(
            appliance_data.get("operatingMode"), HVACMode.HEAT
        )
        if hvac_mode == HVACMode.OFF:
            hvac_mode = HVACMode.HEAT
        await self.async_set_hvac_mode(hvac_mode)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set new preset mode.

        'manual' calls the manual API with the current target temperature.
        'schedule1/2/3' calls the schedule API with the corresponding program id.
        """
        _LOGGER.debug("Setting preset mode to %s", preset_mode)
        preset_mode = preset_mode.lower()
        if preset_mode not in ALLOWED_PRESET_MODES:
            raise ServiceValidationError(f"Unknown preset mode: {preset_mode}")

        # Any zone mode command makes the cloud switch the whole appliance from
        # "Off" to heating/cooling, so a preset change would silently turn the
        # system back on. Require an explicit turn-on instead.
        appliance_data = self.coordinator.get_by_id(self.appliance_id) or {}
        if appliance_data.get("operatingMode") == "Off":
            raise ServiceValidationError(
                "The appliance is switched off. Turn it on first (climate "
                "turn on or the Operating Mode select), then choose a preset; "
                "changing the preset now would switch the whole system on."
            )

        if preset_mode == "manual":
            if (setpoint := self._setpoint()) is None:
                raise ServiceValidationError(
                    f"{self.entity_id} has no target temperature to hold. Turn it on first."
                )
            await self.api.async_set_manual(self.climate_zone_id, setpoint)
        else:
            heating_program = int(preset_mode[-1])
            await self.api.async_set_schedule(self.climate_zone_id, heating_program)

        await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator.

        Once new data is fetched, clear the optimistic HVAC mode override if
        the reported state now matches what was requested, or if the API has
        not caught up within the timeout.
        """
        if self._requested_hvac_mode is not None and (
            self._reported_hvac_mode() == self._requested_hvac_mode
            or time.monotonic() >= self._requested_hvac_mode_expires
        ):
            self._requested_hvac_mode = None

        super()._handle_coordinator_update()
