"""Tests that a get_devices timeout never prunes the device registry."""

import asyncio
from datetime import datetime
import json
from unittest.mock import AsyncMock, MagicMock, patch

from alexapy import AlexaAPI
from alexapy.errors import (
    AlexapyConnectionError,
    AlexapyLoginError,
    AlexapyTooManyRequestsError,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_URL
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components import alexa_media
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
        patch.object(
            AlexaAPI, "get_network_details", AsyncMock(return_value={})
        ) as network_details,
    ):
        yield devices, network_details


def _sample_echo_device():
    """Return a minimal Echo device payload from AlexaAPI.get_devices."""
    return {
        "serialNumber": DEVICE_SERIAL,
        "accountName": "Kitchen Echo",
        "capabilities": ["MUSIC_SKILL"],
        "deviceFamily": "ECHO",
        "deviceType": "A3RMGO6LYLH7YN",
        "softwareVersion": "1",
        "online": True,
        "auth_info": None,
    }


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
    devices, _ = amazon_api
    entry, device = _entry_with_registered_device(hass)
    devices.side_effect = asyncio.TimeoutError

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    devices.assert_awaited()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert dr.async_get(hass).async_get(device.id) is not None


@pytest.mark.parametrize("network_response", [None, {}, []])
async def test_network_discovery_failure_keeps_registered_devices(
    hass, amazon_api, network_response
):
    """A failed/empty network discovery must keep non-media_player devices intact."""
    devices, network_details = amazon_api
    entry, echo_device = _entry_with_registered_device(hass)
    aqm_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "AQMSERIAL0000001")},
        name="Kitchen Air Quality Monitor",
    )
    devices.return_value = [_sample_echo_device()]
    network_details.return_value = network_response

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
        AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]["should_get_network"] is True
    registry = dr.async_get(hass)
    assert registry.async_get(echo_device.id) is not None
    assert registry.async_get(aqm_device.id) is not None


async def test_network_discovery_failure_preserves_existing_entities(hass, amazon_api):
    """Failed force-rediscovery must preserve existing entity discovery and state."""
    devices, network_details = amazon_api
    entry, _ = _entry_with_registered_device(hass)
    aqm_appliance = {
        "entityId": "aqm-entity",
        "applianceId": "aqm-appliance",
        "friendlyName": "Kitchen Air Quality Monitor",
        "modelName": "AQM",
        "manufacturerName": "Amazon",
        "friendlyDescription": "Amazon Indoor Air Quality Monitor",
        "applianceTypes": ["AIR_QUALITY_MONITOR"],
        "alexaDeviceIdentifierList": [{"dmsDeviceSerialNumber": "AQMSERIAL0000001"}],
        "capabilities": [
            {
                "interfaceName": "Alexa.RangeController",
                "instance": "9",
                "properties": {
                    "supported": [{"name": "rangeValue"}],
                    "retrievable": True,
                    "proactivelyReported": True,
                },
            }
        ],
    }
    devices.return_value = [_sample_echo_device()]
    network_details.return_value = [aqm_appliance]

    first_entity_state = {"aqm-entity": [{"name": "rangeValue", "value": 85}]}
    retry_entity_state = {"aqm-entity": [{"name": "rangeValue", "value": 91}]}
    with (
        patch(
            "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.alexa_media.get_entity_data",
            AsyncMock(side_effect=[first_entity_state, retry_entity_state]),
        ) as mock_entity_data,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        account = hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]
        assert account["should_get_network"] is False
        assert account["coordinator"].data == first_entity_state
        discovered_aiaqm = list(account["devices"]["aiaqm"])
        assert len(discovered_aiaqm) == 1

        # Simulate a later poll after force_network_discovery where get_devices_gql fails,
        # while an enabled sensor still monitors entity state.
        aqm_device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, "AQMSERIAL0000001")},
            name="Kitchen Air Quality Monitor",
        )
        account["entities"]["sensor"]["AQMSERIAL0000001"] = {
            "Air_Quality": {
                "aqm-entity_voc": MagicMock(
                    enabled=True, alexa_entity_id="aqm-entity", device_info=None
                )
            }
        }
        account["should_get_network"] = True
        network_details.return_value = None
        await account["coordinator"].async_refresh()
        await hass.async_block_till_done()

    assert account["should_get_network"] is True
    assert account["devices"]["aiaqm"] == discovered_aiaqm
    assert dr.async_get(hass).async_get(aqm_device.id) is not None
    # Initial setup + monitored-entity fetch during retry; failed discovery must not call get_entity_data([]).
    assert mock_entity_data.await_count == 2
    assert mock_entity_data.await_args_list[1].args[1] == ["aqm-entity"]
    assert account["coordinator"].data == retry_entity_state


async def test_successful_discovery_prunes_stale_devices(hass, amazon_api):
    """Stale devices are still pruned when network discovery succeeds."""
    devices, network_details = amazon_api
    entry, echo_device = _entry_with_registered_device(hass)
    stale_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "STALE0000000001")},
        name="Removed Smart Plug",
    )
    devices.return_value = [_sample_echo_device()]
    network_details.return_value = [
        {
            "entityId": "light-1",
            "applianceId": "appliance-1",
            "friendlyName": "Hall Light",
            "modelName": "Smart Light",
            "manufacturerName": "Philips",
            "applianceTypes": ["LIGHT"],
            "capabilities": [],
        }
    ]

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
        AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]["should_get_network"] is False
    registry = dr.async_get(hass)
    assert registry.async_get(echo_device.id) is not None
    assert registry.async_get(stale_device.id) is None


def _equalizer_echo(serial=DEVICE_SERIAL, name="Kitchen Echo"):
    """Return an Echo that lists a bass and a treble band."""
    return {
        **_sample_echo_device(),
        "serialNumber": serial,
        "accountName": name,
        "appDeviceList": [],
        "clusterMembers": [],
        "parentClusters": [],
        "deviceOwnerCustomerId": "CUSTOMER",
        "capabilities": [
            "MUSIC_SKILL",
            "EQUALIZER_CONTROLLER_BASS",
            "EQUALIZER_CONTROLLER_TREBLE",
        ],
    }


@pytest.fixture
def media_player_api():
    """Patch what a registered media player needs."""
    auth = {
        "authenticated": True,
        "canAccessPrimeMusicContent": False,
        "customerEmail": EMAIL,
        "customerId": "CUSTOMER",
        "customerName": "Test",
    }
    with (
        patch.object(AlexaAPI, "get_authentication", AsyncMock(return_value=auth)),
        # The media player's own API client isn't needed here
        patch(
            "custom_components.alexa_media.entity.AlexaAPI",
            MagicMock(
                return_value=AsyncMock(update_login=MagicMock(return_value=False))
            ),
        ),
    ):
        yield


def _band_states(hass, serial=DEVICE_SERIAL):
    """Return each band's state, or None when it has no number."""
    registry = er.async_get(hass)
    result = {}
    for band in ("bass", "mid", "treble"):
        entity_id = registry.async_get_entity_id("number", DOMAIN, f"{serial}_{band}")
        result[band] = entity_id and hass.states.get(entity_id).state
    return result


async def _refresh_numbers(hass):
    """Refresh the coordinator, then poll the numbers."""
    account = hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]
    await account["coordinator"].async_refresh()
    for entity_id in hass.states.async_entity_ids("number"):
        await async_update_entity(hass, entity_id)
    await hass.async_block_till_done()


async def test_equalizer_numbers_follow_the_echo(hass, amazon_api, media_player_api):
    """An Echo gets a number for each band it lists, read until Amazon answers."""
    devices, _network_details = amazon_api
    entry, _device = _entry_with_registered_device(hass)
    devices.return_value = [_equalizer_echo()]

    with patch.object(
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
                {"message": "not an equalizer"},
                {"bass": 0, "mid": 0, "treble": 1},
            ]
        ),
    ) as get_equalizer:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        account = hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]
        http2 = account["http2"]
        assert _band_states(hass) == {
            "bass": "unavailable",
            "mid": None,
            "treble": "unavailable",
        }

        await _refresh_numbers(hass)
        assert _band_states(hass) == {"bass": "-1", "mid": None, "treble": "2"}
        assert account["http2"]

        # With push up, nothing is read again
        await _refresh_numbers(hass)
        assert get_equalizer.await_count == 2

        # Without push, every refresh reads, so changes made in the app show up
        account["http2"] = None
        await _refresh_numbers(hass)
        assert _band_states(hass) == {"bass": "3", "mid": None, "treble": "2"}
        await _refresh_numbers(hass)
        assert get_equalizer.await_count == 4

        # Once push is back, one more read catches anything missed meanwhile,
        # tried again if Amazon turns it away, without losing the refresh
        account["http2"] = http2
        await _refresh_numbers(hass)
        assert account["coordinator"].last_update_success
        assert _band_states(hass) == {"bass": "3", "mid": None, "treble": "2"}
        await _refresh_numbers(hass)
        assert _band_states(hass) == {"bass": "3", "mid": None, "treble": "-5"}
        await _refresh_numbers(hass)
        assert get_equalizer.await_count == 6

        # A reconnect with no refresh in between also gets one more read,
        # and a malformed answer keeps the last levels
        account["http2"] = MagicMock()
        await _refresh_numbers(hass)
        assert _band_states(hass) == {"bass": "3", "mid": None, "treble": "-5"}
        await _refresh_numbers(hass)
        assert _band_states(hass) == {"bass": "0", "mid": None, "treble": "1"}
        await _refresh_numbers(hass)

    assert get_equalizer.await_count == 8
    assert get_equalizer.await_args.args[1:] == (DEVICE_SERIAL, "A3RMGO6LYLH7YN")


async def test_equalizer_push_is_kept_over_an_older_read(
    hass, amazon_api, media_player_api
):
    """A push updates the numbers, even when it lands while a read is out."""
    devices, _network_details = amazon_api
    entry, _device = _entry_with_registered_device(hass)
    devices.return_value = [_equalizer_echo()]

    async def push(bass, treble):
        handler = alexa_media.HTTP2EchoClient.call_args.kwargs["msg_callback"]
        payload = {
            "bass": bass,
            "midrange": 0,
            "treble": treble,
            "dopplerId": {"deviceSerialNumber": DEVICE_SERIAL},
        }
        resource = {
            "command": "PUSH_EQUALIZER_STATE_CHANGE",
            "payload": json.dumps(payload),
        }
        update = {"resourceMetadata": json.dumps(resource)}
        await handler({"directive": {"payload": {"renderingUpdates": [update]}}})

    with patch.object(
        AlexaAPI,
        "get_equalizer",
        AsyncMock(return_value={"bass": -1, "mid": 0, "treble": 2}),
    ) as get_equalizer:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await _refresh_numbers(hass)

        await push(5, 6)
        await _refresh_numbers(hass)
        assert _band_states(hass) == {"bass": "5", "mid": None, "treble": "6"}

        async def read_with_push_in_flight(*args):
            await push(-4, -3)
            return {"bass": 5, "mid": 0, "treble": 6}

        get_equalizer.side_effect = read_with_push_in_flight
        hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]["http2"] = MagicMock()
        await _refresh_numbers(hass)

    assert _band_states(hass) == {"bass": "-4", "mid": None, "treble": "-3"}


async def test_equalizer_failure_only_retries_that_echo(
    hass, amazon_api, media_player_api
):
    """One Echo that can't be read doesn't hold back or re-read the others."""
    devices, _network_details = amazon_api
    entry, _device = _entry_with_registered_device(hass)
    other = "G090YYYYYYYYYYYY"
    devices.return_value = [_equalizer_echo(), _equalizer_echo(other, "Office Echo")]

    async def read(login, serial, device_type):
        if serial == other:
            raise AlexapyConnectionError()
        return {"bass": 1, "mid": 0, "treble": 2}

    with patch.object(
        AlexaAPI, "get_equalizer", AsyncMock(side_effect=read)
    ) as get_equalizer:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await _refresh_numbers(hass)
        get_equalizer.reset_mock()
        await _refresh_numbers(hass)

    assert [call.args[1] for call in get_equalizer.await_args_list] == [other]
    assert _band_states(hass) == {"bass": "1", "mid": None, "treble": "2"}
    assert _band_states(hass, other)["bass"] == "unavailable"


async def test_equalizer_login_error_asks_for_relogin(
    hass, amazon_api, media_player_api
):
    """A login error from the equalizer read is reported like any other."""
    devices, _network_details = amazon_api
    entry, _device = _entry_with_registered_device(hass)
    devices.return_value = [_equalizer_echo()]
    events = async_capture_events(hass, "alexa_media_relogin_required")

    with patch.object(
        AlexaAPI,
        "get_equalizer",
        AsyncMock(return_value={"bass": 1, "mid": 0, "treble": 2}),
    ) as get_equalizer:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await _refresh_numbers(hass)
        assert not events

        # Only the event matters here, not the relogin it starts
        alexa_media._pop_relogin_listeners(hass, EMAIL)
        get_equalizer.side_effect = AlexapyLoginError
        hass.data[DATA_ALEXAMEDIA]["accounts"][EMAIL]["http2"] = None
        await _refresh_numbers(hass)

    assert len(events) == 1
    assert _band_states(hass) == {"bass": "1", "mid": None, "treble": "2"}
