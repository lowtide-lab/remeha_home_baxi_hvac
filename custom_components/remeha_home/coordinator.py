"""Coordinator for fetching the Remeha Home data."""

import asyncio
import logging
import time
from datetime import timedelta

from aiohttp.client_exceptions import ClientError, ClientResponseError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
import homeassistant.util.dt as dt_util

from .api import RemehaHomeAPI
from .const import DEFAULT_CONSUMPTION_DATA, DOMAIN

_LOGGER = logging.getLogger(__name__)

# Home Assistant 2026.10 replaced the `via_device` identifier tuple with
# `via_device_id`, the parent's device registry id; older versions only accept
# `via_device`.
SUPPORTS_VIA_DEVICE_ID = "via_device_id" in DeviceInfo.__annotations__

# Keep showing the last data while the dashboard can't be fetched for this many
# seconds. One slow answer from the cloud would otherwise make every entity
# unavailable until the next poll, and actions called in that minute are skipped.
STALE_DATA_SECONDS = 180

# Zone settings change rarely, so they are fetched every 15 minutes; after a
# failed request they are retried sooner.
ZONE_SETTINGS_INTERVAL = timedelta(minutes=14, seconds=45)
RETRY_INTERVAL = timedelta(minutes=2)

UNKNOWN_GATEWAY = {
    "name": "Unknown",
    "hardwareVersion": "Unknown",
    "softwareVersion": "Unknown",
}


class RemehaHomeUpdateCoordinator(DataUpdateCoordinator):
    """Remeha Home update coordinator."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: RemehaHomeAPI
    ) -> None:
        """Initialize Remeha Home update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=60),
        )
        self.api = api
        self.items = {}
        self.device_info = {}
        self.parent_appliance = {}
        self.appliance_device_ids = {}
        self.technical_info = {}
        self.appliance_consumption_data = {}
        self.appliance_last_consumption_data_update = {}
        self.appliance_active_errors = {}
        self.zone_settings = {}
        self.zone_settings_last_update = {}
        self.zone_settings_next_update = {}
        self.technical_info_next_try = {}
        self.failed_polls = 0
        self.last_poll_error: str | None = None
        self._last_success: float | None = None
        self._gateway_warnings: set[str] = set()

    async def _async_update_zone_settings(self, climate_zone_id: str, now) -> dict:
        """Refresh a zone's heating curve and activity temperatures when due.

        These change rarely and are not part of the dashboard, so they are
        fetched every 15 minutes and right after a change made from HA.
        """
        next_update = self.zone_settings_next_update.get(climate_zone_id)
        if next_update is not None and now < next_update:
            return self.zone_settings.get(climate_zone_id, {})

        failed = False
        settings = dict(self.zone_settings.get(climate_zone_id, {}))
        for key, fetch in (
            ("heatingCurve", self.api.async_get_heating_curve),
            ("activities", self.api.async_get_activities),
        ):
            try:
                async with asyncio.timeout(15):
                    settings[key] = await fetch(climate_zone_id)
            except ClientResponseError as err:
                if err.status == 401:
                    raise ConfigEntryAuthFailed from err
                failed = True
                _LOGGER.warning(
                    "Failed to request %s for climate zone %s: %s",
                    key,
                    climate_zone_id,
                    err,
                )
            except (TimeoutError, ClientError) as err:
                failed = True
                _LOGGER.warning(
                    "Failed to request %s for climate zone %s: %s",
                    key,
                    climate_zone_id,
                    _error_text(err),
                )

        self.zone_settings[climate_zone_id] = settings
        if failed:
            self.zone_settings_next_update[climate_zone_id] = now + RETRY_INTERVAL
        else:
            self.zone_settings_last_update[climate_zone_id] = now
            self.zone_settings_next_update[climate_zone_id] = (
                now + ZONE_SETTINGS_INTERVAL
            )
        return settings

    def invalidate_zone_settings(self, climate_zone_id: str) -> None:
        """Force the zone settings to be fetched on the next refresh."""
        self.zone_settings_next_update.pop(climate_zone_id, None)

    async def _async_update_active_errors(self, appliance_id: str) -> list | None:
        """Refresh the active errors, keeping the last known list on failure."""
        try:
            async with asyncio.timeout(15):
                errors = await self.api.async_get_active_errors(appliance_id)
            if not isinstance(errors, list):
                _LOGGER.warning(
                    "Unexpected active errors response for appliance %s: %s",
                    appliance_id,
                    errors,
                )
            else:
                if errors != self.appliance_active_errors.get(appliance_id):
                    _LOGGER.debug(
                        "Active errors for appliance %s: %s", appliance_id, errors
                    )
                self.appliance_active_errors[appliance_id] = errors
        except ClientResponseError as err:
            if err.status == 401:
                raise ConfigEntryAuthFailed from err
            _LOGGER.warning(
                "Failed to request active errors for appliance %s: %s",
                appliance_id,
                err,
            )
        except (TimeoutError, ClientError) as err:
            _LOGGER.warning(
                "Failed to request active errors for appliance %s: %s",
                appliance_id,
                err,
            )

        return self.appliance_active_errors.get(appliance_id)

    @staticmethod
    def _producers_by_key(consumption_data: dict | None) -> dict:
        """Index the per-producer statistics by '<producerType>_<instance>'."""
        statistics = (consumption_data or {}).get("producerPerformanceStatistics")
        producers = (statistics or {}).get("producers") or []
        result = {}
        for producer in producers:
            producer_type = producer.get("producerType")
            if not producer_type:
                continue
            instance = producer.get("instanceWithinDevice") or 1
            result[f"{producer_type}_{instance}"] = producer
        return result

    async def _async_get_technical_info(self, appliance: dict, now) -> dict:
        """Return cached technical info, falling back to safe defaults.

        Defaults are not cached: a failed request is retried, and the devices
        are updated once it succeeds.
        """
        appliance_id = appliance["applianceId"]
        if appliance_id in self.technical_info:
            return self.technical_info[appliance_id]
        next_try = self.technical_info_next_try.get(appliance_id)
        if next_try is not None and now < next_try:
            return self._default_technical_info(appliance)

        try:
            async with asyncio.timeout(15):
                self.technical_info[appliance_id] = (
                    await self.api.async_get_appliance_technical_information(
                        appliance_id
                    )
                )
                _LOGGER.debug(
                    "Requested technical information for appliance %s: %s",
                    appliance_id,
                    self.technical_info[appliance_id],
                )
        except ClientResponseError as err:
            if err.status == 401:
                raise ConfigEntryAuthFailed from err
            _LOGGER.warning(
                "Failed to request technical information for appliance %s: %s",
                appliance_id,
                err,
            )
        except (TimeoutError, ClientError) as err:
            _LOGGER.warning(
                "Failed to request technical information for appliance %s: %s",
                appliance_id,
                _error_text(err),
            )

        if appliance_id not in self.technical_info:
            self.technical_info_next_try[appliance_id] = now + RETRY_INTERVAL
            return self._default_technical_info(appliance)
        return self.technical_info[appliance_id]

    def _gateway_info(self, appliance_id: str, technical_info: dict) -> dict:
        """Return the gateway details used for the zone devices.

        This assumes that all climate zones of an appliance share one gateway.
        """
        gateways = technical_info.get("internetConnectedGateways") or []
        if len(gateways) != 1 and (
            appliance_id in self.technical_info
            and appliance_id not in self._gateway_warnings
        ):
            self._gateway_warnings.add(appliance_id)
            _LOGGER.warning(
                "Appliance %s reports %d gateways instead of one; using %s",
                appliance_id,
                len(gateways),
                "the first one" if gateways else "unknown values",
            )
        return gateways[0] if gateways else UNKNOWN_GATEWAY

    async def _async_update_consumption_data(
        self, appliance_id: str, now
    ) -> dict | None:
        """Refresh appliance consumption data when due."""
        if appliance_id in self.appliance_last_consumption_data_update and (
            now - self.appliance_last_consumption_data_update[appliance_id]
            < timedelta(minutes=14, seconds=45)
        ):
            return self._consumption_data_for_today(appliance_id, now)

        try:
            async with asyncio.timeout(20):
                consumption_data = (
                    await self.api.async_get_consumption_data_for_today(appliance_id)
                )
            _LOGGER.debug(
                "Requested consumption data for appliance %s: %s",
                appliance_id,
                consumption_data,
            )
            data = consumption_data.get("data") or []
            if data:
                self.appliance_consumption_data[appliance_id] = data[0]
            else:
                _LOGGER.debug(
                    "No consumption data found for appliance %s", appliance_id
                )
                self.appliance_consumption_data.pop(appliance_id, None)

            self.appliance_last_consumption_data_update[appliance_id] = now
        except ClientResponseError as err:
            if err.status == 401:
                raise ConfigEntryAuthFailed from err
            _LOGGER.warning(
                "Failed to request consumption data for appliance %s: %s",
                appliance_id,
                err,
            )
        except (TimeoutError, ClientError) as err:
            _LOGGER.warning(
                "Failed to request consumption data for appliance %s: %s",
                appliance_id,
                err,
            )

        return self._consumption_data_for_today(appliance_id, now)

    def _consumption_data_for_today(self, appliance_id: str, now) -> dict | None:
        """Return the cached daily row, or None if it belongs to an earlier day.

        Daily rows are labelled with their local date (e.g.
        "2026-10-24T18:00:00+00:00" for 24 Oct). If the request fails around
        midnight, the cache still holds yesterday's row; exposing it after
        midnight would make the daily totals look like they never reset.
        """
        data = self.appliance_consumption_data.get(appliance_id)
        if data is None:
            return None
        timestamp = data.get("timeStamp")
        if isinstance(timestamp, str) and not self._is_today(timestamp, now):
            _LOGGER.debug(
                "Dropping consumption data for %s from %s", appliance_id, timestamp
            )
            self.appliance_consumption_data.pop(appliance_id, None)
            return None
        return data

    @staticmethod
    def _is_today(timestamp: str, now) -> bool:
        """Return True if a daily row's timestamp belongs to today's local date.

        Finished days are stamped at midnight UTC of their date, while the row
        for the current day can carry a UTC report time, which reads as the
        previous date between local midnight and UTC midnight. Accept either.
        """
        today = now.date().isoformat()
        if timestamp[:10] == today:
            return True
        parsed = dt_util.parse_datetime(timestamp)
        return parsed is not None and dt_util.as_local(parsed).date().isoformat() == today

    @staticmethod
    def _default_technical_info(appliance: dict) -> dict:
        """Return safe technical info when the optional endpoint is unavailable."""
        return {
            "applianceName": appliance.get("applianceName") or "Unknown",
            "internetConnectedGateways": [],
        }

    async def _async_update_data(self):
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        try:
            async with asyncio.timeout(45):
                data = await self.api.async_get_dashboard()
                _LOGGER.debug("Requested dashboard information: %s", data)
        except ConfigEntryAuthFailed:
            # Newer Home Assistant versions raise an error for a rejected token
            # refresh that is also a ClientResponseError; never treat it as a blip.
            raise
        except (TimeoutError, ClientError) as err:
            # Raising ConfigEntryAuthFailed will cancel future updates
            # and start a config flow with SOURCE_REAUTH (async_step_reauth)
            if isinstance(err, ClientResponseError) and err.status == 401:
                raise ConfigEntryAuthFailed from err
            return self._data_after_failed_poll(err)

        if self.failed_polls:
            _LOGGER.debug("Dashboard is back after %d failed polls", self.failed_polls)
        self.failed_polls = 0
        self._last_success = time.monotonic()

        # Save the current time (timezone-aware) for appliance usage data updates
        now = dt_util.now()
        items = {}
        device_info = {}
        parent_appliance = {}

        for appliance in data.get("appliances", []):
            appliance_id = appliance["applianceId"]
            items[appliance_id] = appliance

            technical_info = await self._async_get_technical_info(appliance, now)
            consumption_data = await self._async_update_consumption_data(
                appliance_id, now
            )

            # Get the cached consumption data for the appliance or use default values
            appliance["consumptionData"] = (
                consumption_data.copy()
                if consumption_data
                else DEFAULT_CONSUMPTION_DATA.copy()
            )
            appliance["producers"] = self._producers_by_key(consumption_data)
            appliance["activeErrors"] = await self._async_update_active_errors(
                appliance_id
            )

            device_info[appliance_id] = {
                "identifiers": {(DOMAIN, appliance_id)},
                "name": (appliance.get("houseName") or "Remeha Home").strip(),
                "manufacturer": "Remeha",
                "model": technical_info.get("applianceName", "Unknown"),
            }
            gateway_info = self._gateway_info(appliance_id, technical_info)

            for climate_zone in appliance.get("climateZones", []):
                climate_zone_id = climate_zone["climateZoneId"]
                items[climate_zone_id] = climate_zone
                climate_zone.update(
                    await self._async_update_zone_settings(climate_zone_id, now)
                )
                device_info[climate_zone_id] = {
                    "identifiers": {(DOMAIN, climate_zone_id)},
                    "name": (climate_zone.get("name") or "Climate Zone").strip(),
                    "manufacturer": "Remeha",
                    "model": gateway_info["name"],
                    "hw_version": gateway_info["hardwareVersion"],
                    "sw_version": gateway_info["softwareVersion"],
                }
                parent_appliance[climate_zone_id] = appliance_id

            for hot_water_zone in appliance.get("hotWaterZones", []):
                hot_water_zone_id = hot_water_zone["hotWaterZoneId"]
                items[hot_water_zone_id] = hot_water_zone
                device_info[hot_water_zone_id] = {
                    "identifiers": {(DOMAIN, hot_water_zone_id)},
                    "name": (hot_water_zone.get("name") or "Hot Water Zone").strip(),
                    "manufacturer": "Remeha",
                    "model": "Hot Water Zone",
                }
                parent_appliance[hot_water_zone_id] = appliance_id

        self.items = items
        self.device_info = device_info
        self.parent_appliance = parent_appliance
        self._async_update_late_devices()
        return data

    def _data_after_failed_poll(self, err: Exception) -> dict:
        """Return the last data after a failed poll, or fail when it is too old."""
        self.failed_polls += 1
        self.last_poll_error = f"{type(err).__name__}: {_error_text(err)}"
        if (
            self.data is None
            or self._last_success is None
            or time.monotonic() - self._last_success >= STALE_DATA_SECONDS
        ):
            raise UpdateFailed(
                f"Could not fetch the dashboard: {_error_text(err)}"
            ) from err
        _LOGGER.debug(
            "Could not fetch the dashboard, keeping the last data: %s",
            _error_text(err),
        )
        return self.data

    def _async_update_late_devices(self) -> None:
        """Fill in device details that were not available during setup."""
        for appliance_id in list(self.technical_info_next_try):
            if (
                appliance_id not in self.technical_info
                or appliance_id not in self.appliance_device_ids
            ):
                continue
            del self.technical_info_next_try[appliance_id]
            device_registry = dr.async_get(self.hass)
            for item_id, fields in self.device_info.items():
                if appliance_id in (item_id, self.parent_appliance.get(item_id)):
                    device_registry.async_get_or_create(
                        config_entry_id=self.config_entry.entry_id, **fields
                    )

    def get_by_id(self, item_id: str):
        """Return item with the specified item id."""
        return self.items.get(item_id)

    def async_register_appliance_devices(self) -> None:
        """Register the appliance devices so zone devices can link to them.

        Must run before the platforms are set up: a zone device's
        `via_device_id` has to refer to an already registered device.
        """
        device_registry = dr.async_get(self.hass)
        for appliance in self.data.get("appliances", []):
            appliance_id = appliance["applianceId"]
            device = device_registry.async_get_or_create(
                config_entry_id=self.config_entry.entry_id,
                **self.device_info[appliance_id],
            )
            self.appliance_device_ids[appliance_id] = device.id

    def get_device_info(self, item_id: str) -> DeviceInfo | None:
        """Return device info for the item with the specified id."""
        # device_info holds plain dicts: Home Assistant 2027.12 can no longer
        # unpack a DeviceInfo.
        fields = self.device_info.get(item_id)
        if fields is None:
            return None
        appliance_id = self.parent_appliance.get(item_id)
        if appliance_id is None:
            return DeviceInfo(**fields)

        if not SUPPORTS_VIA_DEVICE_ID:
            return DeviceInfo(**fields, via_device=(DOMAIN, appliance_id))
        if (device_id := self.appliance_device_ids.get(appliance_id)) is None:
            return DeviceInfo(**fields)
        return DeviceInfo(**fields, via_device_id=device_id)


def _error_text(err: Exception) -> str:
    """Return a readable error; a timeout has no message of its own."""
    return str(err) or ("timed out" if isinstance(err, TimeoutError) else type(err).__name__)
