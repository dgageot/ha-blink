"""Support for Blink Alarm Control Panel."""

import logging
from typing import override

from blinkpy.auth import UnauthorizedError
from blinkpy.blinkpy import Blink, BlinkSyncModule

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_ATTRIBUTION, DEFAULT_BRAND, DOMAIN
from .coordinator import BlinkConfigEntry, BlinkUpdateCoordinator
from .helpers import OptimisticValue

_LOGGER = logging.getLogger(__name__)

# Give the Blink cloud a moment to publish the new state before confirming it.
CONFIRM_DELAY = 5


def _alarm_state(armed: bool | None) -> AlarmControlPanelState | None:
    """Map the Blink armed flag to an alarm state.

    blinkpy returns None when it could not read the network state. Reporting
    that as "disarmed" would claim the system is off while it may well be armed,
    so it stays unknown instead.
    """
    if armed is None:
        return None
    return (
        AlarmControlPanelState.ARMED_AWAY if armed else AlarmControlPanelState.DISARMED
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BlinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Blink Alarm Control Panels."""
    coordinator = config_entry.runtime_data

    sync_modules = []
    for sync_name, sync_module in coordinator.api.sync.items():
        sync_modules.append(BlinkSyncModuleHA(coordinator, sync_name, sync_module))
    async_add_entities(sync_modules)


class BlinkSyncModuleHA(
    CoordinatorEntity[BlinkUpdateCoordinator], AlarmControlPanelEntity
):
    """Representation of a Blink Alarm Control Panel."""

    _attr_attribution = DEFAULT_ATTRIBUTION
    _attr_supported_features = AlarmControlPanelEntityFeature.ARM_AWAY
    _attr_code_arm_required = False
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self, coordinator: BlinkUpdateCoordinator, name: str, sync: BlinkSyncModule
    ) -> None:
        """Initialize the alarm control panel."""
        super().__init__(coordinator)
        self.api: Blink = coordinator.api
        self.sync = sync
        self._requested_arm = OptimisticValue()
        self._cancel_confirm: CALLBACK_TYPE | None = None
        self._attr_unique_id: str = sync.serial
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sync.serial)},
            name=f"{DOMAIN} {name}",
            manufacturer=DEFAULT_BRAND,
            serial_number=sync.serial,
            sw_version=sync.version,
        )
        self._update_attr()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle coordinator update."""
        self._update_attr()
        super()._handle_coordinator_update()

    @callback
    def _update_attr(self) -> None:
        """Update attributes for alarm control panel."""
        self.sync.attributes["network_info"] = self.api.networks
        self.sync.attributes["associated_cameras"] = list(self.sync.cameras)
        self._attr_extra_state_attributes = self.sync.attributes
        self._attr_alarm_state = _alarm_state(self._requested_arm.apply(self.sync.arm))

    async def _async_set_arm(self, value: bool) -> None:
        """Arm or disarm the sync module and reflect the new state."""
        try:
            await self.sync.async_arm(value)
        except TimeoutError as er:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="failed_arm" if value else "failed_disarm",
            ) from er
        except UnauthorizedError as er:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed("Blink authorization failed") from er

        # Blink acknowledges the command before the network endpoint reports the
        # new value, so show what was asked for and confirm it shortly after.
        self._requested_arm.set(value)
        self._update_attr()
        self.async_write_ha_state()
        self._schedule_confirm()

    @callback
    def _schedule_confirm(self) -> None:
        """Refresh once the Blink cloud had time to publish the new state."""
        self._cancel_confirm_timer()

        async def _confirm(_now) -> None:
            self._cancel_confirm = None
            # Blink is authoritative again, whatever it now reports.
            self._requested_arm.clear()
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

    @override
    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Send disarm command."""
        await self._async_set_arm(False)

    @override
    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Send arm command."""
        await self._async_set_arm(True)
