# Copyright (c) 2026 Iakovosv. All rights reserved.
# Personal use only. Commercial use requires written permission.
# See LICENSE and COMMERCIAL.md. Redistribution prohibited.
"""Diagnostics support for the hikvision_access integration."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.util import dt as dt_util

from .isapi import HikvisionAccessClient, HikvisionAccessError, door_command_body, door_command_path

TO_REDACT = {CONF_HOST, CONF_PASSWORD, CONF_USERNAME}


def _text_secrets(entry: ConfigEntry) -> tuple[str, ...]:
    """Values that must not appear in the free-form parts of the report.

    The entry keys are redacted by `async_redact_data`, but a probe error carries the
    URL it was refused on, so the host would otherwise reach the report as text.
    """

    return tuple(str(entry.data[key]) for key in (CONF_HOST, CONF_PASSWORD) if entry.data.get(key))


def _redact_strings(value: Any, secrets: tuple[str, ...]) -> Any:
    """Replace the secrets anywhere in a nested report."""

    if isinstance(value, dict):
        return {key: _redact_strings(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_strings(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "**REDACTED**")
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry.

    The endpoint probe shows which ISAPI calls the account may use, which is what
    distinguishes a wrong password from a missing permission. Host and credentials are
    redacted; probe results only carry status codes and error strings.
    """

    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        # Setup failed before a coordinator existed, which is exactly when the probe is
        # most useful: the entry fields alone say nothing about which call was refused.
        report = {
            "entry": async_redact_data(entry.as_dict(), TO_REDACT),
            "probe": await _probe_endpoints(hass, entry),
            "note": "The integration is not set up, so these probes were run directly.",
        }
        return _redact_strings(report, _text_secrets(entry))

    client = coordinator.client
    diagnostics: dict[str, Any] = {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "device": {
            "serial_number": coordinator.serial_no,
            "model": coordinator.device_info.get("model"),
            "firmware": coordinator.device_info.get("firmwareVersion"),
        },
        "last_update_success": coordinator.last_update_success,
        "event_access_denied": coordinator.event_access_denied,
        "event_query_failed": coordinator.event_query_failed,
        "device_timezone": str(coordinator.device_tz) if coordinator.device_tz else None,
        "timestamp_format": client.timestamp_format,
        "door_numbers": coordinator.door_numbers,
        "persons_enrolled": coordinator.persons_enrolled,
        "last_exception": type(coordinator.last_exception).__name__ if coordinator.last_exception else None,
        "door_commands": _door_command_preview(coordinator.door_numbers),
        "door_control": await _door_control_capabilities(client),
        "door_status": await _door_status(client),
        "probe": await _probe_endpoints(hass, entry, client=client),
    }

    return _redact_strings(diagnostics, _text_secrets(entry))


async def _door_status(client: HikvisionAccessClient) -> dict[str, Any]:
    """Report whether each door is locked and whether the magnet says it is open."""

    try:
        return await client.get_door_status()
    except HikvisionAccessError as ex:
        return {"supported": False, "error": f"{type(ex).__name__}: {ex}"}


async def _door_control_capabilities(client: HikvisionAccessClient) -> dict[str, Any]:
    """Report which doors and commands the terminal accepts, without opening one."""

    try:
        return await client.get_door_capabilities()
    except HikvisionAccessError as ex:
        return {"supported": False, "error": f"{type(ex).__name__}: {ex}"}


def _door_command_preview(door_numbers: list[int]) -> dict[str, dict[str, str]]:
    """Show the door command that would be sent, without sending it.

    There is no read-only way to ask the terminal whether a door command is permitted:
    the only request that answers is the one that unlocks the door. Reporting the exact
    method, path and body lets the command be checked from a distance instead.
    """

    return {
        f"door_{door_no}": {
            "method": "PUT",
            "path": door_command_path(door_no),
            "body": door_command_body(),
        }
        for door_no in door_numbers
    }


async def _probe_endpoints(
    hass: HomeAssistant,
    entry: ConfigEntry,
    client: HikvisionAccessClient | None = None,
) -> dict[str, str]:
    """Report which ISAPI calls the configured account is allowed to use."""

    if client is None:
        verify_ssl = entry.data.get(CONF_VERIFY_SSL, True)
        client = HikvisionAccessClient(
            host=entry.data[CONF_HOST],
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            verify_ssl=verify_ssl,
            session=get_async_client(hass, verify_ssl),
        )

    probes: tuple[tuple[str, str, str, str | None], ...] = (
        ("device_info", "GET", "System/deviceInfo", None),
        (
            "person_list",
            "POST",
            "AccessControl/UserInfo/Search?format=json",
            json.dumps(
                {
                    "UserInfoSearchCond": {
                        "searchID": "hikvision-access-diagnostics",
                        "searchResultPosition": 0,
                        "maxResults": 1,
                    }
                }
            ),
        ),
        (
            "person_count",
            "GET",
            "AccessControl/UserInfo/Count?format=json",
            None,
        ),
        (
            "door_count",
            "GET",
            "AccessControl/Door/Count?format=json",
            None,
        ),
        (
            # Read-only, and the only request that answers whether the account may
            # control a door: the terminal reports the door range and the accepted
            # commands without unlocking anything.
            "door_control_capabilities",
            "GET",
            "AccessControl/RemoteControl/door/capabilities",
            None,
        ),
        (
            # Read-only lock and magnet state, which says whether a door is actually open.
            "door_work_status",
            "GET",
            "AccessControl/AcsWorkStatus?format=json",
            None,
        ),
    )

    result: dict[str, str] = {}
    for name, method, path, data in probes:
        try:
            await client.request(method, path, data=data)
        except HikvisionAccessError as ex:
            result[name] = f"{type(ex).__name__}: {ex}"
        else:
            result[name] = "ok"

    # Probe the event query through the client, so the timestamp fallback is exercised
    # and a firmware that needs an offset is not reported as a permission failure.
    now = dt_util.utcnow()
    try:
        await client.get_access_events(now - dt.timedelta(hours=1), now, max_results=1, minor=0)
    except HikvisionAccessError as ex:
        result["access_events"] = f"{type(ex).__name__}: {ex}"
    else:
        result["access_events"] = "ok"

    return result

