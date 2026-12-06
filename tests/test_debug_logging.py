"""The debug log has to carry what a device report needs.

A report that says "events do not show" cannot be acted on without the query window, the
minor type, and the events that were dropped and why. These tests pin those lines, so a
future change cannot quietly remove the only evidence a firmware difference leaves behind.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from custom_components.hikvision_access.const import DOMAIN, SERVICE_OPEN_DOOR

from .test_integration import ACCESS_EVENT, _setup

DOOR_EVENT = {
    "major": 5,
    "minor": 21,
    "time": "2026-09-28T09:15:00+03:00",
    "doorNo": 1,
    "eventId": "evt-door",
}


def _messages(caplog, needle: str) -> list[str]:
    """Return the captured log lines that contain a marker."""

    return [record.getMessage() for record in caplog.records if needle in record.getMessage()]


def _debug(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.hikvision_access")


async def test_setup_logs_the_device_identity(hass: HomeAssistant, monkeypatch, caplog) -> None:
    """The first line of a log names the model and firmware, which every report needs."""

    _debug(caplog)
    await _setup(hass, monkeypatch, [ACCESS_EVENT])

    lines = _messages(caplog, "Setting up DS-K1T805MBFWX")
    assert lines
    assert "V1.9.1 build 240909" in lines[0]


async def test_poll_logs_the_window_and_the_kept_event(hass: HomeAssistant, monkeypatch, caplog) -> None:
    """The query window and the event count make a timezone shift visible."""

    _debug(caplog)
    await _setup(hass, monkeypatch, [ACCESS_EVENT])

    assert _messages(caplog, "AcsEvent query")
    assert _messages(caplog, "Kept 1 new access event(s) out of 1")


async def test_access_event_is_logged_with_its_details(hass: HomeAssistant, monkeypatch, caplog) -> None:
    """A kept event names the person, the employee number, the card and the door."""

    _debug(caplog)
    await _setup(hass, monkeypatch, [{**ACCESS_EVENT, "cardNo": "2673003718"}])

    lines = _messages(caplog, "Access event:")
    assert lines
    assert "Maria" in lines[0]
    assert "900001" in lines[0]
    assert "2673003718" in lines[0]


async def test_ignored_event_is_logged_with_its_reason(hass: HomeAssistant, monkeypatch, caplog) -> None:
    """An event without an identity is reported, not silently dropped."""

    _debug(caplog)
    await _setup(hass, monkeypatch, [DOOR_EVENT])

    lines = _messages(caplog, "Ignoring access event")
    assert lines
    assert "no name, employee number or card" in lines[0]


async def test_request_and_response_are_logged(hass: HomeAssistant, monkeypatch, caplog) -> None:
    """Each exchange carries the method, the path and the status, without the host."""

    _debug(caplog)
    await _setup(hass, monkeypatch, [ACCESS_EVENT])

    lines = [message for message in _messages(caplog, " -> ") if "AcsEvent" in message]
    assert lines
    assert "POST AccessControl/AcsEvent?format=json -> 200" in lines[0]
    assert "192.0.2.10" not in lines[0]


async def test_probe_logs_the_door_and_person_count(hass: HomeAssistant, monkeypatch, caplog) -> None:
    """The counts a probe found are logged, not only the ones it could not read."""

    _debug(caplog)
    await _setup(
        hass,
        monkeypatch,
        [ACCESS_EVENT],
        door_count=2,
        users=[{"employeeNo": "1001", "name": "Maria"}],
    )

    lines = _messages(caplog, "person(s) enrolled")
    assert lines
    assert "doors [1, 2]" in lines[0]
    assert "1 person(s)" in lines[0]


async def test_door_command_logs_the_device_status(hass: HomeAssistant, monkeypatch, caplog) -> None:
    """A door command leaves the device's own status code in the log."""

    _debug(caplog)
    await _setup(hass, monkeypatch)

    await hass.services.async_call(DOMAIN, SERVICE_OPEN_DOOR, {"door_no": 1}, blocking=True)
    await hass.async_block_till_done()

    assert _messages(caplog, "Sending the open command to door 1")
    assert _messages(caplog, "statusCode=1")


async def test_diagnostics_redact_the_host_everywhere(hass: HomeAssistant, monkeypatch) -> None:
    """The probe error names the refused URL, so the host must be redacted in the text too."""

    entry, _ = await _setup(hass, monkeypatch, denied_paths={"AccessControl/AcsEvent"})

    from custom_components.hikvision_access.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    dumped = str(diagnostics)

    assert "HikvisionAccessPermissionError" in diagnostics["probe"]["access_events"]
    assert "192.0.2.10" not in dumped
    assert "secret" not in dumped
    assert "**REDACTED**" in dumped
