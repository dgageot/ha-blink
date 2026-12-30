"""Support for Blink system camera."""

from collections.abc import Mapping
import logging
from typing import Any, override

from blinkpy.auth import UnauthorizedError
from blinkpy.camera import BlinkCamera as BlinkCameraAPI
from requests.exceptions import ChunkedEncodingError

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import HLS_PROVIDER, Stream
from homeassistant.components.stream.const import SEGMENT_DURATION_ADJUSTER
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DEFAULT_BRAND, DOMAIN
from .coordinator import BlinkConfigEntry, BlinkSyncModuleEntity, BlinkUpdateCoordinator
from .liveview import LiveViewSource

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

# Shorter parts start sooner still, but stutter as soon as the network does.
PART_DURATION = 0.5


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BlinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Blink Camera."""

    coordinator = config_entry.runtime_data
    entities = [
        BlinkCamera(coordinator, name, camera)
        for name, camera in coordinator.api.cameras.items()
    ]

    async_add_entities(entities)


class BlinkCamera(BlinkSyncModuleEntity, Camera):
    """An implementation of a Blink Camera."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self, coordinator: BlinkUpdateCoordinator, name, camera: BlinkCameraAPI
    ) -> None:
        """Initialize a camera."""
        super().__init__(coordinator, camera.sync)
        Camera.__init__(self)
        self._camera = camera
        self._liveview = LiveViewSource(coordinator, camera, self._prepare_hls)
        self._attr_unique_id = f"{camera.serial}-camera"  # pylint: disable=home-assistant-entity-unique-id-redundant-platform
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, camera.serial)},
            serial_number=camera.serial,
            sw_version=camera.version,
            name=name,
            manufacturer=DEFAULT_BRAND,
            model=camera.camera_type,
        )
        _LOGGER.debug("Initialized blink camera %s", self._camera.name)

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        async def shutdown(_event: Event) -> None:
            await self._liveview.close()

        self.async_on_remove(
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown)
        )

    @override
    async def async_will_remove_from_hass(self) -> None:
        await self._liveview.close()
        if self.stream:
            self.stream.dynamic_stream_settings.preload_stream = False
            for provider in self.stream.outputs().values():
                await self.stream.remove_provider(provider)
        await super().async_will_remove_from_hass()

    def _prepare_hls(self) -> Stream | None:
        """Configure just this camera before the first bytes reach the decoder."""
        if not self.stream or not (hls := self.stream.outputs().get(HLS_PROVIDER)):
            return None
        # HA waits for a complete segment before serving its master playlist.
        # The muxer and HLS output share a per-stream copy of these settings.
        settings = hls.stream_settings
        settings.min_segment_duration = min(
            settings.min_segment_duration, 2 - SEGMENT_DURATION_ADJUSTER
        )
        # Players stay two parts behind the live edge, and wait for them to start.
        # The part timeout keeps its default: a late packet is not a dead camera.
        if settings.ll_hls and settings.part_target_duration > PART_DURATION:
            settings.part_target_duration = PART_DURATION
            settings.hls_advance_part_limit = int(3 / PART_DURATION)

        # HA 2026.8 only starts the timer on the first segment. Without one,
        # a failed wake-up would retry forever, even after the viewer leaves.
        # On newer HA start() is already called and is idempotent.
        hls.idle_timer.start()
        return self.stream

    @override
    async def stream_source(self) -> str:
        """Provide HA's shared decoder a stable source, not a Blink session URL."""
        return await self._liveview.source()

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the camera attributes."""
        return self._camera.attributes

    @override
    async def async_enable_motion_detection(self) -> None:
        """Enable motion detection for the camera."""
        try:
            await self._camera.async_arm(True)
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_arm",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self._camera.motion_enabled = True
        await self.coordinator.async_refresh()

    @override
    async def async_disable_motion_detection(self) -> None:
        """Disable motion detection for the camera."""
        try:
            await self._camera.async_arm(False)
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_disarm",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self._camera.motion_enabled = False
        await self.coordinator.async_refresh()

    @property
    @override
    def motion_detection_enabled(self) -> bool:
        """Return the state of the camera."""
        return self._camera.arm

    @property
    @override
    def brand(self) -> str | None:
        """Return the camera brand."""
        return DEFAULT_BRAND

    async def record(self) -> None:
        """Trigger camera to record a clip."""
        try:
            await self._camera.record()
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_clip",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self.async_write_ha_state()

    async def trigger_camera(self) -> None:
        """Trigger camera to take a snapshot."""
        try:
            await self._camera.snap_picture()
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_snap",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        self.async_write_ha_state()

    @override
    def camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still image response from the camera."""
        try:
            return self._camera.image_from_cache
        except ChunkedEncodingError:
            _LOGGER.debug("Could not retrieve image for %s", self._camera.name)
            return None
        except TypeError:
            _LOGGER.debug("No cached image for %s", self._camera.name)
            return None

    async def save_recent_clips(self, file_path) -> None:
        """Save multiple recent clips to output directory."""
        if not await self.hass.async_add_executor_job(
            self.hass.config.is_allowed_path, file_path
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_path",
                translation_placeholders={"target": file_path},
            )

        try:
            await self._camera.save_recent_clips(output_dir=file_path)
        except OSError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cant_write",
            ) from err
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

    async def save_video(self, filename) -> None:
        """Handle save video service calls."""
        if not await self.hass.async_add_executor_job(
            self.hass.config.is_allowed_path, filename
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_path",
                translation_placeholders={"target": filename},
            )

        try:
            await self._camera.video_to_file(filename)
        except OSError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cant_write",
            ) from err
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er
