"""Check camera speaker discovery, playback and teardown without hardware."""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, call, patch

from custom_components.frigate import media_player as mp, speaker
from custom_components.frigate.speaker import PlaybackTrack
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.exceptions import HomeAssistantError

STREAM = {"producers": [{"medias": ["audio, sendonly, PCMA/8000"]}]}


class TestSpeakers(IsolatedAsyncioTestCase):
    """Cover both orders of loading the camera and media player platforms."""

    def setUp(self) -> None:
        self.client = AsyncMock()
        self.client.async_get_go2rtc_stream.return_value = STREAM
        self.data: dict[str, Any] = {
            mp.ATTR_CLIENT: self.client,
            mp.ATTR_CONFIG: {
                "cameras": {"door": {"live": {"streams": {"HD": "main"}}}},
                "go2rtc": {"streams": {"main": ["rtsp://test"]}},
                "mqtt": {"topic_prefix": "frigate"},
            },
        }
        self.hass: Any = SimpleNamespace(data={mp.DOMAIN: {"id": self.data}})
        self.entry: Any = SimpleNamespace(
            entry_id="id",
            options={mp.CONF_ENABLE_WEBRTC: True},
            async_on_unload=Mock(),
            async_create_background_task=lambda hass, coro, name: asyncio.create_task(
                coro
            ),
        )
        self.entities: list[Any] = []

    async def setup_platform(self) -> None:
        """Load the media player platform."""
        await mp.async_setup_entry(
            self.hass, self.entry, Mock(side_effect=self.entities.extend)
        )

    async def test_camera_discovery(self) -> None:
        await self.setup_platform()
        self.assertFalse(self.entities)
        self.data[mp.ATTR_ADD_SPEAKER]("door", "main", True)
        self.data[mp.ATTR_ADD_SPEAKER]("door", "main", True)
        self.assertEqual(len(self.entities), 1)
        self.assertEqual(self.entities[0].entity_id, "media_player.door_speaker")
        self.client.async_get_go2rtc_stream.assert_not_called()
        self.assertIsNone(self.entry.async_on_unload.call_args.args[0]())
        self.assertNotIn(mp.ATTR_ADD_SPEAKER, self.data)

    async def test_on_demand_registers_without_speaker_probe(self) -> None:
        self.data[mp.ATTR_CONFIG]["cameras"]["door"]["live"]["mode"] = "on_demand"
        for enabled in (True, False):
            self.entry.options = {mp.CONF_ENABLE_WEBRTC: enabled}
            self.entities.clear()
            await self.setup_platform()
            self.data[mp.ATTR_ADD_SPEAKER]("door", "main", True)
            await asyncio.sleep(0)
            self.client.async_get_go2rtc_stream.assert_not_called()
            self.assertEqual(len(self.entities), 1)
            self.assertEqual(self.entities[0].entity_id, "media_player.door_speaker")

    async def test_on_demand_only_uses_configured_streams(self) -> None:
        config = self.data[mp.ATTR_CONFIG]
        config["cameras"] = {
            "missing": {"live": {"mode": "on_demand"}},
            "main": {"live": {"mode": "on_demand"}, "enabled_in_config": False},
        }
        await self.setup_platform()
        self.assertEqual(self.entities, [])
        config["cameras"]["main"]["enabled_in_config"] = True
        await self.setup_platform()
        self.assertEqual(self.entities[0].entity_id, "media_player.main_speaker")
        self.client.async_get_go2rtc_stream.assert_not_called()

    async def test_on_demand_playback(self) -> None:
        config = self.data[mp.ATTR_CONFIG]
        config["cameras"]["door"]["live"] = {
            "mode": "on_demand",
            "streams": {"HD": "main", "SD": "sub"},
        }
        config["go2rtc"]["streams"]["sub"] = ["rtsp://test/sub"]
        await self.setup_platform()
        player = self.entities[0]
        player.hass = self.hass
        player.async_write_ha_state = Mock()
        player._available = True
        probe = self.client.async_get_go2rtc_stream
        url = "http://example.invalid/a.wav"
        no_talk = {"producers": [{"medias": ["video, recvonly, H264"]}]}

        async def finish(session: Any, source: str, negotiate: Any, ready: Any) -> None:
            ready.set_result(None)

        with (
            patch.object(mp, "play", AsyncMock(side_effect=finish)) as play,
            patch.object(mp, "async_get_clientsession"),
            patch.object(
                mp, "async_process_play_media_url", side_effect=lambda _, u: u
            ),
        ):
            with self.assertRaises(HomeAssistantError):
                await player.async_play_media("music", "file:///invalid")
            probe.assert_not_called()
            for response, key in (
                (no_talk, "speaker_unsupported"),
                ({"producers": []}, "speaker_unavailable"),
            ):
                probe.return_value = response
                with self.assertRaises(HomeAssistantError) as error:
                    await player.async_play_media("music", url)
                self.assertEqual(error.exception.translation_key, key)
                self.assertEqual(player.state, MediaPlayerState.IDLE)
            play.assert_not_called()
            probe.reset_mock()
            probe.side_effect = [
                no_talk,
                STREAM,
                STREAM,
                dict(STREAM, speaker_busy=True),
            ]
            for _ in range(2):
                await player.async_play_media("music", url)
                self.assertEqual(player._stream, "sub")
                self.assertEqual(player.state, MediaPlayerState.IDLE)
            with self.assertRaisesRegex(HomeAssistantError, "busy"):
                await player.async_play_media("music", url)
            self.assertEqual(play.await_count, 2)
            self.assertEqual(
                probe.await_args_list,
                [call("main"), call("sub"), call("sub"), call("sub")],
            )

    async def test_without_native_web_rtc(self) -> None:
        self.entry.options = {}
        await self.setup_platform()
        await asyncio.sleep(0)
        self.assertEqual(len(self.entities), 1)
        self.client.async_get_go2rtc_stream.assert_awaited_once_with("main")

    async def test_play_and_stop(self) -> None:
        self.data[mp.ATTR_SPEAKERS] = {"door": ("main", True)}
        await self.setup_platform()
        player = self.entities[0]
        player.hass = self.hass
        player.async_write_ha_state = Mock()
        player._available = True
        url = "http://example.invalid/door.wav"

        async def play(
            session: Any, source: str, negotiate: Any, ready: asyncio.Future[None]
        ) -> None:
            self.assertEqual(source, url)
            ready.set_result(None)
            await asyncio.Event().wait()

        resolve = AsyncMock(return_value=SimpleNamespace(url=url))
        with (
            patch.object(mp, "play", play),
            patch.object(mp, "async_get_clientsession"),
            patch.object(
                mp, "async_process_play_media_url", side_effect=lambda _, u: u
            ),
            patch.object(mp.media_source, "async_resolve_media", resolve),
        ):
            for source in (
                "media-source://tts/test",
                "media-source://media_source/local/bell.wav",
                url,
            ):
                await player.async_play_media("music", source)
                self.assertEqual(player.state, MediaPlayerState.PLAYING)
                with self.assertRaises(HomeAssistantError):
                    await player.async_play_media("music", url)
                await player.async_media_stop()
                self.assertEqual(player.state, MediaPlayerState.IDLE)
            self.assertEqual(resolve.await_count, 2)
            with self.assertRaises(HomeAssistantError):
                await player.async_play_media("music", "file:///etc/hosts")
            self.client.async_get_go2rtc_stream.return_value = dict(
                STREAM, speaker_busy=True
            )
            with self.assertRaises(HomeAssistantError):
                await player.async_play_media("music", url)

    def test_ignore_probe_but_reject_active_microphone(self) -> None:
        consumer = {
            "format_name": "probe",
            "receivers": [{"codec": {"codec_type": "audio"}}],
        }
        self.assertFalse(mp.busy({"consumers": [consumer]}))
        consumer["format_name"] = "webrtc/json"
        self.assertTrue(mp.busy({"consumers": [consumer]}))

    async def test_short_announcement(self) -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(bytes(40))
        reader.feed_eof()
        track = PlaybackTrack(reader)
        first = await track.recv()
        second = await track.recv()
        self.assertEqual(first.samples, 960)
        self.assertEqual(second.pts, 960)
        self.assertTrue(track.eof)
        track.tail = 0
        with self.assertRaises(speaker.MediaStreamError):
            await track.recv()
        self.assertTrue(track.done.is_set())
        empty = PlaybackTrack(reader)
        with self.assertRaises(speaker.MediaStreamError):
            await empty.recv()
        self.assertIsInstance(empty.error, HomeAssistantError)

    async def test_discovery_retry(self) -> None:
        self.entry.options = {}
        self.client.async_get_go2rtc_stream.side_effect = [
            mp.FrigateApiClientError("offline"),
            STREAM,
        ]
        with patch.object(mp, "TWO_WAY_AUDIO_RETRY_SECONDS", 0):
            await self.setup_platform()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        self.assertEqual(len(self.entities), 1)

    async def test_availability_and_offer(self) -> None:
        self.enterContext(
            patch.object(mp, "async_process_play_media_url", new=lambda _, url: url)
        )
        self.entry.data = {mp.CONF_URL: "http://example.invalid"}
        self.data[mp.ATTR_SPEAKERS] = {"door": ("main", True)}
        await self.setup_platform()
        player = self.entities[0]
        player.hass = self.hass
        player._available = True
        player.async_write_ha_state = Mock()
        with patch.object(mp.media_source, "async_browse_media", AsyncMock()) as browse:
            await player.async_browse_media()
            check = browse.call_args.kwargs["content_filter"]
            self.assertTrue(check(SimpleNamespace(can_expand=True)))
            self.assertFalse(
                check(SimpleNamespace(can_expand=False, media_content_type="video/mp4"))
            )
        with patch.object(mp, "_async_handle_webrtc_offer", AsyncMock()) as signal:
            with self.assertRaises(HomeAssistantError):
                await player._negotiate("offer")
            signal.side_effect = lambda *args: args[-1](mp.WebRTCAnswer("sdp"))
            self.assertEqual(await player._negotiate("offer"), "sdp")

        self.client.async_get_go2rtc_stream.return_value = {}
        with self.assertRaises(HomeAssistantError):
            await player.async_play_media("music", "http://example.invalid/a.wav")

        pending = asyncio.Event()

        async def wait_for_stream(name: str) -> None:
            pending.set()
            await asyncio.Event().wait()

        self.client.async_get_go2rtc_stream.side_effect = wait_for_stream
        job = asyncio.create_task(
            player.async_play_media("music", "http://example.invalid/a.wav")
        )
        await asyncio.wait_for(pending.wait(), timeout=2)
        player._enabled_message(SimpleNamespace(payload=b"OFF"))
        with self.assertRaises(asyncio.CancelledError):
            await job
        with self.assertRaises(HomeAssistantError):
            await player.async_play_media("music", "http://example.invalid/a.wav")
        self.assertFalse(player.available)
        player._enabled_message(SimpleNamespace(payload=b"ON"))
        self.assertTrue(player.available)
        ready = asyncio.get_running_loop().create_future()
        ready.set_result(None)
        self.client.async_get_go2rtc_stream.side_effect = mp.FrigateApiClientError(
            "offline"
        )
        with self.assertLogs(mp.__name__, level="WARNING"):
            await player._play("http://example.invalid/a.wav", ready)

    async def test_decoder_and_peer_teardown(self) -> None:
        """Check resource ownership at each stage of WebRTC negotiation."""
        for case in ("success", "codec", "disconnect", "decode", "exit", "unavailable"):
            with self.subTest(case=case):
                await self.check_session(case)

    async def check_session(self, case: str) -> None:
        session = Mock()
        response = Mock()

        async def chunks(size: int) -> Any:
            yield b"audio"

        response.content.iter_chunked = chunks
        session.get.return_value = AsyncMock()
        session.get.return_value.__aenter__.return_value = response
        proc = Mock(returncode=None)
        proc.stdin.drain = AsyncMock()
        proc.stdout = asyncio.StreamReader()
        proc.stdout.feed_data(bytes(1920))
        proc.stdout.feed_eof()
        proc.communicate = AsyncMock()
        proc.wait = AsyncMock(return_value=int(case == "exit"))
        if case == "unavailable":
            proc.kill.side_effect = ProcessLookupError()

        peer = Mock()
        peer.createOffer = AsyncMock()
        peer.setLocalDescription = AsyncMock()
        peer.addTransceiver.return_value.currentDirection = (
            "inactive" if case == "codec" else "sendonly"
        )
        peer.close = AsyncMock()
        events: dict[str, Any] = {}
        peer.on.side_effect = lambda event: lambda fn: events.setdefault(event, fn)

        async def answer(description: Any) -> None:
            local = peer.addTransceiver.call_args.args[0]
            remote = AsyncMock()
            remote.recv.side_effect = speaker.MediaStreamError
            events["track"](remote)
            await asyncio.sleep(0)
            if case == "unavailable":
                peer.connectionState = "failed"
                events["connectionstatechange"]()
                return
            await local.recv()
            if case == "disconnect":
                peer.connectionState = "closed"
                events["connectionstatechange"]()
            else:
                local.eof = True
                if case == "decode":
                    local.error = OSError()
                local.done.set()

        peer.setRemoteDescription = answer
        ready = asyncio.get_running_loop().create_future()
        with (
            patch.object(
                speaker.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)
            ),
            patch.object(speaker, "RTCPeerConnection", return_value=peer),
        ):
            job = speaker.play(
                session,
                "http://example.invalid/a",
                AsyncMock(return_value="answer"),
                ready,
            )
            if case == "success":
                await job
                self.assertTrue(ready.done())
                proc.stdin.write.assert_called_once_with(b"audio")
            else:
                with self.assertRaises(HomeAssistantError):
                    await job
        peer.close.assert_awaited_once()
        proc.communicate.assert_awaited_once()
