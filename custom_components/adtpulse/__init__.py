"""ADT Pulse for Home Assistant.

See https://github.com/EVWorth/hass-adtpulse
"""

import asyncio
import logging
from typing import Any
from asyncio import gather

from pyadtpulse.const import (
    ADT_DEFAULT_POLL_INTERVAL,
    ADT_DEFAULT_RELOGIN_INTERVAL,
    ADT_DEFAULT_KEEPALIVE_INTERVAL,
)
from homeassistant.core import HomeAssistant
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_DEVICE_ID,
    CONF_SCAN_INTERVAL,
)
from homeassistant.exceptions import ConfigEntryNotReady, ConfigEntryAuthFailed
from pyadtpulse.pyadtpulse_async import PyADTPulseAsync
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import device_registry
from homeassistant.helpers.typing import ConfigType
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.config_validation import config_entry_only_config_schema

from .const import (
    CONF_HOSTNAME,
    ADTPULSE_DOMAIN,
    CONF_FINGERPRINT,
    CONF_RELOGIN_INTERVAL,
    CONF_KEEPALIVE_INTERVAL,
)
from .utils import (
    get_gateway_unique_id,
    discard_dead_pulse_tasks,
    is_definitive_auth_failure,
    install_pyadtpulse_workarounds,
)
from .coordinator import ADTPulseDataUpdateCoordinator

logger = logging.getLogger(__name__)

# a failed/hung logout must never wedge the entry in FAILED_UNLOAD
UNLOAD_STEP_TIMEOUT = 30  # seconds

SUPPORTED_PLATFORMS = [
    "alarm_control_panel",
    "binary_sensor",
    "sensor",
]

CONFIG_SCHEMA = config_entry_only_config_schema(ADTPULSE_DOMAIN)


async def async_setup(
    hass: HomeAssistant,
    config: ConfigType,  # pylint: disable=unused-argument
) -> bool:
    """Start up the ADT Pulse HA integration.

    Args:
        hass (HomeAssistant): Home Assistant Object
        config (ConfigType): Configuration type

    Returns:
        bool: True if successful
    """
    hass.data.setdefault(ADTPULSE_DOMAIN, {})
    return True


async def async_step_import(self, import_config: dict[str, Any]) -> FlowResult:
    """Import a config entry from configuration.yaml."""
    new_config = {**import_config}
    if self.hass.data[CONF_HOST] is not None:
        new_config.update({CONF_HOSTNAME: self.hass.data[CONF_HOST]})
        new_config.pop(CONF_HOST)
    if self.hass.data[CONF_DEVICE_ID] is not None:
        new_config.update({CONF_FINGERPRINT: self.hass.data[CONF_DEVICE_ID]})
        new_config.pop(CONF_DEVICE_ID)
    return await self.async_step_user(new_config)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Initialize the ADTPulse integration."""
    install_pyadtpulse_workarounds()
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    fingerprint = entry.data.get(CONF_FINGERPRINT)
    poll_interval = entry.options.get(CONF_SCAN_INTERVAL, ADT_DEFAULT_POLL_INTERVAL)
    keepalive = entry.options.get(
        CONF_KEEPALIVE_INTERVAL, ADT_DEFAULT_KEEPALIVE_INTERVAL
    )
    relogin = entry.options.get(CONF_RELOGIN_INTERVAL, ADT_DEFAULT_RELOGIN_INTERVAL)
    # share reference to the service with other components/platforms
    # running within HASS

    host = entry.data[CONF_HOSTNAME]
    if host:
        logger.debug("Using ADT Pulse API host %s", host)
    if username is None or password is None or fingerprint is None:
        raise ConfigEntryAuthFailed("Null value for username, password, or fingerprint")
    service = PyADTPulseAsync(
        username,
        password,
        fingerprint,
        service_host=host,
        keepalive_interval=keepalive,
        relogin_interval=relogin,
    )

    hass.data[ADTPULSE_DOMAIN][entry.entry_id] = service
    try:
        await service.async_login()
    except Exception as ex:  # noqa: BLE001
        # 0.7.10: only a definitive credentials rejection asks for re-auth (HA
        # then stops retrying). Everything else - unexpected/protocol answers
        # like signin.jsp?e=ns (2026-12-01..08), network errors, timeouts, 5xx,
        # parse failures, portal version changes, temporary lockouts - is
        # ConfigEntryNotReady, which HA retries with back-off forever.
        if is_definitive_auth_failure(ex):
            logger.error("ADT Pulse rejected the credentials: %s", ex)
            raise ConfigEntryAuthFailed(
                f"{ADTPULSE_DOMAIN} login rejected: {ex}"
            ) from ex
        logger.error("Unable to connect to ADT Pulse (will retry): %r", ex)
        raise ConfigEntryNotReady(
            f"{ADTPULSE_DOMAIN} could not log in (temporary): {ex}"
        ) from ex

    if service.sites is None:
        logger.error("%s could not retrieve any sites", ADTPULSE_DOMAIN)
        raise ConfigEntryNotReady(f"{ADTPULSE_DOMAIN} could not retrieve any sites")
    try:
        service.site.gateway.poll_interval = poll_interval
    except ValueError as ex:
        logger.warning(
            "Could not set poll interval to %f seconds: %s",
            poll_interval,
            ex,
        )
    # register the gateway device up front so child devices can reference it by
    # device id (via_device_id) regardless of platform setup order
    device_registry.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(ADTPULSE_DOMAIN, get_gateway_unique_id(service.site))},
    )
    coordinator = ADTPulseDataUpdateCoordinator(hass, service)
    hass.data.setdefault(ADTPULSE_DOMAIN, {})
    hass.data[ADTPULSE_DOMAIN][entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, SUPPORTED_PLATFORMS)
    # entities already have their data, no need to call async_refresh()
    entry.async_on_unload(entry.add_update_listener(options_listener))
    await coordinator.start()
    return True


async def options_listener(hass: HomeAssistant, entry: ConfigEntry):
    """Handle options update."""
    new_poll = entry.options.get(CONF_SCAN_INTERVAL)
    new_relogin = entry.options.get(CONF_RELOGIN_INTERVAL)
    new_keepalive = entry.options.get(CONF_KEEPALIVE_INTERVAL)
    coordinator: ADTPulseDataUpdateCoordinator = hass.data[ADTPULSE_DOMAIN][
        entry.entry_id
    ]
    pulse_service = coordinator.adtpulse

    if new_poll is not None and new_poll != "":
        logger.info("Setting new poll interval to %f seconds", new_poll)
    else:
        new_poll = ADT_DEFAULT_POLL_INTERVAL
        logger.info("Re-setting poll interval to default %f seconds", new_poll)
    try:
        pulse_service.site.gateway.poll_interval = new_poll
        coordinator.async_set_updated_data(None)
    except ValueError as ex:
        logger.warning(
            "Could not set poll interval to  %f seconds: %s",
            new_poll,
            ex,
        )

    if new_relogin is None or new_relogin == "":
        new_relogin = ADT_DEFAULT_RELOGIN_INTERVAL
        logger.info("Re-setting relogin interval to default %d seconds", new_relogin)
    else:
        logger.info("Setting new relogin interval to %d seconds", new_relogin)

    if new_keepalive is None or new_keepalive == "":
        new_keepalive = ADT_DEFAULT_KEEPALIVE_INTERVAL
        logger.info(
            "Re-setting keepalive interval to default %d seconds", new_keepalive
        )
    else:
        logger.info("Setting new keepalive interval to %d seconds", new_keepalive)

    try:
        pulse_service.keepalive_interval = new_keepalive
    except ValueError as ex:
        logger.warning(
            "Could not set keepalive interval to %d seconds: %s", new_keepalive, ex
        )

    try:
        pulse_service.relogin_interval = new_relogin
    except ValueError as ex:
        logger.warning(
            "Could not set relogin interval to %d seconds: %s", new_relogin, ex
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    # This is called when an entry/configured device is to be removed. The class
    # needs to unload itself, and remove callbacks. See the classes for further
    # details
    unload_ok = all(
        await gather(
            *[
                hass.config_entries.async_forward_entry_unload(entry, component)
                for component in SUPPORTED_PLATFORMS
            ]
        )
    )

    # Always clean up, and never let a failing stop/logout turn into an unload
    # failure: HA marks the entry FAILED_UNLOAD and no reload can recover it
    # (2026-11-11, pyadtpulse re-raising a dead keepalive task's TypeError).
    coordinator = hass.data.get(ADTPULSE_DOMAIN, {}).pop(entry.entry_id, None)
    if isinstance(coordinator, ADTPulseDataUpdateCoordinator):
        try:
            async with asyncio.timeout(UNLOAD_STEP_TIMEOUT):
                await coordinator.stop()
        except Exception as ex:  # noqa: BLE001
            logger.warning(
                "%s: error stopping update coordinator during unload (ignored): %r",
                ADTPULSE_DOMAIN,
                ex,
            )
        pulse = coordinator.adtpulse
        try:
            discard_dead_pulse_tasks(pulse)
            async with asyncio.timeout(UNLOAD_STEP_TIMEOUT):
                await pulse.async_logout()
        except Exception as ex:  # noqa: BLE001
            logger.warning(
                "%s: Pulse logout failed during unload (ignored): %r",
                ADTPULSE_DOMAIN,
                ex,
            )

    return unload_ok
