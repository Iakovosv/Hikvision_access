# Copyright (c) 2026 Iakovosv. All rights reserved.
# Personal use only. Commercial use requires written permission.
# See LICENSE and COMMERCIAL.md. Redistribution prohibited.
"""Coordinator polling access control events."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    ACCESS_ACTIVE_SECONDS,
    ACS_EVENT_INITIAL_LOOKBACK_SECONDS,
    ACS_EVENT_MAJOR,
    ACS_EVENT_SUCCESS_MINORS,
    DOMAIN,
    EVENT_DEDUP_WINDOW_SECONDS,
    EVENT_REPLAY_GRACE_SECONDS,
    EVENT_TYPE_ACCESS,
    POLL_INTERVAL_DEGRADED_SECONDS,
    POLL_INTERVAL_SECONDS,
)
from .isapi import (
    HikvisionAccessAuthError,
    HikvisionAccessClient,
    HikvisionAccessError,
    HikvisionAccessForbiddenError,
    HikvisionAccessLockedError,
    HikvisionAccessQueryError,
    device_timezone,
)

_LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = dt.timedelta(seconds=POLL_INTERVAL_SECONDS)
POLL_INTERVAL_DEGRADED = dt.timedelta(seconds=POLL_INTERVAL_DEGRADED_SECONDS)


@dataclass
class AccessEvent:
    """A single authentication on the terminal."""

    serial_no: str
    time: dt.datetime
    name: str | None
    employee_no: str | None
    card_no: str | None
    door_no: int | None
    major: int
    minor: int
    event_id: str | None
    verify_mode: str | None = None

    @property
    def granted(self) -> bool:
        """Whether the event is a granted authentication.

        Firmware numbers the success codes differently (the reference terminal reports a
        card read as `minor=1` where the guide says `38`), so a present card number counts
        as a grant on its own, and the documented success codes are accepted as well.
        """

        return bool(self.card_no) or self.minor in ACS_EVENT_SUCCESS_MINORS

    @property
    def method(self) -> str:
        """Return the verify mode the device reported for this access.

        This is the raw mode key (e.g. `cardOrFpOrPw`), which the logbook translates. The
        device reports the combination it accepts rather than the method actually used, so
        the card number is what tells whether a card was involved.
        """

        return self.verify_mode or "access"

    @property
    def unique_id(self) -> str:
        """Stable id used for deduplication.

        The device reports seconds but may repeat an event with a slightly shifted
        timestamp, so events are bucketed into a fixed window instead of comparing
        the exact instant.
        """

        bucket = int(self.time.timestamp()) // EVENT_DEDUP_WINDOW_SECONDS
        return f"{self.serial_no}_{bucket}_{self.employee_no}_{self.card_no}_{self.minor}"


def _parse_time(value: str | None, tz: dt.tzinfo | None = None) -> dt.datetime:
    """Parse an ISAPI timestamp, falling back to now when absent.

    A timestamp without an offset is the device's own local clock, so it is read in the
    device timezone when that is known, and in this instance's timezone otherwise.
    """

    if not value:
        return dt_util.utcnow()
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz or dt_util.get_default_time_zone())
    return dt_util.as_utc(parsed)


class HikvisionAccessCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll the terminal for access events and hold the last authentication."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: HikvisionAccessClient,
        device_info: dict[str, Any],
    ) -> None:
        """Initialize the coordinator."""

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=POLL_INTERVAL,
        )
        self.entry = entry
        self.client = client
        self.device_info = device_info
        self.serial_no: str = device_info.get("serialNumber") or entry.entry_id
        self.last_event: AccessEvent | None = None
        self._seen: set[str] = set()
        self._last_poll: dt.datetime | None = None
        self._started_at = dt_util.utcnow()
        #: The last client error before it was wrapped for the coordinator. Setup uses it
        #: to tell a permission problem from a transport failure and choose the right
        #: config entry error.
        self.last_client_error: HikvisionAccessError | None = None
        #: True when the last poll was refused because the account may not read events.
        #: Setup keeps the entry loaded in that case, and the poll slows down until the
        #: permission is granted.
        self.event_access_denied = False
        #: Door numbers the terminal controls, filled on the first refresh. Defaults to a
        #: single door so a terminal that cannot be asked is never shown doors it lacks.
        self.door_numbers: list[int] = [1]
        #: Number of persons enrolled, or None when the account cannot read the count.
        self.persons_enrolled: int | None = None
        #: Device timezone read from System/time, or None when it cannot be told.
        self.device_tz: dt.tzinfo | None = None
        #: True when the device refuses the shape of the access event query. The entry
        #: stays loaded and the poll slows down; the door and person features keep working.
        self.event_query_failed = False
        self._device_probed = False

    async def async_probe(self) -> None:
        """Read the door count and the person count, tolerating a refusal of either."""

        try:
            count = await self.client.get_door_count()
        except HikvisionAccessError as ex:
            _LOGGER.debug("Could not read the door count from %s: %s", self.serial_no, ex)
        else:
            if count:
                self.door_numbers = list(range(1, count + 1))

        try:
            self.persons_enrolled = await self.client.get_person_count()
        except HikvisionAccessError as ex:
            _LOGGER.debug("Could not read the person count from %s: %s", self.serial_no, ex)

        try:
            system_time = await self.client.get_system_time()
        except HikvisionAccessError as ex:
            _LOGGER.debug("Could not read the device clock from %s: %s", self.serial_no, ex)
        else:
            self.device_tz = device_timezone(system_time)
            self.client.device_tz = self.device_tz
            _LOGGER.debug(
                "Device %s clock %s (timeZone %s) is read as %s",
                self.serial_no,
                system_time.get("localTime"),
                system_time.get("timeZone"),
                self.device_tz or "Home Assistant's timezone",
            )

        self._device_probed = True
        _LOGGER.info(
            "Terminal %s: doors %s, %s person(s) enrolled",
            self.serial_no,
            self.door_numbers,
            "unknown" if self.persons_enrolled is None else self.persons_enrolled,
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch access events since the previous poll."""

        # Ask the terminal about itself once, before touching events. Both calls are best
        # effort and independent of the event permission, so a terminal whose account may
        # not read events still reports its doors and its person count.
        if not self._device_probed:
            await self.async_probe()

        now = dt_util.utcnow()
        start = self._last_poll or (now - dt.timedelta(seconds=ACS_EVENT_INITIAL_LOOKBACK_SECONDS))
        _LOGGER.debug("Polling access events %s .. %s", start.isoformat(), now.isoformat())

        try:
            events = await self.client.get_all_access_events(start, now)
        except HikvisionAccessQueryError as ex:
            # A 400 means the device rejects the shape of the query, not that it is
            # temporarily unreachable. The entry stays loaded: door control, person
            # management and diagnostics do not need access events.
            self.last_client_error = ex
            if not self.event_query_failed:
                _LOGGER.warning(
                    "The device refuses the access event query for %s: %s. Door control and "
                    "person management stay available",
                    self.serial_no,
                    ex,
                )
            self.event_query_failed = True
            self.event_access_denied = False
            self._poll_interval_update(POLL_INTERVAL_DEGRADED)
            return self.data or {}
        except HikvisionAccessLockedError as ex:
            # The account is temporarily blocked; retrying immediately would only extend
            # the lockout, so it is reported as an update failure rather than asking for
            # credentials that are in fact correct.
            self.last_client_error = ex
            self._poll_interval_update(POLL_INTERVAL_DEGRADED)
            raise UpdateFailed(str(ex)) from ex
        except HikvisionAccessAuthError as ex:
            self.last_client_error = ex
            raise ConfigEntryAuthFailed(str(ex)) from ex
        except HikvisionAccessForbiddenError as ex:
            # 401/403 from an authenticated account is a permission problem. Asking for a
            # new password would loop forever with the right one, and raising UpdateFailed
            # would log an ERROR on every poll. Instead the poll slows down, the entities
            # go unavailable and every other feature keeps working. The permission is
            # checked again on the next poll, so granting it needs no restart.
            self.last_client_error = ex
            if not self.event_access_denied:
                _LOGGER.warning("Access events are disabled for %s: %s", self.serial_no, ex)
            self.event_access_denied = True
            self._poll_interval_update(POLL_INTERVAL_DEGRADED)
            return self.data or {}
        except HikvisionAccessError as ex:
            self.last_client_error = ex
            raise UpdateFailed(str(ex)) from ex

        self.last_client_error = None
        if self.event_access_denied:
            _LOGGER.info("Access events are working again for %s", self.serial_no)
        if self.event_query_failed:
            _LOGGER.info("The access event query works again for %s", self.serial_no)
        self.event_access_denied = False
        self.event_query_failed = False
        self._poll_interval_update(POLL_INTERVAL)
        self._last_poll = now

        replay_cutoff = self._started_at - dt.timedelta(seconds=EVENT_REPLAY_GRACE_SECONDS)
        kept = 0
        fired = 0
        for raw in events:
            event = self._build_event(raw)
            if event is None:
                continue
            if event.unique_id in self._seen:
                _LOGGER.debug("Ignoring duplicate access event %s", event.unique_id)
                continue
            self._seen.add(event.unique_id)
            kept += 1
            if self.last_event is None or event.time >= self.last_event.time:
                self.last_event = event
            if event.time < replay_cutoff:
                _LOGGER.debug("Not firing access event from before startup: %s", event.time.isoformat())
                continue
            fired += 1
            self.hass.bus.async_fire(EVENT_TYPE_ACCESS, self._event_payload(event))
        _LOGGER.debug("Kept %d new access event(s) out of %d, fired %d", kept, len(events), fired)

        # Keep the dedup set bounded on a long running instance.
        if len(self._seen) > 500:
            self._seen = set(list(self._seen)[-250:])

        return {"last_event": self.last_event, "count": len(events), "updated_at": now}

    def _poll_interval_update(self, interval: dt.timedelta) -> None:
        """Change the poll pace without waking the coordinator."""

        if self.update_interval != interval:
            self.update_interval = interval

    def _build_event(self, raw: dict[str, Any]) -> AccessEvent | None:
        """Turn one ISAPI event into an AccessEvent, ignoring non-access entries.

        `minor=0` returns every access event, including the door-state pairs (open/close)
        that carry no identity. Only entries that name a person, an employee number or a
        card are kept, so the last-access entities always answer "who", and a real
        authentication is never mistaken for the door simply opening.
        """

        try:
            major = int(raw.get("major", 0))
            minor = int(raw.get("minor", 0))
        except (TypeError, ValueError):
            _LOGGER.debug(
                "Ignoring event with an unreadable major/minor: %r/%r",
                raw.get("major"),
                raw.get("minor"),
            )
            return None

        if major != ACS_EVENT_MAJOR:
            _LOGGER.debug("Ignoring event major=%s minor=%s: not an access event", major, minor)
            return None

        name = raw.get("name") or None
        employee_no = raw.get("employeeNoString") or raw.get("employeeNo") or None
        card_no = raw.get("cardNo") or None
        if not (name or employee_no or card_no):
            _LOGGER.debug(
                "Ignoring access event minor=%s time=%s: no name, employee number or card",
                minor,
                raw.get("time"),
            )
            return None

        _LOGGER.debug(
            "Access event: minor=%s name=%s employee=%s card=%s door=%s time=%s",
            minor,
            name,
            employee_no,
            card_no,
            raw.get("doorNo"),
            raw.get("time"),
        )

        return AccessEvent(
            serial_no=self.serial_no,
            time=_parse_time(raw.get("time"), self.device_tz),
            name=name,
            employee_no=employee_no,
            card_no=card_no,
            door_no=raw.get("doorNo"),
            major=major,
            minor=minor,
            event_id=raw.get("eventId") or raw.get("serialNo"),
            verify_mode=raw.get("currentVerifyMode") or None,
        )

    def _event_payload(self, event: AccessEvent) -> dict[str, Any]:
        """Payload fired on the HA event bus."""

        return {
            "device_id": self.serial_no,
            "name": event.name,
            "employee_no": event.employee_no,
            "card_no": event.card_no,
            "door_no": event.door_no,
            "time": event.time.isoformat(),
            "minor": event.minor,
            "method": event.method,
            "granted": event.granted,
        }

    @property
    def is_entry_granted(self) -> bool:
        """Whether the last event was a successful authentication."""

        return self.last_event is not None and self.last_event.granted

    @property
    def is_recent_entry_granted(self) -> bool:
        """Whether a granted access happened inside the active window."""

        event = self.last_event
        if event is None or not event.granted:
            return False
        return dt_util.utcnow() - event.time <= dt.timedelta(seconds=ACCESS_ACTIVE_SECONDS)
