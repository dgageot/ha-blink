"""Test the Blink switch."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from blinkpy.auth import UnauthorizedError
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.blink.switch import CONFIRM_DELAY

ENTITY_ID = "switch.camera_1_camera_motion_detection"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("motion_enabled", "expected"), [(True, STATE_ON), (False, STATE_OFF)]
)
async def test_motion_state_is_reported(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    motion_enabled: bool,
    expected: str,
) -> None:
    """The switch mirrors the camera motion detection state."""
    camera.motion_enabled = motion_enabled

    await _setup(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == expected


@pytest.mark.parametrize("motion_enabled", [None, "unknown"])
async def test_unknown_motion_state_is_not_reported_as_off(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    motion_enabled: bool | str | None,
) -> None:
    """An unread motion state must not look like motion detection is off."""
    camera.motion_enabled = motion_enabled

    await _setup(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("service", "expected_arm_call", "expected"),
    [(SERVICE_TURN_ON, True, STATE_ON), (SERVICE_TURN_OFF, False, STATE_OFF)],
)
async def test_toggle_updates_state_even_when_api_lags(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    service: str,
    expected_arm_call: bool,
    expected: str,
) -> None:
    """The new state shows up even while Blink still reports the previous one."""
    camera.motion_enabled = not expected_arm_call

    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()

    camera.async_arm.assert_awaited_once_with(expected_arm_call)
    assert hass.states.get(ENTITY_ID).state == expected


async def test_api_wins_once_confirmed(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
) -> None:
    """A command that never took effect must not be hidden past the confirmation."""
    camera.motion_enabled = False

    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CONFIRM_DELAY + 1)
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.parametrize("service", [SERVICE_TURN_ON, SERVICE_TURN_OFF])
async def test_toggle_timeout_raises(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    service: str,
) -> None:
    """A timeout surfaces as an error instead of a silently wrong state."""
    await _setup(hass, mock_config_entry)
    camera.async_arm = AsyncMock(side_effect=TimeoutError)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
        )


@pytest.mark.parametrize("service", [SERVICE_TURN_ON, SERVICE_TURN_OFF])
async def test_toggle_unauthorized_triggers_reauth(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    service: str,
) -> None:
    """An expired token starts a reauth flow."""
    await _setup(hass, mock_config_entry)
    camera.async_arm = AsyncMock(side_effect=UnauthorizedError)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: ENTITY_ID}, blocking=True
        )

    await hass.async_block_till_done()
    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )
