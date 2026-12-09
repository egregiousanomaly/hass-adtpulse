## 0.7.10 (2026-12-08)

Never turn a temporary login failure into a re-auth request (outage 2026-12-01..08: Pulse answered the login with `signin.jsp?e=ns`, pyadtpulse 1.2.14 raised a plain `PulseAuthenticationError` "unexpected response", setup raised `ConfigEntryAuthFailed`, HA stopped retrying for a week; a reload with the same password fixed it).

- pyadtpulse's `PulseConnection.check_login_errors` is wrapped (idempotent): a login answer it can't classify now raises `PulseLoginProtocolError` (a `PulseAuthenticationError` subclass, so pyadtpulse's own handlers are unchanged). Plain `PulseAuthenticationError` is kept only when the page says "Sign In Unsuccessful".
- `async_setup_entry`: `ConfigEntryAuthFailed` only for wrong username/password or MFA required. Everything else (protocol/unexpected page, not logged in, network, timeout, 5xx, parse failures, portal version changes, temporary lockout "Try again in N minutes") raises `ConfigEntryNotReady`, which HA retries with back-off forever. Old: `PulseAuthenticationError` (incl. unexpected page) -> AuthFailed; `PulseMFARequiredError` and unknown exceptions were not caught (setup error, no retry).
- Coordinator: a login failure in the update loop asks for re-auth only if it is a definitive credentials rejection and it has failed 3 times; transient failures keep reconnecting with the existing back-off (60 s, 5, 15, 30 min, repeating). Old: any `PulseLoginException` 3 times -> re-auth. Self-heal (0.7.8) still never re-auths, at most every 5 min.
- tests/test_login_classification.py.

## 0.7.9 (2026-11-24)

- Arm/disarm refused with `PulseNotLoggedInError` (Pulse ended the session without the
  library noticing) now logs in again in place and re-sends the same command once,
  bounded to 20 s in total. Only if that also fails does the entity clear its
  arming state, fire `adtpulse_command_failed` (`attempts: 2`) and raise
  `HomeAssistantError`. Other errors are not retried.
- Coordinator: `async_relogin_for_command()`; relogin shared with the 0.7.8 self-heal
  and serialized by a lock; the update loop restarts its wait task after a command
  relogin.
- tests/test_command_relogin.py (mocked pyadtpulse).

## 0.7.8 (2026-11-12)

Self-heal after a silent Pulse cloud logout (incident 2026-11-11 03:43-04:05 PST: entry stuck in FAILED_UNLOAD, all ADT entities unavailable until an HA restart).

* Root cause: after the portal signed the session out, pyadtpulse 1.2.14 parsed the gateway page into `next_update = None`; its keepalive task then crashed on `next_update < time.time()` (`pyadtpulse_async.py:270`). pyadtpulse re-awaits that dead task in `async_login()`/`async_logout()`, so its own relogin and our unload both re-raised the TypeError.
* Workaround at the source: `ADTPulseGateway.set_gateway_attributes` is wrapped (once, idempotent) so a None `next_update`/`last_update` becomes 0, the dataclass default ("refresh on next keepalive"). Old behaviour: stored None.
* `async_unload_entry`: coordinator stop and Pulse logout are each wrapped in try/except with a 30 s timeout, dead pyadtpulse tasks are discarded first, and failures are logged as warnings. The result is now the platform-unload result only; a failed logout can no longer cause FAILED_UNLOAD. Old behaviour: `await coordinator.stop(); await coordinator.adtpulse.async_logout()` unguarded, and only when platforms unloaded.
* In-integration relogin: when the session health check (0.7.6) has flagged "Not Logged In" / "Connection Stale", the update loop drops dead pyadtpulse tasks, resets the dead session and calls `async_login()` (starts a fresh keepalive task; the sync-check task is recreated by the next `wait_for_update()`). At most one attempt every 5 min, run from the existing 60 s health check (no new task or timer). If it keeps failing, the connection-watchdog automation's entry reload is the fallback and can now always unload. Old behaviour: no relogin; pyadtpulse skips relogin while not connected.
* Gateway binary sensor: `next_update`/`last_update` attributes are None instead of raising TypeError when pyadtpulse reports None/0.

## 0.7.7 (2026-10-26)

* An arm/disarm command that raises (e.g. pyadtpulse `PulseNotLoggedInError`, gateway offline, connection error) no longer escapes raw. The optimistic arming/disarming state is cleared, `adtpulse_command_failed` fires (attempts 1) and a `HomeAssistantError("Could not <action>: <reason>")` is raised, so `continue_on_error: true` in scripts/automations applies. Covers disarm, arm stay/away/night and the force_stay/force_away services. No automatic retry; the connection watchdog handles reconnecting.
* `adtpulse_command_failed` event data gains a short `reason` (e.g. "not logged in to Pulse", "Pulse gateway offline", "cannot reach Pulse", the exception class name, "Pulse portal did not accept it", or "panel communication failure" for the confirm timeout). Existing fields (`entity_id`, `action`, `attempts`, `last_status`, `message`) are unchanged.

## 0.7.6 (2026-10-26)

* Detect a dead or stale Pulse session. pyadtpulse's `wait_for_update()` only returns on data changes or errors, so a session that was silently logged out (2026-10-14..25) left the connection-status sensor at "Connection OK" for days. The update loop now wakes every 60 s and checks the session:
  * not authenticated (`is_connected` false) for 3+ min -> status "Not Logged In"
  * keepalive or sync-check task no longer running, or no relogin for 2 x relogin interval + 1 keepalive interval (125 min with 60/5) -> new status "Connection Stale"
  * clears itself back to "Connection OK" when the session is healthy again; never overrides a more specific error reported by pyadtpulse

## 0.7.5 (2026-10-09)

* Confirm arm/disarm commands actually reach the panel: after the portal accepts a command, wait up to 120 s for Pulse to report the requested state, retry once, then fire an `adtpulse_command_failed` event (`action`, `attempts`, `last_status`) instead of silently reverting
* Confirmation/retry runs in the background so service calls return immediately and don't stall automations
* A command the portal rejects outright also fires `adtpulse_command_failed`

## 0.7.4 (2026-10-08)

* Fix arming, zone-listener and reload issues (see commit 2696c2a)

## 0.7.3 (2026-03-21)

* Fix missing `code` parameter in `async_alarm_arm_night` causing crash when arming to Night mode on HA 2025.8+

## 0.7.2 (2026-03-05)

* Bump integration version to `0.7.2`
* Bump minimum Python version to `>=3.14.3`
* Bump minimum Home Assistant version to `>=2026.3.0`
* Bump `pyadtpulse` requirement to `>=1.2.14`
* Update `.python-version` to `3.14.3`
* Update tooling targets for Python 3.14 (`ruff` target `py314`, `uv` required `>=0.10.0`)

## 0.7.1 (2025-11-16)

* Rename `alarm_disarm_func` to `arm_disarm_func`

## 0.7.0 (2025-10-24)

* Fix inverted `assumed_state()` behavior in alarm control panel
* Refactor alarm control panel state handling to use `AlarmControlPanelState`
* Improve general formatting/readability across the integration
* Fix `binary_sensor` `via_device` to reference the gateway unique ID
* Bump minimum Home Assistant version and package version to `0.7.0`

## 0.6.0 (2025-10-14)

* Bump `pyadtpulse` to `1.2.12`
* Update README ownership and project references
* Merge small README/documentation fixes

## 0.5.1 (2025-08-16)

* Apply repository pre-commit updates

## 0.5.0 (2025-08-14)

* Repo cleanup by @EVWorth in #60
* Resolve setup bugfix and added support for HA 2025.8.0 @EVWorth in #61

## 0.4.8 (2025-07-13)

* updated to the latest HACS validation and hassfest

## 0.4.7 (2025-07-12)

* bump pyadtpulse to 1.2.11 (requires HA 2025.7.1 currently)

## 0.4.6 (2024-04-21)

* add arm night
* bump pyadtpulse to 1.2.9
  This should fix some more instances where it is needed to recover from errors/disconnects
  
## 0.4.5 (2024-04-04)

* bump minimum HA version to 2024.04.0
* fix import of FlowResult

## 0.4.4 (2024-03-06)

* update connection status and next update sensors on successful data fetch
* bump pyadtpulse to 1.2.8 which should provide better error logging and more stability for failures from Pulse site

## 0.4.3 (2024-03-02)

* fix not updating when exception is raised
* change glass break type to sound binary sensor

## 0.4.2 (2024-02-25)

* use default Home Assistant icons where possible
* remove gateway serial number/site id from gateway name

## 0.4.1 (2024-02-24)

* bump pyadtpulse to 1.2.7.
  This will:
  * perform a full re-login approximately every 6 hours
  * speed up zone and alarm update times
  * allow Home Assistant to just refresh updated zones/alarm instead all all entities
  * fix various "you have not logged in yet" errors
* have connection status show authentication errors
* correctly handle coordinator update authentication errors to perform configuration reauthentication flow

## 0.4.0 (2024-02-02)

* bump pyadtpulse to 1.2.0.  This should provide more robust error handling and stability
* add connection status and next update sensors
* remove quick re-login service

## 0.3.5 (2023-12-22)

* bump pyadtpulse to 1.1.5 to fix more changes in Pulse v27

## 0.3.4 (2023-12-13)

* bump pyadtpulse to 1.1.4 to fix changes in Pulse V27

## 0.3.3 (2023-10-12)

* bump pyadtpulse to 1.1.3.  This should fix alarm not updating issue
* add force stay and force away services
* add relogin service
* refactor code to use base entity.  This should cause most entities to become unavailable if the gateway goes offline
* disallow invalid alarm state changes
* revert alarm card functionality.  All states will be available, but exceptions will be thrown if an invalid state is requested.

## 0.3.2 (2023-10-08)

Alarm control panel updates:
* update alarm capabilities based upon existing state of alarm
* disable setting alarm to existing state
* add arming/disarming icons
* add assumed state
* remove site id from attributes
* raise HomeAssistant exception on alarm set failure
* write ha state even if alarm action fails

## 0.3.1 (2023-10-07)

* fix typo in manifest preventing install

## 0.3.0 (2023-10-07)

* bump pyadtpulse to 1.1.2
* add options flow for poll interval, relogin interval, keepalive interval
* add reauth config flow
* change code owner to rlippmann
* add gateway and alarm devices
