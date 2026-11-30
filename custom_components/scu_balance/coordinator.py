"""DataUpdateCoordinator for SCU Balance."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any, Awaitable, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ScuApiClient, ScuAuthExpiredError, ScuServiceError
from .const import (
    CONF_ENABLE_AC,
    CONF_ENABLE_CARD,
    CONF_ENABLE_LIGHTING,
    CONF_STUDENT_ID,
    CONF_UPDATE_INTERVAL,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    ELEC_TYPE_AC,
    ELEC_TYPE_LIGHTING,
    MAX_CONSECUTIVE_ITEM_FAILURES,
    SENSOR_KEY_AC,
    SENSOR_KEY_CARD,
    SENSOR_KEY_LIGHTING,
)
from .storage import async_save_cookies

_LOGGER = logging.getLogger(__name__)


class ScuBalanceCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator fetching campus card, lighting, and AC balances for one account."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: ScuApiClient,
    ) -> None:
        self.entry = entry
        self.client = client
        self._item_failures: dict[str, int] = {}
        self._last_good: dict[str, dict[str, Any]] = {}

        cfg = {**entry.data, **entry.options}
        interval_min = int(cfg.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL))
        self.student_id = str(cfg.get(CONF_STUDENT_ID) or entry.unique_id or "scu")

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.student_id}",
            update_interval=timedelta(minutes=interval_min),
        )

    async def _async_update_data(self) -> dict[str, Any]:
        cfg = {**self.entry.data, **self.entry.options}
        fetchers: list[tuple[str, Callable[[], Awaitable[dict[str, Any]]]]] = []

        if cfg.get(CONF_ENABLE_CARD, True):
            fetchers.append((SENSOR_KEY_CARD, self.client.async_fetch_card_balance))
        if cfg.get(CONF_ENABLE_LIGHTING, True):
            fetchers.append(
                (
                    SENSOR_KEY_LIGHTING,
                    lambda: self.client.async_query_room_info(ELEC_TYPE_LIGHTING),
                )
            )
        if cfg.get(CONF_ENABLE_AC, True):
            fetchers.append(
                (
                    SENSOR_KEY_AC,
                    lambda: self.client.async_query_room_info(ELEC_TYPE_AC),
                )
            )

        if not fetchers:
            return {}

        result: dict[str, Any] = {}
        failed_items: dict[str, str] = {}
        any_success = False

        for key, fetch in fetchers:
            try:
                item_data = await fetch()
            except ScuAuthExpiredError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except ScuServiceError as err:
                failures = self._item_failures.get(key, 0) + 1
                self._item_failures[key] = failures
                if (
                    failures < MAX_CONSECUTIVE_ITEM_FAILURES
                    and key in self._last_good
                ):
                    retained = dict(self._last_good[key])
                    retained["last_error"] = str(err)
                    result[key] = retained
                    _LOGGER.warning(
                        "SCU Balance item '%s' failed (%d/%d), keeping cached value: %s",
                        key,
                        failures,
                        MAX_CONSECUTIVE_ITEM_FAILURES,
                        err,
                    )
                else:
                    failed_items[key] = str(err)
                    _LOGGER.error(
                        "SCU Balance item '%s' failed (%d consecutive): %s",
                        key,
                        failures,
                        err,
                    )
            else:
                any_success = True
                self._item_failures[key] = 0
                clean_item = dict(item_data)
                clean_item.pop("last_error", None)
                self._last_good[key] = clean_item
                result[key] = dict(clean_item)

        if any_success:
            await async_save_cookies(
                self.hass,
                self.student_id,
                self.client.export_cookies(),
            )

        if not result and failed_items:
            summary = "; ".join(f"{k}: {v}" for k, v in failed_items.items())
            raise UpdateFailed(summary)

        return result
