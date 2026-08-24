"""Test Blink sync module availability."""

from unittest.mock import AsyncMock, MagicMock

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

AFFECTED_ENTITIES = (
    "alarm_control_panel.blink_blink_sync_module",
    "binary_sensor.camera_1_battery",
    "binary_sensor.camera_1_motion",
    "camera.camera_1",
    "sensor.blink_camera_1_temperature",
    "sensor.blink_camera_1_wi_fi_signal_strength",
    "switch.camera_1_camera_motion_detection",
)


async def test_entities_expose_sync_module_refresh_failure_and_recovery(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
) -> None:
    """Entities become unavailable with their module and recover with it."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert all(
        hass.states.get(entity_id).state != STATE_UNAVAILABLE
        for entity_id in AFFECTED_ENTITIES
    )

    async def fail_sync_refresh(force: bool) -> bool:
        sync_module.available = False
        return True

    mock_blink_api.refresh = AsyncMock(side_effect=fail_sync_refresh)
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    # blinkpy reports the account refresh as successful even though this module
    # failed. Module availability must still prevent stale values looking current.
    assert mock_config_entry.runtime_data.last_update_success
    assert all(
        hass.states.get(entity_id).state == STATE_UNAVAILABLE
        for entity_id in AFFECTED_ENTITIES
    )

    async def recover_sync_refresh(force: bool) -> bool:
        sync_module.available = True
        return True

    mock_blink_api.refresh = AsyncMock(side_effect=recover_sync_refresh)
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert all(
        hass.states.get(entity_id).state != STATE_UNAVAILABLE
        for entity_id in AFFECTED_ENTITIES
    )
