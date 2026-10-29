"""Tests that a get_devices timeout never prunes the device registry."""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from alexapy import AlexaAPI
from alexapy.errors import AlexapyTooManyRequestsError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_URL
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alexa_media.const import (
    CONF_EXCLUDE_DEVICES,
    CONF_INCLUDE_DEVICES,
    CONF_SCAN_INTERVAL,
    DATA_ALEXAMEDIA,
    DOMAIN,
)

EMAIL = "test@example.com"
DEVICE_SERIAL = "G090XXXXXXXXXXXX"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow Home Assistant to load the custom integration."""
    yield


class FakeAlexaLogin:
    """Network-free stand-in for alexapy.AlexaLogin."""

    def __init__(self, url, email, **kwargs):
        self.url = url
        self.email = email
        self.status = {}
        self.stats = {"login_timestamp": datetime(1, 1, 1), "api_calls": 0}
        self._session = None
        self.session = MagicMock(closed=False)
        self.close_requested = False
        self.access_token = None
        self.close = AsyncMock()
        self.save_cookiefile = AsyncMock()
        self.reset = AsyncMock()

    async def load_cookie(self):
        """Report that no cookie is stored."""
        return None

    async def login(self, cookies=None, **kwargs):
        """Log in successfully."""
        self.status["login_successful"] = True


@pytest.fixture
def amazon_api():
    """Patch the Amazon login layer and every Alexa API call the first refresh makes."""
    with (
        patch("custom_components.alexa_media.AlexaLogin", FakeAlexaLogin),
        patch(
            "custom_components.alexa_media.HTTP2EchoClient",
            MagicMock(return_value=MagicMock(async_run=AsyncMock())),
        ),
        patch.object(AlexaAPI, "get_devices", AsyncMock(return_value=[])) as devices,
        patch.object(AlexaAPI, "get_bluetooth", AsyncMock(return_value={})),
        patch.object(AlexaAPI, "get_device_preferences", AsyncMock(return_value={})),
        patch.object(AlexaAPI, "get_dnd_state", AsyncMock(return_value={})),
        patch.object(AlexaAPI, "get_notification_states", AsyncMock(return_value=[])),
        patch.object(AlexaAPI, "get_equalizer", AsyncMock(return_value=None)),
        patch.object(AlexaAPI, "get_authentication", AsyncMock(return_value={})),
        patch.object(AlexaAPI, "get_network_details", AsyncMock(return_value={})),
    ):
        yield devices


def _entry_with_registered_device(hass):
    """Add a config entry that already owns a device, as after a restart."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_EMAIL: EMAIL,
            CONF_PASSWORD: "password",
            CONF_URL: "amazon.com",
            CONF_INCLUDE_DEVICES: "",
            CONF_EXCLUDE_DEVICES: "",
            CONF_SCAN_INTERVAL: 60,
        },
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, DEVICE_SERIAL)},
        name="Kitchen Echo",
    )
    return entry, device


async def test_get_devices_timeout_keeps_registered_devices(hass, amazon_api):
    """A get_devices timeout must retry setup, not wipe the device registry."""
    entry, device = _entry_with_registered_device(hass)
    amazon_api.side_effect = asyncio.TimeoutError

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    amazon_api.assert_awaited()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert dr.async_get(hass).async_get(device.id) is not None


async def test_equalizer_numbers_follow_the_echo(hass, amazon_api):
    """An Echo gets a number for each band it lists, read until Amazon answers."""
    entry, _device = _entry_with_registered_device(hass)
    amazon_api.return_value = [
        {
            "serialNumber": DEVICE_SERIAL,
            "accountName": "Kitchen Echo",
            "deviceType": "A3S5BH2HU6VAYF",
            "deviceFamily": "ECHO",
            "online": True,
            "appDeviceList": [],
            "clusterMembers": [],
            "parentClusters": [],
            "deviceOwnerCustomerId": "CUSTOMER",
            "softwareVersion": "123456",
            "capabilities": [
                "MUSIC_SKILL",
                "EQUALIZER_CONTROLLER_BASS",
                "EQUALIZER_CONTROLLER_TREBLE",
            ],
        }
    ]
    auth = {
        "authenticated": True,
        "canAccessPrimeMusicContent": False,
        "customerEmail": EMAIL,
        "customerId": "CUSTOMER",
        "customerName": "Test",
    }
    registry = er.async_get(hass)

    def states():
        """Return each band's state, or None when it has no number."""
        result = {}
        for band in ("bass", "mid", "treble"):
            entity_id = registry.async_get_entity_id(
                "number", DOMAIN, f"{DEVICE_SERIAL}_{band}"
            )
            result[band] = entity_id and hass.states.get(entity_id).state
        return result

    async def refresh():
        await account["coordinator"].async_refresh()
        for entity_id in hass.states.async_entity_ids("number"):
            await async_update_entity(hass, entity_id)
        await hass.async_block_till_done()

    with (
        patch.object(
            AlexaAPI,
            "get_equalizer",
            AsyncMock(
                side_effect=[
                    None,
                    {"bass": -1, "mid": 4, "treble": 2},
                    {"bass": 3, "mid": 4, "treble": 2},
                    {"bass": 3, "mid": 4, "treble": 2},
                    AlexapyTooManyRequestsError(),
                    {"bass": 3, "mid": 4, "treble": -5},
                ]
            ),
        ) as get_equalizer,
        patch.object(AlexaAPI, "get_authentication", AsyncMock(return_value=auth)),
        # The media player's own API client isn't needed here
        patch(
            "custom_components.alexa_media.alexa_media.AlexaAPI",
            MagicMock(return_value=AsyncMock()),
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        account = hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]
        http2 = account["http2"]
        assert states() == {"bass": "unavailable", "mid": None, "treble": "unavailable"}

        await refresh()
        assert states() == {"bass": "-1", "mid": None, "treble": "2"}
        assert account["http2"]

        # With push up, nothing is read again
        await refresh()
        assert get_equalizer.await_count == 2

        # Without push, every refresh reads, so changes made in the app show up
        account["http2"] = None
        await refresh()
        assert states() == {"bass": "3", "mid": None, "treble": "2"}
        await refresh()
        assert get_equalizer.await_count == 4

        # Once push is back, one more read catches anything missed meanwhile,
        # tried again if Amazon turns it away, without losing the refresh
        account["http2"] = http2
        await refresh()
        assert account["coordinator"].last_update_success
        assert states() == {"bass": "3", "mid": None, "treble": "2"}
        await refresh()
        assert states() == {"bass": "3", "mid": None, "treble": "-5"}
        await refresh()

    assert get_equalizer.await_count == 6
    assert get_equalizer.await_args.args[1:] == (DEVICE_SERIAL, "A3S5BH2HU6VAYF")
