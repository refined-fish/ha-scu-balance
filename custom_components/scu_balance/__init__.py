"""The SCU Balance integration."""

from __future__ import annotations

from dataclasses import dataclass
import logging

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import ScuApiClient
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_ALIAS,
    CONF_ENABLE_AC,
    CONF_ENABLE_CARD,
    CONF_ENABLE_LIGHTING,
    CONF_REALNAME,
    CONF_STUDENT_ID,
    DOMAIN,
    PLATFORMS,
    SENSOR_KEY_AC,
    SENSOR_KEY_CARD,
    SENSOR_KEY_LIGHTING,
)
from .coordinator import ScuBalanceCoordinator
from .storage import async_load_cookies, async_remove_cookies

_LOGGER = logging.getLogger(__name__)


@dataclass
class ScuBalanceRuntimeData:
    """Runtime objects stored per config entry."""

    session: aiohttp.ClientSession
    client: ScuApiClient
    coordinator: ScuBalanceCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up SCU Balance from a config entry."""
    cfg = {**entry.data, **entry.options}
    student_id = str(cfg.get(CONF_STUDENT_ID) or entry.unique_id or "")
    realname = str(cfg.get(CONF_REALNAME) or "")
    alias = str(cfg.get(CONF_ALIAS) or "")
    access_token = cfg.get(CONF_ACCESS_TOKEN)

    expected_title = f"{alias.strip() or realname.strip()} ({student_id})".strip()
    if not (alias.strip() or realname.strip()):
        expected_title = student_id
    if expected_title and entry.title != expected_title:
        hass.config_entries.async_update_entry(entry, title=expected_title)

    session = async_create_clientsession(
        hass,
        auto_cleanup=False,
        cookie_jar=aiohttp.CookieJar(),
    )
    client = ScuApiClient(
        session=session,
        access_token=access_token,
        student_id=student_id,
        realname=realname,
    )
    saved_cookies = await async_load_cookies(hass, student_id)
    if saved_cookies:
        client.import_cookies(saved_cookies)

    coordinator = ScuBalanceCoordinator(hass, entry, client)

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        if not session.closed:
            session.detach()
        raise

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = ScuBalanceRuntimeData(
        session=session,
        client=client,
        coordinator=coordinator,
    )

    _cleanup_disabled_entities(hass, entry, student_id, cfg)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


def _cleanup_disabled_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    student_id: str,
    cfg: dict,
) -> None:
    """Remove entity registry entries for disabled sensor toggles."""
    ent_reg = er.async_get(hass)
    toggle_map = {
        f"{student_id}_{SENSOR_KEY_CARD}_balance": cfg.get(CONF_ENABLE_CARD, True),
        f"{student_id}_{SENSOR_KEY_LIGHTING}_balance": cfg.get(
            CONF_ENABLE_LIGHTING, True
        ),
        f"{student_id}_{SENSOR_KEY_AC}_balance": cfg.get(CONF_ENABLE_AC, True),
    }
    for unique_id, enabled in toggle_map.items():
        if not enabled:
            entity_id = ent_reg.async_get_entity_id("sensor", DOMAIN, unique_id)
            if entity_id:
                _LOGGER.debug("Removing disabled entity %s", entity_id)
                ent_reg.async_remove(entity_id)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        runtime: ScuBalanceRuntimeData | None = hass.data.get(DOMAIN, {}).pop(
            entry.entry_id, None
        )
        if runtime is not None and not runtime.session.closed:
            runtime.session.detach()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove persisted cookies when the config entry is deleted."""
    student_id = str(entry.data.get(CONF_STUDENT_ID) or entry.unique_id or "")
    if student_id:
        await async_remove_cookies(hass, student_id)
