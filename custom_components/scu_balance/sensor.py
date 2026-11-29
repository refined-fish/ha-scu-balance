"""Sensor platform for SCU Balance."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ScuBalanceRuntimeData
from .const import (
    CONF_ALIAS,
    CONF_ENABLE_AC,
    CONF_ENABLE_CARD,
    CONF_ENABLE_LIGHTING,
    CONF_REALNAME,
    CONF_STUDENT_ID,
    DOMAIN,
    SENSOR_KEY_AC,
    SENSOR_KEY_CARD,
    SENSOR_KEY_LIGHTING,
)
from .coordinator import ScuBalanceCoordinator


@dataclass(frozen=True, kw_only=True)
class ScuBalanceSensorDescription(SensorEntityDescription):
    """Describe a SCU Balance sensor."""

    enable_key: str
    attr_fn: Callable[[dict[str, Any]], dict[str, Any]]


def _card_attrs(item: dict[str, Any]) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "net_balance": item.get("net_balance"),
        "book_borrow_count": item.get("book_borrow_count"),
        "source": item.get("source"),
        "updated_at": item.get("updated_at"),
    }
    if item.get("last_error"):
        attrs["last_error"] = item["last_error"]
    return attrs


def _elec_attrs(item: dict[str, Any]) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "price": item.get("price"),
        "kwh_remaining": item.get("kwh_remaining"),
        "room_full": item.get("room_full"),
        "school_name": item.get("school_name"),
        "reg_name": item.get("reg_name"),
        "unit_name": item.get("unit_name"),
        "room_no": item.get("room_no"),
        "updated_at": item.get("updated_at"),
    }
    if item.get("last_error"):
        attrs["last_error"] = item["last_error"]
    return attrs


SENSOR_DESCRIPTIONS: tuple[ScuBalanceSensorDescription, ...] = (
    ScuBalanceSensorDescription(
        key=SENSOR_KEY_CARD,
        translation_key=SENSOR_KEY_CARD,
        name="校园卡余额",
        icon="mdi:card-account-details-outline",
        native_unit_of_measurement="元",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        enable_key=CONF_ENABLE_CARD,
        attr_fn=_card_attrs,
    ),
    ScuBalanceSensorDescription(
        key=SENSOR_KEY_LIGHTING,
        translation_key=SENSOR_KEY_LIGHTING,
        name="宿舍照明电费余额",
        icon="mdi:home-battery",
        native_unit_of_measurement="元",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        enable_key=CONF_ENABLE_LIGHTING,
        attr_fn=_elec_attrs,
    ),
    ScuBalanceSensorDescription(
        key=SENSOR_KEY_AC,
        translation_key=SENSOR_KEY_AC,
        name="宿舍空调电费余额",
        icon="mdi:air-conditioner",
        native_unit_of_measurement="元",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        enable_key=CONF_ENABLE_AC,
        attr_fn=_elec_attrs,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up SCU Balance sensors from a config entry."""
    runtime: ScuBalanceRuntimeData = hass.data[DOMAIN][entry.entry_id]
    cfg = {**entry.data, **entry.options}

    entities = [
        ScuBalanceSensor(runtime.coordinator, entry, desc)
        for desc in SENSOR_DESCRIPTIONS
        if cfg.get(desc.enable_key, True)
    ]
    async_add_entities(entities)


class ScuBalanceSensor(CoordinatorEntity[ScuBalanceCoordinator], SensorEntity):
    """Representation of a SCU Balance sensor."""

    entity_description: ScuBalanceSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ScuBalanceCoordinator,
        entry: ConfigEntry,
        description: ScuBalanceSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._entry = entry

        cfg = {**entry.data, **entry.options}
        student_id = str(cfg.get(CONF_STUDENT_ID) or entry.unique_id or "")
        alias = str(cfg.get(CONF_ALIAS) or "").strip()
        realname = str(cfg.get(CONF_REALNAME) or "").strip()
        display = alias or realname
        device_name = f"{display} ({student_id})" if display else student_id

        self._attr_unique_id = f"{student_id}_{description.key}_balance"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, student_id)},
            name=device_name,
            manufacturer="四川大学",
            model="校园一卡通与电费账户",
        )

    @property
    def available(self) -> bool:
        """Return True if coordinator succeeded and has data for this key."""
        return bool(
            super().available
            and self.coordinator.data is not None
            and self.entity_description.key in self.coordinator.data
        )

    @property
    def native_value(self) -> float | None:
        """Return current balance."""
        if not self.coordinator.data:
            return None
        item = self.coordinator.data.get(self.entity_description.key)
        if not isinstance(item, dict):
            return None
        val = item.get("balance")
        return float(val) if val is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra metadata attributes."""
        if not self.coordinator.data:
            return None
        item = self.coordinator.data.get(self.entity_description.key)
        if not isinstance(item, dict):
            return None
        return self.entity_description.attr_fn(item)
