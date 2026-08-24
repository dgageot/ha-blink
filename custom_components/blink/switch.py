"""Support for Blink Motion detection switches."""

from typing import Any, override

from blinkpy.auth import UnauthorizedError

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_BRAND, DOMAIN, TYPE_CAMERA_ARMED
from .coordinator import BlinkConfigEntry, BlinkUpdateCoordinator
from .helpers import OptimisticValue

# Give the Blink cloud a moment to publish the new state before confirming it.
CONFIRM_DELAY = 5

SWITCH_TYPES: tuple[SwitchEntityDescription, ...] = (
    SwitchEntityDescription(
        key=TYPE_CAMERA_ARMED,
        translation_key="camera_motion",
        device_class=SwitchDeviceClass.SWITCH,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BlinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Blink switches."""
    coordinator = config_entry.runtime_data

    async_add_entities(
        BlinkSwitch(coordinator, camera, description)
        for camera in coordinator.api.cameras
        for description in SWITCH_TYPES
    )


class BlinkSwitch(CoordinatorEntity[BlinkUpdateCoordinator], SwitchEntity):
    """Representation of a Blink motion detection switch."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: BlinkUpdateCoordinator,
        camera,
        description: SwitchEntityDescription,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self._camera = coordinator.api.cameras[camera]
        self.entity_description = description
        self._requested_motion = OptimisticValue()
        self._cancel_confirm: CALLBACK_TYPE | None = None
        serial = self._camera.serial
        self._attr_unique_id = f"{serial}-{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            serial_number=serial,
            name=camera,
            manufacturer=DEFAULT_BRAND,
            model=self._camera.camera_type,
        )

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._async_set_motion(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._async_set_motion(False)

    async def _async_set_motion(self, value: bool) -> None:
        """Enable or disable motion detection and reflect the new state."""
        try:
            await self._camera.async_arm(value)
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_arm_motion"
                if value
                else "failed_disarm_motion",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        # Blink acknowledges the command before it reports the new value, so show
        # what was asked for and confirm it shortly after.
        self._requested_motion.set(value)
        self.async_write_ha_state()
        self._schedule_confirm()

    @callback
    def _schedule_confirm(self) -> None:
        """Refresh once the Blink cloud had time to publish the new state."""
        self._cancel_confirm_timer()

        async def _confirm(_now) -> None:
            self._cancel_confirm = None
            # Blink is authoritative again, whatever it now reports.
            self._requested_motion.clear()
            await self.coordinator.async_refresh()

        self._cancel_confirm = async_call_later(self.hass, CONFIRM_DELAY, _confirm)

    @callback
    def _cancel_confirm_timer(self) -> None:
        """Cancel a pending confirmation refresh."""
        if self._cancel_confirm:
            self._cancel_confirm()
            self._cancel_confirm = None

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Cancel the pending confirmation refresh."""
        self._cancel_confirm_timer()
        await super().async_will_remove_from_hass()

    @property
    @override
    def is_on(self) -> bool | None:
        """Return if Camera Motion is enabled."""
        enabled = self._camera.motion_enabled
        # blinkpy reports None or "unknown" before it has read the real value;
        # returning False there would wrongly show motion detection as off.
        reported = enabled if isinstance(enabled, bool) else None
        return self._requested_motion.apply(reported)
