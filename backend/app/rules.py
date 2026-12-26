from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .app_settings import get_setting, set_setting
from .config import Settings
from .models import RuleVersion, utcnow

logger = logging.getLogger("autotomato.rules")

_PATH_RE = re.compile(r"^/api/author/[A-Za-z0-9_./-]+$")
# 番茄创建页当前使用这些只读目录接口；它们不在旧的 /api/author 命名空间下。
# 只放行精确路径，不接受任意 /app 路径，避免扩大规则可触达的接口范围。
_EXTRA_ALLOWED_PATHS = frozenset(
    {
        "/app/book/category_list/v0/",
        "/app/book/label_list/v0/",
        "/app/node/config/list",
    }
)
_FIELD_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$")
_WIRE_RE = re.compile(r"^[A-Za-z0-9_]+$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
_FORBIDDEN_RULE_HEADERS = {
    "cookie",
    "authorization",
    "host",
    "content-length",
    "x-secsdk-csrf-token",
    "x-requested-with",
}
ALLOWED_ORIGIN = "https://fanqienovel.com"


class RouteRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["GET", "POST"] = "GET"
    path: str
    query: dict[str, str] = Field(default_factory=dict)

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str) -> str:
        allowed = _PATH_RE.fullmatch(value) is not None or value in _EXTRA_ALLOWED_PATHS
        if not allowed or ".." in value or "//" in value:
            raise ValueError("接口路径不在允许的番茄接口范围内，或包含路径穿越")
        return value

    @field_validator("query")
    @classmethod
    def check_query(cls, value: dict[str, str]) -> dict[str, str]:
        for key, text in value.items():
            if not _WIRE_RE.fullmatch(key) or not isinstance(text, str):
                raise ValueError("查询参数名不合法")
            if len(text) > 300 or "\n" in text or "\r" in text:
                raise ValueError("查询参数值不合法")
        return value


class FormRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: dict[str, str]
    fixed: dict[str, str] = Field(default_factory=dict)

    @field_validator("fields")
    @classmethod
    def check_fields(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("表单字段映射不能为空")
        for logical, wire in value.items():
            if not _WIRE_RE.fullmatch(logical) or not _WIRE_RE.fullmatch(wire):
                raise ValueError("表单字段名不合法")
        return value

    @field_validator("fixed")
    @classmethod
    def check_fixed(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 100:
            raise ValueError("固定表单字段过多")
        for key, text in value.items():
            if not _WIRE_RE.fullmatch(key) or not isinstance(text, str) or len(text) > 500:
                raise ValueError("固定表单字段不合法")
        return value


class ItemFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: list[str]
    name: list[str]
    # 标签接口把分组和上限放在目录/配置里；分组字段用于在界面上按组限额。
    group_id: list[str] = Field(default_factory=list)
    group_name: list[str] = Field(default_factory=list)

    @field_validator("id", "name", "group_id", "group_name")
    @classmethod
    def check_fields(cls, value: list[str]) -> list[str]:
        if any(not _FIELD_RE.fullmatch(item) for item in value):
            raise ValueError("条目的字段路径不合法")
        return value

    @model_validator(mode="after")
    def check_required_fields(self) -> "ItemFields":
        if not self.id or not self.name:
            raise ValueError("条目的 ID 与名称字段路径不能为空")
        return self


class RuleSet(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_version: int = Field(alias="schema")
    revision: int = Field(ge=1)
    updated_at: str
    base_url: str
    common_params: dict[str, str]
    csrf_header: str
    headers: dict[str, str] = Field(default_factory=dict)
    routes: dict[str, RouteRule]
    forms: dict[str, FormRule]
    extract: dict[str, list[str]]
    item_fields: dict[str, ItemFields]
    child_list_keys: list[str] = Field(default_factory=list)

    @field_validator("schema_version")
    @classmethod
    def check_schema(cls, value: int) -> int:
        if value != 1:
            raise ValueError("不支持的规则版本")
        return value

    @field_validator("base_url")
    @classmethod
    def check_base(cls, value: str) -> str:
        if value.rstrip("/") != ALLOWED_ORIGIN:
            raise ValueError("规则只能访问固定的番茄域名，凭据不会发往其他站点")
        return ALLOWED_ORIGIN

    @field_validator("csrf_header")
    @classmethod
    def check_csrf_header(cls, value: str) -> str:
        if not _HEADER_NAME_RE.fullmatch(value):
            raise ValueError("CSRF 头名称不合法")
        return value

    @field_validator("common_params")
    @classmethod
    def check_common(cls, value: dict[str, str]) -> dict[str, str]:
        if not value or len(value) > 40:
            raise ValueError("公共参数不合法")
        for key, text in value.items():
            if not _WIRE_RE.fullmatch(key) or not isinstance(text, str) or len(text) > 300:
                raise ValueError("公共参数不合法")
        return value

    @field_validator("headers")
    @classmethod
    def check_headers(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 60:
            raise ValueError("请求头过多")
        for key, text in value.items():
            if not _HEADER_NAME_RE.fullmatch(key):
                raise ValueError("请求头名称不合法")
            if key.lower() in _FORBIDDEN_RULE_HEADERS:
                raise ValueError(f"规则不允许设置敏感请求头: {key}")
            if not isinstance(text, str) or len(text) > 1000 or "\n" in text or "\r" in text:
                raise ValueError("请求头值不合法")
        return value

    @field_validator("extract")
    @classmethod
    def check_extract(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        if not value:
            raise ValueError("摘取路径不能为空")
        for key, paths in value.items():
            if not _WIRE_RE.fullmatch(key) or not paths:
                raise ValueError("摘取路径不合法")
            if any(not _FIELD_RE.fullmatch(path) for path in paths):
                raise ValueError("摘取路径不合法")
        return value

    def require_route(self, name: str) -> RouteRule:
        if name not in self.routes:
            raise ValueError(f"规则缺少路由: {name}")
        return self.routes[name]

    def require_form(self, name: str) -> FormRule:
        if name not in self.forms:
            raise ValueError(f"规则缺少表单: {name}")
        return self.forms[name]

    def require_extract(self, name: str) -> list[str]:
        if name not in self.extract:
            raise ValueError(f"规则缺少摘取路径: {name}")
        return self.extract[name]

    def require_item(self, name: str) -> ItemFields:
        if name not in self.item_fields:
            raise ValueError(f"规则缺少条目字段: {name}")
        return self.item_fields[name]


def validate_rules(payload: Any) -> RuleSet:
    rules = RuleSet.model_validate(payload)
    for name in (
        "categories",
        "labels",
        "label_config",
        "create_book",
        "book_list",
        "books_fallback",
        "new_article",
        "publish_article",
        "volumes",
    ):
        rules.require_route(name)
    for name in ("create_book", "new_article", "publish_article"):
        rules.require_form(name)
    for name in ("categories", "labels", "book_list", "book_id", "item_id", "volume_id", "volumes"):
        rules.require_extract(name)
    for name in ("category", "label", "book", "volume"):
        rules.require_item(name)
    return rules


def load_rules_text(raw_text: str) -> RuleSet:
    return validate_rules(json.loads(raw_text))


class RuleService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._cache_version_id: int | None = None
        self._cache_rules: RuleSet | None = None

    def bootstrap(self, db: Session) -> RuleVersion:
        active = db.scalar(select(RuleVersion).where(RuleVersion.is_active.is_(True)))
        if active is not None:
            bundled_raw = self.settings.bundled_rules_path.read_text(encoding="utf-8")
            bundled = load_rules_text(bundled_raw)
            # 比较版本只需验证数据模型，不能先要求旧规则具备新 bundle 才有的
            # label_config 等路由；否则升级前重启会先被旧版本自身卡死。
            stored = RuleSet.model_validate(json.loads(active.raw_text))
            if bundled.revision > stored.revision:
                # 应用升级时自带的只读路由修复必须能替换旧数据库中的活动规则；
                # 否则 bootstrap 会永久沿用旧版本，直到管理员手动上传规则。
                with self._lock:
                    db.execute(
                        RuleVersion.__table__.update()
                        .where(RuleVersion.is_active.is_(True))
                        .values(is_active=False)
                    )
                    installed = RuleVersion(
                        revision=bundled.revision,
                        raw_text=bundled_raw,
                        content_sha256=hashlib.sha256(bundled_raw.encode("utf-8")).hexdigest(),
                        source="bundled",
                        is_active=True,
                    )
                    db.add(installed)
                    db.commit()
                    db.refresh(installed)
                    self._cache_version_id = None
                    self._cache_rules = None
                logger.info(
                    "已更新内置番茄规则 revision=%s -> %s",
                    stored.revision,
                    bundled.revision,
                )
                return installed
            return active
        raw = self.settings.bundled_rules_path.read_text(encoding="utf-8")
        rules = load_rules_text(raw)
        version = RuleVersion(
            revision=rules.revision,
            raw_text=raw,
            content_sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            source="bundled",
            is_active=True,
        )
        db.add(version)
        db.commit()
        db.refresh(version)
        logger.info("已载入内置番茄规则 revision=%s", version.revision)
        return version

    def current(self, db: Session) -> tuple[RuleVersion, RuleSet]:
        with self._lock:
            version = db.scalar(select(RuleVersion).where(RuleVersion.is_active.is_(True)))
            if version is None:
                version = self.bootstrap(db)
            if self._cache_version_id != version.id or self._cache_rules is None:
                self._cache_rules = load_rules_text(version.raw_text)
                self._cache_version_id = version.id
            return version, self._cache_rules

    def meta(self, db: Session) -> dict[str, Any]:
        version, rules = self.current(db)
        return {
            "revision": version.revision,
            "updated_at": rules.updated_at,
            "installed_at": version.installed_at.isoformat(),
            "source": version.source,
            "sha256": version.content_sha256,
            "feed_url": self.settings.rule_feed_url,
            "last_checked_at": get_setting(db, "rule_last_checked_at"),
            "last_check_status": get_setting(db, "rule_last_check_status", "never"),
            "last_check_message": get_setting(db, "rule_last_check_message"),
        }

    async def refresh(self, db: Session) -> dict[str, Any]:
        version, active_rules = self.current(db)
        active_revision = version.revision
        active_hash = version.content_sha256
        # 网络请求前结束只读事务，避免外部请求期间占用 SQLite 事务。
        db.rollback()
        checked_at = utcnow().isoformat()
        result: dict[str, Any] = {
            "ok": False,
            "updated": False,
            "revision": active_revision,
            "message": "",
            "checked_at": checked_at,
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(12.0, connect=6.0), follow_redirects=False
            ) as client:
                response = await client.get(
                    self.settings.rule_feed_url,
                    headers={"Accept": "application/json", "Cache-Control": "no-cache"},
                )
            if response.status_code != 200:
                raise ValueError(f"更新源返回 HTTP {response.status_code}")
            if len(response.content) > 300_000:
                raise ValueError("规则文件超过大小限制")
            raw = response.text
            new_rules = load_rules_text(raw)
            new_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            if new_rules.revision < active_rules.revision:
                raise ValueError("更新源版本低于当前版本，已忽略")
            if new_rules.revision == active_rules.revision:
                if new_hash != active_hash:
                    raise ValueError("同一 revision 的内容发生变化，已拒绝覆盖")
                result.update(ok=True, message="已是最新规则。")
            else:
                with self._lock:
                    existing = db.scalar(
                        select(RuleVersion).where(RuleVersion.revision == new_rules.revision)
                    )
                    if existing is not None:
                        raise ValueError("该 revision 已存在且内容不同，已拒绝覆盖")
                    db.execute(
                        RuleVersion.__table__.update().where(RuleVersion.is_active.is_(True)).values(is_active=False)
                    )
                    installed = RuleVersion(
                        revision=new_rules.revision,
                        raw_text=raw,
                        content_sha256=new_hash,
                        source=self.settings.rule_feed_url,
                        is_active=True,
                    )
                    db.add(installed)
                    db.commit()
                    db.refresh(installed)
                    self._cache_version_id = None
                    self._cache_rules = None
                result.update(
                    ok=True,
                    updated=True,
                    revision=new_rules.revision,
                    message=f"已更新到规则 revision {new_rules.revision}，下一次调用立即生效。",
                )
            set_setting(db, "rule_last_checked_at", checked_at)
            set_setting(db, "rule_last_check_status", "ok")
            set_setting(db, "rule_last_check_message", result["message"])
            db.commit()
        except Exception as exc:  # noqa: BLE001 - report any feed failure while keeping the active rules
            message = str(exc) or exc.__class__.__name__
            if isinstance(exc, httpx.HTTPError):
                message = "无法连接规则更新源，请稍后重试。"
            logger.warning("规则更新检查失败: %s", message)
            db.rollback()
            set_setting(db, "rule_last_checked_at", checked_at)
            set_setting(db, "rule_last_check_status", "error")
            set_setting(db, "rule_last_check_message", message[:500])
            db.commit()
            result.update(ok=False, message=f"检查失败：{message[:500]}。当前规则继续可用。")
        return result


async def rule_refresh_loop(rule_service: RuleService, session_factory, hours: float) -> None:
    import asyncio

    import anyio

    interval = max(0.25, hours) * 3600
    while True:
        try:
            with session_factory() as db:
                await rule_service.refresh(db)
            await anyio.sleep(interval)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("定时规则检查异常")
