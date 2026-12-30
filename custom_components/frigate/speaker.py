"""Play audio through the same WebRTC backchannel as the camera microphone."""

from __future__ import annotations

import asyncio
from fractions import Fraction
from typing import Any, Awaitable, Callable

import aiohttp
from aiortc import (
    AudioStreamTrack,
    RTCConfiguration,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame

from homeassistant.exceptions import HomeAssistantError

RATE = 48000
SAMPLES = RATE // 50


class PlaybackTrack(AudioStreamTrack):
    """Read 20 ms frames with a real-time clock and flush short announcements."""

    def __init__(self, reader: asyncio.StreamReader) -> None:
        super().__init__()
        self.reader = reader
        self.done = asyncio.Event()
        self.started = asyncio.Event()
        self.pts = 0
        self.deadline = 0.0
        self.tail = 15
        self.error: Exception | None = None
        self.eof = False

    async def recv(self) -> AudioFrame:
        """Send one frame. Report decoder errors to the service caller."""
        try:
            data = b""
            if not self.eof:
                try:
                    async with asyncio.timeout(10):
                        data = await self.reader.readexactly(SAMPLES * 2)
                except asyncio.IncompleteReadError as exc:
                    data = exc.partial
                    self.eof = True
            if not data:
                if not self.pts:
                    raise HomeAssistantError("No decodable camera audio")
                if not self.tail:
                    self.done.set()
                    raise MediaStreamError
                self.tail -= 1
            frame = AudioFrame(format="s16", layout="mono", samples=SAMPLES)
            frame.planes[0].update(data.ljust(SAMPLES * 2, b"\0"))
            frame.pts = self.pts
            frame.sample_rate = RATE
            frame.time_base = Fraction(1, RATE)
            self.pts += SAMPLES
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0, self.deadline - loop.time()))
            self.deadline = max(loop.time(), self.deadline) + 0.02
            self.started.set()
            return frame
        except (TimeoutError, OSError, HomeAssistantError) as err:
            self.error = err
            self.done.set()
            raise MediaStreamError from err


async def _feed(response: aiohttp.ClientResponse, writer: asyncio.StreamWriter) -> None:
    """Only pass media bytes to FFmpeg, never a user URL or a shell command."""
    try:
        async for chunk in response.content.iter_chunked(32768):
            writer.write(chunk)
            await writer.drain()
    finally:
        writer.close()


async def _discard(track: Any) -> None:
    """Drain incoming audio if the camera also negotiates a listening track."""
    try:
        while True:
            await track.recv()
    except MediaStreamError:
        return


async def play(
    session: aiohttp.ClientSession,
    url: str,
    negotiate: Callable[[str], Awaitable[str]],
    ready: asyncio.Future[None],
) -> None:
    """Stream one announcement and release all resources on stop or disconnect."""
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=15)
    async with session.get(url, timeout=timeout, raise_for_status=True) as response:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-protocol_whitelist",
            "pipe",
            "-i",
            "pipe:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-f",
            "s16le",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdout and proc.stdin
        track = PlaybackTrack(proc.stdout)
        tasks: list[asyncio.Task[Any]] = [
            asyncio.create_task(_feed(response, proc.stdin))
        ]
        peer = None
        try:
            peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))

            @peer.on("track")
            def on_track(remote: Any) -> None:
                tasks.append(asyncio.create_task(_discard(remote)))

            @peer.on("connectionstatechange")
            def changed() -> None:
                if peer is not None and peer.connectionState in ("failed", "closed"):
                    track.done.set()

            # go2rtc treats a send-only offer as a publishing source.
            sender = peer.addTransceiver(track, direction="sendrecv")
            async with asyncio.timeout(35):
                await peer.setLocalDescription(await peer.createOffer())
                answer = await negotiate(peer.localDescription.sdp)
                await peer.setRemoteDescription(RTCSessionDescription(answer, "answer"))
                if sender.currentDirection not in ("sendonly", "sendrecv"):
                    raise HomeAssistantError("No compatible speaker audio codec")
                start = asyncio.create_task(track.started.wait())
                end = asyncio.create_task(track.done.wait())
                tasks.extend((start, end))
                await asyncio.wait((start, end), return_when=asyncio.FIRST_COMPLETED)
                if not track.started.is_set():
                    raise HomeAssistantError("Could not start camera audio")
                if not ready.done():
                    ready.set_result(None)
            await track.done.wait()
            if track.error or not track.eof:
                raise HomeAssistantError("Camera audio interrupted")
            await tasks[0]
            if await proc.wait():
                raise HomeAssistantError("Camera audio decoding failed")
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            track.stop()
            if peer is not None:
                await peer.close()
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.communicate()
