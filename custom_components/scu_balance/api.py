"""Async SCU SSO and balance query API client."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from http.cookies import Morsel, SimpleCookie
import json
import logging
import re
import time
from typing import Any, Awaitable, Callable, TypeVar
from urllib.parse import urljoin, urlsplit

import aiohttp
from yarl import URL

from .const import (
    DEFAULT_UA,
    ID_BASE,
    ID_CLIENT_ID,
    ID_ENTERPRISE,
    PAY_BASE,
    PAY_SSO_URL,
    WFW_BASE,
)
from .sm2 import sm2_encrypt_base64

_LOGGER = logging.getLogger(__name__)
_TZ_BEIJING = timezone(timedelta(hours=8))
_SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "cookie"}
_PAY_AUTH_PATHS = {
    "/eleFees/index.html",
    "/eleFees/oauth/airWarrant",
    "/eleFees/oauth/lightWarrant",
}

T = TypeVar("T")


class ScuError(Exception):
    """Base error for SCU Balance client."""


class ScuInvalidCaptchaError(ScuError):
    """Raised when login captcha text is incorrect."""


class ScuInvalidCredentialsError(ScuError):
    """Raised when student ID or password is invalid."""


class ScuAuthExpiredError(ScuError):
    """Raised when all session cookies and tokens have expired."""


class ScuServiceError(ScuError):
    """Raised on upstream service/network/parsing failures."""


class _SessionRetryNeeded(Exception):
    """Internal signal to run lossless session recovery and replay once."""


def _now_beijing_iso() -> str:
    return datetime.now(_TZ_BEIJING).isoformat(timespec="seconds")


def _extract_number(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    match = re.search(r"[-+]?\d+(?:\.\d+)?", str(raw))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _looks_like_login_page(body_text: str) -> bool:
    trimmed = body_text.lstrip()
    return trimmed.startswith("<") and "login" in body_text


def _strip_sensitive_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: v
        for k, v in headers.items()
        if k.lower() not in _SENSITIVE_HEADERS
    }


def _make_url(raw_url: str) -> URL:
    try:
        return URL(raw_url, encoded=True)
    except ValueError:
        return URL(raw_url)


class ScuApiClient:
    """Async API client encapsulating SCU IDaaS -> WFW -> PayApp SSO."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        access_token: str | None = None,
        student_id: str | None = None,
        realname: str | None = None,
    ) -> None:
        self.session = session
        self.access_token = access_token
        self.student_id = student_id
        self.realname = realname

        self._auth_lock = asyncio.Lock()
        self._timeout = aiohttp.ClientTimeout(total=25)

    def _clear_cookies(self) -> None:
        jar = getattr(self.session, "cookie_jar", None)
        if jar is not None and hasattr(jar, "clear"):
            jar.clear()

    def export_cookies(self) -> list[dict[str, Any]]:
        """Serialize cookies from the isolated CookieJar for persistence."""
        jar = getattr(self.session, "cookie_jar", None)
        if jar is None:
            return []
        if hasattr(jar, "export_dict"):
            return jar.export_dict()

        host_only_set = getattr(jar, "_host_only_cookies", set())
        exported: list[dict[str, Any]] = []
        for cookie in jar:
            if not isinstance(cookie, Morsel):
                continue
            domain = str(cookie["domain"] or "")
            path = str(cookie["path"] or "/")
            host_only = (domain, cookie.key) in host_only_set
            exported.append(
                {
                    "key": cookie.key,
                    "value": cookie.value,
                    "domain": domain,
                    "path": path,
                    "expires": str(cookie["expires"] or ""),
                    "max_age": str(cookie["max-age"] or ""),
                    "secure": bool(cookie["secure"]),
                    "httponly": bool(cookie["httponly"]),
                    "host_only": host_only,
                }
            )
        return exported

    def import_cookies(self, items: list[dict[str, Any]]) -> None:
        """Restore persisted cookies into the isolated CookieJar."""
        jar = getattr(self.session, "cookie_jar", None)
        if jar is None or not items:
            return
        if hasattr(jar, "import_dict"):
            jar.import_dict(items)
            return

        for item in items:
            key = str(item.get("key") or "")
            domain = str(item.get("domain") or "")
            if not key or not domain:
                continue
            path = str(item.get("path") or "/")
            sc = SimpleCookie()
            sc[key] = str(item.get("value") or "")
            morsel = sc[key]
            if not item.get("host_only", False):
                morsel["domain"] = domain
            morsel["path"] = path
            if item.get("expires"):
                morsel["expires"] = str(item["expires"])
            if item.get("max_age"):
                morsel["max-age"] = str(item["max_age"])
            if item.get("secure"):
                morsel["secure"] = True
            if item.get("httponly"):
                morsel["httponly"] = True
            req_host = domain.lstrip(".")
            req_path = path if path.startswith("/") else f"/{path}"
            jar.update_cookies(sc, URL(f"https://{req_host}{req_path}"))

    def _id_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": ID_BASE,
            "Referer": f"{ID_BASE}/frontend/login",
            "User-Agent": DEFAULT_UA,
        }
        if extra:
            headers.update(extra)
        return headers

    def _pay_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": PAY_BASE,
            "Referer": PAY_BASE,
            "User-Agent": DEFAULT_UA,
        }

    async def _follow_redirects(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        max_hops: int = 12,
    ) -> tuple[int, Any, bytes, str]:
        curr_url = url
        curr_headers = dict(headers or {})
        prev_origin: tuple[str, str] | None = None

        for _ in range(max_hops):
            parsed = urlsplit(curr_url)
            origin = (parsed.scheme.lower(), parsed.netloc.lower())
            if prev_origin is not None and origin != prev_origin:
                curr_headers = _strip_sensitive_headers(curr_headers)

            try:
                async with self.session.get(
                    _make_url(curr_url),
                    headers=curr_headers,
                    allow_redirects=False,
                    timeout=self._timeout,
                ) as resp:
                    body = await resp.read()
                    status = resp.status
                    resp_headers = resp.headers
                    final_url = str(resp.url)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise ScuServiceError(f"认证跳转请求失败: {exc}") from exc

            if status not in (301, 302, 303, 307, 308):
                return status, resp_headers, body, final_url

            loc = resp_headers.get("Location") or resp_headers.get("location")
            if not loc:
                raise ScuServiceError(f"认证重定向缺少 Location (HTTP {status})")

            # SCU IDaaS occasionally emits literal spaces in redirect Location
            loc = loc.replace(" ", "%20")
            curr_url = urljoin(final_url, loc)
            prev_origin = origin

        raise ScuServiceError("认证重定向次数超过上限")

    async def async_fetch_captcha(self) -> tuple[str, str]:
        """Fetch login captcha code and base64 image data URI."""
        ts = int(time.time() * 1000)
        url = (
            f"{ID_BASE}/api/public/bff/v1.2/one_time_login/captcha"
            f"?_enterprise_id={ID_ENTERPRISE}&timestamp={ts}"
        )
        try:
            async with self.session.get(
                url,
                headers=self._id_headers(),
                timeout=self._timeout,
            ) as resp:
                status = resp.status
                raw = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise ScuServiceError(f"获取验证码失败: {exc}") from exc

        if status < 200 or status >= 300:
            raise ScuServiceError(f"获取验证码接口返回 HTTP {status}")

        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ScuServiceError("验证码接口返回非 JSON 数据") from exc

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ScuServiceError("验证码响应格式异常")

        code = str(data.get("code") or "").strip()
        captcha_b64 = str(data.get("captcha") or "").strip()
        if not code or not captcha_b64:
            raise ScuServiceError("验证码字段缺失")

        if not captcha_b64.startswith("data:"):
            captcha_b64 = f"data:image/png;base64,{captcha_b64}"
        return code, captcha_b64

    async def async_fetch_sm2_key(self) -> tuple[str, str]:
        """Fetch SM2 public key and key code (retries up to 3 times)."""
        last_err = "SM2 公钥接口返回异常"
        for attempt in range(3):
            if attempt > 0:
                await asyncio.sleep(0.5)
            try:
                async with self.session.post(
                    f"{ID_BASE}/api/public/bff/v1.2/sm2_key",
                    headers=self._id_headers(),
                    data=b"{}",
                    timeout=self._timeout,
                ) as resp:
                    raw = await resp.read()
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                data = payload.get("data") if isinstance(payload, dict) else None
                if isinstance(data, dict):
                    pub_key = str(data.get("publicKey") or "").strip()
                    sm2_code = str(data.get("code") or "").strip()
                    if pub_key and sm2_code:
                        return pub_key, sm2_code
            except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
                last_err = str(exc)
        raise ScuServiceError(f"获取 SM2 公钥失败: {last_err}")

    async def async_login(
        self,
        username: str,
        password: str,
        captcha_code: str,
        captcha_text: str,
    ) -> str:
        """Perform SM2-encrypted login and return access_token."""
        self._clear_cookies()

        pub_key, sm2_code = await self.async_fetch_sm2_key()
        try:
            encrypted_pw = sm2_encrypt_base64(password, pub_key)
        except ValueError as exc:
            raise ScuServiceError(f"密码 SM2 加密失败: {exc}") from exc

        body = json.dumps(
            {
                "client_id": ID_CLIENT_ID,
                "grant_type": "password",
                "scope": "read",
                "username": username,
                "password": encrypted_pw,
                "_enterprise_id": ID_ENTERPRISE,
                "sm2_code": sm2_code,
                "cap_code": captcha_code,
                "cap_text": captcha_text,
            },
            separators=(",", ":"),
        ).encode("utf-8")

        try:
            async with self.session.post(
                f"{ID_BASE}/api/public/bff/v1.2/rest_token",
                headers=self._id_headers(),
                data=body,
                timeout=self._timeout,
            ) as resp:
                status = resp.status
                raw = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise ScuServiceError(f"登录请求失败: {exc}") from exc

        if status < 200 or status >= 300:
            snippet = raw.decode("utf-8", errors="replace")[:200]
            raise ScuServiceError(f"登录请求异常 (HTTP {status}): {snippet}")

        try:
            result = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ScuServiceError("登录响应解析失败") from exc

        if not result.get("success"):
            msg = str(result.get("message") or result.get("msg") or "登录失败")
            if msg == "invalid_captcha":
                raise ScuInvalidCaptchaError("验证码错误")
            raise ScuInvalidCredentialsError(msg)

        token = str((result.get("data") or {}).get("access_token") or "").strip()
        if not token:
            raise ScuServiceError("登录响应缺少 access_token")

        self.access_token = token
        self.student_id = username
        return token

    async def _bind_id_session_with_token(self) -> None:
        """Bind IDaaS session cookie without clearing existing subsystem cookies."""
        if not self.access_token:
            raise ScuAuthExpiredError("校园微服务登录态已过期，请重新认证")

        headers = self._id_headers({"Authorization": f"Bearer {self.access_token}"})
        try:
            async with self.session.post(
                f"{ID_BASE}/api/bff/v1.2/commons/session/save",
                headers=headers,
                data=b"{}",
                timeout=self._timeout,
            ) as resp:
                status = resp.status
                raw = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise ScuServiceError(f"会话续期请求失败: {exc}") from exc

        if status in (401, 403):
            raise ScuAuthExpiredError("统一身份认证令牌已失效，请重新认证")
        if status < 200 or status >= 300:
            raise ScuServiceError(f"会话续期失败 (HTTP {status})")

        try:
            result = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ScuServiceError("会话续期响应解析失败") from exc

        if str(result.get("error") or "").lower() == "invalid_token":
            raise ScuAuthExpiredError("统一身份认证令牌已过期，请重新认证")
        if not result.get("success"):
            raise ScuServiceError(f"会话续期失败: {result}")

    async def async_bootstrap_sessions(self) -> dict[str, str]:
        """Establish full IDaaS -> WFW -> PayApp cookie chain right after login."""
        async with self._auth_lock:
            await self._bind_id_session_with_token()
            status, _, body, _ = await self._follow_redirects(
                f"{WFW_BASE}/uc/wap/user/get-info",
                headers={"User-Agent": DEFAULT_UA},
            )
            if status in (401, 403):
                raise ScuAuthExpiredError("微服务初始化认证失败")
            if status < 200 or status >= 400:
                raise ScuServiceError(f"微服务初始化失败 (HTTP {status})")

            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                raise ScuServiceError("微服务初始化响应解析失败") from exc

            e_val = data.get("e")
            if e_val != 0 and str(e_val) != "0":
                raise ScuServiceError("微服务会话未能成功建立")

            base = ((data.get("d") or {}).get("base") or {})
            realname = str(base.get("realname") or "").strip()
            role = base.get("role") if isinstance(base.get("role"), dict) else {}
            number = str(role.get("number") or self.student_id or "").strip()
            if number:
                self.student_id = number
            if realname:
                self.realname = realname

            try:
                await self._follow_redirects(
                    PAY_SSO_URL,
                    headers={
                        "Accept": "text/html,application/xhtml+xml,*/*",
                        "User-Agent": DEFAULT_UA,
                    },
                )
            except ScuServiceError as err:
                _LOGGER.debug("Optional PayApp bootstrap skipped: %s", err)

            return {"student_id": number, "realname": realname}

    async def _try_wfw_cookie_sso(self) -> tuple[bool, int]:
        """Attempt lossless WFW renewal using existing CookieJar."""
        status, _, body, _ = await self._follow_redirects(
            f"{WFW_BASE}/uc/wap/user/get-info",
            headers={"User-Agent": DEFAULT_UA},
        )
        if 200 <= status < 300:
            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
                e_val = data.get("e")
                if e_val == 0 or str(e_val) == "0":
                    return True, status
            except json.JSONDecodeError:
                pass
        return False, status

    async def _recover_wfw_session_locked(self) -> None:
        """Recover WFW session without discarding surviving cookies first."""
        ok, _ = await self._try_wfw_cookie_sso()
        if ok:
            return

        if not self.access_token:
            raise ScuAuthExpiredError("校园微服务登录态已过期，请重新认证")

        await self._bind_id_session_with_token()
        ok, status = await self._try_wfw_cookie_sso()
        if ok:
            return
        if status >= 500:
            raise ScuServiceError(f"微服务恢复失败 (HTTP {status})")
        raise ScuAuthExpiredError("校园微服务登录态已过期，请重新认证")

    async def _is_wfw_alive_locked(self) -> bool:
        try:
            async with self.session.get(
                f"{WFW_BASE}/uc/wap/user/get-info",
                headers={"User-Agent": DEFAULT_UA},
                allow_redirects=False,
                timeout=self._timeout,
            ) as resp:
                if resp.status != 200:
                    return False
                raw = await resp.read()
                data = json.loads(raw.decode("utf-8", errors="replace"))
                e_val = data.get("e")
                return e_val == 0 or str(e_val) == "0"
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError):
            return False

    async def _recover_pay_session_locked(self) -> None:
        """Recover PayApp session primarily via WFW OAuth (no Bearer token needed)."""
        if not await self._is_wfw_alive_locked():
            await self._recover_wfw_session_locked()

        sso_headers = {
            "Accept": "text/html,application/xhtml+xml,*/*",
            "User-Agent": DEFAULT_UA,
        }
        status, _, _, final_url = await self._follow_redirects(
            PAY_SSO_URL,
            headers=sso_headers,
        )
        final_host = urlsplit(final_url).netloc.lower()
        if 200 <= status < 400 and final_host == "payapp.scu.edu.cn":
            return

        # Fallback: WFW cookie may have expired between checks; refresh WFW once
        await self._recover_wfw_session_locked()
        status, _, _, final_url = await self._follow_redirects(
            PAY_SSO_URL,
            headers=sso_headers,
        )
        final_host = urlsplit(final_url).netloc.lower()
        if 200 <= status < 400 and final_host == "payapp.scu.edu.cn":
            return

        # Final fallback with access_token if available
        if self.access_token:
            status, _, _, final_url = await self._follow_redirects(
                PAY_SSO_URL,
                headers={
                    **sso_headers,
                    "Authorization": f"Bearer {self.access_token}",
                },
            )
            final_host = urlsplit(final_url).netloc.lower()
            if 200 <= status < 400 and final_host == "payapp.scu.edu.cn":
                return

        if status in (401, 403) or final_host == "id.scu.edu.cn":
            raise ScuAuthExpiredError("缴费平台与统一认证登录态已失效，请重新认证")
        raise ScuServiceError(f"缴费平台 SSO 中继失败 (HTTP {status})")

    async def _request_with_retry(
        self,
        recover_fn: Callable[[], Awaitable[None]],
        fn: Callable[[], Awaitable[T]],
    ) -> T:
        async with self._auth_lock:
            try:
                return await fn()
            except _SessionRetryNeeded:
                _LOGGER.debug(
                    "SCU session expired; running lossless recovery and replaying once"
                )
                await recover_fn()
                try:
                    return await fn()
                except _SessionRetryNeeded as exc:
                    raise ScuServiceError(str(exc)) from exc

    async def _wfw_get(
        self, path: str, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        async def _do() -> dict[str, Any]:
            try:
                async with self.session.get(
                    f"{WFW_BASE}{path}",
                    headers=headers,
                    allow_redirects=False,
                    timeout=self._timeout,
                ) as resp:
                    status = resp.status
                    raw = await resp.read()
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise ScuServiceError(f"微服务请求失败 ({path}): {exc}") from exc

            return self._decode_wfw_response(status, raw, path)

        return await self._request_with_retry(self._recover_wfw_session_locked, _do)

    async def _wfw_post_form(
        self, path: str, form: dict[str, str]
    ) -> dict[str, Any]:
        async def _do() -> dict[str, Any]:
            try:
                async with self.session.post(
                    f"{WFW_BASE}{path}",
                    headers={
                        "User-Agent": DEFAULT_UA,
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    data=form,
                    allow_redirects=False,
                    timeout=self._timeout,
                ) as resp:
                    status = resp.status
                    raw = await resp.read()
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise ScuServiceError(f"微服务请求失败 ({path}): {exc}") from exc

            return self._decode_wfw_response(status, raw, path)

        return await self._request_with_retry(self._recover_wfw_session_locked, _do)

    def _decode_wfw_response(
        self, status: int, raw: bytes, path: str
    ) -> dict[str, Any]:
        text = raw.decode("utf-8", errors="replace")
        if status in (301, 302, 401, 403) or not text.strip():
            raise _SessionRetryNeeded("微服务会话已过期")
        if _looks_like_login_page(text):
            raise _SessionRetryNeeded("微服务返回登录页面")

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ScuServiceError(f"微服务响应解析失败 ({path})") from exc

        if not isinstance(data, dict):
            raise ScuServiceError(f"微服务响应结构异常 ({path})")

        e_val = data.get("e")
        if e_val == 10013 or str(e_val) == "10013":
            raise _SessionRetryNeeded("微服务会话失效 (e=10013)")
        if e_val != 0 and str(e_val) != "0":
            msg = str(data.get("m") or f"微服务业务请求失败 ({path})")
            raise ScuServiceError(msg)

        return data

    async def _pay_post(
        self, path: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        async def _do() -> dict[str, Any]:
            try:
                async with self.session.post(
                    f"{PAY_BASE}{path}",
                    headers=self._pay_headers(),
                    data=body_bytes,
                    allow_redirects=False,
                    timeout=self._timeout,
                ) as resp:
                    status = resp.status
                    resp_headers = resp.headers
                    raw = await resp.read()
                    req_url = str(resp.url)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise ScuServiceError(f"缴费平台请求失败 ({path}): {exc}") from exc

            self._check_pay_expiry(status, resp_headers, raw, req_url)

            try:
                out = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                raise ScuServiceError(f"缴费平台响应解析失败 ({path})") from exc

            if not isinstance(out, dict):
                raise ScuServiceError(f"缴费平台响应结构异常 ({path})")

            if out.get("respCode") != "00":
                desc = str(out.get("respDesc") or "缴费平台请求失败")
                raise ScuServiceError(desc)

            return out

        return await self._request_with_retry(self._recover_pay_session_locked, _do)

    def _check_pay_expiry(
        self, status: int, headers: Any, raw: bytes, req_url: str
    ) -> None:
        if 300 <= status < 400:
            loc = headers.get("Location") or headers.get("location")
            if loc:
                target = urlsplit(urljoin(req_url, loc))
                if target.netloc.lower() == "payapp.scu.edu.cn" and target.path in _PAY_AUTH_PATHS:
                    raise _SessionRetryNeeded("缴费平台登录状态已失效")
                if target.netloc.lower() in ("id.scu.edu.cn", "wfw.scu.edu.cn"):
                    raise _SessionRetryNeeded("缴费平台跳转认证页")

        text = raw.decode("utf-8", errors="replace")
        lower = text.lower()
        ctype = str(headers.get("Content-Type") or headers.get("content-type") or "").lower()
        looks_html = "text/html" in ctype or "<html" in lower or "<!doctype html" in lower
        has_warrant = (
            "/elefees/oauth/airwarrant" in lower
            or "/elefees/oauth/lightwarrant" in lower
        )
        if looks_html and "登录超时" in text and has_warrant:
            raise _SessionRetryNeeded("缴费平台登录超时")

    async def async_fetch_user_profile(self) -> dict[str, str]:
        """Fetch student ID and realname from WFW."""
        resp = await self._wfw_get("/uc/wap/user/get-info", {"User-Agent": DEFAULT_UA})
        base = ((resp.get("d") or {}).get("base") or {})
        realname = str(base.get("realname") or "").strip()
        role = base.get("role") if isinstance(base.get("role"), dict) else {}
        number = str(role.get("number") or self.student_id or "").strip()
        if number:
            self.student_id = number
        if realname:
            self.realname = realname
        return {"student_id": number, "realname": realname}

    async def _ensure_profile(self) -> tuple[str, str]:
        if self.student_id and self.realname is not None:
            return self.student_id, self.realname
        profile = await self.async_fetch_user_profile()
        stu_id = profile.get("student_id") or self.student_id or ""
        name = profile.get("realname") or self.realname or ""
        if not stu_id:
            raise ScuServiceError("无法获取学号信息")
        return stu_id, name

    async def async_fetch_card_balance(self) -> dict[str, Any]:
        """Query campus card balance via labels with transactions fallback."""
        labels_resp = await self._wfw_get(
            "/mashupapp/wap/real/user",
            headers={
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": WFW_BASE,
                "User-Agent": DEFAULT_UA,
            },
        )
        labels = (labels_resp.get("d") or {}).get("labels")

        balance: float | None = None
        net_balance: float | None = None
        book_borrow_count: int | None = None
        source = ""

        if isinstance(labels, list):
            for item in labels:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                val = item.get("value")
                if "校园卡" in name or "一卡通" in name:
                    num = _extract_number(val)
                    if num is not None:
                        balance = round(num, 2)
                        source = "labels"
                elif "网费" in name:
                    num = _extract_number(val)
                    if num is not None:
                        net_balance = round(num, 2)
                elif "图书" in name or "借阅" in name:
                    num = _extract_number(val)
                    if num is not None:
                        book_borrow_count = int(round(num))

        if balance is None:
            tx_resp = await self._wfw_post_form(
                "/cardhis/wap/default/get-index",
                {"sdate": "", "edate": ""},
            )
            tx_list = (tx_resp.get("d") or {}).get("list")
            if isinstance(tx_list, dict):
                latest_jdate = -1.0
                latest_syje: float | None = None
                for rows in tx_list.values():
                    if not isinstance(rows, list):
                        continue
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        jdate = _extract_number(row.get("jdate")) or 0.0
                        syje = _extract_number(row.get("syje"))
                        if syje is not None and jdate >= latest_jdate:
                            latest_jdate = jdate
                            latest_syje = syje
                if latest_syje is not None:
                    balance = round(latest_syje, 2)
                    source = "transactions"

        if balance is None:
            raise ScuServiceError("未在用户标签或近期流水中获取到校园卡余额")

        return {
            "balance": balance,
            "net_balance": net_balance,
            "book_borrow_count": book_borrow_count,
            "source": source,
            "updated_at": _now_beijing_iso(),
        }

    async def async_get_campuses(self) -> list[dict[str, str]]:
        """List campuses from PayApp."""
        resp = await self._pay_post("/electric/getCampus", {})
        datas = (resp.get("data") or {}).get("datas") or []
        return [
            {"name": str(x.get("name") or ""), "code": str(x.get("code") or "")}
            for x in datas
            if isinstance(x, dict) and x.get("code") is not None
        ]

    async def async_get_buildings(self, school_code: str) -> list[dict[str, str]]:
        """List buildings for a campus."""
        resp = await self._pay_post(
            "/electric/getArchitecture", {"schoolCode": school_code}
        )
        datas = (resp.get("data") or {}).get("datas") or []
        return [
            {"name": str(x.get("name") or ""), "code": str(x.get("code") or "")}
            for x in datas
            if isinstance(x, dict) and x.get("code") is not None
        ]

    async def async_get_units(
        self, school_code: str, reg_code: str
    ) -> list[dict[str, str]]:
        """List units for a building."""
        resp = await self._pay_post(
            "/electric/getUnit",
            {"schoolCode": school_code, "regCode": reg_code},
        )
        datas = (resp.get("data") or {}).get("datas") or []
        return [
            {"name": str(x.get("name") or ""), "code": str(x.get("code") or "")}
            for x in datas
            if isinstance(x, dict) and x.get("code") is not None
        ]

    async def async_verify_room(
        self,
        elec_type: int,
        school_code: str,
        reg_code: str,
        unit_code: str,
        room_no: str,
    ) -> bool:
        """Bind/verify dormitory room for lighting (1) or AC (2)."""
        cus_no, cus_name = await self._ensure_profile()
        resp = await self._pay_post(
            "/electric/verificationRoom",
            {
                "cusNo": cus_no,
                "type": elec_type,
                "cusName": cus_name,
                "schoolCode": school_code,
                "regCode": reg_code,
                "unitCode": unit_code,
                "roomNo": room_no,
            },
        )
        return (resp.get("data") or {}).get("status") is True

    async def async_query_room_info(self, elec_type: int) -> dict[str, Any]:
        """Query electricity room balance for lighting (1) or AC (2)."""
        cus_no, cus_name = await self._ensure_profile()
        resp = await self._pay_post(
            "/electric/queryRoomInfo",
            {"cusNo": cus_no, "type": elec_type, "cusName": cus_name},
        )
        info = resp.get("data")
        if not isinstance(info, dict):
            raise ScuServiceError("电费查询返回数据为空")

        kwh_val = _extract_number(info.get("balance"))
        if kwh_val is None:
            raise ScuServiceError(f"剩余电量格式异常: {info.get('balance')!r}")
        kwh_remaining = round(kwh_val, 2)

        price: float | None = None
        balance_cny: float | None = None
        price_val = _extract_number(info.get("price"))
        if price_val is not None and price_val > 0:
            price = round(price_val, 4)
            balance_cny = round(kwh_val * price_val, 2)

        school_name = str(info.get("schoolName") or "").strip()
        reg_name = str(info.get("regName") or "").strip()
        unit_name = str(info.get("unitName") or "").strip()
        room_no = str(info.get("roomNo") or "").strip()
        room_full = " ".join(
            part for part in (school_name, reg_name, unit_name, room_no) if part
        )

        return {
            "balance": balance_cny,
            "balance_cny": balance_cny,
            "kwh_remaining": kwh_remaining,
            "price": price,
            "school_name": school_name,
            "reg_name": reg_name,
            "unit_name": unit_name,
            "room_no": room_no,
            "room_full": room_full,
            "updated_at": _now_beijing_iso(),
        }
