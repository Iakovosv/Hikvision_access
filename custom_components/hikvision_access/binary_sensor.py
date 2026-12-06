# Copyright (c) 2026 Iakovosv. All rights reserved.
# Personal use only. Commercial use requires written permission.
# See LICENSE and COMMERCIAL.md. Redistribution prohibited.
"""Binary sensor for the last access event on a terminal."""

from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import HikvisionAccessEntity
from .coordinator import HikvisionAccessCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the last-access binary sensor."""

    coordinator: HikvisionAccessCoordinator = entry.runtime_data
    async_add_entities([LastAccessSensor(coordinator)])


class LastAccessSensor(HikvisionAccessEntity, CoordinatorEntity, BinarySensorEntity):
    """Turn on for a moment when someone authenticates."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    _attr_translation_key = "last_access"

    def __init__(self, coordinator: HikvisionAccessCoordinator) -> None:
        """Initialize the sensor."""

        HikvisionAccessEntity.__init__(self, coordinator)
        CoordinatorEntity.__init__(self, coordinator)
        self._attr_unique_id = f"{coordinator.serial_no}_last_access"

    @property
    def is_on(self) -> bool:
        """Whether a granted access happened recently."""

        return self.coordinator.is_recent_entry_granted

    @property
    def available(self) -> bool:
        """Whether the coordinator has data and may read events.

        When the account cannot read access events there is nothing this sensor can show,
        so it reports unavailable instead of a permanent off, which would look like an
        idle door.
        """

        if self.coordinator.event_access_denied or self.coordinator.event_query_failed:
            return False
        return super().available

    @property
    def extra_state_attributes(self) -> dict:
        """Expose who last authenticated."""

        if self.coordinator.event_access_denied:
            return {"reason": "The device account may not read access events"}
        if self.coordinator.event_query_failed:
            return {"reason": "The device refuses the access event query"}

        event = self.coordinator.last_event
        if event is None:
            return {}
        return {
            "name": event.name,
            "employee_no": event.employee_no,
            "card_no": event.card_no,
            "door_no": event.door_no,
            "method": event.method,
            "time": event.time.isoformat(),
        }
