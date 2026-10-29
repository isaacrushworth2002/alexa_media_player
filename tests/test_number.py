"""Tests for the alarm and notification volume and equalizer numbers."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from alexapy import AlexapyConnectionError
from alexapy.errors import AlexapyTooManyRequestsError
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
import pytest

from custom_components.alexa_media import _equalizer_levels
from custom_components.alexa_media.const import DATA_ALEXAMEDIA, DOMAIN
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
    assert numbers[SERIAL].unique_id == f"{SERIAL}_notification_volume"
    assert mock_add_devices.call_args_list[0].args[1] == [numbers[SERIAL]]
    assert mock_add_devices.call_args_list[1].args[1] == []


@pytest.mark.asyncio
async def test_setup_retries_numbers_after_registration_failure(
    mock_hass, mock_account_dict, mock_client
):
    """Retry both numbers after a failed add and skip them after a successful add."""
    mock_account_dict["login_obj"] = mock_client._login
    device = mock_account_dict["devices"]["media_player"][SERIAL]
    config = {"email": EMAIL}
    add_callback = MagicMock(side_effect=[RuntimeError("add failed"), None])
    numbers = mock_account_dict["entities"]["number"]

    with (
        patch(
            "custom_components.alexa_media.number.supports_display",
            side_effect=lambda candidate: candidate is device,
        ),
        patch(
            "custom_components.alexa_media.number.async_get_display_state",
            new_callable=AsyncMock,
            return_value=MagicMock(client=mock_client),
        ),
    ):
        assert not await async_setup_platform(mock_hass, config, add_callback)
        assert not numbers

        assert await async_setup_platform(mock_hass, config, add_callback)
        assert set(numbers) == {SERIAL, f"{SERIAL}_display_brightness"}
        add_callback.assert_called_with(
            [numbers[SERIAL], numbers[f"{SERIAL}_display_brightness"]], False
        )

        assert await async_setup_platform(mock_hass, config, add_callback)
        assert add_callback.call_count == 2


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

    numbers = mock_account_dict["entities"]["number"]
    assert list(numbers) == [SERIAL, f"{SERIAL}_bass", f"{SERIAL}_treble"] + [
        f"{SERIAL}_mid"
    ]
    bass = numbers[f"{SERIAL}_bass"]
    assert isinstance(bass, AlexaEqualizer)
    assert bass.unique_id == f"{SERIAL}_bass"
    assert bass.translation_key == "bass"
    assert bass.entity_category is EntityCategory.CONFIG
    assert bass.device_info["identifiers"] == {(DOMAIN, SERIAL)}
    assert (bass.native_min_value, bass.native_max_value) == (-6, 6)
    assert mock_add_devices.call_args_list[1].args[1] == [numbers[f"{SERIAL}_mid"]]


@pytest.mark.asyncio
async def test_setup_creates_bands_without_a_volume(mock_hass, mock_account_dict):
    """An Echo with an equalizer but no alarm volume only gets the bands."""
    mock_account_dict["devices"]["number"][SERIAL] = {"bass": True}
    with patch(
        "custom_components.alexa_media.number.add_devices",
        new_callable=AsyncMock,
        return_value=True,
    ):
        await async_setup_platform(mock_hass, {"email": EMAIL}, MagicMock())

    assert list(mock_account_dict["entities"]["number"]) == [f"{SERIAL}_bass"]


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
@pytest.mark.parametrize(
    "error", [AlexapyConnectionError(), AlexapyTooManyRequestsError()]
)
async def test_set_band_request_error_raises(treble, error):
    """A request that raises is reported and keeps the old level."""
    with (
        patch(
            "custom_components.alexa_media.number.AlexaAPI.set_equalizer",
            new_callable=AsyncMock,
            side_effect=error,
        ),
        pytest.raises(HomeAssistantError, match="Could not set the treble"),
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
    ("payload", "mid_key", "bands"),
    [
        (
            {"bass": 1, "midrange": -2, "treble": 6, "dopplerId": {}},
            "midrange",
            {"bass": 1, "mid": -2, "treble": 6},
        ),
        (
            {"bass": 1, "mid": -2, "treble": 6},
            "mid",
            {"bass": 1, "mid": -2, "treble": 6},
        ),
        ({"bass": 1, "treble": 6}, "midrange", None),
        ({"bass": "1", "mid": 0, "treble": 6}, "mid", None),
        ({"message": "error"}, "mid", None),
        ([], "mid", None),
        (None, "mid", None),
    ],
)
def test_equalizer_levels(payload, mid_key, bands):
    """A read or a push only counts when it carries all three bands."""
    assert _equalizer_levels(payload, mid_key) == bands
