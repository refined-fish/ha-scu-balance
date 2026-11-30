"""Constants for the SCU Balance integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "scu_balance"
PLATFORMS: list[Platform] = [Platform.SENSOR]

CONF_STUDENT_ID = "student_id"
CONF_PASSWORD = "password"
CONF_ACCESS_TOKEN = "access_token"
CONF_REALNAME = "realname"
CONF_ALIAS = "alias"
CONF_ENABLE_CARD = "enable_card"
CONF_ENABLE_LIGHTING = "enable_lighting"
CONF_ENABLE_AC = "enable_ac"
CONF_UPDATE_INTERVAL = "update_interval"
CONF_ELEC_DISPLAY_MODE = "elec_display_mode"
CONF_LIGHTING_BINDING = "lighting_binding"
CONF_AC_BINDING = "ac_binding"

ELEC_MODE_CNY = "cny"
ELEC_MODE_KWH = "kwh"
DEFAULT_ELEC_DISPLAY_MODE = ELEC_MODE_CNY

DEFAULT_UPDATE_INTERVAL = 360  # minutes (6 hours)
MIN_UPDATE_INTERVAL = 15
MAX_UPDATE_INTERVAL = 1440  # minutes (24 hours)

ELEC_TYPE_LIGHTING = 1
ELEC_TYPE_AC = 2

ID_BASE = "https://id.scu.edu.cn"
ID_CLIENT_ID = "1371cbeda563697537f28d99b4744a973uDKtgYqL5B"
ID_ENTERPRISE = "scdx"

WFW_BASE = "https://wfw.scu.edu.cn"
PAY_BASE = "https://payapp.scu.edu.cn/eleFees"
PAY_SSO_URL = "https://payapp.scu.edu.cn/eleFees/oauth/airWarrant"

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

COOKIE_STORAGE_VERSION = 1
MAX_CONSECUTIVE_ITEM_FAILURES = 3

SENSOR_KEY_CARD = "card"
SENSOR_KEY_LIGHTING = "lighting"
SENSOR_KEY_AC = "ac"
