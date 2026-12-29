"""Bridge BlinkPy Live View to Home Assistant's local stream worker."""

import asyncio
from collections.abc import Callable
from contextlib import aclosing
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import ClientConnectionError
from blinkpy.auth import BlinkTwoFARequiredError, UnauthorizedError
from blinkpy.camera import BlinkCamera

from homeassistant.components.stream import HLS_PROVIDER, Stream
from homeassistant.components.stream.core import StreamOutput
from homeassistant.exceptions import HomeAssistantError

from .coordinator import BlinkUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Leave room for a second wake-up and the first HLS segment inside the
# decoder's 30-second open timeout.
FIRST_PACKET_TIMEOUT = 12
PLAYLIST_TIMEOUT = 9
RETRY_DELAY = 1


class LiveViewSource:
    """One private MPEG-TS socket per camera, shared by HA's HLS viewers.

    HA probes stream_source during provider discovery and caches the URL across
    worker restarts. Only a decoder connecting to it should wake the camera.
    """

    def __init__(
        self,
        coordinator: BlinkUpdateCoordinator,
        camera: BlinkCamera,
        on_connect: Callable[[], Stream | None],
    ) -> None:
        self._coordinator = coordinator
        self._camera = camera
        self._on_connect = on_connect
        self._lock = asyncio.Lock()
        self._directory: TemporaryDirectory | None = None
        self._server: asyncio.Server | None = None
        self._worker: asyncio.Task | None = None
        self._closed = False
        self._retried_hls: StreamOutput | None = None

    async def source(self) -> str:
        """Use a private directory so no unauthenticated TCP port is exposed."""
        async with self._lock:
            if self._closed:
                raise HomeAssistantError("Blink camera unloaded")
            if self._directory is None:
                self._directory = await self._coordinator.hass.async_add_executor_job(
                    TemporaryDirectory
                )
            path = Path(self._directory.name) / "live.ts"
            if self._server is None:
                self._server = await asyncio.start_unix_server(self._serve, path)
            return f"unix:{path}"

    async def close(self) -> None:
        """Stop an active session and remove its socket on unload or shutdown."""
        async with self._lock:
            self._closed = True
            if self._server:
                self._server.close()
                self._server.abort_clients()
                await self._server.wait_closed()
                self._server = None
            if self._worker:
                await self._worker
            if self._directory:
                await self._coordinator.hass.async_add_executor_job(
                    self._directory.cleanup
                )
                self._directory = None

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        # HA fans one worker out to all viewers. Never start competing commands.
        if self._closed or self._worker:
            writer.close()
            return
        stream = self._on_connect()
        hls = stream.outputs().get(HLS_PROVIDER) if stream else None
        deadline: asyncio.TimerHandle | None = None

        def pending() -> bool:
            # HA's master playlist needs a complete segment and the next one.
            return bool(
                not self._closed
                and stream
                and hls
                and stream.outputs().get(HLS_PROVIDER) is hls
                and len(hls.sequences) < 2
            )

        def check_playlist() -> None:
            if pending():
                _LOGGER.warning(
                    "Blink Live View for %s received data but no playable HLS "
                    "playlist after %ds",
                    self._camera.name,
                    PLAYLIST_TIMEOUT,
                )
                feed.cancel()

        def first_packet(retried: bool) -> None:
            nonlocal deadline
            if retried:
                self._retried_hls = hls
            if pending():
                deadline = asyncio.get_running_loop().call_later(
                    PLAYLIST_TIMEOUT, check_playlist
                )

        self._worker = asyncio.current_task()
        # Share one retry budget between a failed wake and a decoder restart.
        retry = hls is None or self._retried_hls is not hls
        feed = asyncio.create_task(self._feed(writer, first_packet, retry=retry))
        disconnected = asyncio.create_task(reader.read(1))
        try:
            await asyncio.wait(
                (feed, disconnected), return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            if deadline:
                deadline.cancel()
            disconnected.cancel()
            feed.cancel()
            await asyncio.gather(disconnected, feed, return_exceptions=True)
            self._worker = None
            writer.close()

        if not stream or not hls or not pending():
            return
        if deadline and self._retried_hls is not hls:
            # The next decoder keeps the URL without splicing timestamps.
            self._retried_hls = hls
            stream.update_source(stream.source)
        elif not stream.dynamic_stream_settings.preload_stream:
            # Release waiting readers. A new tap must not rejoin a failed worker.
            await stream.remove_provider(hls)

    async def _feed(
        self,
        writer: asyncio.StreamWriter,
        first_packet: Callable[[bool], None],
        *,
        retry: bool,
    ) -> None:
        """Close the Blink command even on a disconnect before the first frame."""
        # Closing the socket sends HA's worker into a 10s (then 20s, ...)
        # backoff. Retry a failed wake once on the same socket. Once any bytes
        # have reached the muxer, HA must handle the timestamp discontinuity.
        loop = asyncio.get_running_loop()
        requested = loop.time()
        for attempt in range(2 if retry else 1):
            started = False
            try:
                async with (
                    asyncio.timeout(FIRST_PACKET_TIMEOUT) as startup,
                    self._camera.liveview() as session,
                    aclosing(session.iter_mpegts()) as packets,
                ):
                    async for packet in packets:
                        if not started:
                            startup.reschedule(None)
                            started = True
                            first_packet(attempt > 0)
                            _LOGGER.debug(
                                "First Live View packet for %s after %.2fs",
                                self._camera.name,
                                loop.time() - requested,
                            )
                        writer.write(packet)
                        await writer.drain()
                if started:
                    return
                reason = "empty stream"
            except UnauthorizedError, BlinkTwoFARequiredError:
                self._coordinator.config_entry.async_start_reauth(
                    self._coordinator.hass
                )
                return
            except Exception as err:
                # BlinkPy exceptions can include a signed URL. Log only the type.
                reason = type(err).__name__
                if started and isinstance(err, (BrokenPipeError, ConnectionResetError)):
                    _LOGGER.debug("Live View disconnected for %s", self._camera.name)
                    return
                if started or not isinstance(
                    err, (ClientConnectionError, OSError, ValueError)
                ):
                    break
            if retry and attempt == 0:
                _LOGGER.debug(
                    "Retrying Live View for %s (%s)", self._camera.name, reason
                )
                await asyncio.sleep(RETRY_DELAY)

        _LOGGER.warning("Blink Live View failed for %s (%s)", self._camera.name, reason)
