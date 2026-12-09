"""0.7.10: only a definitive credentials rejection asks for re-auth.

2026-12-01..08: Pulse answered the login with signin.jsp?e=ns, pyadtpulse raised
PulseAuthenticationError ("unexpected response"), setup raised
ConfigEntryAuthFailed and HA stopped retrying for a week. Mocked pyadtpulse
objects only; nothing talks to ADT.
Run: pytest tests/ (needs homeassistant + pyadtpulse + pytest-asyncio).
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from yarl import URL
from homeassistant.exceptions import ConfigEntryNotReady, ConfigEntryAuthFailed
from pyadtpulse.exceptions import (
    PulseNotLoggedInError,
    PulseMFARequiredError,
    PulseAccountLockedError,
    PulseAuthenticationError,
    PulseServerConnectionError,
)
from pyadtpulse.pulse_backoff import PulseBackoff
from pyadtpulse.pulse_connection import PulseConnection

import custom_components.adtpulse as integration
from custom_components.adtpulse import coordinator as coord_mod
from custom_components.adtpulse.utils import (
    PulseLoginProtocolError,
    is_definitive_auth_failure,
    install_login_classification,
)
from custom_components.adtpulse.coordinator import ADTPulseDataUpdateCoordinator

BASE = "https://portal.adtpulse.com/myhome/31.0.0-39"
WARN_PAGE = (
    "<html><body><div id='warnMsgContents'>{}</div></body></html>"
)


def fake_connection():
    conn = object.__new__(PulseConnection)
    props = MagicMock()
    props.make_url = lambda uri: BASE + uri
    conn._connection_properties = props
    conn._login_backoff = PulseBackoff("login", 1.0)
    conn._login_in_progress = True
    return conn


def check(text, url):
    install_login_classification()
    conn = fake_connection()
    return conn.check_login_errors((200, text, URL(url)))


def backoff():
    return PulseBackoff("t", 1.0)


# --- classification of pyadtpulse's login answer -----------------------------


def test_signin_e_ns_is_protocol_error():
    """The exact 2026-12-01 answer: sign-in page with an unknown message."""
    with pytest.raises(PulseLoginProtocolError) as err:
        check(
            WARN_PAGE.format("Your session has ended. Please sign in again."),
            BASE + "/access/signin.jsp?e=ns&partner=adt",
        )
    assert isinstance(err.value, PulseAuthenticationError)  # pyadtpulse still catches it
    assert not is_definitive_auth_failure(err.value)


def test_unexpected_page_elsewhere_is_protocol_error():
    with pytest.raises(PulseLoginProtocolError):
        check("<html><body>maintenance</body></html>", BASE + "/oops.jsp")


def test_bad_password_stays_definitive():
    with pytest.raises(PulseAuthenticationError) as err:
        check(
            WARN_PAGE.format("Sign In Unsuccessful. Check your username."),
            BASE + "/access/signin.jsp?e=1",
        )
    assert not isinstance(err.value, PulseLoginProtocolError)
    assert is_definitive_auth_failure(err.value)


def test_classifier_install_is_idempotent():
    install_login_classification()
    first = PulseConnection.check_login_errors
    install_login_classification()
    assert PulseConnection.check_login_errors is first


@pytest.mark.parametrize(
    ("ex", "definitive"),
    [
        (PulseAuthenticationError(), True),
        (PulseMFARequiredError(), True),
        (PulseLoginProtocolError("x"), False),
        (PulseNotLoggedInError(), False),
        (PulseAccountLockedError(backoff(), 0), False),
        (PulseServerConnectionError("500", backoff()), False),
        (asyncio.TimeoutError(), False),
        (ValueError("parse"), False),
    ],
)
def test_is_definitive(ex, definitive):
    assert is_definitive_auth_failure(ex) is definitive


# --- async_setup_entry -------------------------------------------------------


def make_entry():
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.data = {
        "username": "u",
        "password": "p",
        "fingerprint": "f",
        "hostname": "portal.adtpulse.com",
    }
    entry.options = {}
    return entry


async def setup_with_login_error(ex):
    hass = MagicMock()
    hass.data = {integration.ADTPULSE_DOMAIN: {}}
    service = MagicMock()
    service.async_login = AsyncMock(side_effect=ex)
    with patch.object(integration, "PyADTPulseAsync", return_value=service):
        await integration.async_setup_entry(hass, make_entry())


@pytest.mark.asyncio
async def test_setup_protocol_error_is_not_ready():
    with pytest.raises(ConfigEntryNotReady):
        await setup_with_login_error(PulseLoginProtocolError("signin.jsp?e=ns"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ex",
    [
        PulseNotLoggedInError(),
        PulseServerConnectionError("502", backoff()),
        asyncio.TimeoutError(),
        RuntimeError("version page changed"),
        PulseAccountLockedError(backoff(), 0),
    ],
)
async def test_setup_transient_errors_are_not_ready(ex):
    with pytest.raises(ConfigEntryNotReady):
        await setup_with_login_error(ex)


@pytest.mark.asyncio
async def test_setup_bad_password_is_auth_failed():
    with pytest.raises(ConfigEntryAuthFailed):
        await setup_with_login_error(PulseAuthenticationError())


@pytest.mark.asyncio
async def test_setup_mfa_is_auth_failed():
    with pytest.raises(ConfigEntryAuthFailed):
        await setup_with_login_error(PulseMFARequiredError())


# --- coordinator runtime -----------------------------------------------------


def make_coordinator(failures):
    coord = object.__new__(ADTPulseDataUpdateCoordinator)
    coord.hass = MagicMock()
    coord.hass.is_stopping = False
    coord.config_entry = MagicMock()
    coord.config_entry.entry_id = "e1"
    coord._shutdown_requested = False
    coord._wait_task = None
    coord._restart_wait_pending = False
    coord._health_exception = None
    coord._unhealthy_since = None
    coord._reconnect_later = AsyncMock()
    coord._failure_count = lambda: failures
    return coord


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ex", [PulseLoginProtocolError("signin.jsp?e=ns"), PulseNotLoggedInError()]
)
async def test_runtime_protocol_error_keeps_retrying(ex):
    """Even after many failures a transient login error never asks for reauth."""
    coord = make_coordinator(failures=10)
    coord._adt_pulse = MagicMock()
    coord._adt_pulse.wait_for_update = AsyncMock(side_effect=ex)
    await coord._async_update_data()
    coord._reconnect_later.assert_awaited_once()
    coord.config_entry.async_start_reauth.assert_not_called()


@pytest.mark.asyncio
async def test_runtime_bad_password_reauths_after_retries():
    coord = make_coordinator(failures=coord_mod.LOGIN_RETRIES_BEFORE_REAUTH)
    coord._adt_pulse = MagicMock()
    coord._adt_pulse.wait_for_update = AsyncMock(side_effect=PulseAuthenticationError())
    await coord._async_update_data()
    coord.config_entry.async_start_reauth.assert_called_once()
    coord._reconnect_later.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_bad_password_first_time_still_retries():
    coord = make_coordinator(failures=0)
    coord._adt_pulse = MagicMock()
    coord._adt_pulse.wait_for_update = AsyncMock(side_effect=PulseAuthenticationError())
    await coord._async_update_data()
    coord._reconnect_later.assert_awaited_once()
    coord.config_entry.async_start_reauth.assert_not_called()
