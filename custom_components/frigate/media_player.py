"""Expose one speaker per camera with a go2rtc audio backchannel."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from yarl import URL

from homeassistant.components import media_source
from homeassistant.components.camera import WebRTCAnswer
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    async_process_play_media_url,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import (
    FrigateMQTTEntity,
    ReceiveMessage,
    decode_if_necessary,
    get_frigate_device_identifier,
    get_frigate_entity_unique_id,
)
from .api import FrigateApiClient, FrigateApiClientError
from .camera import (
    TWO_WAY_AUDIO_RETRY_SECONDS,
    _async_handle_webrtc_offer,
    _two_way_audio_from_stream,
)
from .const import (
    ATTR_ADD_SPEAKER,
    ATTR_CLIENT,
    ATTR_CONFIG,
    ATTR_SPEAKERS,
    CONF_ENABLE_WEBRTC,
    DOMAIN,
)
from .speaker import play

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Reuse native WebRTC discovery, including cameras coming online later."""
    data = hass.data[DOMAIN][entry.entry_id]
    client = data[ATTR_CLIENT]
    config = data[ATTR_CONFIG]
    known: set[str] = set()

    @callback
    def add(camera: str, stream: str, *alternates: str) -> None:
        if camera not in known:
            known.add(camera)
            async_add_entities(
                [CameraSpeaker(entry, config, client, camera, stream, alternates)]
            )

    async def discover(camera: str, streams: list[str]) -> None:
        while camera not in known:
            retry = False
            for stream in streams:
                try:
                    result = _two_way_audio_from_stream(
                        await client.async_get_go2rtc_stream(stream)
                    )
                except FrigateApiClientError:
                    result = None
                if result:
                    add(camera, stream)
                    return
                retry |= result is None
            if not retry:
                return
            await asyncio.sleep(TWO_WAY_AUDIO_RETRY_SECONDS)

    available = config.get("go2rtc", {}).get("streams", {})

    @callback
    def register(camera: str, primary: str, supported: bool) -> None:
        settings = config["cameras"][camera]
        if settings.get("live", {}).get("mode") == "on_demand":
            return
        if supported:
            add(camera, primary)
            return
        live = settings.get("live", {}).get("streams") or {}
        streams = [
            s
            for s in dict.fromkeys([*live.values(), camera])
            if s in available and s != primary
        ]
        if streams and settings.get("enabled_in_config", True):
            entry.async_create_background_task(
                hass, discover(camera, streams), f"frigate_speaker_{camera}"
            )

    # The camera platform may load before or after the media player platform.
    data[ATTR_ADD_SPEAKER] = register

    @callback
    def unsubscribe() -> None:
        data.pop(ATTR_ADD_SPEAKER, None)

    entry.async_on_unload(unsubscribe)
    for camera, settings in config["cameras"].items():
        live = settings.get("live", {})
        if live.get("mode") == "on_demand":
            # Even a metadata probe can start a video call. Only use config here.
            streams = live.get("streams") or {camera: camera}
            candidates = [
                name for name in dict.fromkeys(streams.values()) if name in available
            ]
            if candidates and settings.get("enabled_in_config", True):
                add(camera, *candidates)
        elif not entry.options.get(CONF_ENABLE_WEBRTC, False):
            register(camera, "", False)
        elif result := data.get(ATTR_SPEAKERS, {}).get(camera):
            register(camera, *result)


def busy(stream: dict[str, Any]) -> bool:
    """Ignore temporary capability probes and ordinary video consumers."""
    return bool(stream.get("speaker_busy")) or any(
        consumer.get("format_name") != "probe"
        and any(
            item.get("codec", {}).get("codec_type") == "audio"
            for item in consumer.get("receivers", [])
        )
        for consumer in stream.get("consumers") or []
    )


class CameraSpeaker(FrigateMQTTEntity, MediaPlayerEntity):
    """Stream HA media to the camera without disclosing media URLs to Frigate."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_translation_key = "speaker"
    _attr_state = MediaPlayerState.IDLE
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.STOP
    )
    _attr_should_poll = False

    def __init__(
        self,
        entry: ConfigEntry,
        config: dict[str, Any],
        client: FrigateApiClient,
        camera: str,
        stream: str,
        alternates: tuple[str, ...] = (),
    ) -> None:
        self._client = client
        self._camera = camera
        self._stream = stream
        self._streams = (stream, *alternates)
        self._playback: asyncio.Task[None] | None = None
        self._enabled = config["cameras"][camera].get("enabled", True)
        super().__init__(
            entry,
            config,
            {
                "enabled_topic": {
                    "msg_callback": self._enabled_message,
                    "topic": f"{config['mqtt']['topic_prefix']}/{camera}/enabled/state",
                    "qos": 0,
                    "encoding": None,
                }
            },
        )
        self._set_entity_id("media_player", camera, "speaker")
        self._attr_unique_id = get_frigate_entity_unique_id(
            entry.entry_id, "media_player", f"{camera}_speaker"
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Attach to the Frigate camera device."""
        return {
            "identifiers": {
                get_frigate_device_identifier(self._config_entry, self._camera)
            }
        }

    @property
    def available(self) -> bool:
        """Match Frigate and camera availability."""
        return self._enabled and super().available

    @callback
    def _enabled_message(self, msg: ReceiveMessage) -> None:
        self._enabled = decode_if_necessary(msg.payload) == "ON"
        if not self._enabled and self._playback:
            self._playback.cancel()
        self.async_write_ha_state()

    async def async_browse_media(
        self, media_content_type: str | None = None, media_content_id: str | None = None
    ) -> BrowseMedia:
        """Browse HA audio sources."""
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.can_expand
            or item.media_content_type.startswith("audio/"),
        )

    async def _negotiate(self, offer: str) -> str:
        answers: list[str] = []

        def receive(message: Any) -> None:
            if isinstance(message, WebRTCAnswer):
                answers.append(message.answer)

        await _async_handle_webrtc_offer(
            self.hass,
            self._client,
            self._config_entry.data[CONF_URL],
            self._stream,
            offer,
            receive,
        )
        if not answers:
            raise HomeAssistantError("No camera WebRTC answer")
        return answers[0]

    async def _select_stream(self) -> None:
        """Check the last working stream first, without starting a retry loop."""
        unknown = False
        for name in dict.fromkeys((self._stream, *self._streams)):
            try:
                stream = await self._client.async_get_go2rtc_stream(name)
            except FrigateApiClientError:
                unknown = True
                continue
            if busy(stream):
                raise HomeAssistantError("Camera speaker is busy")
            supported = _two_way_audio_from_stream(stream)
            if supported:
                self._stream = name
                return
            unknown |= supported is None or not stream.get("producers")
        if unknown:
            raise HomeAssistantError(
                "Could not check the camera speaker",
                translation_domain=DOMAIN,
                translation_key="speaker_unavailable",
            )
        raise HomeAssistantError(
            "No configured live stream supports audio backchannel",
            translation_domain=DOMAIN,
            translation_key="speaker_unsupported",
        )

    async def _play(self, media_id: str, ready: asyncio.Future[None]) -> None:
        try:
            if media_source.is_media_source_id(media_id):
                resolved = await media_source.async_resolve_media(
                    self.hass, media_id, self.entity_id
                )
                media_id = resolved.url
            url = async_process_play_media_url(self.hass, media_id)
            parsed = URL(url)
            if parsed.scheme not in ("http", "https") or not parsed.host:
                raise HomeAssistantError("Use an HA audio source or HTTP(S) URL")
            await self._select_stream()
            await play(async_get_clientsession(self.hass), url, self._negotiate, ready)
        except Exception as exc:
            if not ready.done():
                error = (
                    exc
                    if isinstance(exc, HomeAssistantError)
                    else HomeAssistantError("Unable to play camera audio")
                )
                ready.set_exception(error)
            else:
                _LOGGER.warning(
                    "Camera audio interrupted for %s (%s)",
                    self._camera,
                    type(exc).__name__,
                )
        finally:
            if not ready.done():
                ready.cancel()
            self._attr_state = MediaPlayerState.IDLE
            self.async_write_ha_state()

    async def async_play_media(
        self, media_type: str, media_id: str, **kwargs: Any
    ) -> None:
        """Start one playback session and report negotiation errors to HA."""
        if not self.available or not media_id:
            raise HomeAssistantError("Camera speaker unavailable")
        if self._playback and not self._playback.done():
            raise HomeAssistantError("Camera speaker is busy")
        ready = asyncio.get_running_loop().create_future()
        self._playback = self._config_entry.async_create_background_task(
            self.hass, self._play(media_id, ready), f"frigate_play_{self._camera}"
        )
        task = self._playback
        # A stop can cancel a scheduled task before its coroutine enters finally.
        task.add_done_callback(lambda _: ready.cancel() if not ready.done() else None)
        try:
            await ready
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        if not task.done():
            self._attr_state = MediaPlayerState.PLAYING
            self.async_write_ha_state()

    async def async_media_stop(self) -> None:
        """Stop playback and release the camera speaker."""
        if self._playback and not self._playback.done():
            self._playback.cancel()
            await asyncio.gather(self._playback, return_exceptions=True)

    async def async_will_remove_from_hass(self) -> None:
        """Close playback on integration unload."""
        await self.async_media_stop()
        await super().async_will_remove_from_hass()
