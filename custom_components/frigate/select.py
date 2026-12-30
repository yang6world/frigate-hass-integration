"""Select platform for frigate."""

from __future__ import annotations

import json
import logging
from typing import Any

from homeassistant.components.mqtt import async_publish, async_subscribe
from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import (
    FrigateMQTTEntity,
    ReceiveMessage,
    decode_if_necessary,
    get_cameras,
    get_frigate_device_identifier,
    get_frigate_entity_unique_id,
    get_frigate_friendly_name,
    get_frigate_via_device,
    verify_frigate_version,
)
from .const import ATTR_CONFIG, DOMAIN, NAME, PROFILE_NONE

_LOGGER: logging.Logger = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Select entry setup."""
    frigate_config = hass.data[DOMAIN][entry.entry_id][ATTR_CONFIG]

    entities: list[SelectEntity] = []

    # Profile selector requires Frigate 0.18+
    if verify_frigate_version(frigate_config, "0.18"):
        profiles = frigate_config.get("profiles", {})
        if profiles:
            entities.append(FrigateProfileSelect(entry, frigate_config, profiles))

    async_add_entities(entities)

    cameras = get_cameras(frigate_config)
    prefix = frigate_config["mqtt"]["topic_prefix"]
    lights: dict[str, FrigateLightSelect] = {}

    @callback
    def discover_light(msg: ReceiveMessage) -> None:
        camera = msg.topic.removeprefix(prefix + "/").removesuffix("/light/state")
        if camera not in cameras:
            return
        try:
            data = json.loads(msg.payload or "{}")
        except (ValueError, TypeError, RecursionError):
            return
        if not isinstance(data, dict) or not isinstance(data.get("options", []), list):
            return
        modes = [
            mode
            for mode in ("infrared", "white", "smart", "off")
            if mode in data.get("options", [])
        ]
        if camera in lights:
            lights[camera].update_light(data, modes)
        elif modes:
            light = FrigateLightSelect(entry, frigate_config, camera)
            lights[camera] = light
            light.update_light(data, modes)
            async_add_entities([light])

    entry.async_on_unload(
        await async_subscribe(hass, f"{prefix}/+/light/state", discover_light)
    )


class FrigateLightSelect(FrigateMQTTEntity, SelectEntity):
    """A camera's advertised supplement light modes."""

    _attr_translation_key = "supplement_light"
    _attr_icon = "mdi:lightbulb-auto"

    def __init__(self, entry: ConfigEntry, config: dict[str, Any], camera: str) -> None:
        super().__init__(entry, config, {})
        self._camera = camera
        self._set_entity_id("select", camera, "supplement_light")
        self._attr_unique_id = get_frigate_entity_unique_id(
            entry.entry_id, "select", f"{camera}_supplement_light"
        )
        self._command_topic = f"{config['mqtt']['topic_prefix']}/{camera}/light/set"
        self._online = False
        self._pending = False

    @property
    def device_info(self) -> DeviceInfo:
        """Attach to the existing Frigate camera device."""
        return {
            "identifiers": {
                get_frigate_device_identifier(self._config_entry, self._camera)
            },
            **get_frigate_via_device(self.hass, self._config_entry),
            "name": get_frigate_friendly_name(self.frigate_config, self._camera),
            "model": self._get_model(),
            "manufacturer": NAME,
            "configuration_url": f"{self._config_entry.data.get(CONF_URL)}/cameras/{self._camera}",
        }

    @property
    def available(self) -> bool:
        return self._online and super().available

    @callback
    def update_light(self, data: dict[str, Any], modes: list[str]) -> None:
        """Keep unselectable states such as Yi AUTO and unreported ONVIF states unknown."""
        self._online = data.get("available") is True and bool(modes)
        self._pending = bool(data.get("pending"))
        self._attr_options = modes
        mode = data.get("mode")
        self._attr_current_option = mode if mode in modes else None
        if self.hass and self.entity_id:
            self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        """Send a non-retained command. The next state message confirms it."""
        if self.available and not self._pending and option in self.options:
            await async_publish(self.hass, self._command_topic, option, 0, False)


class FrigateProfileSelect(FrigateMQTTEntity, SelectEntity):
    """Frigate Profile Select class."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "profile"

    def __init__(
        self,
        config_entry: ConfigEntry,
        frigate_config: dict[str, Any],
        profiles: dict[str, Any],
    ) -> None:
        """Construct a FrigateProfileSelect."""
        self._frigate_config = frigate_config
        self._profiles = profiles
        self._attr_options = [PROFILE_NONE] + list(profiles.keys())
        self._attr_current_option = None
        self._command_topic = f"{frigate_config['mqtt']['topic_prefix']}/profile/set"

        super().__init__(
            config_entry,
            frigate_config,
            {
                "state_topic": {
                    "msg_callback": self._state_message_received,
                    "qos": 0,
                    "topic": (
                        f"{frigate_config['mqtt']['topic_prefix']}/profile/state"
                    ),
                },
            },
        )

    @callback
    def _state_message_received(self, msg: ReceiveMessage) -> None:
        """Handle a new received MQTT state message."""
        payload = decode_if_necessary(msg.payload)
        if payload in self._attr_options:
            self._attr_current_option = payload
        self.async_write_ha_state()

    @property
    def unique_id(self) -> str:
        """Return a unique ID to use for this entity."""
        return get_frigate_entity_unique_id(
            self._config_entry.entry_id,
            "select",
            "profile",
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Get device information."""
        return {
            "identifiers": {get_frigate_device_identifier(self._config_entry)},
            "name": NAME,
            "model": self._get_model(),
            "configuration_url": self._config_entry.data.get(CONF_URL),
            "manufacturer": NAME,
        }

    @property
    def name(self) -> str:
        """Return the name of the entity."""
        return "Profile"

    @property
    def icon(self) -> str:
        """Return the icon of the entity."""
        return "mdi:home-account"

    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await async_publish(
            self.hass,
            self._command_topic,
            option,
            0,
            False,
        )
