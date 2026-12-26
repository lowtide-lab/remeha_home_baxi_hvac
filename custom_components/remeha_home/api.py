"""API for Remeha Home bound to Home Assistant OAuth."""

import asyncio
import base64
import datetime as dt
import hashlib
import json
import logging
import secrets
import urllib.parse
from json import JSONDecodeError

from aiohttp import ClientError, ClientResponse, ClientResponseError, ClientSession

from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.config_entry_oauth2_flow import (
    AbstractOAuth2Implementation,
    OAuth2Session,
)
import homeassistant.util.dt as dt_util

from .const import DOMAIN, API_SUBSCRIPTION_KEY

_LOGGER = logging.getLogger(__name__)

# Seconds to wait for a request made by a user action.
ACTION_TIMEOUT = 30


class RemehaHomeAPI:
    """Provide Remeha Home authentication tied to an OAuth2 based config entry."""

    def __init__(
        self,
        oauth_session: OAuth2Session = None,
    ) -> None:
        """Initialize Remeha Home auth."""
        self._oauth_session = oauth_session

    async def async_get_access_token(self) -> str:
        """Return a valid access token."""
        if not self._oauth_session.valid_token:
            await self._oauth_session.async_ensure_token_valid()

        return self._oauth_session.token["access_token"]

    async def _async_api_request(self, method: str, path: str, **kwargs):
        headers = kwargs.pop("headers", {})
        return await self._oauth_session.async_request(
            method,
            "https://api.bdrthermea.net/Mobile/api" + path,
            **kwargs,
            headers={
                **headers,
                "Ocp-Apim-Subscription-Key": API_SUBSCRIPTION_KEY,
            },
        )

    async def _async_action_request(
        self, method: str, path: str, **kwargs
    ) -> ClientResponse:
        """Make a request for a user action, raising errors the UI can show.

        The coordinator's own reads use _async_api_request instead, because it
        handles aiohttp errors itself.
        """
        try:
            async with asyncio.timeout(ACTION_TIMEOUT):
                response = await self._async_api_request(method, path, **kwargs)
                if response.status >= 400:
                    _LOGGER.debug(
                        "%s %s returned %s: %s",
                        method,
                        path,
                        response.status,
                        (await response.text())[:500],
                    )
                response.raise_for_status()
        except ConfigEntryAuthFailed:
            raise
        except ClientResponseError as err:
            raise HomeAssistantError(
                f"Remeha Home refused the request (HTTP {err.status})"
            ) from err
        except TimeoutError as err:
            raise HomeAssistantError(
                "Remeha Home did not answer in time; the change may not have been applied"
            ) from err
        except ClientError as err:
            raise HomeAssistantError(f"Could not reach Remeha Home: {err}") from err
        return response

    async def async_set_operating_mode(self, appliance_id: str, mode: str) -> None:
        """Set the operating mode for an appliance.

        HVACMode.HEAT: mode should be "AutomaticCoolingHeating"
        HVACMode.COOL: mode should be "ForcedCooling"
        """
        await self._async_action_request(
            "POST",
            f"/appliances/{appliance_id}/operatingmode",
            json={"operatingMode": mode},
        )

    async def async_set_manual(self, climate_zone_id: str, setpoint: float):
        """Set a climate zone to manual mode with a specific temperature setpoint.

        (This is now a preset.)
        """
        await self._async_action_request(
            "POST",
            f"/climate-zones/{climate_zone_id}/modes/manual",
            json={
                "roomTemperatureSetPoint": setpoint,
            },
        )

    async def async_set_schedule(self, climate_zone_id: str, heating_program_id: int):
        """Set a climate zone to schedule mode.

        The heating program id can be 1, 2 or 3 for Schedule1, Schedule2 or Schedule3.
        """
        await self._async_action_request(
            "POST",
            f"/climate-zones/{climate_zone_id}/modes/schedule",
            json={
                "heatingProgramId": heating_program_id,
            },
        )

    async def async_set_off(self, climate_zone_id: str):
        """Set a climate zone to off (anti-frost mode)."""
        await self._async_action_request(
            "POST",
            f"/climate-zones/{climate_zone_id}/modes/anti-frost",
        )

    async def async_set_temporary_override(
        self,
        climate_zone_id: str,
        setpoint: float,
        end_time: dt.datetime | None = None,
    ):
        """Override the clock program of a climate zone with another setpoint.

        Without an end time the override lasts until the next switch point of the
        clock program. With one, the appliance ends it at that time by itself.
        The end time is sent in UTC, as the API reports temporaryOverride.endTime.
        """
        payload: dict = {"roomTemperatureSetPoint": setpoint}
        if end_time is not None:
            payload["endTime"] = end_time.astimezone(dt.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        await self._async_action_request(
            "POST",
            f"/climate-zones/{climate_zone_id}/modes/temporary-override",
            json=payload,
        )

    async def async_set_fireplace_mode(self, climate_zone_id: str, active: bool) -> None:
        """Enable or disable fireplace mode for a climate zone."""
        await self._async_action_request(
            "POST",
            f"/climate-zones/{climate_zone_id}/modes/fireplacemode",
            json={"fireplaceModeActive": active},
        )

    async def async_get_dashboard(self) -> dict:
        """Return the Remeha Home dashboard JSON."""
        # Add a timestamp to the request to prevent caching
        timestamp = int(dt_util.now().timestamp())
        response = await self._async_api_request(
            "GET", f"/homes/dashboard?t={timestamp}"
        )
        response.raise_for_status()
        return await response.json()

    async def async_set_holiday(self, appliance_id: str, start: str, end: str) -> None:
        """Set the appliance holiday period (UTC timestamps; the cloud keeps dates).

        Start and end in the past clear the holiday.
        """
        await self._async_action_request(
            "POST",
            f"/appliances/{appliance_id}/holidayschedule",
            json={"holidayModeStartTime": start, "holidayModeEndTime": end},
        )

    async def async_negotiate_signalr(self) -> dict:
        """Negotiate a SignalR connection for push updates.

        Returns the Azure SignalR ``url`` and the client ``accessToken``. The
        request has no body, the same as the official app sends.
        """
        response = await self._async_api_request("POST", "/homes/signalr/negotiate")
        response.raise_for_status()
        return await response.json()

    async def async_get_appliance_technical_information(
        self, appliance_id: str
    ) -> dict:
        """Get technical information for an appliance."""
        response = await self._async_api_request(
            "GET",
            f"/appliances/{appliance_id}/technicaldetails",
        )
        response.raise_for_status()
        return await response.json()

    async def async_get_active_errors(self, appliance_id: str) -> list:
        """Get the list of currently active errors for an appliance."""
        response = await self._async_api_request(
            "GET",
            f"/appliances/{appliance_id}/activeerrors",
        )
        response.raise_for_status()
        return await response.json()

    async def async_get_consumption_data_for_today(self, appliance_id: str) -> dict:
        """Get consumption data for an appliance for today."""
        today = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
        end_of_today = today + dt.timedelta(hours=23, minutes=59, seconds=59)

        today_string = today.strftime("%Y-%m-%d %H:%M:%S.%fZ")
        end_of_today_string = end_of_today.strftime("%Y-%m-%d %H:%M:%S.%fZ")

        response = await self._async_api_request(
            "GET",
            f"/appliances/{appliance_id}/energyconsumption/daily?startDate={today_string}&endDate={end_of_today_string}",
        )
        response.raise_for_status()
        return await response.json()

    async def async_get_consumption_data_for_range(
        self, appliance_id: str, start_date: dt.date, end_date: dt.date
    ) -> dict:
        """Get daily consumption rows for an inclusive range of local dates."""
        response = await self._async_api_request(
            "GET",
            f"/appliances/{appliance_id}/energyconsumption/daily",
            params={
                "startDate": f"{start_date.isoformat()}T00:00:00.000Z",
                "endDate": f"{end_date.isoformat()}T23:59:59.999Z",
            },
        )
        response.raise_for_status()
        return await response.json()

    async def async_set_hot_water_boost(self, hot_water_zone_id: str) -> None:
        """Activate Boost mode for a given hot water zone.

        Boost mode boosts the hot water to the comfort target set point for 30 minutes.
        Note: This mode can only be activated when the hot water zone is in Scheduled mode.
        """
        await self._async_action_request(
            "POST", f"/hot-water-zones/{hot_water_zone_id}/modes/boost"
        )

    async def async_set_hot_water_schedule(self, hot_water_zone_id: str) -> None:
        """Activate Scheduled mode for a given hot water zone."""
        await self._async_action_request(
            "POST", f"/hot-water-zones/{hot_water_zone_id}/modes/schedule"
        )

    async def async_set_hot_water_comfort(self, hot_water_zone_id: str) -> None:
        """Activate Comfort mode for a given hot water zone.

        This mode uses the continuous comfort endpoint.
        """
        await self._async_action_request(
            "POST", f"/hot-water-zones/{hot_water_zone_id}/modes/continuous-comfort"
        )

    async def async_set_hot_water_eco(self, hot_water_zone_id: str) -> None:
        """Activate Eco mode for a given hot water zone.

        This sets the mode to anti-frost (eco) mode.
        """
        await self._async_action_request(
            "POST", f"/hot-water-zones/{hot_water_zone_id}/modes/anti-frost"
        )

    async def async_set_hot_water_comfort_setpoint(self, hot_water_zone_id: str, temperature: float) -> None:
        """Set a new comfort setpoint temperature for a hot water zone."""
        await self._async_action_request(
            "POST",
            f"/hot-water-zones/{hot_water_zone_id}/comfort-setpoint",
            json={"comfortSetpoint": temperature},
        )

    async def async_set_hot_water_reduced_setpoint(self, hot_water_zone_id: str, temperature: float) -> None:
        """Set a new reduced (eco) setpoint temperature for a hot water zone."""
        await self._async_action_request(
            "POST",
            f"/hot-water-zones/{hot_water_zone_id}/reduced-setpoint",
            json={"reducedSetpoint": temperature},
        )

    async def _async_get_json(self, path: str):
        """GET a path and return the decoded JSON body."""
        response = await self._async_api_request("GET", path)
        response.raise_for_status()
        return await response.json()

    async def async_get_heating_curve(self, climate_zone_id: str) -> dict:
        """Get the heating curve (slope, base setpoint, limits) of a climate zone."""
        return await self._async_get_json(f"/climate-zones/{climate_zone_id}/heating-curve")

    async def async_set_heating_curve(
        self, climate_zone_id: str, slope: float, base_setpoint: float
    ) -> None:
        """Set the heating curve of a climate zone."""
        await self._async_action_request(
            "POST",
            f"/climate-zones/{climate_zone_id}/heating-curve",
            json={"slope": slope, "baseSetpoint": base_setpoint},
        )

    async def async_get_activities(self, climate_zone_id: str) -> list:
        """Get the heating and cooling activity (schedule preset) temperatures."""
        return await self._async_get_json(f"/climate-zones/{climate_zone_id}/activities")

    async def async_set_activities(self, climate_zone_id: str, activities: list) -> None:
        """Replace the activity temperatures of a climate zone.

        Each item needs activityNumber, type ("Heating"/"Cooling"), name and
        temperature; send the full list as returned by async_get_activities.
        """
        await self._async_action_request(
            "PUT",
            f"/climate-zones/{climate_zone_id}/activities",
            json=[
                {
                    "activityNumber": activity["activityNumber"],
                    "type": activity["type"],
                    "name": activity.get("name") or "",
                    "temperature": activity["temperature"],
                }
                for activity in activities
            ],
        )

    async def async_get_climate_time_program(
        self, climate_zone_id: str, program_type: str, program_number: int
    ) -> dict:
        """Get a climate zone time program ("heating" 1-3 or "cooling" 1)."""
        response = await self._async_action_request(
            "GET",
            f"/climate-zones/{climate_zone_id}/time-programs/{program_type}/{program_number}",
        )
        return await response.json()

    async def async_set_climate_time_program(
        self,
        climate_zone_id: str,
        program_type: str,
        program_number: int,
        switch_points: list,
    ) -> None:
        """Replace the switch points of a climate zone time program."""
        await self._async_action_request(
            "PUT",
            f"/climate-zones/{climate_zone_id}/time-programs/{program_type}/{program_number}",
            json={"switchPoints": switch_points},
        )

    async def async_get_hot_water_time_program(self, hot_water_zone_id: str) -> dict:
        """Get the hot water time program (the API only has program 1)."""
        response = await self._async_action_request(
            "GET", f"/hot-water-zones/{hot_water_zone_id}/time-programs/1"
        )
        return await response.json()

    async def async_set_hot_water_time_program(
        self, hot_water_zone_id: str, switch_points: list
    ) -> None:
        """Replace the switch points of the hot water time program."""
        await self._async_action_request(
            "PUT",
            f"/hot-water-zones/{hot_water_zone_id}/time-programs/1",
            json={"switchPoints": switch_points},
        )

    async def async_set_preheat(self, appliance_id: str, enabled_by_zone: dict[str, bool]) -> None:
        """Set pre-heat for the climate zones of an appliance.

        The body lists every climate zone of the appliance (zone id -> enabled),
        so callers must pass the current value of each zone they do not change.
        """
        await self._async_action_request(
            "POST",
            f"/appliances/{appliance_id}/preheat",
            json={
                "climateZones": [
                    {"climateZoneId": zone_id, "preHeatEnabled": enabled}
                    for zone_id, enabled in enabled_by_zone.items()
                ]
            },
        )


class RemehaHomeAuthFailed(Exception):
    """Error to indicate that authentication failed."""


class RemehaHomeLoginError(Exception):
    """Error to indicate that the login flow returned an unexpected response."""


class RemehaHomeOAuth2Implementation(AbstractOAuth2Implementation):
    """Custom OAuth2 implementation for the Remeha Home integration."""

    def __init__(self, session: ClientSession) -> None:
        """Create a Remeha Home OAuth2 implementation."""
        self._session = session

    @property
    def name(self) -> str:
        """Name of the implementation."""
        return "Remeha Home"

    @property
    def domain(self) -> str:
        """Domain that is providing the implementation."""
        return DOMAIN

    async def async_resolve_external_data(self, external_data) -> dict:
        """Resolve external data to tokens."""
        email = external_data["email"]
        password = external_data["password"]

        # Generate a random state and code challenge
        random_state = secrets.token_urlsafe()
        code_challenge = secrets.token_urlsafe(64)
        code_challenge_sha256 = (
            base64.urlsafe_b64encode(
                hashlib.sha256(code_challenge.encode("ascii")).digest()
            )
            .decode("ascii")
            .rstrip("=")
        )

        async with asyncio.timeout(60):
            # Request the login page starting a new login transaction
            response = await self._session.get(
                "https://remehalogin.bdrthermea.net/bdrb2cprod.onmicrosoft.com/oauth2/v2.0/authorize",
                params={
                    "response_type": "code",
                    "client_id": "6ce007c6-0628-419e-88f4-bee2e6418eec",
                    "redirect_uri": "com.b2c.remehaapp://login-callback",
                    "scope": "openid https://bdrb2cprod.onmicrosoft.com/iotdevice/user_impersonation offline_access",
                    "state": random_state,
                    "code_challenge": code_challenge_sha256,
                    "code_challenge_method": "S256",
                    "p": "B2C_1A_RPSignUpSignInNewRoomV3.1",
                    "brand": "remeha",
                    "lang": "en",
                    "nonce": "defaultNonce",
                    "prompt": "login",
                    "signUp": "False",
                },
            )
            response.raise_for_status()

            # Find the request id from the headers and package it up in base64 encoded json
            request_id = response.headers.get("x-request-id")
            if request_id is None:
                raise RemehaHomeLoginError("Login page did not return a request id")
            state_properties_json = f'{{"TID":"{request_id}"}}'.encode("ascii")
            state_properties = (
                base64.urlsafe_b64encode(state_properties_json)
                .decode("ascii")
                .rstrip("=")
            )

            # Find the CSRF token in the "x-ms-cpim-csrf" header
            csrf_token = next(
                (
                    cookie.value
                    for cookie in self._session.cookie_jar
                    if (
                        cookie.key == "x-ms-cpim-csrf"
                        and cookie["domain"] == "remehalogin.bdrthermea.net"
                    )
                ),
                None,
            )
            if csrf_token is None:
                raise RemehaHomeLoginError("Login page did not set a CSRF cookie")

            # Post the user credentials to authenticate
            response = await self._session.post(
                "https://remehalogin.bdrthermea.net/bdrb2cprod.onmicrosoft.com/B2C_1A_RPSignUpSignInNewRoomv3.1/SelfAsserted",
                params={
                    "tx": "StateProperties=" + state_properties,
                    "p": "B2C_1A_RPSignUpSignInNewRoomv3.1",
                },
                headers={
                    "x-csrf-token": csrf_token,
                },
                data={
                    "request_type": "RESPONSE",
                    "signInName": email,
                    "password": password,
                },
            )
            response.raise_for_status()
            try:
                response_json = json.loads(await response.text())
            except JSONDecodeError as err:
                _LOGGER.warning(
                    "Remeha Home authentication returned an unexpected non-JSON response"
                )
                raise RemehaHomeAuthFailed from err
            if response_json.get("status") != "200":
                raise RemehaHomeAuthFailed

            # Request the authentication complete callback
            response = await self._session.get(
                "https://remehalogin.bdrthermea.net/bdrb2cprod.onmicrosoft.com/B2C_1A_RPSignUpSignInNewRoomv3.1/api/CombinedSigninAndSignup/confirmed",
                params={
                    "rememberMe": "false",
                    "csrf_token": csrf_token,
                    "tx": "StateProperties=" + state_properties,
                    "p": "B2C_1A_RPSignUpSignInNewRoomv3.1",
                },
                allow_redirects=False,
            )
            response.raise_for_status()

            # Parse the callback url for the authorization code
            location = response.headers.get("location")
            if location is None:
                raise RemehaHomeLoginError("Login did not redirect to the callback url")
            parsed_callback_url = urllib.parse.urlparse(location)
            query_string_dict = urllib.parse.parse_qs(parsed_callback_url.query)
            if "code" not in query_string_dict:
                raise RemehaHomeLoginError("Callback url has no authorization code")
            authorization_code = query_string_dict["code"][0]

            # Request a new token with the authorization code
            grant_params = {
                "grant_type": "authorization_code",
                "code": authorization_code,
                "redirect_uri": "com.b2c.remehaapp://login-callback",
                "code_verifier": code_challenge,
                "client_id": "6ce007c6-0628-419e-88f4-bee2e6418eec",
            }
            return await self._async_request_new_token(grant_params)

    async def _async_refresh_token(self, token: dict) -> dict:
        """Refresh a token."""
        grant_params = {
            "grant_type": "refresh_token",
            "refresh_token": token["refresh_token"],
            "client_id": "6ce007c6-0628-419e-88f4-bee2e6418eec",
        }
        return await self._async_request_new_token(grant_params)

    async def async_generate_authorize_url(self, flow_id: str) -> str:
        """Generate a url for the user to authorize."""
        return ""

    async def _async_request_new_token(self, grant_params):
        """Call the OAuth2 token endpoint with specific grant parameters."""
        async with asyncio.timeout(30), self._session.post(
            "https://remehalogin.bdrthermea.net/bdrb2cprod.onmicrosoft.com/oauth2/v2.0/token?p=B2C_1A_RPSignUpSignInNewRoomV3.1",
            data=grant_params,
            allow_redirects=True,
        ) as response:
            # NOTE: The OAuth2 token request sometimes returns a "400 Bad Request" response. The root cause of this
            #       problem has not been found, but this workaround allows you to reauthenticate at least. Otherwise
            #       Home Assistant would get stuck on refreshing the token forever.
            if response.status == 400:
                response_json = await response.json(content_type=None)
                _LOGGER.error(
                    "OAuth2 token request returned '400 Bad Request': %s",
                    response_json.get("error_description", response_json),
                )
                raise ConfigEntryAuthFailed

            response.raise_for_status()
            response_json = await response.json(content_type=None)

        return response_json
