"""Tests for the alarm and notification volume and equalizer numbers."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.alexa_media import _equalizer_from_push
from custom_components.alexa_media.const import DATA_ALEXAMEDIA
from custom_components.alexa_media.number import (
    AlexaEqualizer,
    AlexaNotificationVolume,
    async_setup_platform,
)

EMAIL = "test@example.com"  # noqa: S105
SERIAL = "G090XXXXXXXXXXXX"


@pytest.fixture
def mock_client():
    """Create a mock media player client."""
    client = MagicMock()
    client.available = True
    client.device_serial_number = SERIAL
    client.unique_id = SERIAL
    client.name = "Kitchen Echo"
    client._login = MagicMock(email=EMAIL)
    return client


@pytest.fixture
def mock_account_dict(mock_client):
    """Create a mock account dictionary with one Echo that reports a volume."""
    return {
        "devices": {
            "media_player": {
                SERIAL: {
                    "deviceType": "A3S5BH2HU6VAYF",
                    "notification_volume": 40,
                    "notification_software_version": "123456",
                    "equalizer": {"bass": -1, "mid": 4, "treble": 2},
                },
                "OTHER": {"deviceType": "A3S5BH2HU6VAYF"},
            },
            "number": {SERIAL: {"notification_volume": True}},
        },
        "entities": {
            "media_player": {SERIAL: mock_client, "OTHER": MagicMock()},
            "number": {},
        },
    }


@pytest.fixture
def mock_hass(mock_account_dict):
    """Create a mock hass object."""
    hass = MagicMock()
    hass.data = {DATA_ALEXAMEDIA: {"accounts": {EMAIL: mock_account_dict}}}
    return hass


@pytest.fixture
def number(mock_hass, mock_client):
    """Create a number attached to the mock hass."""
    entity = AlexaNotificationVolume(mock_client)
    entity.hass = mock_hass
    entity.async_write_ha_state = MagicMock()
    return entity


@pytest.mark.asyncio
async def test_setup_creates_number_for_echo_with_volume(mock_hass, mock_account_dict):
    """Only the Echo that reported a volume gets a number."""
    with patch(
        "custom_components.alexa_media.number.add_devices",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_add_devices:
        assert await async_setup_platform(mock_hass, {"email": EMAIL}, MagicMock())
        await async_setup_platform(mock_hass, {"email": EMAIL}, MagicMock())

    numbers = mock_account_dict["entities"]["number"]
    assert list(numbers) == [SERIAL]
    volume = numbers[SERIAL]["notification_volume"]
    assert volume.unique_id == f"{SERIAL}_notification_volume"
    assert mock_add_devices.call_args_list[0].args[1] == [volume]
    assert mock_add_devices.call_args_list[1].args[1] == []


@pytest.mark.asyncio
async def test_setup_creates_number_for_each_band(mock_hass, mock_account_dict):
    """Each band the Echo has gets a number, next to the volume."""
    mock_account_dict["devices"]["number"][SERIAL].update(bass=True, treble=True)
    with patch(
        "custom_components.alexa_media.number.add_devices",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_add_devices:
        await async_setup_platform(mock_hass, {"email": EMAIL}, MagicMock())
        mock_account_dict["devices"]["number"][SERIAL]["mid"] = True
        await async_setup_platform(mock_hass, {"email": EMAIL}, MagicMock())

    numbers = mock_account_dict["entities"]["number"][SERIAL]
    assert list(numbers) == ["notification_volume", "bass", "treble", "mid"]
    assert isinstance(numbers["bass"], AlexaEqualizer)
    assert numbers["bass"].unique_id == f"{SERIAL}_bass"
    assert numbers["bass"].translation_key == "bass"
    assert mock_add_devices.call_args_list[1].args[1] == [numbers["mid"]]


def test_value_is_read_from_coordinator_data(number, mock_account_dict):
    """The value follows the latest poll."""
    assert number.native_value == 40
    mock_account_dict["devices"]["media_player"][SERIAL]["notification_volume"] = 70
    assert number.native_value == 70


def test_availability_follows_the_device(number, mock_client, mock_account_dict):
    """The number is unavailable while the Echo is, and current when it returns."""
    assert number.available
    mock_client.available = False
    assert not number.available
    mock_account_dict["devices"]["media_player"][SERIAL]["notification_volume"] = 15
    mock_client.available = True
    assert number.available
    assert number.native_value == 15


def test_unavailable_without_volume(number, mock_account_dict):
    """The number is unavailable when the volume isn't known."""
    del mock_account_dict["devices"]["media_player"][SERIAL]["notification_volume"]
    assert not number.available


@pytest.mark.asyncio
async def test_set_value_calls_api(number, mock_client, mock_account_dict):
    """Setting the value sends the device's details and updates the state."""
    with patch(
        "custom_components.alexa_media.number.AlexaAPI.set_notification_volume",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_set:
        await number.async_set_native_value(25.0)

    mock_set.assert_awaited_once_with(
        mock_client._login, SERIAL, "A3S5BH2HU6VAYF", "123456", 25
    )
    assert number.native_value == 25
    number.async_write_ha_state.assert_called_once()


@pytest.mark.asyncio
async def test_set_value_failure_raises(number):
    """A failed set raises and keeps the old value."""
    with (
        patch(
            "custom_components.alexa_media.number.AlexaAPI.set_notification_volume",
            new_callable=AsyncMock,
            return_value=False,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await number.async_set_native_value(25.0)

    assert number.native_value == 40
    number.async_write_ha_state.assert_not_called()


@pytest.fixture
def treble(mock_hass, mock_client):
    """Create a treble number attached to the mock hass."""
    entity = AlexaEqualizer(mock_client, "treble")
    entity.hass = mock_hass
    entity.async_write_ha_state = MagicMock()
    return entity


def test_band_value_is_read_from_device(treble, mock_client, mock_account_dict):
    """The level follows the latest poll or push, and is unavailable without one."""
    assert treble.available
    assert treble.native_value == 2
    mock_account_dict["devices"]["media_player"][SERIAL]["equalizer"]["treble"] = -3
    assert treble.native_value == -3
    mock_client.available = False
    assert not treble.available
    mock_client.available = True
    del mock_account_dict["devices"]["media_player"][SERIAL]["equalizer"]
    assert not treble.available


@pytest.mark.asyncio
async def test_set_band_keeps_other_bands(treble, mock_client, mock_account_dict):
    """Setting one band sends the other two unchanged."""
    with patch(
        "custom_components.alexa_media.number.AlexaAPI.set_equalizer",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock_set:
        await treble.async_set_native_value(5.0)

    mock_set.assert_awaited_once_with(
        mock_client._login, SERIAL, "A3S5BH2HU6VAYF", -1, 4, 5
    )
    assert mock_account_dict["devices"]["media_player"][SERIAL]["equalizer"] == {
        "bass": -1,
        "mid": 4,
        "treble": 5,
    }
    treble.async_write_ha_state.assert_called_once()


@pytest.mark.asyncio
async def test_set_band_failure_raises(treble):
    """A failed set raises and keeps the old level."""
    with (
        patch(
            "custom_components.alexa_media.number.AlexaAPI.set_equalizer",
            new_callable=AsyncMock,
            return_value=False,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await treble.async_set_native_value(5.0)

    assert treble.native_value == 2
    treble.async_write_ha_state.assert_not_called()


@pytest.mark.asyncio
async def test_set_band_before_levels_are_known_raises(treble, mock_account_dict):
    """Without the current levels, setting one band would reset the others."""
    del mock_account_dict["devices"]["media_player"][SERIAL]["equalizer"]
    with (
        patch(
            "custom_components.alexa_media.number.AlexaAPI.set_equalizer",
            new_callable=AsyncMock,
        ) as mock_set,
        pytest.raises(HomeAssistantError),
    ):
        await treble.async_set_native_value(5.0)

    mock_set.assert_not_awaited()


@pytest.mark.asyncio
async def test_sets_on_one_echo_take_turns(mock_hass, mock_client, mock_account_dict):
    """Two bands set at once both stick, as each set sends all three."""
    sent = []

    async def set_equalizer(login, serial, device_type, bass, mid, treble):
        sent.append((bass, mid, treble))
        await asyncio.sleep(0)
        return True

    bass = AlexaEqualizer(mock_client, "bass")
    treble = AlexaEqualizer(mock_client, "treble")
    for entity in (bass, treble):
        entity.hass = mock_hass
        entity.async_write_ha_state = MagicMock()
    with patch(
        "custom_components.alexa_media.number.AlexaAPI.set_equalizer",
        side_effect=set_equalizer,
    ):
        await asyncio.gather(
            bass.async_set_native_value(3.0), treble.async_set_native_value(-4.0)
        )

    assert sent == [(3, 4, 2), (3, 4, -4)]
    assert mock_account_dict["devices"]["media_player"][SERIAL]["equalizer"] == {
        "bass": 3,
        "mid": 4,
        "treble": -4,
    }


@pytest.mark.parametrize(
    ("payload", "bands"),
    [
        (
            {"bass": 1, "midrange": -2, "treble": 6, "dopplerId": {}},
            {"bass": 1, "mid": -2, "treble": 6},
        ),
        ({"bass": 1, "treble": 6}, None),
        ({"bass": "1", "midrange": 0, "treble": 6}, None),
        (None, None),
    ],
)
def test_equalizer_from_push(payload, bands):
    """A push only counts when it carries all three bands."""
    assert _equalizer_from_push(payload) == bands
