"""Exercise Live View through HA's real camera, websocket and HLS components."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import av
from blinkpy.auth import UnauthorizedError
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.typing import WebSocketGenerator
from pytest_socket import socket_allow_hosts

from homeassistant.components.camera import (
    CameraEntityFeature,
    async_get_stream_source,
    async_request_stream,
)
from homeassistant.components.stream.const import ATTR_SETTINGS, OUTPUT_STARTUP_TIMEOUT
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.blink import liveview as relay

ENTITY = "camera.camera_1"


@pytest.fixture(autouse=True)
async def setup_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    socket_enabled: None,
) -> None:
    socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


def _mpegts() -> bytes:
    """Generate H.264 transport packets without a camera or external executable."""
    data = BytesIO()
    with av.open(data, "w", format="mpegts") as mux:
        video = mux.add_stream("libx264", rate=10)
        video.width, video.height = 160, 96
        video.gop_size = 10
        video.options = {"preset": "ultrafast", "tune": "zerolatency"}
        # Stay inside HA's five-segment window even at faster than real time.
        for i in range(60):
            frame = av.VideoFrame(160, 96, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes([i]) * plane.buffer_size)
            mux.mux(video.encode(frame))
        mux.mux(video.encode())
    return data.getvalue()


async def _check_video(client, url: str) -> None:
    """Decode a full video segment served by HA, not just a playlist URL."""
    base = url.rsplit("/", 1)[0] + "/"
    playlist = await (await client.get(base + "playlist.m3u8")).text()
    assert "#EXT-X-TARGETDURATION:2\n" in playlist
    assert "#EXT-X-PART-INF:PART-TARGET=0.500\n" in playlist
    segment = next(line for line in playlist.splitlines() if line.endswith(".m4s"))
    header = await (await client.get(base + "init.mp4")).read()
    response = await client.get(base + segment)
    assert response.status == 200
    media = await response.read()
    with av.open(BytesIO(header + media)) as stream:
        assert next(stream.decode(video=0)).width == 160


async def test_live_hls(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    camera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Follow Maison's negotiation and decode an actual fMP4 segment."""
    defaults = hass.data["stream"][ATTR_SETTINGS]
    original = replace(defaults)
    video = await hass.async_add_executor_job(_mpegts)
    closed = asyncio.Event()

    async def packets():
        yield video
        await asyncio.Event().wait()

    @asynccontextmanager
    async def liveview():
        try:
            yield MagicMock(iter_mpegts=packets)
        finally:
            closed.set()

    camera.liveview.side_effect = liveview
    state = hass.states.get(ENTITY)
    assert state.attributes["brand"] == "Blink"
    assert state.attributes["supported_features"] & CameraEntityFeature.STREAM
    ws = await hass_ws_client(hass)

    async def command(kind):
        await ws.send_json_auto_id({"type": kind, "entity_id": ENTITY})
        return await ws.receive_json()

    assert not (await command("camera/webrtc/get_client_config"))["success"]
    assert (await command("camera/capabilities"))["result"][
        "frontend_stream_types"
    ] == ["hls"]
    source = await async_get_stream_source(hass, ENTITY)
    camera.liveview.assert_not_called()
    async with asyncio.timeout(10):
        url = (await command("camera/stream"))["result"]["url"]
        assert url.startswith("/api/hls/")
        assert (await command("camera/stream"))["result"]["url"] == url
        master = await (await ws.client.get(url)).text()
        assert "playlist.m3u8" in master
        await _check_video(ws.client, url)
        assert defaults == original
        camera.liveview.assert_called_once()
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        assert closed.is_set()
        assert not Path(source.removeprefix("unix:")).exists()


async def test_disconnect_and_reopen(hass: HomeAssistant, camera: MagicMock) -> None:
    """Reusing HA's cached source creates a fresh command after a disconnect."""
    ended = asyncio.Event()

    async def packets():
        yield b"video"
        await asyncio.Event().wait()

    @asynccontextmanager
    async def liveview():
        try:
            yield MagicMock(iter_mpegts=packets)
        finally:
            ended.set()

    camera.liveview.side_effect = liveview
    sources = await asyncio.gather(
        *(async_get_stream_source(hass, ENTITY) for _ in range(2))
    )
    assert sources[0] == sources[1]
    path = sources[0].removeprefix("unix:")
    async with asyncio.timeout(3):
        for _ in range(2):
            ended.clear()
            reader, writer = await asyncio.open_unix_connection(path)
            assert await reader.readexactly(5) == b"video"
            writer.close()
            await writer.wait_closed()
            await ended.wait()
    assert camera.liveview.call_count == 2


async def _read_source(hass: HomeAssistant) -> bytes:
    """Read one finite decoder connection, including any in-place retry."""
    source = await async_get_stream_source(hass, ENTITY)
    async with asyncio.timeout(3):
        reader, writer = await asyncio.open_unix_connection(
            source.removeprefix("unix:")
        )
        try:
            return await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()


async def test_unauthorized(
    hass: HomeAssistant,
    camera: MagicMock,
    mock_config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An expired Blink session requests reauthentication, not a blank video."""
    reauth = MagicMock()
    monkeypatch.setattr(mock_config_entry, "async_start_reauth", reauth)
    camera.liveview.side_effect = UnauthorizedError()
    assert await _read_source(hass) == b""
    reauth.assert_called_once_with(hass)
    camera.liveview.assert_called_once()


async def test_failed_start_expires(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    camera: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A wake-up without any packets must not keep retrying after viewers leave."""
    attempted = asyncio.Event()

    def reject():
        attempted.set()
        raise NotImplementedError("Unsupported: example://private-url")

    camera.liveview.side_effect = reject
    ws = await hass_ws_client(hass)
    async with asyncio.timeout(5):
        url = await async_request_stream(hass, ENTITY, "hls")
        await attempted.wait()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=OUTPUT_STARTUP_TIMEOUT + 1)
    )
    await hass.async_block_till_done()
    assert (await ws.client.get(url)).status == 404
    assert "private-url" not in caplog.text
    camera.liveview.assert_called_once()


@pytest.mark.parametrize("failure", ["connection", "empty", "timeout"])
async def test_failed_wake_retries_before_first_packet(
    hass: HomeAssistant,
    camera: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """Recover without making the decoder reopen or overlapping Live Views."""
    monkeypatch.setattr(relay, "RETRY_DELAY", 0)
    monkeypatch.setattr(relay, "FIRST_PACKET_TIMEOUT", 0.1)
    sessions = []

    async def packets():
        if camera.liveview.call_count == 1:
            if failure == "timeout":
                await asyncio.Event().wait()
            if failure == "connection":
                raise ConnectionResetError()
            return
        yield b"video"

    @asynccontextmanager
    async def liveview():
        sessions.append("start")
        try:
            yield MagicMock(iter_mpegts=packets)
        finally:
            sessions.append("end")

    camera.liveview.side_effect = liveview
    assert await _read_source(hass) == b"video"
    assert sessions == ["start", "end", "start", "end"]


async def test_never_splice_a_new_session_into_an_active_stream(
    hass: HomeAssistant, camera: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only HA's worker can reset the stream timestamps after playback starts."""
    monkeypatch.setattr(relay, "RETRY_DELAY", 0)

    async def packets():
        yield b"first"
        raise ConnectionResetError()

    camera.liveview.return_value.__aenter__.return_value = MagicMock(
        iter_mpegts=packets
    )
    assert await _read_source(hass) == b"first"
    camera.liveview.assert_called_once()


async def test_wake_retry_is_bounded(
    hass: HomeAssistant, camera: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Let HA apply its normal backoff if the camera remains unreachable."""
    monkeypatch.setattr(relay, "RETRY_DELAY", 0)
    camera.liveview.side_effect = ConnectionResetError()
    assert await _read_source(hass) == b""
    assert camera.liveview.call_count == 2


async def test_dead_start_does_not_leave_the_playlist_waiting(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    camera: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Viewers must not wait for HA's idle timer after both wakes fail."""
    monkeypatch.setattr(relay, "RETRY_DELAY", 0)
    camera.liveview.side_effect = ConnectionResetError()
    ws = await hass_ws_client(hass)
    url = await async_request_stream(hass, ENTITY, "hls")
    async with asyncio.timeout(3):
        assert (await ws.client.get(url)).status == 404
    assert camera.liveview.call_count == 2

    # The next tap should start a new decoder, not rejoin a dead one.
    camera.liveview.side_effect = None
    video = await hass.async_add_executor_job(_mpegts)

    async def packets():
        yield video
        await asyncio.Event().wait()

    camera.liveview.return_value.__aenter__.return_value = MagicMock(
        iter_mpegts=packets
    )
    async with asyncio.timeout(5):
        fresh = await async_request_stream(hass, ENTITY, "hls")
        assert fresh != url
        assert "playlist.m3u8" in await (await ws.client.get(fresh)).text()
        await _check_video(ws.client, fresh)
    assert camera.liveview.call_count == 3


@pytest.mark.parametrize("second_wake", ["video", "silence", "error"])
async def test_transport_header_then_silence_restarts_decoder(
    second_wake: str,
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    camera: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One transport packet isn't playable. Recover on the original HLS URL."""
    monkeypatch.setattr(relay, "PLAYLIST_TIMEOUT", 0.5)
    monkeypatch.setattr(relay, "RETRY_DELAY", 0)
    video = await hass.async_add_executor_job(_mpegts)
    first_closed = asyncio.Event()

    async def packets():
        if camera.liveview.call_count == 1 or second_wake == "silence":
            try:
                yield video[:188]
                await asyncio.Event().wait()
            finally:
                first_closed.set()
        else:
            assert first_closed.is_set()
            if second_wake == "error":
                raise ConnectionResetError()
            yield video
            await asyncio.Event().wait()

    camera.liveview.return_value.__aenter__.return_value = MagicMock(
        iter_mpegts=packets
    )
    ws = await hass_ws_client(hass)
    url = await async_request_stream(hass, ENTITY, "hls")
    async with asyncio.timeout(4):
        response = await ws.client.get(url)
        if second_wake == "video":
            assert response.status == 200
            assert "playlist.m3u8" in await response.text()
            await _check_video(ws.client, url)
        else:
            assert response.status == 404
    assert camera.liveview.call_count == 2
