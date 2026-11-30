"""Persistent cookie storage per SCU account."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import COOKIE_STORAGE_VERSION, DOMAIN


def _get_cookie_store(hass: HomeAssistant, student_id: str) -> Store[dict[str, Any]]:
    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in student_id.strip())
    return Store(hass, COOKIE_STORAGE_VERSION, f"{DOMAIN}_cookies_{safe_id}")


async def async_load_cookies(hass: HomeAssistant, student_id: str) -> list[dict[str, Any]]:
    """Load persisted cookies for a student account."""
    if not student_id:
        return []
    data = await _get_cookie_store(hass, student_id).async_load()
    if not isinstance(data, dict):
        return []
    cookies = data.get("cookies")
    if not isinstance(cookies, list):
        return []
    return [c for c in cookies if isinstance(c, dict)]


async def async_save_cookies(
    hass: HomeAssistant, student_id: str, cookies: list[dict[str, Any]]
) -> None:
    """Persist cookies for a student account."""
    if not student_id:
        return
    await _get_cookie_store(hass, student_id).async_save({"cookies": cookies})


async def async_remove_cookies(hass: HomeAssistant, student_id: str) -> None:
    """Delete persisted cookies when an account entry is removed."""
    if not student_id:
        return
    await _get_cookie_store(hass, student_id).async_remove()
