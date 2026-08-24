"""Test the Blink alarm control panel."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from blinkpy.auth import UnauthorizedError
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.components.alarm_control_panel import (
    DOMAIN as ALARM_DOMAIN,
    AlarmControlPanelState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_ALARM_ARM_AWAY,
    SERVICE_ALARM_DISARM,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.blink.alarm_control_panel import CONFIRM_DELAY

ENTITY_ID = "alarm_control_panel.blink_blink_sync_module"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("armed", "expected"),
    [
        (True, AlarmControlPanelState.ARMED_AWAY),
        (False, AlarmControlPanelState.DISARMED),
    ],
)
async def test_arm_state_is_reported(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
    armed: bool,
    expected: AlarmControlPanelState,
) -> None:
    """The panel mirrors the sync module arm state."""
    sync_module.arm = armed

    await _setup(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == expected


async def test_unknown_arm_state_is_not_reported_as_disarmed(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
) -> None:
    """An unreadable arm state must not look like a disarmed system."""
    sync_module.arm = None

    await _setup(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


async def test_unavailable_sync_module_state_is_unknown(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
) -> None:
    """A sync module that failed to update stays controllable.

    Home Assistant drops unavailable entities from service calls, so the panel
    must not go unavailable on a failed read or the user could no longer
    arm/disarm it.
    """
    sync_module.arm = None
    sync_module.available = False

    await _setup(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNKNOWN
    assert state.state != STATE_UNAVAILABLE

    await hass.services.async_call(
        ALARM_DOMAIN, SERVICE_ALARM_ARM_AWAY, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    sync_module.async_arm.assert_awaited_once_with(True)


@pytest.mark.parametrize(
    ("service", "expected_arm_call", "expected"),
    [
        (SERVICE_ALARM_ARM_AWAY, True, AlarmControlPanelState.ARMED_AWAY),
        (SERVICE_ALARM_DISARM, False, AlarmControlPanelState.DISARMED),
    ],
)
async def test_arm_updates_state_even_when_api_lags(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
    service: str,
    expected_arm_call: bool,
    expected: AlarmControlPanelState,
) -> None:
    """The new state shows up even while Blink still reports the previous one."""
    sync_module.arm = not expected_arm_call

    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        ALARM_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()

    sync_module.async_arm.assert_awaited_once_with(expected_arm_call)
    assert hass.states.get(ENTITY_ID).state == expected

    # Still shown while the confirmation is pending, even though Blink is stale.
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CONFIRM_DELAY - 1)
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == expected


@pytest.mark.parametrize(
    ("service", "expected_arm_call", "expected"),
    [
        (SERVICE_ALARM_ARM_AWAY, True, AlarmControlPanelState.ARMED_AWAY),
        (SERVICE_ALARM_DISARM, False, AlarmControlPanelState.DISARMED),
    ],
)
async def test_arm_confirmed_by_api(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
    service: str,
    expected_arm_call: bool,
    expected: AlarmControlPanelState,
) -> None:
    """Once Blink reports the new value, it is used as the source of truth."""
    sync_module.arm = not expected_arm_call

    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        ALARM_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()

    sync_module.arm = expected_arm_call
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CONFIRM_DELAY + 1)
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == expected


async def test_api_wins_once_confirmed(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
) -> None:
    """A command that never took effect must not be hidden past the confirmation."""
    sync_module.arm = False

    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        ALARM_DOMAIN, SERVICE_ALARM_ARM_AWAY, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == AlarmControlPanelState.ARMED_AWAY

    # Blink still says disarmed at the confirmation, so it wins again.
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CONFIRM_DELAY + 1)
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == AlarmControlPanelState.DISARMED


async def test_repeated_commands_keep_one_pending_confirmation(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
) -> None:
    """Toggling repeatedly must not pile up confirmation refreshes."""
    sync_module.arm = False

    await _setup(hass, mock_config_entry)
    refreshes_before = mock_blink_api.refresh.await_count

    for service in (
        SERVICE_ALARM_ARM_AWAY,
        SERVICE_ALARM_DISARM,
        SERVICE_ALARM_ARM_AWAY,
    ):
        await hass.services.async_call(
            ALARM_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
        )
    await hass.async_block_till_done()

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CONFIRM_DELAY + 1)
    )
    await hass.async_block_till_done()

    # Only the last command's confirmation runs.
    assert mock_blink_api.refresh.await_count == refreshes_before + 1


async def test_pending_confirmation_cancelled_on_unload(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
) -> None:
    """Unloading must not leave a confirmation refresh behind."""
    sync_module.arm = False

    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        ALARM_DOMAIN, SERVICE_ALARM_ARM_AWAY, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    refreshes_after_unload = mock_blink_api.refresh.await_count

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CONFIRM_DELAY + 1)
    )
    await hass.async_block_till_done()

    assert mock_blink_api.refresh.await_count == refreshes_after_unload


@pytest.mark.parametrize("service", [SERVICE_ALARM_ARM_AWAY, SERVICE_ALARM_DISARM])
async def test_arm_timeout_raises(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
    service: str,
) -> None:
    """A timeout surfaces as an error instead of a silently wrong state."""
    await _setup(hass, mock_config_entry)
    sync_module.async_arm = AsyncMock(side_effect=TimeoutError)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            ALARM_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
        )


@pytest.mark.parametrize("service", [SERVICE_ALARM_ARM_AWAY, SERVICE_ALARM_DISARM])
async def test_arm_unauthorized_triggers_reauth(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
    service: str,
) -> None:
    """An expired token starts a reauth flow."""
    await _setup(hass, mock_config_entry)
    sync_module.async_arm = AsyncMock(side_effect=UnauthorizedError)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            ALARM_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
        )

    await hass.async_block_till_done()
    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )
