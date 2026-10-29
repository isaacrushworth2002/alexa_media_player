"""
Alexa Devices Numbers.

SPDX-License-Identifier: Apache-2.0

For more details about this platform, please refer to the documentation at
https://community.home-assistant.io/t/echo-devices-alexa-as-media-player-testers-needed/58639
"""

import asyncio
import logging

from alexapy import AlexaAPI
from homeassistant.components.number import NumberEntity
from homeassistant.const import PERCENTAGE
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from . import CONF_EMAIL, DATA_ALEXAMEDIA, DOMAIN as ALEXA_DOMAIN, hide_email
from .alexa_media import AlexaMedia
from .helpers import _catch_login_errors, add_devices, safe_get

_LOGGER = logging.getLogger(__name__)

# Setting one band sends all three, so sets on the same Echo take turns
_EQUALIZER_LOCKS: dict[str, asyncio.Lock] = {}


async def async_setup_platform(hass, config, add_devices_callback, discovery_info=None):
    """Set up the Alexa number platform."""
    devices: list[NumberEntity] = []
    account = None
    if config:
        account = config.get(CONF_EMAIL)
    if account is None and discovery_info:
        account = safe_get(discovery_info, ["config", CONF_EMAIL])
    if account is None:
        raise ConfigEntryNotReady
    account_dict = hass.data[DATA_ALEXAMEDIA]["accounts"][account]
    _LOGGER.debug("%s: Loading numbers", hide_email(account))
    for key, kinds in account_dict["devices"]["number"].items():
        client = account_dict["entities"]["media_player"].get(key)
        if client is None:
            continue
        numbers = account_dict["entities"]["number"].setdefault(key, {})
        for kind in kinds:
            if kind in numbers:
                continue
            if kind == "notification_volume":
                number = AlexaNotificationVolume(client)
            else:
                number = AlexaEqualizer(client, kind)
            numbers[kind] = number
            devices.append(number)
    return await add_devices(hide_email(account), devices, add_devices_callback)


async def async_setup_entry(hass, config_entry, async_add_devices):
    """Set up the Alexa number platform by config_entry."""
    return await async_setup_platform(
        hass, config_entry.data, async_add_devices, discovery_info=None
    )


async def async_unload_entry(hass, entry) -> bool:
    """Unload a config entry."""
    account = entry.data[CONF_EMAIL]
    _LOGGER.debug("Attempting to unload numbers")
    account_dict = hass.data[DATA_ALEXAMEDIA]["accounts"][account]
    for numbers in account_dict["entities"]["number"].values():
        for number in numbers.values():
            await number.async_remove()
    return True


class AlexaNotificationVolume(NumberEntity, AlexaMedia):
    """Representation of an Alexa alarm and notification volume."""

    _attr_has_entity_name = True
    _attr_translation_key = "notification_volume"
    _attr_icon = "mdi:alarm-bell"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, client):
        """Initialize the Alexa number."""
        self._client = client
        self._attr_unique_id = f"{client.unique_id}_notification_volume"
        self._attr_device_info = {"identifiers": {(ALEXA_DOMAIN, client.unique_id)}}
        super().__init__(client, client._login)

    @property
    def _device(self) -> dict:
        return self.hass.data[DATA_ALEXAMEDIA]["accounts"][self.email]["devices"][
            "media_player"
        ].get(self._client.device_serial_number, {})

    @property
    def available(self):
        """Return the availability of the number."""
        return (
            self._client.available
            and self._device.get("notification_volume") is not None
        )

    @property
    def native_value(self):
        """Return the volume."""
        return self._device.get("notification_volume")

    @_catch_login_errors
    async def async_set_native_value(self, value: float) -> None:
        """Set the volume."""
        device = self._device
        if not await AlexaAPI.set_notification_volume(
            self._login,
            self._client.device_serial_number,
            device["deviceType"],
            device["notification_software_version"],
            int(value),
        ):
            raise HomeAssistantError(
                f"Could not set the alarm volume of {self._client.name}"
            )
        device["notification_volume"] = int(value)
        self.async_write_ha_state()


class AlexaEqualizer(NumberEntity, AlexaMedia):
    """Representation of an Alexa bass, mid or treble setting."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:equalizer"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = -6
    _attr_native_max_value = 6
    _attr_native_step = 1

    def __init__(self, client, band: str):
        """Initialize the Alexa number."""
        self._client = client
        self._band = band
        self._attr_translation_key = band
        self._attr_unique_id = f"{client.unique_id}_{band}"
        self._attr_device_info = {"identifiers": {(ALEXA_DOMAIN, client.unique_id)}}
        super().__init__(client, client._login)

    @property
    def _device(self) -> dict:
        return self.hass.data[DATA_ALEXAMEDIA]["accounts"][self.email]["devices"][
            "media_player"
        ].get(self._client.device_serial_number, {})

    @property
    def available(self):
        """Return the availability of the number."""
        return self._client.available and self.native_value is not None

    @property
    def native_value(self):
        """Return the level of the band."""
        return self._device.get("equalizer", {}).get(self._band)

    @_catch_login_errors
    async def async_set_native_value(self, value: float) -> None:
        """Set the level of the band."""
        serial = self._client.device_serial_number
        async with _EQUALIZER_LOCKS.setdefault(serial, asyncio.Lock()):
            device = self._device
            if "equalizer" not in device:
                raise HomeAssistantError(
                    f"The {self._band} of {self._client.name} isn't known yet"
                )
            # Amazon sets any band that isn't sent to 0
            bands = dict(device["equalizer"])
            bands[self._band] = int(value)
            if not await AlexaAPI.set_equalizer(
                self._login,
                serial,
                device["deviceType"],
                bands["bass"],
                bands["mid"],
                bands["treble"],
            ):
                raise HomeAssistantError(
                    f"Could not set the {self._band} of {self._client.name}"
                )
            # A refresh may have replaced the device while the request was out
            self._device["equalizer"] = bands
        self.async_write_ha_state()
