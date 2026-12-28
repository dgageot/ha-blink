"""Test the Blink init."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
from blinkpy.auth import Auth, LoginError
from blinkpy.blinkpy import Blink
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import HARDWARE_ID
from custom_components.blink import async_remove_config_entry_device
from custom_components.blink.const import DEFAULT_SCAN_INTERVAL, DOMAIN
from custom_components.blink.helpers import is_valid_hardware_id
from custom_components.blink.services import SERVICE_SAVE_VIDEO

CAMERA_NAME = "Camera 1"
FILENAME = "blah"
PIN = "1234"


@pytest.mark.parametrize(
    ("the_error", "available"),
    [(ClientError, False), (TimeoutError, False), (None, False)],
)
async def test_setup_not_ready(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    the_error,
    available,
) -> None:
    """Test setup failed because we can't connect to the Blink system."""

    mock_blink_api.start = AsyncMock(side_effect=the_error)
    mock_blink_api.available = available

    mock_config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_not_ready_authkey_required(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup failed because 2FA is needed to connect to the Blink system."""

    mock_blink_api.start = AsyncMock(side_effect=LoginError)

    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_unload_entry(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unload doesn't un-register services."""

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert hass.services.has_service(DOMAIN, SERVICE_SAVE_VIDEO)


async def test_scan_interval_controls_coordinator_polling(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The scan interval option controls how often Blink is polled."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_SCAN_INTERVAL: 60}
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert coordinator.update_interval == timedelta(seconds=60)


async def test_default_scan_interval_is_unchanged(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The default scan interval remains five minutes."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)
    assert DEFAULT_SCAN_INTERVAL == 300


async def test_migrate_V0(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test migration script version 0."""
    mock_config_entry.add_to_hass(hass)

    hass.config_entries.async_update_entry(mock_config_entry, version=0)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(("version"), [1, 2])
async def test_migrate(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    version,
) -> None:
    """Test migration scripts."""
    mock_config_entry.add_to_hass(hass)

    hass.config_entries.async_update_entry(
        mock_config_entry,
        version=version,
        data={**mock_config_entry.data, "login_response": "Blah"},
    )

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_migrate_v3_to_v5(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test migration from version 3 to 5 drops the legacy non-UUID device_id."""
    mock_config_entry.add_to_hass(hass)

    data = {**mock_config_entry.data}
    data.pop("hardware_id", None)
    data["device_id"] = "Home Assistant"
    hass.config_entries.async_update_entry(
        mock_config_entry,
        version=3,
        data=data,
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 5
    assert "device_id" not in entry.data
    assert is_valid_hardware_id(entry.data["hardware_id"])


async def test_migrate_v4_keeps_the_login(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Moving to version 5 must not cost a new 2FA code."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=4)
    before = dict(mock_config_entry.data)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.version == 5
    assert dict(mock_config_entry.data) == before
    assert not hass.config_entries.flow.async_progress()


async def test_only_devices_gone_from_the_account_can_be_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    camera: MagicMock,
    sync_module: MagicMock,
) -> None:
    """A device still on the account stays, one that left it can go."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for serial, removable in (
        (camera.serial, False),
        (sync_module.serial, False),
        ("sold", True),
    ):
        device = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id, identifiers={(DOMAIN, serial)}
        )
        assert (
            await async_remove_config_entry_device(hass, mock_config_entry, device)
            is removable
        )


async def test_invalid_hardware_id_is_replaced_and_persisted(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """An invalid hardware ID is replaced by a UUID and written to the entry."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, "hardware_id": "Home Assistant"},
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert is_valid_hardware_id(entry.data["hardware_id"])


async def test_hardware_id_is_stable_across_reloads(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A valid hardware ID must survive reloads, otherwise Blink forces 2FA again."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    hardware_id = hass.config_entries.async_get_entry(mock_config_entry.entry_id).data[
        "hardware_id"
    ]

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry.data["hardware_id"] == hardware_id == HARDWARE_ID


async def _setup_with_real_auth(
    hass: HomeAssistant, entry: MockConfigEntry, mock_blink_api: MagicMock
) -> Auth:
    """Set up the entry with blinkpy's own Auth, which owns the dict it exposes."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return mock_blink_api.auth


async def test_every_token_refresh_is_stored(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_blink_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Every refreshed token reaches the disk, not only the first one."""
    auth = await _setup_with_real_auth(hass, mock_config_entry, mock_blink_api)

    for token in ("first", "second", "third"):
        auth.refresh_token = token
        auth.callback()
        # What a restart would read back.
        await hass.config_entries._store.async_save(hass.config_entries._data_to_save())
        assert mock_config_entry.data["refresh_token"] == token

        # Blinkpy goes on changing its own dict: the entry must not follow.
        auth.data["refresh_token"] = "in memory only"
        assert mock_config_entry.data["refresh_token"] == token


async def test_token_renewed_at_startup_is_stored(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Blinkpy renews the token on start without telling anybody."""

    async def _start() -> bool:
        mock_blink_api.auth.refresh_token = "renewed"
        return True

    mock_blink_api.start = AsyncMock(side_effect=_start)

    await _setup_with_real_auth(hass, mock_config_entry, mock_blink_api)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data["refresh_token"] == "renewed"


async def test_token_renewed_by_a_failed_setup_is_stored(
    hass: HomeAssistant,
    mock_blink_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The next attempt must not log in with a token this one already used."""

    async def _start() -> bool:
        mock_blink_api.auth.refresh_token = "renewed"
        raise TimeoutError

    mock_blink_api.start = AsyncMock(side_effect=_start)

    await _setup_with_real_auth(hass, mock_config_entry, mock_blink_api)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.data["refresh_token"] == "renewed"


async def test_polls_are_never_skipped_nor_forced(
    hass: HomeAssistant,
    mock_blink_auth_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    sync_module: MagicMock,
    camera: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Every refresh reads Blink, without downloading again what is cached.

    With blinkpy's own Blink: it is the one that skips a refresh that comes too
    soon, and that turns a forced one into another download of every clip.
    """

    async def _start(blink: Blink) -> bool:
        blink.available = True
        blink.sync = {sync_module.name: sync_module}
        blink.cameras = {camera.name: camera}
        return True

    mock_config_entry.add_to_hass(hass)
    with (
        patch.object(Blink, "start", autospec=True, side_effect=_start),
        patch.object(Blink, "get_homescreen", AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert sync_module.refresh.await_count == 1

        # The confirmation of a command comes seconds after a poll.
        freezer.tick(5)
        await mock_config_entry.runtime_data.async_refresh()
        assert sync_module.refresh.await_count == 2

    for call in sync_module.refresh.await_args_list:
        assert not call.kwargs.get("force_cache")
