"""Fixtures: a fake Remeha cloud behind the integration's HTTP requests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
import copy
import json
from pathlib import Path
import time
from unittest.mock import AsyncMock, patch

from aiohttp import ClientResponseError, RequestInfo
import pytest
from yarl import URL

from homeassistant.core import HomeAssistant

try:
    from pytest_homeassistant_custom_component.common import MockConfigEntry
except ImportError:  # Home Assistant core's own copy of the same helpers
    from pytest_homeassistant.common import MockConfigEntry

DOMAIN = "remeha_home"
FIXTURE = json.loads((Path(__file__).parent / "fixtures/cloud.json").read_text())

APPLIANCE = "00000000-0000-4000-8000-000000000001"
HOT_WATER = "00000000-0000-4000-8000-000000000002"
LIVING = "00000000-0000-4000-8000-000000000003"
UPSTAIRS = "00000000-0000-4000-8000-000000000004"


class FakeResponse:
    """The parts of an aiohttp response the integration uses."""

    def __init__(self, status: int, payload) -> None:
        """Create a response."""
        self.status = status
        self._payload = payload

    def raise_for_status(self) -> None:
        """Raise like aiohttp does."""
        if self.status >= 400:
            url = URL("https://api.example/path")
            raise ClientResponseError(
                RequestInfo(url, "GET", {}, url), (), status=self.status, message="error"
            )

    async def json(self, **_):
        """Return the decoded body."""
        return copy.deepcopy(self._payload)

    async def text(self) -> str:
        """Return the body as text."""
        return json.dumps(self._payload)


class FakeCloud:
    """Answers API requests and records the writes."""

    def __init__(self) -> None:
        """Start with a healthy system: Living heats in manual, Upstairs is off."""
        data = copy.deepcopy(FIXTURE)
        self.dashboard = data["dashboard"]
        self.appliance = self.dashboard["appliances"][0]
        self.living, self.upstairs = self.appliance["climateZones"]
        self.hot_water = self.appliance["hotWaterZones"][0]
        self.technical = data["technical_details"]
        self.zone_settings = data["zone_settings"]
        # path fragment -> HTTP status or exception to answer with
        self.fail: dict[str, int | Exception] = {}
        self.writes: list[tuple[str, dict | None]] = []
        self.requests: list[str] = []

    async def request(self, _api, method: str, path: str, **kwargs) -> FakeResponse:
        """Stand in for RemehaHomeAPI._async_api_request."""
        self.requests.append(path)
        for fragment, failure in self.fail.items():
            if fragment in path:
                if isinstance(failure, Exception):
                    raise failure
                return FakeResponse(failure, {"error": "nope"})
        if method != "GET":
            self.writes.append((path, kwargs.get("json")))
            return FakeResponse(200, None)
        return FakeResponse(200, self._read(path))

    def _read(self, path: str):
        if path.startswith("/homes/dashboard"):
            return self.dashboard
        if path.endswith("/technicaldetails"):
            return self.technical
        if path.endswith("/activeerrors"):
            return []
        if "/energyconsumption/" in path:
            return {"data": []}
        if path.endswith("/heating-curve"):
            return self.zone_settings[path.split("/")[2]]["heatingCurve"]
        if path.endswith("/activities"):
            return self.zone_settings[path.split("/")[2]]["activities"]
        if "/time-programs/" in path:
            return {"switchPoints": []}
        raise AssertionError(f"unexpected GET {path}")


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Let Home Assistant load the integration from custom_components."""


@pytest.fixture
def cloud():
    """Replace the cloud and the push connection."""
    fake = FakeCloud()

    async def request(api, method, path, **kwargs):
        return await fake.request(api, method, path, **kwargs)

    with (
        patch(
            "custom_components.remeha_home.api.RemehaHomeAPI._async_api_request", request
        ),
        patch(
            "custom_components.remeha_home.RemehaHomeSignalR.async_run", AsyncMock()
        ),
    ):
        yield fake


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry that is not set up yet."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "access",
                "refresh_token": "refresh",
                "expires_at": time.time() + 3600,
            },
        },
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture
async def coordinator(hass: HomeAssistant, cloud, entry) -> AsyncGenerator:
    """Set the integration up and return its coordinator."""
    await setup(hass, entry)
    return get_coordinator(hass, entry)


async def setup(hass: HomeAssistant, entry) -> None:
    """Set up the config entry."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def get_coordinator(hass: HomeAssistant, entry):
    """Return the coordinator of a loaded entry."""
    return hass.data[DOMAIN][entry.entry_id]["coordinator"]


async def refresh(hass: HomeAssistant, coordinator) -> None:
    """Poll once."""
    await coordinator.async_refresh()
    await hass.async_block_till_done()
