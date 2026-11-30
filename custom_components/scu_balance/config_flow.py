"""Config flow, reauth flow, and options flow for SCU Balance."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import aiohttp
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .api import (
    ScuApiClient,
    ScuAuthExpiredError,
    ScuInvalidCaptchaError,
    ScuInvalidCredentialsError,
    ScuServiceError,
)
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_AC_BINDING,
    CONF_ALIAS,
    CONF_ELEC_DISPLAY_MODE,
    CONF_ENABLE_AC,
    CONF_ENABLE_CARD,
    CONF_ENABLE_LIGHTING,
    CONF_LIGHTING_BINDING,
    CONF_PASSWORD,
    CONF_REALNAME,
    CONF_STUDENT_ID,
    CONF_UPDATE_INTERVAL,
    DEFAULT_ELEC_DISPLAY_MODE,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    ELEC_MODE_CNY,
    ELEC_MODE_KWH,
    ELEC_TYPE_AC,
    ELEC_TYPE_LIGHTING,
    MAX_UPDATE_INTERVAL,
    MIN_UPDATE_INTERVAL,
)
from .storage import async_load_cookies, async_save_cookies

_LOGGER = logging.getLogger(__name__)

CONF_CAPTCHA_TEXT = "captcha_text"
CONF_REBIND_ROOMS = "rebind_rooms"
CONF_CAMPUS_CODE = "campus_code"
CONF_BUILDING_CODE = "building_code"
CONF_UNIT_CODE = "unit_code"
CONF_ROOM_NO = "room_no"
CONF_USE_SAME_ROOM = "use_same_room"


def _elec_type_label(elec_type: int) -> str:
    return "宿舍照明电费" if elec_type == ELEC_TYPE_LIGHTING else "宿舍空调电费"


def _format_account_title(student_id: str, alias: str, realname: str) -> str:
    display = alias.strip() or realname.strip()
    if display:
        return f"{display} ({student_id})"
    return student_id


def _elec_display_mode_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(
                    value=ELEC_MODE_CNY, label="按实时电价折算余额（元）"
                ),
                SelectOptionDict(
                    value=ELEC_MODE_KWH, label="直接显示剩余电量（kWh）"
                ),
            ],
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


class _RoomBindingFlowMixin:
    """Shared cascade room-binding steps for ConfigFlow and OptionsFlow."""

    _flow_client: ScuApiClient | None = None
    _bind_queue: list[int]
    _bindings: dict[int, dict[str, str]]
    _campuses: list[dict[str, str]]
    _buildings: list[dict[str, str]]
    _units: list[dict[str, str]]
    _selected_campus: dict[str, str]
    _selected_building: dict[str, str]

    def _init_binding_state(self) -> None:
        self._bind_queue = []
        self._bindings = {}
        self._campuses = []
        self._buildings = []
        self._units = []
        self._selected_campus = {}
        self._selected_building = {}

    def _detach_flow_session(self) -> None:
        if self._flow_client is not None:
            session = self._flow_client.session
            self._flow_client = None
            if session is not None and not session.closed:
                session.detach()

    def __del__(self) -> None:
        client = getattr(self, "_flow_client", None)
        if client is not None:
            session = getattr(client, "session", None)
            if session is not None and not getattr(session, "closed", True):
                session.detach()

    async def _async_finish_room_binding(self) -> ConfigFlowResult:
        raise NotImplementedError

    def _current_elec_type(self) -> int:
        return self._bind_queue[0]

    async def async_step_select_campus(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select campus for the next unbound electricity meter."""
        assert self._flow_client is not None
        elec_type = self._current_elec_type()
        errors: dict[str, str] = {}

        if user_input is not None:
            code = str(user_input[CONF_CAMPUS_CODE])
            match = next((c for c in self._campuses if c["code"] == code), None)
            self._selected_campus = match or {"code": code, "name": code}
            return await self.async_step_select_building()

        try:
            self._campuses = await self._flow_client.async_get_campuses()
        except ScuAuthExpiredError:
            self._detach_flow_session()
            return self.async_abort(reason="reauth_required")
        except ScuServiceError:
            errors["base"] = "cannot_connect"
            self._campuses = []

        if not self._campuses:
            return self.async_show_form(
                step_id="select_campus",
                data_schema=vol.Schema({}),
                errors=errors or {"base": "cannot_connect"},
                description_placeholders={"elec_type": _elec_type_label(elec_type)},
            )

        options = [
            SelectOptionDict(value=c["code"], label=c["name"] or c["code"])
            for c in self._campuses
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_CAMPUS_CODE): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="select_campus",
            data_schema=schema,
            errors=errors,
            description_placeholders={"elec_type": _elec_type_label(elec_type)},
        )

    async def async_step_select_building(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select building within the chosen campus."""
        assert self._flow_client is not None
        elec_type = self._current_elec_type()
        errors: dict[str, str] = {}

        if user_input is not None:
            code = str(user_input[CONF_BUILDING_CODE])
            match = next((b for b in self._buildings if b["code"] == code), None)
            self._selected_building = match or {"code": code, "name": code}
            return await self.async_step_select_room()

        try:
            self._buildings = await self._flow_client.async_get_buildings(
                self._selected_campus["code"]
            )
        except ScuAuthExpiredError:
            self._detach_flow_session()
            return self.async_abort(reason="reauth_required")
        except ScuServiceError:
            errors["base"] = "cannot_connect"
            self._buildings = []

        if not self._buildings:
            return self.async_show_form(
                step_id="select_building",
                data_schema=vol.Schema({}),
                errors=errors or {"base": "cannot_connect"},
                description_placeholders={
                    "elec_type": _elec_type_label(elec_type),
                    "campus_name": self._selected_campus.get("name", ""),
                },
            )

        options = [
            SelectOptionDict(value=b["code"], label=b["name"] or b["code"])
            for b in self._buildings
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_BUILDING_CODE): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="select_building",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "elec_type": _elec_type_label(elec_type),
                "campus_name": self._selected_campus.get("name", ""),
            },
        )

    async def async_step_select_room(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select unit (if applicable) and enter room number."""
        assert self._flow_client is not None
        elec_type = self._current_elec_type()
        errors: dict[str, str] = {}

        if user_input is None:
            try:
                self._units = await self._flow_client.async_get_units(
                    self._selected_campus["code"],
                    self._selected_building["code"],
                )
            except ScuAuthExpiredError:
                self._detach_flow_session()
                return self.async_abort(reason="reauth_required")
            except ScuServiceError:
                self._units = []
                errors["base"] = "cannot_connect"
        else:
            unit_code = str(user_input.get(CONF_UNIT_CODE) or "")
            if not unit_code and len(self._units) == 1:
                unit_code = self._units[0]["code"]
            room_no = str(user_input.get(CONF_ROOM_NO) or "").strip()
            if not room_no:
                errors[CONF_ROOM_NO] = "room_required"
            else:
                try:
                    verified = await self._flow_client.async_verify_room(
                        elec_type,
                        self._selected_campus["code"],
                        self._selected_building["code"],
                        unit_code,
                        room_no,
                    )
                    if not verified:
                        errors["base"] = "room_bind_failed"
                    else:
                        info = await self._flow_client.async_query_room_info(elec_type)
                        self._bindings[elec_type] = {
                            "school_code": self._selected_campus["code"],
                            "reg_code": self._selected_building["code"],
                            "unit_code": unit_code,
                            "room_no": room_no,
                            "room_full": str(info.get("room_full") or room_no),
                        }
                        self._bind_queue.pop(0)
                        return await self._advance_after_room_bound()
                except ScuAuthExpiredError:
                    self._detach_flow_session()
                    return self.async_abort(reason="reauth_required")
                except ScuServiceError as err:
                    _LOGGER.warning("Room verification/query failed: %s", err)
                    errors["base"] = "room_bind_failed"

        schema_fields: dict[Any, Any] = {}
        unit_hint = "无单元划分"
        if len(self._units) > 1:
            unit_options = [
                SelectOptionDict(value=u["code"], label=u["name"] or u["code"])
                for u in self._units
            ]
            schema_fields[vol.Required(CONF_UNIT_CODE)] = SelectSelector(
                SelectSelectorConfig(
                    options=unit_options,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
            unit_hint = "请选择单元"
        elif len(self._units) == 1:
            unit_hint = self._units[0].get("name") or self._units[0]["code"]

        schema_fields[vol.Required(CONF_ROOM_NO)] = TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT)
        )

        return self.async_show_form(
            step_id="select_room",
            data_schema=vol.Schema(schema_fields),
            errors=errors,
            description_placeholders={
                "elec_type": _elec_type_label(elec_type),
                "campus_name": self._selected_campus.get("name", ""),
                "building_name": self._selected_building.get("name", ""),
                "unit_hint": unit_hint,
            },
        )

    async def _advance_after_room_bound(self) -> ConfigFlowResult:
        if not self._bind_queue:
            return await self._async_finish_room_binding()
        if (
            self._bind_queue == [ELEC_TYPE_AC]
            and ELEC_TYPE_LIGHTING in self._bindings
        ):
            return await self.async_step_ac_same_room()
        return await self.async_step_select_campus()

    async def async_step_ac_same_room(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer reusing the just-bound lighting room for AC electricity."""
        assert self._flow_client is not None
        lighting_binding = self._bindings[ELEC_TYPE_LIGHTING]
        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input.get(CONF_USE_SAME_ROOM, True):
                return await self.async_step_select_campus()
            try:
                verified = await self._flow_client.async_verify_room(
                    ELEC_TYPE_AC,
                    lighting_binding["school_code"],
                    lighting_binding["reg_code"],
                    lighting_binding["unit_code"],
                    lighting_binding["room_no"],
                )
                if not verified:
                    errors["base"] = "ac_same_room_failed"
                else:
                    info = await self._flow_client.async_query_room_info(ELEC_TYPE_AC)
                    self._bindings[ELEC_TYPE_AC] = {
                        **lighting_binding,
                        "room_full": str(
                            info.get("room_full") or lighting_binding["room_full"]
                        ),
                    }
                    self._bind_queue.pop(0)
                    return await self._async_finish_room_binding()
            except ScuAuthExpiredError:
                self._detach_flow_session()
                return self.async_abort(reason="reauth_required")
            except ScuServiceError:
                errors["base"] = "ac_same_room_failed"

        return self.async_show_form(
            step_id="ac_same_room",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USE_SAME_ROOM, default=True): BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders={
                "room_full": lighting_binding.get("room_full", ""),
            },
        )


class ScuBalanceConfigFlow(_RoomBindingFlowMixin, ConfigFlow, domain=DOMAIN):
    """Handle config flow for SCU Balance."""

    VERSION = 1

    def __init__(self) -> None:
        self._init_binding_state()
        self._captcha_code: str = ""
        self._captcha_image: str = ""
        self._pending_data: dict[str, Any] = {}
        self._pending_options: dict[str, Any] = {}
        self._probed_summary: list[str] = []
        self._reauth_entry: ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> ScuBalanceOptionsFlow:
        """Return the options flow handler."""
        return ScuBalanceOptionsFlow()

    def _ensure_client(self) -> ScuApiClient:
        if self._flow_client is None:
            session = async_create_clientsession(
                self.hass,
                auto_cleanup=False,
                cookie_jar=aiohttp.CookieJar(),
            )
            self._flow_client = ScuApiClient(session)
        return self._flow_client

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle initial login and feature selection step."""
        client = self._ensure_client()
        errors: dict[str, str] = {}

        if user_input is not None:
            student_id = str(user_input[CONF_STUDENT_ID]).strip()
            password = str(user_input[CONF_PASSWORD])
            captcha_text = str(user_input[CONF_CAPTCHA_TEXT]).strip()
            alias = str(user_input.get(CONF_ALIAS) or "").strip()
            enable_card = bool(user_input.get(CONF_ENABLE_CARD, True))
            enable_lighting = bool(user_input.get(CONF_ENABLE_LIGHTING, True))
            enable_ac = bool(user_input.get(CONF_ENABLE_AC, True))
            elec_display_mode = str(
                user_input.get(CONF_ELEC_DISPLAY_MODE, DEFAULT_ELEC_DISPLAY_MODE)
            )
            update_interval = int(
                user_input.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
            )

            await self.async_set_unique_id(student_id)
            self._abort_if_unique_id_configured()

            try:
                token = await client.async_login(
                    student_id, password, self._captcha_code, captcha_text
                )
                profile = await client.async_bootstrap_sessions()
            except ScuInvalidCaptchaError:
                errors[CONF_CAPTCHA_TEXT] = "invalid_captcha"
            except ScuInvalidCredentialsError:
                errors["base"] = "invalid_auth"
            except ScuServiceError:
                errors["base"] = "cannot_connect"
            else:
                await async_save_cookies(
                    self.hass, student_id, client.export_cookies()
                )
                realname = profile.get("realname") or ""
                self._pending_data = {
                    CONF_STUDENT_ID: student_id,
                    CONF_PASSWORD: password,
                    CONF_ACCESS_TOKEN: token,
                    CONF_REALNAME: realname,
                }
                self._pending_options = {
                    CONF_ALIAS: alias,
                    CONF_ENABLE_CARD: enable_card,
                    CONF_ENABLE_LIGHTING: enable_lighting,
                    CONF_ENABLE_AC: enable_ac,
                    CONF_ELEC_DISPLAY_MODE: elec_display_mode,
                    CONF_UPDATE_INTERVAL: update_interval,
                }
                return await self._probe_rooms_and_proceed()

        try:
            self._captcha_code, self._captcha_image = await client.async_fetch_captcha()
        except ScuServiceError:
            self._captcha_code = ""
            self._captcha_image = ""
            if "base" not in errors:
                errors["base"] = "cannot_connect"

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_STUDENT_ID, default=defaults.get(CONF_STUDENT_ID, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Required(
                    CONF_PASSWORD, default=defaults.get(CONF_PASSWORD, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Required(CONF_CAPTCHA_TEXT): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT)
                ),
                vol.Optional(
                    CONF_ALIAS, default=defaults.get(CONF_ALIAS, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Required(
                    CONF_ENABLE_CARD,
                    default=defaults.get(CONF_ENABLE_CARD, True),
                ): BooleanSelector(),
                vol.Required(
                    CONF_ENABLE_LIGHTING,
                    default=defaults.get(CONF_ENABLE_LIGHTING, True),
                ): BooleanSelector(),
                vol.Required(
                    CONF_ENABLE_AC,
                    default=defaults.get(CONF_ENABLE_AC, True),
                ): BooleanSelector(),
                vol.Required(
                    CONF_ELEC_DISPLAY_MODE,
                    default=defaults.get(
                        CONF_ELEC_DISPLAY_MODE, DEFAULT_ELEC_DISPLAY_MODE
                    ),
                ): _elec_display_mode_selector(),
                vol.Required(
                    CONF_UPDATE_INTERVAL,
                    default=defaults.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_UPDATE_INTERVAL,
                        max=MAX_UPDATE_INTERVAL,
                        step=15,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="min",
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders={"captcha_image": self._captcha_image},
        )

    async def _probe_rooms_and_proceed(self) -> ConfigFlowResult:
        assert self._flow_client is not None
        enabled_types: list[int] = []
        if self._pending_options.get(CONF_ENABLE_LIGHTING, True):
            enabled_types.append(ELEC_TYPE_LIGHTING)
        if self._pending_options.get(CONF_ENABLE_AC, True):
            enabled_types.append(ELEC_TYPE_AC)

        if not enabled_types:
            return await self._async_finish_room_binding()

        self._probed_summary = []
        unbound: list[int] = []
        for elec_type in enabled_types:
            try:
                info = await self._flow_client.async_query_room_info(elec_type)
            except ScuServiceError:
                unbound.append(elec_type)
            else:
                room_full = info.get("room_full") or info.get("room_no") or "已绑定房间"
                if info.get("balance_cny") is not None:
                    self._probed_summary.append(
                        f"- **{_elec_type_label(elec_type)}**：{room_full}"
                        f"（剩余 {info.get('kwh_remaining')} 度 × 电价 {info.get('price')} 元/度"
                        f" ≈ {info.get('balance_cny')} 元）"
                    )
                else:
                    self._probed_summary.append(
                        f"- **{_elec_type_label(elec_type)}**：{room_full}"
                        f"（剩余电量 {info.get('kwh_remaining')} kWh）"
                    )

        if not unbound:
            return await self.async_step_confirm_rooms()

        self._bind_queue = unbound
        return await self.async_step_select_campus()

    async def async_step_confirm_rooms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm existing server-side bound rooms or choose to rebind."""
        if user_input is not None:
            if not user_input.get(CONF_REBIND_ROOMS, False):
                return await self._async_finish_room_binding()
            queue: list[int] = []
            if self._pending_options.get(CONF_ENABLE_LIGHTING, True):
                queue.append(ELEC_TYPE_LIGHTING)
            if self._pending_options.get(CONF_ENABLE_AC, True):
                queue.append(ELEC_TYPE_AC)
            self._bind_queue = queue
            return await self.async_step_select_campus()

        return self.async_show_form(
            step_id="confirm_rooms",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_REBIND_ROOMS, default=False): BooleanSelector(),
                }
            ),
            description_placeholders={
                "rooms_summary": "\n".join(self._probed_summary),
            },
        )

    async def _async_finish_room_binding(self) -> ConfigFlowResult:
        student_id = self._pending_data[CONF_STUDENT_ID]
        if self._flow_client is not None:
            await async_save_cookies(
                self.hass, student_id, self._flow_client.export_cookies()
            )
        self._detach_flow_session()

        data = dict(self._pending_data)
        if ELEC_TYPE_LIGHTING in self._bindings:
            data[CONF_LIGHTING_BINDING] = self._bindings[ELEC_TYPE_LIGHTING]
        if ELEC_TYPE_AC in self._bindings:
            data[CONF_AC_BINDING] = self._bindings[ELEC_TYPE_AC]

        title = _format_account_title(
            student_id,
            self._pending_options.get(CONF_ALIAS, ""),
            data.get(CONF_REALNAME, ""),
        )
        return self.async_create_entry(
            title=title,
            data=data,
            options=self._pending_options,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when long-lived session and token expire."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask user for captcha (and optional updated password) to reauthenticate."""
        assert self._reauth_entry is not None
        client = self._ensure_client()
        errors: dict[str, str] = {}
        student_id = str(self._reauth_entry.data.get(CONF_STUDENT_ID) or "")

        if user_input is not None:
            password = str(user_input.get(CONF_PASSWORD) or "") or str(
                self._reauth_entry.data.get(CONF_PASSWORD) or ""
            )
            captcha_text = str(user_input[CONF_CAPTCHA_TEXT]).strip()
            try:
                token = await client.async_login(
                    student_id, password, self._captcha_code, captcha_text
                )
                profile = await client.async_bootstrap_sessions()
            except ScuInvalidCaptchaError:
                errors[CONF_CAPTCHA_TEXT] = "invalid_captcha"
            except ScuInvalidCredentialsError:
                errors["base"] = "invalid_auth"
            except ScuServiceError:
                errors["base"] = "cannot_connect"
            else:
                await async_save_cookies(
                    self.hass, student_id, client.export_cookies()
                )
                self._detach_flow_session()
                updates: dict[str, Any] = {
                    CONF_ACCESS_TOKEN: token,
                    CONF_PASSWORD: password,
                }
                if profile.get("realname"):
                    updates[CONF_REALNAME] = profile["realname"]
                return self.async_update_reload_and_abort(
                    self._reauth_entry,
                    data_updates=updates,
                )

        try:
            self._captcha_code, self._captcha_image = await client.async_fetch_captcha()
        except ScuServiceError:
            self._captcha_code = ""
            self._captcha_image = ""
            if "base" not in errors:
                errors["base"] = "cannot_connect"

        schema = vol.Schema(
            {
                vol.Required(CONF_CAPTCHA_TEXT): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT)
                ),
                vol.Optional(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "student_id": student_id,
                "captcha_image": self._captcha_image,
            },
        )


class ScuBalanceOptionsFlow(_RoomBindingFlowMixin, OptionsFlow):
    """Handle options flow for SCU Balance."""

    def __init__(self) -> None:
        self._init_binding_state()
        self._pending_options: dict[str, Any] = {}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage account options and optional room rebinding."""
        cfg = {**self.config_entry.data, **self.config_entry.options}

        if user_input is not None:
            enable_card = bool(user_input.get(CONF_ENABLE_CARD, True))
            enable_lighting = bool(user_input.get(CONF_ENABLE_LIGHTING, True))
            enable_ac = bool(user_input.get(CONF_ENABLE_AC, True))
            elec_display_mode = str(
                user_input.get(CONF_ELEC_DISPLAY_MODE, DEFAULT_ELEC_DISPLAY_MODE)
            )
            alias = str(user_input.get(CONF_ALIAS) or "").strip()
            update_interval = int(
                user_input.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
            )
            rebind = bool(user_input.get(CONF_REBIND_ROOMS, False))

            self._pending_options = {
                CONF_ALIAS: alias,
                CONF_ENABLE_CARD: enable_card,
                CONF_ENABLE_LIGHTING: enable_lighting,
                CONF_ENABLE_AC: enable_ac,
                CONF_ELEC_DISPLAY_MODE: elec_display_mode,
                CONF_UPDATE_INTERVAL: update_interval,
            }

            if not rebind or (not enable_lighting and not enable_ac):
                return self.async_create_entry(title="", data=self._pending_options)

            student_id = str(self.config_entry.data.get(CONF_STUDENT_ID) or "")
            session = async_create_clientsession(
                self.hass,
                auto_cleanup=False,
                cookie_jar=aiohttp.CookieJar(),
            )
            client = ScuApiClient(
                session,
                access_token=self.config_entry.data.get(CONF_ACCESS_TOKEN),
                student_id=student_id,
                realname=self.config_entry.data.get(CONF_REALNAME),
            )
            saved_cookies = await async_load_cookies(self.hass, student_id)
            if saved_cookies:
                client.import_cookies(saved_cookies)
            self._flow_client = client

            queue: list[int] = []
            if enable_lighting:
                queue.append(ELEC_TYPE_LIGHTING)
            if enable_ac:
                queue.append(ELEC_TYPE_AC)
            self._bind_queue = queue
            return await self.async_step_select_campus()

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ALIAS, default=cfg.get(CONF_ALIAS, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Required(
                    CONF_ENABLE_CARD, default=cfg.get(CONF_ENABLE_CARD, True)
                ): BooleanSelector(),
                vol.Required(
                    CONF_ENABLE_LIGHTING,
                    default=cfg.get(CONF_ENABLE_LIGHTING, True),
                ): BooleanSelector(),
                vol.Required(
                    CONF_ENABLE_AC, default=cfg.get(CONF_ENABLE_AC, True)
                ): BooleanSelector(),
                vol.Required(
                    CONF_ELEC_DISPLAY_MODE,
                    default=cfg.get(CONF_ELEC_DISPLAY_MODE, DEFAULT_ELEC_DISPLAY_MODE),
                ): _elec_display_mode_selector(),
                vol.Required(
                    CONF_UPDATE_INTERVAL,
                    default=cfg.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_UPDATE_INTERVAL,
                        max=MAX_UPDATE_INTERVAL,
                        step=15,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="min",
                    )
                ),
                vol.Required(CONF_REBIND_ROOMS, default=False): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def _async_finish_room_binding(self) -> ConfigFlowResult:
        student_id = str(self.config_entry.data.get(CONF_STUDENT_ID) or "")
        if self._flow_client is not None and student_id:
            await async_save_cookies(
                self.hass, student_id, self._flow_client.export_cookies()
            )
        self._detach_flow_session()

        data_updates = dict(self.config_entry.data)
        if ELEC_TYPE_LIGHTING in self._bindings:
            data_updates[CONF_LIGHTING_BINDING] = self._bindings[ELEC_TYPE_LIGHTING]
        if ELEC_TYPE_AC in self._bindings:
            data_updates[CONF_AC_BINDING] = self._bindings[ELEC_TYPE_AC]

        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data=data_updates,
        )
        return self.async_create_entry(title="", data=self._pending_options)
