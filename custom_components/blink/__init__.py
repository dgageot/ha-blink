"""Support for Blink Home Camera System."""

from copy import deepcopy
import logging
from typing import Any

from blinkpy.auth import Auth
from blinkpy.blinkpy import Blink

from homeassistant.components import persistent_notification
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import CONF_HARDWARE_ID, DEFAULT_SCAN_INTERVAL, DOMAIN, PLATFORMS
from .coordinator import BlinkConfigEntry, BlinkUpdateCoordinator
from .helpers import is_valid_hardware_id, new_hardware_id
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def _reauth_flow_wrapper(
    hass: HomeAssistant, entry: BlinkConfigEntry, data: dict[str, Any]
) -> None:
    """Reauth flow wrapper."""
    entry.async_start_reauth(hass, data=data)
    persistent_notification.async_create(
        hass,
        (
            "Blink configuration migrated to a new version. Please go to the"
            " integrations page to re-configure (such as sending a new 2FA key)."
        ),
        "Blink Migration",
    )


async def async_migrate_entry(hass: HomeAssistant, entry: BlinkConfigEntry) -> bool:
    """Handle migration of a previous version config entry."""
    _LOGGER.debug("Migrating from version %s", entry.version)
    data = {**entry.data}
    if entry.version == 1:
        data.pop("login_response", None)
        await _reauth_flow_wrapper(hass, entry, data)
        return False
    if entry.version == 2:
        await _reauth_flow_wrapper(hass, entry, data)
        return False
    if entry.version in (3, 4):
        # Version 5 is what the built-in integration uses, so that an entry can move
        # between the two. BlinkPy only accepts a UUID as hardware_id: drop the legacy
        # device_id (historically the literal "Home Assistant") so that a valid one
        # gets generated and stored on setup.
        data.pop("device_id", None)
        hass.config_entries.async_update_entry(entry, data=data, version=5)
        return True
    return True


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Blink."""

    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: BlinkConfigEntry) -> bool:
    """Set up Blink via config entry."""
    _async_import_options_from_data_if_missing(hass, entry)
    _async_ensure_hardware_id(hass, entry)
    session = async_get_clientsession(hass)
    blink = Blink(session=session)
    auth_data = deepcopy(dict(entry.data))
    blink.auth = Auth(
        auth_data,
        no_prompt=True,
        session=session,
        callback=lambda: _async_update_entry_data(hass, entry, blink),
    )
    scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    # The coordinator alone sets the pace. BlinkPy would otherwise skip a refresh that
    # comes too soon, like the one that confirms an arm command seconds after a poll.
    blink.refresh_rate = 0
    coordinator = BlinkUpdateCoordinator(hass, entry, blink, scan_interval)

    try:
        await coordinator.async_config_entry_first_refresh()
    finally:
        # Auth.startup() renews the token without invoking the callback. Store it even
        # when the setup fails later on: the retry must not reuse the previous token.
        _async_update_entry_data(hass, entry, blink)

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


@callback
def _async_update_entry_data(
    hass: HomeAssistant, entry: BlinkConfigEntry, blink: Blink
) -> None:
    """Update the config entry data after token refresh."""
    # A copy, BlinkPy changes the dict it returns in place on every refresh
    hass.config_entries.async_update_entry(
        entry, data=dict(blink.auth.login_attributes)
    )


@callback
def _async_ensure_hardware_id(hass: HomeAssistant, entry: BlinkConfigEntry) -> None:
    """Store a stable hardware ID, generating one if it is missing or invalid.

    blinkpy silently replaces an invalid hardware ID with a random UUID but never
    persists it, so without this the ID changes on every restart and Blink revokes
    the refresh token.
    """
    if is_valid_hardware_id(entry.data.get(CONF_HARDWARE_ID)):
        return
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_HARDWARE_ID: new_hardware_id()}
    )


@callback
def _async_import_options_from_data_if_missing(
    hass: HomeAssistant, entry: BlinkConfigEntry
) -> None:
    options = dict(entry.options)
    if CONF_SCAN_INTERVAL not in entry.options:
        options[CONF_SCAN_INTERVAL] = entry.data.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        hass.config_entries.async_update_entry(entry, options=options)


async def async_unload_entry(hass: HomeAssistant, entry: BlinkConfigEntry) -> bool:
    """Unload Blink entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: BlinkConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow removal of a device that is no longer on the Blink account."""
    blink = entry.runtime_data.api
    serials = {camera.serial for camera in blink.cameras.values()} | {
        sync_module.serial for sync_module in blink.sync.values()
    }
    return not any(
        identifier[0] == DOMAIN and identifier[1] in serials
        for identifier in device_entry.identifiers
    )
