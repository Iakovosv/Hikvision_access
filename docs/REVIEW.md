# Review and roadmap

This document records what changed in 0.6.15, 0.6.16, 0.6.17 and 0.6.18, how it was verified, and what remains,
with the file and the function each remaining item touches. It is the working reference
for the next changes; the README stays the user-facing document.

The current release is 0.6.18. The reference device is DS-K1T805MBFWX firmware V1.9.1 build 240909.
Two reports describe other models: #26 (DS-K1T342MWX, timezone) and #27
(DS-K1T671MF V3.7.80, timezone offset required on `AcsEvent`). Both are addressed in
0.6.17 and 0.6.18; confirmation from the reporters is pending.

## Status at a glance

| Release | What it fixed | Tests |
| --- | --- | --- |
| 0.6.15 | Debug logging for every ISAPI exchange, redacted diagnostics, device-report form | 132 |
| 0.6.16 | Reauthentication after a password change, `cannot_connect`, Refresh people, startup replay, binary sensor reset | 139 |
| 0.6.17 | Device timezone, offset fallback, query degrade, `doorRight`, validity window, event time, diagnostics probe | 148 |
| 0.6.18 | `GMT+8` / `UTC+3` read as display offsets | 149 |

Remaining: multi-door `doorRight` read-back (needs a device), `granted` for a refused card,
door count parsing, door status, door event `doorNo`, visitor number overwrite, card
replacement atomicity, deduplication window, failed-first-probe retry. The details are in
section 4.

## 1. What 0.6.17 changes

This release addresses the two open reports without needing a device: the event window is
built in the terminal's own timezone, and a firmware that refuses a timestamp without an
offset is retried once with an offset. The accepted format is remembered.

| Item | Status in 0.6.17 |
| --- | --- |
| #26 event window shifted by the timezone difference | Fixed: `System/time` is read once, and the window is built in the device timezone |
| #27 timestamps without an offset rejected | Fixed: plain first, offset fallback, remembered |
| Setup fails when the event query is rejected | Fixed: the entry loads and the poll slows down |
| `doorRight` is always `"1"` | Fixed: the selected door is written |
| Person validity window in the wrong timezone | Fixed: `Valid` is built in the device timezone |
| Event time parsed in the Home Assistant timezone | Fixed: a timestamp without an offset is read in the device timezone |
| Diagnostics probe asks for `minor=75` and 1970 | Fixed: the probe uses the client, a recent window and `minor=0` |
| Door count parsing, granted for a refused card, door status, door event `doorNo`, multi-door read-back | Still open |

The device timezone is read from `System/time`: the offset on `localTime` wins, then
`timeZone` as an IANA name or as the POSIX form the terminals use (`CST-8:00:00` is
UTC+8). When neither can be read, Home Assistant's timezone is kept, which is the previous
behaviour.

A timestamp without an offset is read in the device timezone; a timestamp with an offset
is used as it is. The `AcsEvent` window is sent in the device timezone, and if the device
refuses it, the same window is sent once with an ISO offset. When both formats are refused,
the coordinator logs one warning, slows the poll to five minutes and keeps the entry
loaded. Door control and person management do not depend on the event query, so they stay
available; the last-access sensors report the reason.

0.6.18 fixes one parser nuance found while preparing the test instructions: `GMT+8`
and `UTC+3` are display offsets (+8/+3), while `CST-8:00:00` keeps the POSIX inversion
(+8). The baseline is 149 passing tests and a clean `ruff check`.

## 2. What 0.6.16 changes

Five fixes that need no device data, each with a test that fails without it.

- **A password changed on the device asks for reauthentication.**
  `isapi.py`, `_refresh_auth()`. The retry after a spent digest nonce now clears
  `_auth_verified`, so a 401 re-checks the credentials instead of being reported as a
  missing permission. Setup raises `ConfigEntryAuthFailed` and Home Assistant starts the
  reauth flow.
- **An unreachable terminal is reported as a connection problem.**
  `isapi.py`, `HikvisionAccessConnectionError`; `config_flow.py`. Transport failures are a
  distinct error type, so the flow shows `cannot_connect` instead of
  `insufficient_permission` for a wrong IP or a powered-off device.
- **Refresh people re-reads the counts.**
  `button.py`, `RefreshPeopleButton.async_press()`. The button now calls
  `coordinator.async_probe()` before polling, so the person count updates after a
  permission is granted without a restart.
- **A restart no longer replays a day of access events.**
  `coordinator.py`, `_async_update_data()`; `const.py`, `EVENT_REPLAY_GRACE_SECONDS`.
  Events older than five minutes before startup still fill the sensors but are not fired
  on the bus, so automations and notifications do not react to yesterday's entries. A
  real access during startup still fires.
- **The last-access binary sensor turns off again.**
  `binary_sensor.py`, `is_on`; `coordinator.py`, `is_recent_entry_granted()`;
  `const.py`, `ACCESS_ACTIVE_SECONDS`. The sensor is a one-minute pulse instead of a
  permanent flag, so a state trigger can fire on each entry and the device page stops
  looking occupied forever.

Baseline after these changes: 139 passing tests (132 before, 7 new) and a clean
`ruff check`.

## 3. What 0.6.15 changes

No behaviour changes. The door command path is untouched: `open_door` still sends
`PUT AccessControl/RemoteControl/door/N` with `<RemoteControlDoor><cmd>open</cmd></RemoteControlDoor>`,
and the existing tests still assert the method, the full path and the exact body.

### 3.1 Debug logging

The integration logged twenty lines before this release, almost all of them warnings,
and none of them said what was sent to the terminal. The following lines were added.

| File | Function | Line | Level |
| --- | --- | --- | --- |
| `isapi.py` | `_short_path()` | ISAPI path of a URL, so a log line carries no host | helper |
| `isapi.py` | `_send()` | method, path, status, response size for every exchange | DEBUG |
| `isapi.py` | `_send()` | transport failure with the path | DEBUG |
| `isapi.py` | `_detect_auth()` | digest or basic negotiated | DEBUG |
| `isapi.py` | `request()` | digest nonce refused and renegotiated | DEBUG |
| `isapi.py` | `get_access_events()` | window, major, minor, position, maxResults | DEBUG |
| `isapi.py` | `get_all_access_events()` | number of events collected across pages | DEBUG |
| `isapi.py` | `open_door()` | command and door number | INFO |
| `isapi.py` | `_door_command_result()` | device `statusCode` and `statusString` | DEBUG |
| `coordinator.py` | `async_probe()` | doors and person count found | INFO |
| `coordinator.py` | `_async_update_data()` | poll window | DEBUG |
| `coordinator.py` | `_async_update_data()` | kept events out of received events | DEBUG |
| `coordinator.py` | `_async_update_data()` | duplicate event suppressed | DEBUG |
| `coordinator.py` | `_build_event()` | kept event with minor, name, employee, card, door, time | DEBUG |
| `coordinator.py` | `_build_event()` | ignored event and the reason (no identity, not major 5, unreadable codes) | DEBUG |
| `__init__.py` | `async_setup_entry()` | model, firmware, serial | INFO |
| `__init__.py` | `_warn_on_clock_drift()` | drift while it is still within tolerance | DEBUG |
| `notifications.py` | `async_setup_notifications()` | effective notification and announcement settings | DEBUG |
| `notifications.py` | `async_handle_event()` | event from another device, event not reported, notify and TTS dispatch | DEBUG |

A report now contains the evidence needed to diagnose a firmware difference:

```
Setting up DS-K1T805MBFWX V1.9.1 build 240909 (serial DSK1T805TEST0001)
Terminal DSK1T805TEST0001: doors [1], 1 person(s) enrolled
POST AccessControl/AcsEvent?format=json -> 200 (312 bytes)
AcsEvent query 2026-09-27T09:15:00 .. 2026-09-28T09:15:00 (major=5, minor=0, position=0, maxResults=30)
Access event: minor=1 name=Maria employee=900001 card=2673003718 door=1 time=2026-09-28T09:15:00+03:00
Kept 1 new access event(s) out of 1
Sending the open command to door 1
Door command for AccessControl/RemoteControl/door/1 answered statusCode=1 (OK)
```

The README already promised that a terminal which numbers its events differently still
shows them in the debug log. Until this release the coordinator never logged an event,
so that promise was false; it is true now.

Raw event lines contain names, employee numbers and card numbers. They are at DEBUG
only, and the README already warns that a debug log may need redaction before it is
attached to a report. PINs and passwords are never logged: request bodies only appear in
error messages, through `_masked_payload()`, which blanks `password` and `pin`.

### 3.2 Diagnostics redaction

`diagnostics.py` redacted the entry keys, but a probe error carries the URL it was
refused on, for example:

```
HikvisionAccessPermissionError: Authenticated, but the device refused http://192.0.2.10/ISAPI/...
```

so the host reached the report as text even though the README says it is redacted. The
new `_text_secrets()` and `_redact_strings()` walk the whole report, both the loaded and
the setup-failed branch, and replace the configured host and password. A test asserts
that neither the host nor the password appears anywhere in the returned dictionary.

### 3.3 Cleanup

- Removed `HikvisionAccessClient.event_picture_url()` and `ACS_EVENT_PIC_URL_PREFIX`: the
  picture was never fetched, and the README no longer asks for `Remote: Live View`.
- Removed `ATTR_AUTO_PIN` and `VISITOR_USER_TYPES`: no code read them.
- Removed an unused `DOMAIN` import in `options_flow.py` and an unused `noqa` in
  `coordinator.py`.
- Removed `async-timeout` from `requirements.test.txt` and from the note in `AGENTS.md`;
  nothing imports it.
- `datetime.fromisoformat()` already accepts `Z` on Python 3.11 and later, which is the
  only version Home Assistant supports, so the `replace("Z", "+00:00")` call is gone.
- `ruff check custom_components` is clean, and the CI workflow now runs it. The
  `pyproject.toml` configuration is enforced instead of advisory.
- Added `.github/ISSUE_TEMPLATE/device-report.yml`, which asks for the model, the
  firmware, the Home Assistant version and timezone, `System/time`, the debug log and
  the diagnostics. GitHub reads issue forms from the default branch, so it appears once
  this change is on `main`.

### 3.4 Tests

`tests/test_debug_logging.py` adds eight tests: the setup identity line, the poll window
and count, a kept event with its details, an ignored event with its reason, the request
line without the host, the probe counts, the door status code, and the diagnostics
redaction across the whole report.

Baseline: 132 passed (`124` before, `8` new), `ruff check` clean.

## 4. What remains

### 4.1 Priority 1: defects with a visible user impact

**1. A device password changed after setup is reported as a missing permission. Fixed in 0.6.16.**
`isapi.py`, `_refresh_auth()` and `_unauthorized_error()`.
After the credentials are verified once, `_auth_verified` stays true. When the password
is changed on the terminal, the retried request is still refused with 401, and
`_unauthorized_error()` short-circuits on the stale flag, so the user is told a
permission is missing and never gets a reauthentication prompt. During setup this
becomes `ConfigEntryNotReady` in a loop.
Change: set `_auth_verified = False` in `_refresh_auth()` so the retry re-checks the
credentials. Risk: low. Device data: none.

**2. An unreachable host is reported as a permission problem. Fixed in 0.6.16.**
`config_flow.py`, `async_step_user()`.
`HikvisionAccessError` is the base class for transport failures as well as refusals, and
the flow maps it to `insufficient_permission`. A wrong IP or a powered-off terminal shows
"the device refused the request".
Change: introduce a connection error type, or map the "Cannot reach" case to
`cannot_connect`. Risk: low. Device data: none.

**3. `button.refresh_people` does not re-read the counts. Fixed in 0.6.16.**
`button.py`, `RefreshPeopleButton.async_press()`; `coordinator.py`, `async_probe()` and
the `_device_probed` guard in `_async_update_data()`.
The probe runs once, and `async_refresh()` skips it afterwards, so the person count never
updates and a new door count cannot be picked up. The button is documented as the way to
recover after granting a permission without a restart.
Change: let the button call `async_probe()` explicitly, then refresh. Risk: low (two
read-only GETs). Device data: none.

**4. Every restart or reload replays up to a day of events on the bus. Fixed in 0.6.16.**
`coordinator.py`, `_async_update_data()` and the in-memory `_seen` set.
The first poll looks back 24 hours and the dedup set is per process, so each start fires
`hikvision_access_event` for every access of the last day. Automations, including the
bundled lights blueprint, react to them. Notifications escape only because the listener
is registered after the first refresh, which is ordering, not design.
Change: shorten the first lookback, suppress bus events older than setup, or persist the
last poll time. Risk: medium. Device data: none.

**5. The last-access binary sensor never turns off. Fixed in 0.6.16.**
`binary_sensor.py`, `is_on`; `coordinator.py`, `is_entry_granted`.
It stays `on` after the first granted access, with `device_class: occupancy`, so a state
trigger fires once in the lifetime of the integration and the device page looks occupied
forever.
Change: reset after a delay, or redefine the entity and the README as "the last access
was granted". Risk: medium (visible entity behaviour). Device data: none.

**6. A refused card read is counted as granted.**
`coordinator.py`, `AccessEvent.granted`.
`granted` is true whenever a card number is present, so a failed card authentication
(the documented failure minors) is reported as an opening. The refused-access
notification and the logbook "Access refused" line cannot fire for a card.
Change: keep the documented success minors and exclude the failure minors, or read a
status field if the firmware provides one. Risk: medium (a wrong exclusion hides a real
event). Device data: a debug log with one refused card and one granted card.

### 4.2 Priority 2: correctness and robustness

**7. Timezone and time format (#26, #27). Fixed in 0.6.17.**
`isapi.py`, `_isapi_time()`, `get_access_events()`, `_person_payload()`;
`coordinator.py`, `_parse_time()`; `__init__.py`, `_warn_on_clock_drift()`;
`diagnostics.py`, the `AcsEvent` probe.
The window is built in Home Assistant's timezone and sent without an offset, while the
terminal reads it as its own local time. If the two timezones differ, the window shifts
by the difference (#26). Some firmware also rejects a timestamp without an offset
outright (#27). The same assumption affects the validity window of a person and the
timestamp shown by the sensor.
Change: read `System/time` once, derive the device timezone from `localTime` or from the
POSIX `timeZone` field, build the window in that timezone, send the current format first
and retry once with an ISO offset when the device answers `badJsonContent` on
`startTime`, remember the accepted format, and parse event times in the device timezone.
Risk: medium to high, because it touches every event query; the plain-first fallback
keeps the reference device on its current path. Device data: required (see section 5).

**8. A permanently rejected event query fails setup. Fixed in 0.6.17.**
`coordinator.py`, `_async_update_data()`; `__init__.py`, `async_setup_entry()`.
A 400 from `AcsEvent` (the #27 case) becomes `UpdateFailed`, then `ConfigEntryNotReady`,
so the platforms are never forwarded: the door button, the Configure menu and the
services are all unreachable even though none of them needs access events. This
contradicts the rule in `AGENTS.md` that a missing event permission must never fail
setup.
Change: treat a permanent query rejection like a denied permission: load the entry,
warn once, slow the poll, keep the other features, and explain the reason. Risk: medium.
Device data: none.

**9. `doorRight` is always `"1"`. Fixed in 0.6.17.**
`isapi.py`, `_person_payload()`.
`doorRight` is a comma-separated list of the doors a person may open; `RightPlan` maps
each door to a plan template. A person created for door 2 gets `doorRight: "1"` with a
plan for door 2, which is inconsistent and may grant the wrong door. Single-door
terminals, including the reference device, are unaffected.
Change: `"doorRight": str(door_no)`. Risk: low for single-door, but confirm the format
on a multi-door terminal first. Device data: a `UserInfo/Search` read-back of a person
created from the device web UI with rights to door 2 (and, if available, to two doors).

**10. An automatic visitor number can overwrite an existing person.**
`options_flow.py`, `_next_employee_no()`; `services.py`, `_next_employee_no()`.
When the enrolment list cannot be read, both fall back to `900001`, and
`UserInfo/Record` is create-or-replace. The README promises that an existing person is
never overwritten.
Change: refuse automatic allocation when the list is unavailable and ask for an explicit
number. Risk: medium (a new refusal path). Device data: none.

**11. Door status reads `magneticStatus`, the documentation talks about `doorStatus`.**
`isapi.py`, `get_door_status()`.
A terminal without a door contact reports `doorStatus: [4]`, meaning it cannot tell. The
code reads `magneticStatus` only, so on such a terminal `magnet_open` is `None` rather
than the `false` the README describes, and the "cannot tell" state is invisible.
Change: report `doorStatus` as well, with an explicit unknown state, and align the
README. Risk: low. Device data: one `AcsWorkStatus` reply from a terminal without a
contact.

**12. The timestamp sensor stays available when event access is denied.** Kept deliberately in 0.6.17: it carries the reason.
`sensor.py`, `LastAccessSensor`.
The binary sensor and the last-person sensor override `available`; the timestamp sensor
does not, so it shows `unknown` with a reason instead of going unavailable. The README
and `AGENTS.md` say the sensor goes unavailable.
Change: override `available` like the other two, or document the difference. Risk: low.
Device data: none.

**13. Services always use the first loaded entry.**
`services.py`, `_coordinator_for()`.
With two terminals configured, every service call targets the first one.
Change: accept a device selector and resolve the entry from it, keeping the current
single-entry behaviour as the default. Risk: low to medium. Device data: none.

**14. A card replacement is not atomic.**
`options_flow.py`, `_sync_card()`.
The old cards are deleted before the new one is written. If the write fails, the person
is left without a card.
Change: write the new card first and delete the old ones afterwards, or restore on
failure. Risk: low. Device data: none.

**15. The deduplication window can hide a second entry.**
`coordinator.py`, `AccessEvent.unique_id` and `EVENT_DEDUP_WINDOW_SECONDS`.
Two entries by the same person inside the same 60-second bucket collapse into one. The
`_seen` trim also drops arbitrary entries because a set has no order.
Change: include the event id when the device reports one, and trim by insertion order
(`collections.deque`). Risk: low. Device data: a log with two quick entries.

**16. The diagnostics probe still asks for `minor=75`. Fixed in 0.6.17.**
`diagnostics.py`, `_probe_endpoints()`.
Every other call uses `minor=0`, and some firmware rejects the 1970 timestamps. The
probe can therefore report a failure that is not about permission.
Change: use `minor=0` and a recent window, or label the probe as a permission check only.
Risk: low. Device data: none.

**17. A failed first probe is never retried.**
`coordinator.py`, `_device_probed`.
If the first door or person read fails, the flag is set anyway and the probe never runs
again, even after `refresh_people`.
Change: set the flag only when both reads succeed, or reset it on the refresh button.
Risk: low. Device data: none.

### 4.3 Priority 3: hygiene

- `ruff format` would reformat nine files in `custom_components`; run it as a separate
  mechanical commit so it does not hide a functional diff.
- Test gaps: reconfiguration, duplicate entry, `blueprints.py`, `entity_selector.py`.
  Reauthentication, the refresh button, the binary sensor reset and both timezone
  fallbacks are now covered.
- `pytest-cov` is installed but CI does not report coverage; add `--cov` with a threshold
  once the gaps above are covered.
- No `quality_scale.yaml`, no translated service names, no `icons.json`.
- `sensor.persons_enrolled` uses the unit string `"persons"`, which is not translated.
- The README service table omits `max_times`, and `services.yaml` caps `door_no` at 4
  while the options flow derives the range from the terminal.

## 5. Data needed from users

GitHub reads issue forms from the default branch, so the new `Device report` form is
available once this change is merged. The same questions can be asked directly in a
comment.

### 5.1 Issue #26 (DS-K1T342MWX, event window shifted by the timezone difference; addressed in 0.6.17, confirmation pending)

1. Model and firmware.
2. The full `GET /ISAPI/System/time` reply, which carries `localTime` and `timeZone`.
3. The Home Assistant version and timezone.
4. A debug log of one poll on 0.6.15 or newer; it contains the `AcsEvent query` line
   with the exact window and the events received.
5. Whether the door button still works, which separates the event path from the door
   path.

### 5.2 Issue #27 (DS-K1T671MF, timestamps without an offset rejected; addressed in 0.6.17, confirmation pending)

The same five items, plus the exact `curl` body that succeeds and the one that fails.
The report already contains the useful matrix (with and without `+05:30`, with and
without `minor`), so only `System/time` and a debug log are missing.

### 5.3 Multi-door read-back for `doorRight`

From a terminal with more than one door:

1. Create a person on the device web interface with access to door 2 only.
2. Read the person back with
   `POST /ISAPI/AccessControl/UserInfo/Search?format=json` and share `doorRight` and
   `RightPlan`. Redact the name, the PIN and the card number.
3. If the model supports it, repeat with access to two doors, to confirm the
   comma-separated form.

## 6. How the remaining work is validated

- Each fix gets a failing test first, written against the `MockTransport` terminal in
  `tests/conftest.py`, never against a mock of the integration itself.
- The timezone work adds two fake firmwares: one that accepts the plain format and one
  that rejects it with `badJsonContent` on `startTime`, so both paths are pinned.
- The door command path is not touched; the tests that assert the method, the path and
  the body stay as they are.
- The baseline is 149 passing tests and a clean `ruff check`. Any change that lowers
  either is not ready.
- `hassfest` and the HACS action run on every pull request and must stay green.

## 7. Release checklist

1. Bump `manifest.json` and add the `CHANGELOG.md` entry.
2. Run `python -m pytest -q` and `ruff check custom_components`.
3. Confirm the door command tests still pass unchanged.
4. Open the pull request, let `hassfest`, HACS and CI run.
5. Tag the release after merge.
