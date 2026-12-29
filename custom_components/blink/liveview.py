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

from homeassistant.exceptions import HomeAssistantError

from .coordinator import BlinkUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Leave room for a second wake-up and the first HLS segment inside the
# decoder's 30-second open timeout.
FIRST_PACKET_TIMEOUT = 12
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
        on_connect: Callable[[], None],
    ) -> None:
        self._coordinator = coordinator
        self._camera = camera
        self._on_connect = on_connect
        self._lock = asyncio.Lock()
        self._directory: TemporaryDirectory | None = None
        self._server: asyncio.Server | None = None
        self._worker: asyncio.Task | None = None
        self._closed = False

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
        self._on_connect()
        self._worker = asyncio.current_task()
        feed = asyncio.create_task(self._feed(writer))
        disconnected = asyncio.create_task(reader.read(1))
        try:
            await asyncio.wait(
                (feed, disconnected), return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            writer.close()
            disconnected.cancel()
            feed.cancel()
            await asyncio.gather(disconnected, feed, return_exceptions=True)
            self._worker = None

    async def _feed(self, writer: asyncio.StreamWriter) -> None:
        """Close the Blink command even on a disconnect before the first frame."""
        # Closing the socket sends HA's worker into a 10s (then 20s, ...)
        # backoff. Retry a failed wake once on the same socket. Once any bytes
        # have reached the muxer, HA must handle the timestamp discontinuity.
        loop = asyncio.get_running_loop()
        requested = loop.time()
        for attempt in range(2):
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
            if attempt == 0:
                _LOGGER.debug(
                    "Retrying Live View for %s (%s)", self._camera.name, reason
                )
                await asyncio.sleep(RETRY_DELAY)

        _LOGGER.warning("Blink Live View failed for %s (%s)", self._camera.name, reason)
