from __future__ import annotations

# The QR login protocol follows fysh1010/mcp-server-fanqie (MIT):
# https://github.com/fysh1010/mcp-server-fanqie/blob/main/server/accounts.mjs

import asyncio
import html
import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from sqlalchemy.orm import Session

from ..app_settings import get_setting, set_setting
from ..config import Settings
from ..errors import ServiceError
from ..models import AppSetting
from ..security import SecretBox
from .fanqie import FanqieAccountService, normalize_cookie, normalize_csrf_token

logger = logging.getLogger("autotomato.fanqie_login")

_ORIGIN = "https://fanqienovel.com"
_LOGIN_PAGE = _ORIGIN + "/main/writer/login"
_QR_PATH = "/passport/web/get_qrcode/"
_CHECK_PATH = "/passport/web/check_qrconnect/"
_PROGRESS_PATH = "/api/reader/book/progress"
_CSRF_PATH = "/main/writer/"
_PENDING_KEY = "fanqie_login_pending_encrypted"
_PASSPORT = {
    "passport_jssdk_version": "3.0.16",
    "passport_jssdk_type": "normal",
    "aid": "2503",
    "language": "zh",
    "account_sdk_source": "web",
}
_QR_TIMEOUT_SECONDS = 300.0
_DEFAULT_POLL_SECONDS = 3.0
_DEFAULT_REQUEST_GAP = 0.5
_MAX_RESPONSE_BYTES = 4_000_000
_CSRF_VERSION = "1.2.22"
_FALLBACK_INSTRUCTION = "请使用本人手机扫码，并在手机上确认登录。"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_PENDING_FIELDS = {"login_id", "token", "cookies", "expires_at", "last_poll", "last_status"}
_UNSAFE_COOKIE_NAMES = {"__proto__", "constructor", "prototype"}
_BAD_COOKIE_VALUE = re.compile(r"[;\r\n]")
_COOKIE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_QR_DATA = re.compile(r"^[A-Za-z0-9+/=]+$")


def _iso_from_epoch(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_instruction(raw: Any) -> str:
    text = str(raw or "")
    text = re.sub(r"\[[^\]]*\]", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text[:160] or _FALLBACK_INSTRUCTION


def _apply_set_cookies(jar: dict[str, str], response: httpx.Response) -> None:
    """Apply only first-party Fanqie cookies from Set-Cookie response headers."""

    headers = response.headers
    values = headers.get_list("set-cookie") if hasattr(headers, "get_list") else [headers.get("set-cookie", "")]
    for line in values:
        if not line:
            continue
        parts = [part.strip() for part in line.split(";")]
        first = parts[0] if parts else ""
        separator = first.find("=")
        if separator < 1:
            continue
        name = first[:separator].strip()
        value = first[separator + 1 :].strip()
        if not _COOKIE_NAME.fullmatch(name) or name in _UNSAFE_COOKIE_NAMES:
            continue
        if _BAD_COOKIE_VALUE.search(value):
            continue
        domains = [
            part.split("=", 1)[1].strip().lstrip(".").lower()
            for part in parts[1:]
            if part.lower().startswith("domain=") and "=" in part
        ]
        if domains and any(domain != "fanqienovel.com" for domain in domains):
            continue
        expired = any(re.fullmatch(r"max-age\s*=\s*0", part, re.IGNORECASE) for part in parts[1:])
        if expired or not value:
            jar.pop(name, None)
        else:
            jar[name] = value


def _cookie_header(jar: dict[str, str]) -> str:
    return "; ".join(f"{name}={value}" for name, value in jar.items())


def _safe_official_url(url: str, base_url: str) -> str:
    target = urljoin(base_url, url)
    parts = urlsplit(target)
    try:
        port = parts.port
    except ValueError as exc:
        raise ServiceError(
            "FANQIE_REDIRECT_DENIED",
            "番茄登录跳转地址不安全，已停止登录，请重新生成二维码。",
        ) from exc
    if (
        parts.scheme != "https"
        or parts.hostname != "fanqienovel.com"
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
    ):
        raise ServiceError(
            "FANQIE_REDIRECT_DENIED",
            "番茄登录跳转到了非官方地址，已停止登录，请重新生成二维码。",
        )
    return target


class FanqieLoginService:
    """Runs the official Fanqie QR login and stores only encrypted credentials."""

    def __init__(
        self,
        settings: Settings,
        account: FanqieAccountService,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
        now: Callable[[], float] = time.time,
        min_request_gap: float = _DEFAULT_REQUEST_GAP,
        poll_interval: float = _DEFAULT_POLL_SECONDS,
    ) -> None:
        if transport is not None and http_client is not None:
            raise ValueError("transport 与 http_client 只能二选一")
        self.settings = settings
        self.account = account
        self._transport = transport
        self._http_client = http_client
        self._now = now
        self._min_request_gap = max(0.0, float(min_request_gap))
        self._poll_interval = max(0.0, float(poll_interval))
        self._last_request_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def _box(self) -> SecretBox:
        return SecretBox(self.settings.master_key_path)

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._http_client is not None:
            yield self._http_client
            return
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=10.0),
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            yield client

    def _base_headers(self) -> dict[str, str]:
        return {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": _LOGIN_PAGE,
        }

    def _headers(self, jar: dict[str, str]) -> dict[str, str]:
        headers = self._base_headers()
        if jar:
            headers["Cookie"] = _cookie_header(jar)
        if jar.get("passport_csrf_token"):
            headers["x-tt-passport-csrf-token"] = jar["passport_csrf_token"]
        return headers

    async def _pace(self) -> None:
        if self._min_request_gap > 0:
            delay = self._min_request_gap - (time.monotonic() - self._last_request_at)
            if delay > 0:
                await asyncio.sleep(delay)
        self._last_request_at = time.monotonic()

    async def _send(
        self,
        method: str,
        url: str,
        jar: dict[str, str],
        *,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        await self._pace()
        try:
            async with self._client() as client:
                response = await client.request(
                    method,
                    url,
                    headers=headers if headers is not None else self._headers(jar),
                )
        except httpx.TimeoutException as exc:
            raise ServiceError(
                "FANQIE_LOGIN_TIMEOUT",
                "连接番茄登录服务超时，请稍后重试。",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ServiceError(
                "FANQIE_LOGIN_UPSTREAM",
                "无法连接番茄登录服务，请稍后重试。",
                retryable=True,
            ) from exc
        if len(response.content) > _MAX_RESPONSE_BYTES:
            raise ServiceError(
                "FANQIE_LOGIN_FORMAT",
                "番茄登录服务返回的数据异常，已停止处理。",
            )
        if response.status_code == 429:
            raise ServiceError(
                "FANQIE_RATE_LIMITED",
                "番茄登录服务提示操作过于频繁，请稍后重试。",
                retryable=True,
            )
        if response.status_code in (401, 403) or response.status_code >= 400:
            raise ServiceError(
                "FANQIE_LOGIN_UPSTREAM",
                f"番茄登录服务暂时不可用（HTTP {response.status_code}），请稍后重试。",
                retryable=True,
            )
        _apply_set_cookies(jar, response)
        return response

    async def _get(self, path: str, jar: dict[str, str]) -> httpx.Response:
        url = path if path.startswith("https://") else _ORIGIN + path
        return await self._send("GET", url, jar)

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except (ValueError, json.JSONDecodeError):
            return None

    @staticmethod
    def _redirect_from(response: httpx.Response) -> str | None:
        location = response.headers.get("location")
        if location:
            return location
        payload = FanqieLoginService._json(response)
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, dict) and isinstance(data.get("redirect_url"), str):
                return data["redirect_url"] or None
        return None

    async def _json_get(self, url: str, jar: dict[str, str]) -> dict[str, Any]:
        response = await self._get(url, jar)
        payload = self._json(response)
        if not isinstance(payload, dict):
            raise ServiceError(
                "FANQIE_LOGIN_FORMAT",
                "番茄登录服务返回了无法识别的数据，请稍后重试。",
            )
        return payload

    async def fetch_csrf_token(self, cookies: dict[str, str]) -> str:
        """Ask the official web security SDK endpoint for the write-side CSRF token."""

        headers = self._headers(cookies)
        headers["x-secsdk-csrf-request"] = "1"
        headers["x-secsdk-csrf-version"] = _CSRF_VERSION
        response = await self._send("HEAD", _ORIGIN + _CSRF_PATH, cookies, headers=headers)
        raw = response.headers.get("x-ware-csrf-token", "")
        parts = [part.strip() for part in raw.split(",")]
        if response.status_code != 200 or len(parts) < 2 or parts[0] != "0" or not parts[1]:
            raise ServiceError(
                "FANQIE_CSRF_FAILED",
                "扫码已通过，但未能取得发布所需的写令牌。请稍后重试或重新生成二维码。",
                retryable=True,
            )
        try:
            return normalize_csrf_token(parts[1])
        except ServiceError as exc:
            raise ServiceError(
                "FANQIE_CSRF_FAILED",
                "番茄返回的写令牌格式不正确。请重新生成二维码。",
            ) from exc

    def _load_pending(self, db: Session) -> dict[str, Any] | None:
        encrypted = get_setting(db, _PENDING_KEY)
        if not encrypted:
            return None
        try:
            raw = self._box.decrypt(encrypted)
            pending = json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001 - 损坏的 pending 不应阻塞重新登录
            logger.warning("番茄扫码登录的临时会话无法读取，已忽略。")
            self._clear_pending(db)
            return None
        if not isinstance(pending, dict) or not _PENDING_FIELDS.issubset(pending):
            return None
        cookies = pending.get("cookies")
        if not isinstance(cookies, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in cookies.items()
        ):
            return None
        return pending

    def _save_pending(self, db: Session, pending: dict[str, Any], *, commit: bool = True) -> None:
        raw = json.dumps(pending, ensure_ascii=False, separators=(",", ":"))
        set_setting(db, _PENDING_KEY, self._box.encrypt(raw) or "")
        if commit:
            db.commit()

    def _clear_pending(self, db: Session, *, commit: bool = True) -> None:
        row = db.get(AppSetting, _PENDING_KEY)
        if row is not None:
            db.delete(row)
        if commit:
            db.commit()

    def clear_pending(self, db: Session) -> None:
        self._clear_pending(db)

    async def start(self, db: Session) -> dict[str, Any]:
        async with self._lock:
            jar: dict[str, str] = {}
            await self._get(_LOGIN_PAGE, jar)
            query = urlencode({**_PASSPORT, "need_logo": "true", "next": _LOGIN_PAGE})
            response = await self._get(_QR_PATH + "?" + query, jar)
            payload = self._json(response)
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(payload, dict) or payload.get("message") != "success" or not isinstance(data, dict):
                raise ServiceError(
                    "FANQIE_LOGIN_UNAVAILABLE",
                    "番茄暂未提供可用的登录二维码，请稍后重试。",
                    retryable=True,
                )
            token = data.get("token")
            qrcode = data.get("qrcode")
            if (
                not isinstance(token, str)
                or not token.strip()
                or len(token) > 4096
                or not isinstance(qrcode, str)
                or not _QR_DATA.fullmatch(qrcode)
                or len(qrcode) > 2_000_000
            ):
                raise ServiceError(
                    "FANQIE_LOGIN_UNAVAILABLE",
                    "番茄暂未提供可用的登录二维码，请稍后重试。",
                    retryable=True,
                )
            now = self._now()
            try:
                upstream_expires = float(data.get("expire_time"))
            except (TypeError, ValueError):
                upstream_expires = _QR_TIMEOUT_SECONDS
            expires_at = min(now + upstream_expires, now + _QR_TIMEOUT_SECONDS)
            raw_copy = data.get("copywriting")
            if isinstance(raw_copy, str):
                try:
                    copy_data = json.loads(raw_copy)
                except (ValueError, TypeError):
                    copy_data = None
            else:
                copy_data = raw_copy
            instruction = _clean_instruction(
                copy_data.get("desc") if isinstance(copy_data, dict) else None
            )
            login_id = str(uuid.uuid4())
            pending = {
                "login_id": login_id,
                "token": token.strip(),
                "cookies": jar,
                "expires_at": expires_at,
                "last_poll": 0.0,
                "last_status": "waiting_scan",
            }
            self._save_pending(db, pending)
            return {
                "login_id": login_id,
                "status": "waiting_scan",
                "qrcode": "data:image/png;base64," + qrcode,
                "instruction": instruction,
                "expires_at": _iso_from_epoch(expires_at),
                "poll_interval_seconds": int(_DEFAULT_POLL_SECONDS),
            }

    async def poll(self, db: Session, login_id: str) -> dict[str, Any]:
        async with self._lock:
            pending = self._load_pending(db)
            if pending is None or pending.get("login_id") != login_id:
                raise ServiceError(
                    "FANQIE_LOGIN_NOT_FOUND",
                    "登录请求不存在、已完成或已被替换，请重新生成二维码。",
                )
            now = self._now()
            expires_at = float(pending.get("expires_at") or 0)
            if now >= expires_at:
                self._clear_pending(db)
                return {
                    "login_id": login_id,
                    "status": "expired",
                    "message": "二维码已过期，请重新生成。",
                    "poll_interval_seconds": int(_DEFAULT_POLL_SECONDS),
                }
            last_poll = float(pending.get("last_poll") or 0)
            if now - last_poll < self._poll_interval:
                return {
                    "login_id": login_id,
                    "status": pending.get("last_status") or "waiting_scan",
                    "poll_interval_seconds": int(_DEFAULT_POLL_SECONDS),
                }

            jar: dict[str, str] = dict(pending["cookies"])
            pending["last_poll"] = now
            upstream_status = "waiting_scan"
            current_url = _ORIGIN + _CHECK_PATH
            if not jar.get("sessionid"):
                params = urlencode({**_PASSPORT, "token": pending["token"], "next": "/"})
                response = await self._get(_CHECK_PATH + "?" + params, jar)
                payload = self._json(response)
                data = payload.get("data") if isinstance(payload, dict) else None
                raw_status = data.get("status") if isinstance(data, dict) else None
                upstream_status = self._normalize_status(raw_status)
                redirect = self._redirect_from(response)
                current_url = str(response.url)
                hops = 0
                while not jar.get("sessionid") and redirect and hops < 5:
                    next_url = _safe_official_url(redirect, current_url)
                    response = await self._send("GET", next_url, jar)
                    current_url = str(response.url)
                    redirect = self._redirect_from(response)
                    hops += 1
                if not jar.get("sessionid") and redirect:
                    raise ServiceError(
                        "FANQIE_LOGIN_FORMAT",
                        "番茄登录跳转次数过多，请重新生成二维码。",
                    )

            pending["cookies"] = jar
            if jar.get("sessionid"):
                pending["last_status"] = "connecting"
                self._save_pending(db, pending)
                try:
                    await self._verify_session(jar)
                    csrf_token = await self.fetch_csrf_token(jar)
                    cookie_text = normalize_cookie(_cookie_header(jar))
                    self.account.save(db, cookie=cookie_text, csrf_token=csrf_token, commit=False)
                    self._clear_pending(db, commit=False)
                    db.commit()
                except ServiceError:
                    db.rollback()
                    # Keep the logged-in cookies so the next poll can retry verification.
                    pending["cookies"] = jar
                    pending["last_status"] = "connecting"
                    self._save_pending(db, pending)
                    raise
                return {
                    "login_id": login_id,
                    "status": "connected",
                    "message": "扫码登录成功，凭据已加密保存。",
                    "poll_interval_seconds": int(_DEFAULT_POLL_SECONDS),
                }

            pending["last_status"] = upstream_status
            if upstream_status in ("expired", "cancelled"):
                self._clear_pending(db, commit=False)
                db.commit()
                message = "二维码已过期，请重新生成。" if upstream_status == "expired" else "本次扫码登录已取消。"
                return {
                    "login_id": login_id,
                    "status": upstream_status,
                    "message": message,
                    "poll_interval_seconds": int(_DEFAULT_POLL_SECONDS),
                }
            self._save_pending(db, pending)
            return {
                "login_id": login_id,
                "status": upstream_status,
                "poll_interval_seconds": int(_DEFAULT_POLL_SECONDS),
            }

    @staticmethod
    def _normalize_status(status: Any) -> str:
        value = str(status or "").strip().lower()
        if value == "confirm":
            return "confirming"
        if value in ("scanned", "confirming"):
            return value
        if value in ("expired", "cancelled", "canceled"):
            return "cancelled" if value == "canceled" else value
        return "waiting_scan"

    async def _verify_session(self, jar: dict[str, str]) -> None:
        payload = await self._json_get(_PROGRESS_PATH, jar)
        if str(payload.get("code")) != "0" or not isinstance(payload.get("data"), list):
            raise ServiceError(
                "FANQIE_LOGIN_FORMAT",
                "登录会话校验未通过，请重新生成二维码。",
            )

    async def cancel(self, db: Session) -> dict[str, Any]:
        async with self._lock:
            self._clear_pending(db)
            return {"status": "cancelled", "message": "已取消扫码登录。"}
