# Copyright (c) 2026 Iakovosv. All rights reserved.
# Personal use only. Commercial use requires written permission.
# See LICENSE and COMMERCIAL.md. Redistribution prohibited.

"""Tests for the ISAPI client."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest

from custom_components.hikvision_access.isapi import (
    HikvisionAccessAuthError,
    HikvisionAccessClient,
    HikvisionAccessError,
    HikvisionAccessQueryError,
    _device_error,
    _isapi_time,
    _masked_payload,
    device_timezone,
    door_command_body,
    door_command_path,
)

from .conftest import decoder, make_handler

HOST = "http://192.0.2.10"


@pytest.fixture
def client(session: httpx.AsyncClient) -> HikvisionAccessClient:
    """Client wired to the fake terminal."""

    return HikvisionAccessClient(HOST, "admin", "secret", session=session)


async def test_detects_digest_auth(client: HikvisionAccessClient) -> None:
    """The client negotiates digest authentication from the challenge."""

    await client.get_device_info()
    assert isinstance(client._auth, httpx.DigestAuth)


async def test_get_access_events_payload(session: httpx.AsyncClient) -> None:
    """Access events are requested with the access major type."""

    captured: list[httpx.Request] = []
    session = httpx.AsyncClient(transport=httpx.MockTransport(make_handler(captured=captured)))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    start = dt.datetime(2026, 1, 1, 10, 0, 0)
    end = dt.datetime(2026, 1, 1, 10, 5, 0)
    await client.get_access_events(start, end)

    request = captured[-1]
    body = decoder(request)["AcsEventCond"]
    assert body["major"] == 5
    assert body["minor"] == 0
    assert body["startTime"] == "2026-01-01T10:00:00"
    assert body["endTime"] == "2026-01-01T10:05:00"
    assert request.headers["Content-Type"] == "application/json"


async def test_create_person_payload(session: httpx.AsyncClient) -> None:
    """A person is created with a PIN and a validity window."""

    captured: list[httpx.Request] = []
    session = httpx.AsyncClient(transport=httpx.MockTransport(make_handler(captured=captured)))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    await client.create_person(
        employee_no="900001",
        name="Maria",
        begin_time=dt.datetime(2026, 3, 1, 8, 0, 0),
        end_time=dt.datetime(2026, 3, 1, 20, 0, 0),
        pin="123456",
    )

    request = captured[-1]
    assert request.method == "POST"
    assert request.url.path.endswith("AccessControl/UserInfo/Record")
    user = decoder(request)["UserInfo"]
    assert user["employeeNo"] == "900001"
    assert user["name"] == "Maria"
    assert user["password"] == "123456"
    assert user["Valid"]["enable"] is True
    assert user["Valid"]["beginTime"] == "2026-03-01T08:00:00"
    assert user["Valid"]["endTime"] == "2026-03-01T20:00:00"


async def test_rejected_write_reports_the_device_reason(session: httpx.AsyncClient) -> None:
    """A refused write explains itself instead of hiding the device's sub-status."""

    from custom_components.hikvision_access.isapi import HikvisionAccessError

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Digest realm="DS-1", nonce="abc"'})
        if request.url.path.endswith("UserInfo/Record"):
            return httpx.Response(
                400,
                json={
                    "statusCode": 4,
                    "statusString": "Invalid Operation",
                    "subStatusCode": "badJsonContent",
                },
            )
        return httpx.Response(200, json={"statusCode": 1, "statusString": "OK"})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    with pytest.raises(HikvisionAccessError) as err:
        await client.create_person(employee_no="900001", name="Maria", pin="123456")

    message = str(err.value)
    assert "400" in message
    assert "badJsonContent" in message
    # The PIN we sent must never be echoed back into a log line.
    assert "123456" not in message
    assert "***" in message


async def test_create_person_retries_with_put_when_post_is_refused() -> None:
    """A firmware that only accepts PUT for UserInfo/Record is not left failing."""

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Digest realm="DS-1", nonce="abc"'})
        if request.url.path.endswith("UserInfo/Record"):
            seen.append(request.method)
            if request.method == "POST":
                return httpx.Response(
                    400,
                    json={"statusCode": 4, "statusString": "Invalid Operation", "subStatusCode": "methodNotAllowed"},
                )
            return httpx.Response(200, json={"statusCode": 1, "statusString": "OK"})
        return httpx.Response(200, json={"statusCode": 1, "statusString": "OK"})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    await client.create_person(employee_no="900001", name="Maria")

    assert seen == ["POST", "PUT"]


async def test_create_person_does_not_retry_a_real_rejection() -> None:
    """A genuine payload error is raised, not hidden behind a pointless verb retry."""

    from custom_components.hikvision_access.isapi import HikvisionAccessError

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Digest realm="DS-1", nonce="abc"'})
        seen.append(request.method)
        return httpx.Response(
            400,
            json={"statusCode": 6, "statusString": "Invalid Content", "subStatusCode": "badJsonContent"},
        )

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    with pytest.raises(HikvisionAccessError):
        await client.create_person(employee_no="900001", name="Maria")

    assert seen == ["POST"]


def test_masked_payload_blanks_credentials() -> None:
    """Password and PIN values are blanked before a body is put into a message."""

    masked = _masked_payload('{"UserInfo": {"employeeNo": "1", "password": "123456"}}')
    assert "123456" not in masked
    assert '"password": "***"' in masked


def test_device_error_reads_json_and_plain_text() -> None:
    """The device reason is read from a JSON envelope, or kept as short text."""

    json_response = httpx.Response(
        400, json={"statusString": "Invalid Operation", "subStatusCode": "badJsonContent"}
    )
    assert _device_error(json_response) == "Invalid Operation (badJsonContent)"

    text_response = httpx.Response(400, text="<ResponseStatus>bad</ResponseStatus>")
    assert "ResponseStatus" in _device_error(text_response)


async def test_forbidden_raises(session: httpx.AsyncClient) -> None:
    """A 403 is surfaced as a permission error, not a generic transport error."""

    from custom_components.hikvision_access.isapi import HikvisionAccessForbiddenError

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Digest realm="DS-1", nonce="abc"'})
        return httpx.Response(403, json={"statusCode": 4, "statusString": "Invalid Operation"})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    with pytest.raises(HikvisionAccessForbiddenError):
        await client.get_users()


def test_isapi_time_format() -> None:
    """Timestamps are converted to local time and formatted without an offset.

    The device filters events against its own clock, so a UTC timestamp is shifted
    to the local zone before it is sent.
    """

    from homeassistant.util import dt as dt_util

    moment = dt.datetime(2026, 5, 5, 23, 59, 59, tzinfo=dt.timezone.utc)
    expected = dt_util.as_local(moment).strftime("%Y-%m-%dT%H:%M:%S")
    assert _isapi_time(moment) == expected
    assert _isapi_time(moment).endswith(":59")

    # A naive timestamp is already local device time and is passed through unchanged.
    assert _isapi_time(dt.datetime(2026, 5, 5, 8, 0, 0)) == "2026-05-05T08:00:00"


def test_find_door_count_walks_the_capabilities_tree() -> None:
    """The door count is found wherever the firmware nests it."""

    from custom_components.hikvision_access.isapi import _find_door_count

    assert _find_door_count({"AccessControl": {"Door": {"doorNumber": 2}}}) == 2
    assert _find_door_count({"DeviceCap": [{"doorCount": "1"}]}) == 1
    assert _find_door_count({"AccessControl": {"AcsEvent": {}}}) is None
    assert _find_door_count({}) is None
    assert _find_door_count({"x": {"numberOfDoors": 0}}) is None


async def test_get_door_count_reads_the_count_endpoint() -> None:
    """AccessControl/Door/Count is preferred when the firmware answers it."""

    from custom_components.hikvision_access.isapi import HikvisionAccessClient

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": 'Digest realm="DS-1", qop="auth", nonce="abc", opaque="xyz"'},
            )
        if request.url.path.endswith("AccessControl/Door/Count"):
            return httpx.Response(200, json={"DoorCount": {"doorNumber": "2"}})
        return httpx.Response(404, json={"statusCode": 4})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(
        host="http://192.0.2.10", username="admin", password="secret", session=session
    )
    assert await client.get_door_count() == 2


async def test_get_door_count_falls_back_to_capabilities() -> None:
    """When the count endpoint is absent the capabilities tree is used."""

    from custom_components.hikvision_access.isapi import HikvisionAccessClient

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": 'Digest realm="DS-1", qop="auth", nonce="abc", opaque="xyz"'},
            )
        if request.url.path.endswith("AccessControl/Door/Count"):
            return httpx.Response(404, json={"statusCode": 4})
        if request.url.path.endswith("System/capabilities"):
            return httpx.Response(200, json={"DeviceCap": {"AccessControl": {"doorNumber": 4}}})
        return httpx.Response(404, json={"statusCode": 4})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(
        host="http://192.0.2.10", username="admin", password="secret", session=session
    )
    assert await client.get_door_count() == 4


async def test_get_door_count_returns_none_when_unknown() -> None:
    """A device that will not say how many doors it has returns None, not a guess."""

    from custom_components.hikvision_access.isapi import HikvisionAccessClient

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": 'Digest realm="DS-1", qop="auth", nonce="abc", opaque="xyz"'},
            )
        if request.url.path.endswith("System/capabilities"):
            return httpx.Response(200, json={"DeviceCap": {}})
        return httpx.Response(404, json={"statusCode": 4})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(
        host="http://192.0.2.10", username="admin", password="secret", session=session
    )
    assert await client.get_door_count() is None


async def test_get_person_count_falls_back_to_search() -> None:
    """Firmware without UserInfo/Count reports the total from the search."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": 'Digest realm="DS-1", qop="auth", nonce="abc", opaque="xyz"'},
            )
        if request.url.path.endswith("AccessControl/UserInfo/Count"):
            return httpx.Response(404, json={"statusCode": 4})
        if request.url.path.endswith("AccessControl/UserInfo/Search"):
            return httpx.Response(200, json={"UserInfoSearch": {"totalMatches": 7}})
        return httpx.Response(404, json={"statusCode": 4})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(
        host="http://192.0.2.10", username="admin", password="secret", session=session
    )
    assert await client.get_person_count() == 7


def test_device_time_parsing() -> None:
    """The device clock is parsed as local time."""

    from custom_components.hikvision_access.isapi import _parse_device_time

    parsed = _parse_device_time("2026-05-05T08:00:00")
    assert parsed.tzinfo is not None
    assert parsed.hour == 8


async def test_missing_permission_is_not_an_auth_failure() -> None:
    """A 401 from a valid account is a permission problem, not a wrong password.

    The device answers 401 both when the password is wrong and when the account may
    not use an endpoint. After a successful login the second case must not be
    reported as bad credentials, or the user is asked for the same correct password
    forever.
    """

    from custom_components.hikvision_access.isapi import HikvisionAccessPermissionError

    session = httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler(denied_paths={"AccessControl/AcsEvent"}))
    )
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    # The identity is confirmed first; that is what makes the following 401 a permission error.
    await client.get_device_info()

    with pytest.raises(HikvisionAccessPermissionError):
        await client.get_all_access_events(
            dt.datetime(2026, 1, 1, 0, 0, 0), dt.datetime(2026, 1, 1, 1, 0, 0)
        )


async def test_spent_digest_nonce_is_renegotiated() -> None:
    """A 401 from a reused nonce is retried with a fresh challenge, not read as permission.

    The terminal accepts each digest nonce once. httpx reuses the cached challenge, so
    the second and later requests carry a spent nonce and the device refuses without
    advertising a new one. That refusal is not a missing permission and must not be
    reported as one, or person management looks broken on a correctly configured device.
    """

    used: set[str] = set()
    counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            counter["n"] += 1
            nonce = f"nonce{counter['n']}"
            return httpx.Response(
                401, headers={"WWW-Authenticate": f'Digest realm="DS-1", qop="auth", nonce="{nonce}"'}
            )
        nonce = request.headers["Authorization"].split("nonce=")[1].split('"')[1]
        if nonce in used:
            # The device spends the nonce; the retry after re-negotiation must succeed.
            return httpx.Response(401, json={"statusCode": 4, "subStatusCode": "invalidOperation"})
        used.add(nonce)
        return httpx.Response(200, json={"UserInfoSearch": {"totalMatches": 4, "UserInfo": []}})

    # Setup proves the credentials with a first deviceInfo call.
    def info_handler(request: httpx.Request) -> httpx.Response:
        response = handler(request)
        if response.status_code == 200 and "deviceInfo" in request.url.path:
            return httpx.Response(200, json={"DeviceInfo": {"model": "DS-K1T805MBFWX"}})
        return response

    session = httpx.AsyncClient(transport=httpx.MockTransport(info_handler))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)
    await client.get_device_info()

    first = await client.get_users()
    second = await client.get_users()
    assert first["UserInfoSearch"]["totalMatches"] == 4
    assert second["UserInfoSearch"]["totalMatches"] == 4


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("AccessControl/AcsEvent", "Log Search"),
        ("AccessControl/UserInfo/Search", "Parameters Settings"),
        ("AccessControl/UserInfo/Record", "Parameters Settings"),
    ],
)
async def test_permission_error_names_the_right_permission(endpoint, expected) -> None:
    """A 401 names the one permission the refused endpoint needs, not both.

    Sending a user to enable both permissions when only one is missing makes them look
    for the wrong setting on the terminal.
    """

    from custom_components.hikvision_access.isapi import HikvisionAccessPermissionError

    session = httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler(denied_paths={endpoint}))
    )
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)
    await client.get_device_info()

    with pytest.raises(HikvisionAccessPermissionError) as excinfo:
        await client.request("GET", endpoint)

    message = str(excinfo.value)
    assert expected in message
    assert "Log Search and Remote" not in message


async def test_wrong_password_is_an_auth_failure() -> None:
    """A 401 when the identity cannot be confirmed stays a credential error."""

    from custom_components.hikvision_access.isapi import HikvisionAccessAuthError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            headers={"WWW-Authenticate": 'Digest realm="DS-1", qop="auth", nonce="abc", opaque="xyz"'},
        )

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(HOST, "admin", "wrong", session=session)

    with pytest.raises(HikvisionAccessAuthError):
        await client.get_all_access_events(
            dt.datetime(2026, 1, 1, 0, 0, 0), dt.datetime(2026, 1, 1, 1, 0, 0)
        )


async def test_lockout_is_reported_separately() -> None:
    """The device's lockout body is not mistaken for a wrong password."""

    from custom_components.hikvision_access.isapi import HikvisionAccessLockedError

    session = httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler(lockout_paths={"AccessControl/AcsEvent"}))
    )
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    with pytest.raises(HikvisionAccessLockedError):
        await client.get_all_access_events(
            dt.datetime(2026, 1, 1, 0, 0, 0), dt.datetime(2026, 1, 1, 1, 0, 0)
        )


def test_door_command_path_points_at_the_door() -> None:
    """The path carries the door number, and nothing else."""

    assert door_command_path(1) == "AccessControl/RemoteControl/door/1"
    assert door_command_path(4) == "AccessControl/RemoteControl/door/4"


def test_door_command_body_carries_the_command() -> None:
    """The body is the RemoteControlDoor document the terminal expects."""

    assert door_command_body() == "<RemoteControlDoor><cmd>open</cmd></RemoteControlDoor>"
    assert door_command_body("resume") == "<RemoteControlDoor><cmd>resume</cmd></RemoteControlDoor>"


async def test_open_door_dry_run_sends_no_request(client: HikvisionAccessClient) -> None:
    """A dry run returns the request it would send and puts nothing on the wire."""

    result = await client.open_door(2, dry_run=True)

    assert result == {
        "dry_run": True,
        "method": "PUT",
        "path": "AccessControl/RemoteControl/door/2",
        "body": "<RemoteControlDoor><cmd>open</cmd></RemoteControlDoor>",
    }


async def test_open_door_rejects_an_unknown_command(client: HikvisionAccessClient) -> None:
    """An unknown command is refused before anything is sent."""

    with pytest.raises(HikvisionAccessError):
        await client.open_door(1, command="unlock")


async def test_open_door_reports_the_status_the_device_returned() -> None:
    """An accepted command carries the device's own status code back to the caller."""

    captured: list[httpx.Request] = []
    session = httpx.AsyncClient(
        transport=httpx.MockTransport(
            make_handler(
                captured=captured,
                door_reply=(
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<ResponseStatus version="2.0">'
                    "<statusCode>1</statusCode>"
                    "<statusString>OK</statusString>"
                    "<subStatusCode>ok</subStatusCode>"
                    "</ResponseStatus>"
                ),
            )
        )
    )
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    result = await client.open_door(1)

    assert result["sent"] is True
    assert result["status_code"] == 1
    assert result["status_string"] == "OK"


async def test_open_door_raises_when_the_device_refuses_the_command() -> None:
    """HTTP 200 with a failing statusCode is a refusal, not a door that opened.

    A door with no relay, or a command the model does not accept, is answered this way.
    Reporting it as success would tell an automation the door opened when it did not.
    """

    session = httpx.AsyncClient(
        transport=httpx.MockTransport(
            make_handler(
                door_reply=(
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<ResponseStatus version="2.0">'
                    "<statusCode>4</statusCode>"
                    "<statusString>Invalid Operation</statusString>"
                    "</ResponseStatus>"
                ),
            )
        )
    )
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    with pytest.raises(HikvisionAccessError) as excinfo:
        await client.open_door(1)

    assert "Invalid Operation" in str(excinfo.value)
    assert "statusCode 4" in str(excinfo.value)


async def test_door_capabilities_report_doors_and_commands(client: HikvisionAccessClient) -> None:
    """The read-only capability GET answers which doors and commands are supported."""

    result = await client.get_door_capabilities()

    assert result["supported"] is True
    assert result["doors"] == [1]
    assert "open" in result["commands"]


def test_parse_door_capabilities_reads_a_door_range() -> None:
    """The parser turns the XML attributes into a door list and a command list."""

    from custom_components.hikvision_access.isapi import _parse_door_capabilities

    raw = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<RemoteControlDoor version="2.0">'
        '<doorNo min="1" max="4"/>'
        '<cmd opt="open,close,alwaysOpen,alwaysClose,resume"/>'
        "</RemoteControlDoor>"
    )

    assert _parse_door_capabilities(raw) == {
        "supported": True,
        "doors": [1, 2, 3, 4],
        "commands": ["open", "close", "alwaysOpen", "alwaysClose", "resume"],
    }


def test_parse_door_capabilities_reads_attributes_in_any_order() -> None:
    """The attribute order in the reply is not guaranteed, so it must not matter."""

    from custom_components.hikvision_access.isapi import _parse_door_capabilities

    raw = '<RemoteControlDoor><doorNo max="2" min="1"/><cmd opt="open"/></RemoteControlDoor>'

    assert _parse_door_capabilities(raw) == {"supported": True, "doors": [1, 2], "commands": ["open"]}


def test_parse_door_capabilities_reads_a_real_terminal_reply() -> None:
    """A DS-K1T805MBFWX reply, copied verbatim from the terminal.

    It differs from the documented shape in two ways that must not break the parser: the
    door number is repeated as element text, and `resume` is absent from the command list.
    """

    from custom_components.hikvision_access.isapi import _parse_door_capabilities

    raw = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<RemoteControlDoor version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">\n'
        '  <doorNo min="1" max="1">1</doorNo>\n'
        '  <cmd opt="open,close,alwaysOpen,alwaysClose"/>\n'
        "</RemoteControlDoor>"
    )

    result = _parse_door_capabilities(raw)

    assert result["doors"] == [1]
    assert "open" in result["commands"]
    # The integration still offers `resume`, but this terminal does not accept it, so the
    # capability report is the only place that difference shows up.
    assert "resume" not in result["commands"]


async def test_door_status_reports_lock_and_magnet_state(client: HikvisionAccessClient) -> None:
    """The read-only work status answers whether a door is locked and whether it is open."""

    result = await client.get_door_status()

    assert result["supported"] is True
    assert result["doors"] == [{"door_no": 1, "locked": True, "magnet_open": False}]


def test_as_int_list_accepts_a_single_value_and_skips_junk() -> None:
    """A terminal may report one door as a bare value, and junk must not read as a state."""

    from custom_components.hikvision_access.isapi import _as_int_list

    assert _as_int_list([0, 1]) == [0, 1]
    assert _as_int_list(1) == [1]
    assert _as_int_list(None) == []
    assert _as_int_list(["1", "x"]) == [1, None]



async def test_password_change_after_verification_asks_for_reauth() -> None:
    """A password changed on the device is an auth failure, not a permission problem.

    Once the credentials are verified the client remembers it. If the password changes,
    the retry after a spent nonce must check the credentials again instead of reporting
    the 401 as a missing permission.
    """

    state = {"password": "secret"}

    def handler(request: httpx.Request) -> httpx.Response:
        if "Authorization" not in request.headers:
            return httpx.Response(
                401, headers={"WWW-Authenticate": 'Digest realm="DS-1", qop="auth", nonce="abc"'}
            )
        if state["password"] != "secret":
            return httpx.Response(401, json={"statusCode": 4, "subStatusCode": "invalidOperation"})
        return httpx.Response(200, json={"DeviceInfo": {"model": "DS-K1T805MBFWX"}})

    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)
    await client.get_device_info()

    state["password"] = "changed"
    with pytest.raises(HikvisionAccessAuthError):
        await client.get_device_info()


async def test_plain_timestamp_is_retried_with_an_offset() -> None:
    """A terminal that refuses a timestamp without an offset is retried once.

    Some firmware answers badJsonContent on startTime unless the value carries an ISO
    offset. The accepted format is remembered, so later polls do not pay for the retry.
    """

    captured: list[httpx.Request] = []
    session = httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler(captured=captured, reject_plain_times=True))
    )
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    start = dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.UTC)
    end = dt.datetime(2026, 1, 1, 10, 5, tzinfo=dt.UTC)

    body = await client.get_access_events(start, end)
    assert body["AcsEvent"]["InfoList"] == []
    assert client.timestamp_format == "offset"

    starts = [
        decoder(request)["AcsEventCond"]["startTime"]
        for request in captured
        if "AcsEvent" in str(request.url) and request.headers.get("Authorization")
    ]
    assert _isapi_time(start) in starts
    assert starts[-1] == _isapi_time(start, with_offset=True)

    captured.clear()
    await client.get_access_events(start, end)
    starts = [
        decoder(request)["AcsEventCond"]["startTime"]
        for request in captured
        if "AcsEvent" in str(request.url) and request.headers.get("Authorization")
    ]
    assert starts == [_isapi_time(start, with_offset=True)]


async def test_both_timestamp_formats_refused_is_a_query_error() -> None:
    """A device that refuses both formats is reported as a query failure, not a permission."""

    session = httpx.AsyncClient(transport=httpx.MockTransport(make_handler(reject_event_query=True)))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)

    with pytest.raises(HikvisionAccessQueryError):
        await client.get_access_events(
            dt.datetime(2026, 1, 1, 10, 0, tzinfo=dt.UTC),
            dt.datetime(2026, 1, 1, 10, 5, tzinfo=dt.UTC),
        )


def test_device_timezone_prefers_the_local_time_offset() -> None:
    """An offset on localTime wins over the timeZone string."""

    tz = device_timezone({"localTime": "2026-09-28T09:15:00+08:00", "timeZone": "CST-2:00:00"})
    assert tz is not None
    assert tz.utcoffset(None) == dt.timedelta(hours=8)


def test_device_timezone_reads_posix_and_iana_strings() -> None:
    """The terminal reports POSIX strings; an IANA name is accepted as well."""

    cst = device_timezone({"localTime": "2026-09-28T09:15:00", "timeZone": "CST-8:00:00"})
    assert cst is not None
    assert cst.utcoffset(None) == dt.timedelta(hours=8)

    est = device_timezone({"localTime": "2026-09-28T09:15:00", "timeZone": "EST5EDT"})
    assert est is not None
    winter = dt.datetime(2026, 1, 15, 12, 0, tzinfo=dt.UTC)
    assert est.utcoffset(winter) == dt.timedelta(hours=-5)

    athens = device_timezone({"timeZone": "Europe/Athens"})
    assert athens is not None
    assert athens.key == "Europe/Athens"


async def test_person_validity_uses_the_device_timezone_and_the_selected_door() -> None:
    """A person created for door 2 gets door 2, and a validity window in the device zone."""

    captured: list[httpx.Request] = []
    session = httpx.AsyncClient(transport=httpx.MockTransport(make_handler(captured=captured)))
    client = HikvisionAccessClient(HOST, "admin", "secret", session=session)
    client.device_tz = dt.timezone(dt.timedelta(hours=8))

    await client.create_person(
        employee_no="900002",
        name="Nikos",
        begin_time=dt.datetime(2026, 3, 1, 0, 0, tzinfo=dt.UTC),
        end_time=dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.UTC),
        door_no=2,
    )

    user = decoder(captured[-1])["UserInfo"]
    assert user["doorRight"] == "2"
    assert user["RightPlan"] == [{"doorNo": 2, "planTemplateNo": "1"}]
    assert user["Valid"]["beginTime"] == "2026-03-01T08:00:00"
    assert user["Valid"]["endTime"] == "2026-03-01T20:00:00"


def test_device_timezone_reads_display_offsets() -> None:
    """GMT+8 and UTC+8 mean UTC+8 on these terminals, unlike the POSIX CST-8 form."""

    gmt = device_timezone({"localTime": "2026-09-28T09:15:00", "timeZone": "GMT+8"})
    assert gmt is not None
    assert gmt.utcoffset(None) == dt.timedelta(hours=8)

    utc = device_timezone({"localTime": "2026-09-28T09:15:00", "timeZone": "UTC-3"})
    assert utc is not None
    assert utc.utcoffset(None) == dt.timedelta(hours=-3)
