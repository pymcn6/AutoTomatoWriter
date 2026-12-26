from __future__ import annotations

import html
import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from ..app_settings import get_setting, set_setting
from ..config import Settings
from ..errors import ServiceError
from ..models import AppSetting, utcnow
from ..rules import RuleSet, RuleService
from ..security import SecretBox

logger = logging.getLogger("autotomato.fanqie")

_COOKIE_KEY = "fanqie_cookie_encrypted"
_CSRF_KEY = "fanqie_csrf_encrypted"
_UPDATED_KEY = "fanqie_credentials_updated_at"
_LEGACY_QR_PENDING_KEY = "fanqie_login_pending_encrypted"
_CSRF_VERSION = "1.2.22"
# 当前番茄创建页在未自行上传/生成封面时提交的官方默认封面。
_DEFAULT_BOOK_COVER_URI = "novel-static/7107d91219967759d105674fa8393923"
_CSRF_TOKEN_ROUTES = (
    "publish_article",
    "create_book",
    "new_article",
    "book_list",
    "books_fallback",
    "categories",
    "labels",
    "label_config",
    "volumes",
)

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
# Only the headings rendered by novel.render_chapter() delimit chapter sections.
# Their order is fixed by the template: summary -> opening -> body -> notes.
_TEMPLATE_SECTIONS: dict[str, int] = {
    "本章概要": 0,
    "章首引子": 1,
    "正文": 2,
    "章节备注": 3,
}
_PUBLIC_SECTIONS = ("章首引子", "正文")
_TEMPLATE_HEADING = re.compile(
    r"^##[ \t]+(" + "|".join(_TEMPLATE_SECTIONS) + r")[ \t]*$"
)
_MARKDOWN_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_MARKDOWN_LIST = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)")


class FanqieCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cookie: str
    csrf_token: str


def normalize_cookie(raw: str) -> str:
    value = raw.strip()
    if value.lower().startswith("cookie:"):
        value = value[7:].strip()
    value = re.sub(r";\s*[\r\n]+\s*", "; ", value)
    value = re.sub(r"[\r\n]+", "; ", value)
    value = re.sub(r";(?:\s*;)+", ";", value).strip().strip(";").strip()
    if len(value) > 12_000:
        raise ServiceError("FANQIE_CREDENTIAL_INVALID", "Cookie 格式不正确：内容过长，请粘贴浏览器请求头里的单行 Cookie。")
    # HTTP 请求标头只能是可见 ASCII（httpx 遇到中文或不可见空白会直接报错）。
    # 提早在输入校验中拒绝，避免脏输入在构造请求时变成 500。
    if re.search(r"[^\x20-\x7e]", value):
        raise ServiceError(
            "FANQIE_CREDENTIAL_INVALID",
            "Cookie 格式不正确：只能包含可见 ASCII 字符，请不要包含中文、全角标点或不可见控制字符。",
        )
    if len(value) < 5 or "=" not in value:
        raise ServiceError("FANQIE_CREDENTIAL_INVALID", "Cookie 格式不正确：没有找到名值对。")
    return value


def normalize_csrf_token(raw: str) -> str:
    value = raw.strip()
    if value.lower().startswith("x-secsdk-csrf-token:"):
        value = value.split(":", 1)[1].strip()
    if len(value) > 2048 or len(value) < 3 or re.search(r"\s", value):
        raise ServiceError("FANQIE_CREDENTIAL_INVALID", "CSRF Token 格式不正确：请只粘贴请求头的值。")
    if re.search(r"[^\x21-\x7e]", value):
        raise ServiceError("FANQIE_CREDENTIAL_INVALID", "CSRF Token 只能包含可见 ASCII 字符。")
    return value


class FanqieAccountService:
    """Stores the author's own Fanqie credentials and manages the daily check state."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def _box(self) -> SecretBox:
        return SecretBox(self.settings.master_key_path)

    def load(self, db: Session) -> FanqieCredentials | None:
        cookie = self._box.decrypt(get_setting(db, _COOKIE_KEY))
        csrf = self._box.decrypt(get_setting(db, _CSRF_KEY))
        if not cookie or not csrf:
            return None
        return FanqieCredentials(cookie=cookie, csrf_token=csrf)

    def save(
        self,
        db: Session,
        *,
        cookie: str,
        csrf_token: str,
        commit: bool = True,
    ) -> dict[str, Any]:
        clean_cookie = normalize_cookie(cookie)
        clean_csrf = normalize_csrf_token(csrf_token)
        now = utcnow().isoformat()
        set_setting(db, _COOKIE_KEY, self._box.encrypt(clean_cookie) or "")
        set_setting(db, _CSRF_KEY, self._box.encrypt(clean_csrf) or "")
        set_setting(db, _UPDATED_KEY, now)
        set_setting(db, "fanqie_last_checked_at", "")
        set_setting(db, "fanqie_last_check_status", "untested")
        set_setting(db, "fanqie_last_check_message", "登录凭据已保存，尚未检测。")
        self._purge_legacy_qr_pending(db, commit=False)
        # 先落成同一事务内的行，后续 record_probe 才能更新这些设置而不是重复插入。
        db.flush()
        if commit:
            db.commit()
        return self.status(db)

    def clear(self, db: Session) -> None:
        for key in (_COOKIE_KEY, _CSRF_KEY, _UPDATED_KEY):
            row = db.get(AppSetting, key)
            if row is not None:
                db.delete(row)
        set_setting(db, "fanqie_last_checked_at", "")
        set_setting(db, "fanqie_last_check_status", "never")
        set_setting(db, "fanqie_last_check_message", "尚未配置番茄账号。")
        self._purge_legacy_qr_pending(db, commit=False)
        db.commit()

    def _purge_legacy_qr_pending(self, db: Session, *, commit: bool = True) -> None:
        row = db.get(AppSetting, _LEGACY_QR_PENDING_KEY)
        if row is not None:
            db.delete(row)
        if commit:
            db.commit()

    def purge_legacy_qr_state(self, db: Session) -> None:
        """Drop the encrypted session left by the retired QR-login flow."""

        self._purge_legacy_qr_pending(db)

    def status(self, db: Session) -> dict[str, Any]:
        configured = bool(get_setting(db, _COOKIE_KEY) and get_setting(db, _CSRF_KEY))
        return {
            "configured": configured,
            "updated_at": get_setting(db, _UPDATED_KEY) or None,
            "last_checked_at": get_setting(db, "fanqie_last_checked_at") or None,
            "last_check_status": get_setting(db, "fanqie_last_check_status", "never"),
            "last_check_message": get_setting(db, "fanqie_last_check_message")
            or ("登录凭据已保存，尚未检测。" if configured else "尚未配置番茄账号。"),
        }

    def record_probe(self, db: Session, *, status: str, message: str) -> None:
        set_setting(db, "fanqie_last_checked_at", utcnow().isoformat())
        set_setting(db, "fanqie_last_check_status", status)
        set_setting(db, "fanqie_last_check_message", message[:500])
        db.commit()


def plain_text_to_html(text: str) -> str:
    """Turns model prose into the paragraph HTML expected by Fanqie's editor."""

    paragraphs: list[str] = []
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            line = line.lstrip(">").strip()
            if not line:
                continue
        # Markdown block markers are formatting, not story text. Drop thematic
        # breaks (including spaced forms such as "- - -"), then turn headings and
        # list items into plain paragraphs without ever emitting raw HTML.
        if _is_horizontal_rule(line):
            continue
        if set(line) == {"#"}:
            continue
        line = _MARKDOWN_LIST.sub("", line).strip()
        heading = _MARKDOWN_HEADING.fullmatch(line)
        if heading:
            line = heading.group(1).strip()
        if line:
            paragraphs.append(f"<p>{html.escape(line, quote=False)}</p>")
    return "".join(paragraphs)


def _is_horizontal_rule(line: str) -> bool:
    """Recognizes Markdown thematic breaks like ---, ***, ___ or - - -."""

    characters = [character for character in line if character not in " \t"]
    return (
        len(characters) >= 3
        and len(set(characters)) == 1
        and characters[0] in "-*_"
    )


def draft_plain_text(opening: str, body: str, ending_hook: str) -> str:
    parts = [opening.strip(), body.strip(), ending_hook.strip()]
    return "\n\n".join(part for part in parts if part)


def chapter_markdown_to_plain_text(markdown: str) -> str:
    """Extracts the public prose, excluding summary and author-only notes.

    Only the template's own level-two headings delimit sections, and sections can
    only advance in template order. A ``## ...`` heading written inside the
    opening or body is therefore kept as prose instead of dropping the rest of
    the chapter.
    """

    source = markdown.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    sections: dict[str, list[str]] = {}
    chapter_title: str | None = None
    current: str | None = None
    current_rank = -1
    found_public = False
    source_lines = source.split("\n")
    for raw_line in source_lines:
        probe = raw_line.strip()
        if not probe:
            continue
        # 仅把正文模板最开头的章题 H1 纳入公开正文；正文内的 # 仍按原逻辑处理。
        if probe.startswith("# ") and not probe.startswith("# 本章"):
            candidate = probe[2:].strip()
            if re.match(
                r"^(?:第\s*[0-9零〇一二三四五六七八九十百千万两]+\s*章|chapter\s*\d+)"
                r"(?:[ \t]+|[：:、.．·—\-]+)\s*\S",
                candidate,
                flags=re.IGNORECASE,
            ):
                chapter_title = candidate
        break
    for raw_line in source_lines:
        line = raw_line.rstrip()
        heading = _TEMPLATE_HEADING.fullmatch(line)
        if heading:
            name = heading.group(1)
            rank = _TEMPLATE_SECTIONS[name]
            if rank > current_rank:
                current = name
                current_rank = rank
                sections.setdefault(name, [])
                if name in _PUBLIC_SECTIONS:
                    found_public = True
                continue
            # Same or earlier template heading inside prose: keep it as content.
        if current is not None:
            probe = line.strip()
            if probe.startswith(">"):
                probe = probe.lstrip(">").strip()
            if _is_horizontal_rule(probe):
                continue
            sections[current].append(line)
    if not found_public:
        return markdown
    chosen: list[str] = []
    if chapter_title:
        chosen.append(chapter_title)
    for name in _PUBLIC_SECTIONS:
        chosen.extend(sections.get(name, []))
    return "\n".join(chosen)


def _replace_placeholders(value: str, variables: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in variables:
            raise ServiceError("FANQIE_RULE_PARAM_MISSING", f"番茄规则缺少参数：{key}。")
        return str(variables[key])

    rendered = _PLACEHOLDER.sub(replace, value)
    if "{" in rendered or "}" in rendered:
        raise ServiceError("FANQIE_RULE_INVALID", "番茄规则的参数模板有误。")
    return rendered


class FanqieService:
    def __init__(
        self,
        settings: Settings,
        rules: RuleSet,
        credentials: FanqieCredentials,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if transport is not None and http_client is not None:
            raise ValueError("transport 与 http_client 只能二选一")
        self.settings = settings
        self.rules = rules
        self.credentials = credentials
        self._transport = transport
        self._http_client = http_client

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._http_client is not None:
            yield self._http_client
            return
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(25.0, connect=10.0),
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            yield client

    def _headers(self) -> dict[str, str]:
        headers = dict(self.rules.headers)
        headers["Cookie"] = self.credentials.cookie
        headers[self.rules.csrf_header] = self.credentials.csrf_token
        headers.setdefault("Origin", "https://fanqienovel.com")
        headers.setdefault("Referer", "https://fanqienovel.com/main/writer/")
        return headers

    async def fetch_csrf_token(self) -> str:
        """Fetch the write token the same way Fanqie's browser SDK does.

        Fanqie's secsdk sends a HEAD request to the protected ``/api/author/``
        route it is about to call and reads ``x-ware-csrf-token``.  The old
        login implementation asked ``/main/writer/`` instead; that page does
        not issue a write token and caused QR login to stop after scanning.
        """

        paths: list[str] = []
        for name in _CSRF_TOKEN_ROUTES:
            route = self.rules.routes.get(name)
            if route is not None and route.path not in paths:
                paths.append(route.path)
        headers = dict(self.rules.headers)
        headers["Cookie"] = self.credentials.cookie
        headers["x-secsdk-csrf-request"] = "1"
        headers["x-secsdk-csrf-version"] = _CSRF_VERSION
        denied_count = 0
        answered_count = 0
        try:
            async with self._client() as client:
                for path in paths:
                    response = await client.request(
                        "HEAD",
                        self.rules.base_url.rstrip("/") + path,
                        params=self.rules.common_params,
                        headers=headers,
                    )
                    if response.status_code == 429:
                        raise ServiceError(
                            "FANQIE_RATE_LIMITED",
                            "番茄接口提示操作过于频繁，请稍后重试。",
                            retryable=True,
                        )
                    if response.status_code in (401, 403):
                        denied_count += 1
                        continue
                    answered_count += 1
                    if not 200 <= response.status_code < 300:
                        continue
                    parts = [
                        part.strip()
                        for part in response.headers.get("x-ware-csrf-token", "").split(",")
                    ]
                    if len(parts) < 2 or parts[0] != "0" or not parts[1]:
                        continue
                    try:
                        return normalize_csrf_token(parts[1])
                    except ServiceError:
                        continue
        except ServiceError:
            raise
        except httpx.TimeoutException as exc:
            raise ServiceError(
                "FANQIE_CSRF_FAILED",
                "申请番茄写令牌超时，请稍后重试；若仍失败，可展开表单中的手动填写项。",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ServiceError(
                "FANQIE_CSRF_FAILED",
                "无法连接番茄申请写令牌，请检查网络后重试；若仍失败，可展开表单中的手动填写项。",
                retryable=True,
            ) from exc
        if denied_count and not answered_count:
            raise ServiceError(
                "FANQIE_AUTH",
                "番茄登录状态可能已失效：申请写令牌时被拒绝。请重新登录番茄作家后台并复制最新 Cookie 后重试。",
                needs_attention=True,
            )
        raise ServiceError(
            "FANQIE_CSRF_FAILED",
            "未能从番茄自动取得写令牌。请确认粘贴的是已登录作家后台的完整 Cookie 后重试；"
            "仍失败时，可展开表单中的手动填写项，粘贴 X-Secsdk-Csrf-Token 的值。",
            retryable=True,
        )

    @staticmethod
    def _payload_value(value: Any) -> str:
        if isinstance(value, (list, tuple)):
            return ",".join(str(item) for item in value)
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return ""
        return str(value)

    async def _request(
        self,
        name: str,
        *,
        variables: dict[str, str] | None = None,
        fields: dict[str, Any] | None = None,
        is_publish: bool = False,
    ) -> Any:
        route = self.rules.require_route(name)
        variables = variables or {}
        path = _replace_placeholders(route.path, variables)
        query = {
            key: _replace_placeholders(value, variables) for key, value in route.query.items()
        }
        query.update(self.rules.common_params)
        url = self.rules.base_url + path
        headers = self._headers()
        data: dict[str, str] | None = None
        if route.method == "POST":
            form_rule = self.rules.require_form(name)
            values = fields or {}
            data = dict(self.rules.common_params)
            data.update(form_rule.fixed)
            for logical, wire in form_rule.fields.items():
                if logical not in values:
                    raise ServiceError("FANQIE_FIELD_MISSING", f"番茄接口缺少提交字段：{logical}。")
                data[wire] = self._payload_value(values[logical])
            headers["Content-Type"] = "application/x-www-form-urlencoded;charset=UTF-8"
        try:
            async with self._client() as client:
                response = await client.request(
                    route.method,
                    url,
                    params=query,
                    data=data,
                    headers=headers,
                )
        except httpx.TimeoutException as exc:
            if is_publish:
                raise ServiceError(
                    "FANQIE_OUTCOME_UNKNOWN",
                    "番茄发布请求超时，尚未确认是否成功。请先到番茄作家后台核对，再决定是否重试。",
                    needs_attention=True,
                    outcome_unknown=True,
                ) from exc
            raise ServiceError(
                "FANQIE_TIMEOUT",
                "连接番茄接口超时，请稍后重试。",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            if is_publish:
                raise ServiceError(
                    "FANQIE_OUTCOME_UNKNOWN",
                    "番茄发布请求中断，尚未确认是否成功。请先到番茄作家后台核对，再决定是否重试。",
                    needs_attention=True,
                    outcome_unknown=True,
                ) from exc
            raise ServiceError(
                "FANQIE_NETWORK_ERROR",
                "无法连接番茄接口，请检查网络后重试。",
                retryable=True,
            ) from exc

        status = response.status_code
        logger.info("番茄接口 %s 返回 HTTP %s", name, status)
        if status in (401, 403):
            raise ServiceError(
                "FANQIE_AUTH",
                "番茄登录状态可能已失效，或 CSRF Token 不正确。请重新获取 Cookie 和 CSRF Token。",
                needs_attention=True,
            )
        if status == 429:
            raise ServiceError(
                "FANQIE_RATE_LIMITED",
                "番茄接口提示操作过于频繁，请稍后再试。",
                retryable=not is_publish,
            )
        if status == 408 or status >= 500:
            if is_publish:
                raise ServiceError(
                    "FANQIE_OUTCOME_UNKNOWN",
                    f"番茄发布接口返回 HTTP {status}，尚未确认章节是否已发布。请先到作家后台核对。",
                    needs_attention=True,
                    outcome_unknown=True,
                )
            raise ServiceError(
                "FANQIE_HTTP_ERROR",
                f"番茄接口暂时不可用（HTTP {status}）。",
                retryable=True,
            )
        if status < 200 or status >= 300:
            raise ServiceError(
                "FANQIE_HTTP_ERROR",
                f"番茄接口拒绝了请求（HTTP {status}）。请检查 Cookie 与 CSRF Token。",
                needs_attention=status in (302, 303, 307, 308),
            )
        if len(response.content) > 2_000_000:
            raise ServiceError(
                "FANQIE_MALFORMED_RESPONSE",
                "番茄接口返回了异常偏大的响应，已停止处理。",
                needs_attention=True,
                outcome_unknown=is_publish,
            )
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise ServiceError(
                "FANQIE_OUTCOME_UNKNOWN" if is_publish else "FANQIE_NON_JSON",
                "番茄接口没有返回正常数据。请检查登录状态；若正在发布，请先到作家后台核对章节。"
                if is_publish
                else "番茄接口没有返回正常数据，请稍后重试或检查登录状态。",
                needs_attention=True,
                outcome_unknown=is_publish,
            ) from exc
        if not isinstance(payload, dict) or "code" not in payload:
            raise ServiceError(
                "FANQIE_OUTCOME_UNKNOWN" if is_publish else "FANQIE_MALFORMED_RESPONSE",
                "番茄接口返回格式与规则不一致。请检查规则是否有新版本。",
                needs_attention=True,
                outcome_unknown=is_publish,
            )
        if str(payload.get("code")).strip() != "0":
            platform_code = str(payload.get("code"))[:30]
            raw_message = str(payload.get("message") or payload.get("msg") or "未说明原因")
            raw_message = re.sub(r"\s+", " ", raw_message).strip()[:200]
            auth_like = bool(
                re.search(r"登录|登陆|未授权|权限|csrf|token|重新验证", raw_message, re.IGNORECASE)
            )
            if auth_like:
                raise ServiceError(
                    "FANQIE_AUTH",
                    f"番茄登录状态可能已失效（{platform_code}）：{raw_message}",
                    needs_attention=True,
                )
            raise ServiceError(
                "FANQIE_API_ERROR",
                f"番茄接口返回错误（{platform_code}）：{raw_message}",
            )
        data = payload.get("data")
        return {} if data is None else data

    @staticmethod
    def _resolve_path(data: Any, path: str) -> Any:
        current: Any = {"data": data}
        for part in path.split("."):
            if not isinstance(current, dict) or part not in current:
                return None
            current = current[part]
        return current

    def _extract_optional(self, data: Any, name: str) -> Any:
        for path in self.rules.require_extract(name):
            value = self._resolve_path(data, path)
            if value is not None and not isinstance(value, (dict, list)):
                return value
        return None

    def _flatten_items(self, value: Any, child_keys: list[str]) -> list[Any]:
        if isinstance(value, list):
            items: list[Any] = []
            for entry in value:
                if isinstance(entry, dict):
                    nested_key = next(
                        (
                            key
                            for key in child_keys
                            if isinstance(entry.get(key), (list, dict))
                        ),
                        None,
                    )
                    if nested_key is not None:
                        items.extend(self._flatten_items(entry[nested_key], child_keys))
                        continue
                items.append(entry)
            return items
        if isinstance(value, dict):
            for key in [*child_keys, "list", "items", "rows"]:
                child = value.get(key)
                if isinstance(child, (list, dict)):
                    result = self._flatten_items(child, child_keys)
                    if result:
                        return result
            for child in value.values():
                if isinstance(child, (list, dict)):
                    result = self._flatten_items(child, child_keys)
                    if result:
                        return result
        return []

    def _extract_list(self, data: Any, kind: str) -> list[Any]:
        child_keys = list(self.rules.child_list_keys)
        for path in self.rules.require_extract(kind):
            value = self._resolve_path(data, path)
            if value is None:
                continue
            items = self._flatten_items(value, child_keys)
            if items:
                return items
        return []

    def _named_items(self, data: Any, kind: str) -> list[dict[str, Any]]:
        fields = self.rules.require_item(kind)
        extract_name = {
            "category": "categories",
            "label": "labels",
            "book": "book_list",
            "volume": "volumes",
        }[kind]
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for source in self._extract_list(data, extract_name):
            if not isinstance(source, dict):
                continue
            item_id = next((source.get(key) for key in fields.id if source.get(key) not in (None, "")), None)
            name = next((source.get(key) for key in fields.name if source.get(key) not in (None, "")), None)
            if item_id is None or name is None:
                continue
            item_id_text = str(item_id).strip()
            if not item_id_text or item_id_text in seen:
                continue
            seen.add(item_id_text)
            normalized: dict[str, Any] = {
                "id": item_id_text,
                "name": str(name).strip()[:120],
            }
            # 分类/标签目录带分组元数据；标签上限也可来自平台配置。
            for attribute in ("group_id", "group_name"):
                candidates = getattr(fields, attribute, [])
                value = next(
                    (
                        source.get(key)
                        for key in candidates
                        if source.get(key) not in (None, "")
                    ),
                    None,
                )
                if value is not None:
                    normalized[attribute] = str(value).strip()[:120]
            items.append(normalized)
        return items

    @staticmethod
    def _scalar_id(value: Any) -> str | None:
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
        return None

    async def list_categories(self, gender: str) -> list[dict[str, str]]:
        if gender not in ("0", "1"):
            raise ServiceError("FANQIE_GENDER_INVALID", "频道参数不正确。")
        data = await self._request("categories", variables={"gender": gender})
        # 番茄目录同时含主分类、主题、角色、情节分类。旧表单只有单值字段，
        # 仅把可作为 category 提交的主分类暴露出来，避免把附属分类误当主分类。
        return [
            {"id": item["id"], "name": item["name"]}
            for item in self._named_items(data, "category")
            if item.get("group_name") in (None, "", "主分类")
        ]

    def _label_group_limits(self, data: Any) -> dict[str, dict[str, Any]]:
        """Read the live per-group selection limits for Fanqie content labels."""

        limits: dict[str, dict[str, Any]] = {}
        for entry in self._flatten_items(data, list(self.rules.child_list_keys)):
            if not isinstance(entry, dict):
                raise ServiceError(
                    "FANQIE_LABEL_CONFIG_INVALID",
                    "番茄标签分组配置格式异常，请稍后重试；未发出建书请求。",
                )
            group_id = self._scalar_id(entry.get("group_id"))
            try:
                max_count = int(entry.get("max_count"))
            except (TypeError, ValueError):
                max_count = -1
            required_raw = str(entry.get("required", "0")).strip().lower()
            if required_raw not in ("0", "1", "true", "false"):
                max_count = -1
            if not group_id or max_count < 0 or group_id in limits:
                raise ServiceError(
                    "FANQIE_LABEL_CONFIG_INVALID",
                    "番茄标签分组配置缺少有效的分组、上限或存在重复项，请稍后重试；未发出建书请求。",
                )
            required = required_raw in ("1", "true")
            if required and max_count == 0:
                raise ServiceError(
                    "FANQIE_LABEL_CONFIG_INVALID",
                    "番茄标签必选分组的可选上限为 0，配置无法满足，请稍后重试；未发出建书请求。",
                )
            limits[group_id] = {
                "group_name": str(entry.get("name") or entry.get("group_name") or "").strip()[:120],
                "max_count": max_count,
                "required": required,
            }
        if not limits:
            raise ServiceError(
                "FANQIE_LABEL_CONFIG_INVALID",
                "番茄没有返回可用的标签分组配置，请稍后重试；未发出建书请求。",
            )
        return limits

    async def _load_label_catalog(
        self, gender: str
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """Fetch and intersect the label catalog with the authoritative group config."""

        data = await self._request("labels", variables={"gender": gender})
        items = self._named_items(data, "label")
        config = await self._request("label_config")
        limits = self._label_group_limits(config)
        catalog: list[dict[str, Any]] = []
        for item in items:
            limit = limits.get(str(item.get("group_id") or ""))
            if limit is None:
                # 目录中的孤儿/停用标签不属于当前发布配置，不能展示或提交。
                continue
            if limit.get("group_name"):
                item["group_name"] = limit["group_name"]
            item["max_count"] = limit["max_count"]
            item["required"] = limit["required"]
            catalog.append(item)
        return catalog, limits

    async def list_labels(self, gender: str) -> list[dict[str, Any]]:
        if gender not in ("0", "1"):
            raise ServiceError("FANQIE_GENDER_INVALID", "频道参数不正确。")
        catalog, _limits = await self._load_label_catalog(gender)
        return catalog

    async def _validate_book_labels(self, gender: str, label_ids: list[str]) -> None:
        """Fail before create_book when selected labels break the live platform rules."""

        catalog, limits = await self._load_label_catalog(gender)
        by_id = {str(item.get("id")): item for item in catalog}
        missing = [label_id for label_id in label_ids if label_id not in by_id]
        if missing:
            raise ServiceError(
                "FANQIE_LABEL_INVALID",
                f"所选平台标签已不在当前频向的番茄目录中（{'、'.join(missing[:5])}）。"
                "请在书籍设置的平台信息中重新选择后再发布。",
            )
        counts: dict[str, int] = {}
        groups: dict[str, dict[str, Any]] = {}
        for label_id in label_ids:
            item = by_id[label_id]
            group_id = str(item.get("group_id") or "")
            if not group_id or "max_count" not in item or group_id not in limits:
                raise ServiceError(
                    "FANQIE_LABEL_CONFIG_INVALID",
                    "所选番茄标签缺少有效的分组限额，请重新选择后再发布；未发出建书请求。",
                )
            counts[group_id] = counts.get(group_id, 0) + 1
            groups[group_id] = item
        for group_id, count in counts.items():
            item = groups[group_id]
            group_name = str(item.get("group_name") or "未命名分组")
            maximum = int(item["max_count"])
            if count > maximum:
                raise ServiceError(
                    "FANQIE_LABEL_LIMIT_EXCEEDED",
                    f"番茄内容标签「{group_name}」最多选择 {maximum} 个，当前已选 {count} 个。"
                    "请在书籍设置的平台信息中减少后再发布。",
                )
        for group_id, limit in limits.items():
            if limit.get("required") and counts.get(group_id, 0) == 0:
                raise ServiceError(
                    "FANQIE_LABEL_REQUIRED",
                    f"番茄内容标签「{limit.get('group_name') or '未命名分组'}」为必选，请先在书籍设置中选择至少一个。",
                )

    async def list_books(self, *, fallback: bool = False) -> list[dict[str, str]]:
        names = ["book_list", "books_fallback"] if fallback else ["book_list"]
        last_error: ServiceError | None = None
        for name in names:
            try:
                data = await self._request(name)
            except ServiceError as exc:
                if not fallback or exc.code == "FANQIE_AUTH":
                    raise
                last_error = exc
                continue
            books = self._named_items(data, "book")
            if books or not fallback or name == "books_fallback":
                return books
        if last_error is not None:
            raise last_error
        return []

    async def list_volumes(self, book_id: str) -> list[dict[str, str]]:
        data = await self._request("volumes", variables={"book_id": str(book_id)})
        return self._named_items(data, "volume")

    async def probe(self) -> dict[str, Any]:
        books = await self.list_books()
        return {"ok": True, "book_count": len(books)}

    async def create_book(
        self,
        *,
        book_name: str,
        gender: str,
        abstract: str,
        category_id: str,
        label_ids: list[str] | str,
        protagonist_1: str,
        protagonist_2: str,
        sign_pattern: str,
    ) -> str:
        if gender not in ("0", "1"):
            raise ServiceError("FANQIE_GENDER_INVALID", "频道参数不正确。")
        if sign_pattern not in ("0", "1"):
            raise ServiceError("FANQIE_SIGN_PATTERN_INVALID", "签约模式只能选择连载签约或完结签约。")
        name = re.sub(r"\s+", "", book_name).strip("《》\"'“”")
        if len(name) < 2 or len(name) > 15:
            raise ServiceError("FANQIE_BOOK_NAME_INVALID", "番茄书名需为 2 至 15 个字符，请先在书籍设置中修改。")
        abstract_line = re.sub(r"\s+", " ", abstract).strip()
        if len(abstract_line) < 50:
            raise ServiceError("FANQIE_ABSTRACT_INVALID", "番茄简介至少需要 50 个字符，且必须为单行。")
        if len(abstract_line) > 2000:
            raise ServiceError("FANQIE_ABSTRACT_INVALID", "番茄简介过长，请压缩后再创建书籍。")
        category_text = str(category_id).strip()
        if not category_text:
            raise ServiceError("FANQIE_CATEGORY_MISSING", "请先选择番茄分类。")
        primary_categories = {item["id"] for item in await self.list_categories(gender)}
        if category_text not in primary_categories:
            raise ServiceError(
                "FANQIE_CATEGORY_INVALID",
                "所选番茄分类已失效或不是当前频向的主分类。旧版本可能保存了附属分类；"
                "请在书籍设置中重新选择唯一的主分类后再发布。",
            )
        raw_label_ids = (
            label_ids if isinstance(label_ids, (list, tuple)) else [label_ids]
        )
        label_values: list[str] = []
        for raw in raw_label_ids:
            for item in re.split(r"[,\s]+", str(raw).strip()):
                if item and item not in label_values:
                    label_values.append(item)
        p1, p2 = protagonist_1.strip()[:5], protagonist_2.strip()[:5]
        if not p1:
            raise ServiceError("FANQIE_PROTAGONIST_MISSING", "请填写番茄主角名，最多 5 个字符。")
        # 旧版本只读取名称、没有向用户展示分组上限；现在必须在发出建书请求前
        # 用实时目录与配置校验，避免把注定被平台参数错误拒绝的请求发出去。
        await self._validate_book_labels(gender, label_values)
        roles = [name for name in (p1, p2) if name]
        fields = {
            "book_name": name,
            "gender": gender,
            "abstract": abstract_line,
            "category": category_text,
            "thumb_uri": _DEFAULT_BOOK_COVER_URI,
            "roles": json.dumps(roles, ensure_ascii=False, separators=(",", ":")),
            "activity_id": "0",
            "is_self_pic": "0",
            "label_list": ",".join(label_values),
            "sign_pattern": sign_pattern,
        }
        data = await self._request("create_book", fields=fields)
        book_id = self._scalar_id(self._extract_optional(data, "book_id"))
        if not book_id:
            raise ServiceError(
                "FANQIE_BOOK_ID_MISSING",
                "番茄没有返回书籍 ID。请先到番茄作家后台核对是否已创建，避免重复提交。",
                needs_attention=True,
            )
        return book_id

    async def _default_volume_from_data(self, data: Any, book_id: str) -> tuple[str, str]:
        volume_id = self._scalar_id(self._extract_optional(data, "volume_id")) or ""
        raw_name = self._extract_optional(data, "volume_name")
        volume_name = str(raw_name) if raw_name not in (None, "") else ""
        if isinstance(data, dict) and (not volume_id or not volume_name):
            raw_volume_data = data.get("volume_data")
            if isinstance(raw_volume_data, str):
                try:
                    raw_volume_data = json.loads(raw_volume_data)
                except (json.JSONDecodeError, TypeError):
                    raw_volume_data = None
            entries: list[Any] = []
            if isinstance(raw_volume_data, list):
                entries = raw_volume_data
            elif isinstance(raw_volume_data, dict):
                entries = [raw_volume_data]
            chosen = None
            for entry in entries:
                if isinstance(entry, dict) and volume_id and str(entry.get("volume_id")) == volume_id:
                    chosen = entry
                    break
            if chosen is None and entries and isinstance(entries[0], dict):
                chosen = entries[0]
            if chosen is not None:
                volume_id = volume_id or self._scalar_id(chosen.get("volume_id") or chosen.get("id")) or ""
                volume_name = volume_name or str(chosen.get("volume_name") or chosen.get("name") or "")
        if not volume_id:
            volumes = await self.list_volumes(book_id)
            if volumes:
                volume_id, volume_name = volumes[0]["id"], volumes[0]["name"]
        if not volume_id:
            raise ServiceError(
                "FANQIE_VOLUME_MISSING",
                "番茄没有返回可用的分卷。请先在番茄作家后台为这本书创建分卷。",
                needs_attention=True,
            )
        return volume_id, volume_name or "正文"

    async def create_article(self, book_id: str) -> dict[str, str]:
        data = await self._request("new_article", fields={"book_id": book_id})
        item_id = self._scalar_id(self._extract_optional(data, "item_id"))
        if not item_id and isinstance(data, (str, int)):
            item_id = self._scalar_id(data)
        if not item_id:
            raise ServiceError(
                "FANQIE_ITEM_ID_MISSING",
                "番茄新建章节后没有返回章节 ID。请先到作家后台核对，避免重复创建草稿。",
                needs_attention=True,
            )
        volume_id, volume_name = await self._default_volume_from_data(data, str(book_id))
        return {"item_id": item_id, "volume_id": volume_id, "volume_name": volume_name}

    async def publish_article(
        self,
        *,
        book_id: str,
        item_id: str,
        title: str,
        content_html: str,
        volume_id: str,
        volume_name: str,
    ) -> str:
        if not content_html.strip():
            raise ServiceError("FANQIE_CONTENT_EMPTY", "章节正文为空，未提交发布。")
        if len(title) < 2 or len(title) > 30:
            raise ServiceError("FANQIE_CHAPTER_TITLE_INVALID", "番茄章节标题需为 2 至 30 个字符。")
        if not book_id or not item_id or not volume_id:
            raise ServiceError("FANQIE_PUBLISH_INPUT_INVALID", "发布信息不完整，未提交发布。")
        send_values = {
            "item_id": item_id,
            "book_id": book_id,
            "content": content_html,
            "title": title,
            "volume_id": volume_id,
            "volume_name": volume_name or "正文",
        }
        data = await self._request("publish_article", fields=send_values, is_publish=True)
        returned = self._scalar_id(self._extract_optional(data, "item_id"))
        return returned or item_id
