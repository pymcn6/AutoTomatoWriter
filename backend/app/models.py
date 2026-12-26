from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# 只有这些作品设置会影响规划或正文。发布元数据、自动发布开关和暂停开关不会改变正文。
PLAN_INPUT_FIELDS = (
    "title",
    "synopsis",
    "genre",
    "audience",
    "tone",
    "core_hook",
    "setting",
    "protagonist",
    "supporting",
    "main_conflict",
    "innovation",
    "extra_notes",
    "total_chapters",
    "min_words_per_chapter",
    "target_words_per_chapter",
    "sign_pattern",
)
# 已批准规划生成后，作者仍可在任务暂停时调整这两项。它们只约束后续写作的
# 篇幅，不改变大纲的章数、人物或剧情；不能据此删除已写章节。
PLAN_WORD_COUNT_FIELDS = ("min_words_per_chapter", "target_words_per_chapter")
PLAN_DIGEST_VERSION = "atw-plan-v1"


def plan_input_digest(source: Any) -> str:
    """计算规划/写作输入的稳定摘要；支持 ORM 对象或列值映射。"""
    if isinstance(source, dict):
        payload = {field: source.get(field) for field in PLAN_INPUT_FIELDS}
    else:
        payload = {field: getattr(source, field) for field in PLAN_INPUT_FIELDS}
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(
        (PLAN_DIGEST_VERSION + "\0" + canonical).encode("utf-8")
    ).hexdigest()


def planned_chapter_numbers(book: Book) -> list[int]:
    """返回当前 outline_json 中的连续章号；结构不完整或章数不符时返回空列表。"""
    total = int(book.total_chapters or 0)
    if total < 1:
        return []
    outline = book.outline_json
    if not isinstance(outline, dict):
        return []
    raw = outline.get("chapters")
    if not isinstance(raw, list) or len(raw) != total:
        return []
    numbers: list[int] = []
    for item in raw:
        if not isinstance(item, dict):
            return []
        value = item.get("chapterNumber")
        if isinstance(value, bool) or not isinstance(value, int):
            return []
        if value < 1 or value > total:
            return []
        numbers.append(value)
    expected = list(range(1, total + 1))
    return expected if sorted(numbers) == expected else []


def plan_is_current(book: Book) -> bool:
    """规划必须同时匹配生成时的输入摘要，且恰好覆盖 1..total_chapters。"""
    if not book.plan_input_hash:
        return False
    if book.plan_input_hash != plan_input_digest(book):
        return False
    return planned_chapter_numbers(book) == list(range(1, int(book.total_chapters or 0) + 1))


def chapter_in_current_plan(book: Book, chapter_number: int) -> bool:
    if isinstance(chapter_number, bool):
        return False
    total = int(book.total_chapters or 0)
    if chapter_number < 1 or chapter_number > total:
        return False
    return plan_is_current(book) and chapter_number in planned_chapter_numbers(book)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    access_code_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    must_change_code: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    user_agent: Mapped[str | None] = mapped_column(String(300))


class ApiToken(Base):
    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )


class RuleVersion(Base):
    __tablename__ = "rule_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(500), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    installed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class LLMModel(Base):
    __tablename__ = "llm_models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False, default="custom")
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    model_name: Mapped[str] = mapped_column(String(200), nullable=False)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    key_hint: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, default=32768)
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=4096)
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.8)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    # phase：沿用内置的分阶段策略；off/low/medium/high/max：显式思考挡位。
    thinking_effort: Mapped[str] = mapped_column(
        String(16), nullable=False, default="phase", server_default="phase"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    routes: Mapped[list["RoleRoute"]] = relationship(
        back_populates="model", cascade="all, delete-orphan"
    )


class RoleRoute(Base):
    __tablename__ = "role_routes"
    __table_args__ = (
        UniqueConstraint(
            "role", "model_id", "thinking_effort", name="uq_role_model_thinking"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    model_id: Mapped[int] = mapped_column(
        ForeignKey("llm_models.id", ondelete="CASCADE"), nullable=False
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # inherit：跟随模型默认挡位；其他值是该路由条目自己的思考挡位。
    thinking_effort: Mapped[str] = mapped_column(
        String(16), nullable=False, default="inherit", server_default="inherit"
    )
    model: Mapped[LLMModel] = relationship(back_populates="routes")


class Book(Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    synopsis: Mapped[str] = mapped_column(Text, nullable=False)
    genre: Mapped[str] = mapped_column(String(120), nullable=False)
    audience: Mapped[str] = mapped_column(String(10), nullable=False, default="male")
    tone: Mapped[str] = mapped_column(Text, nullable=False)
    core_hook: Mapped[str] = mapped_column(Text, nullable=False)
    setting: Mapped[str] = mapped_column(Text, nullable=False)
    protagonist: Mapped[str] = mapped_column(Text, nullable=False)
    supporting: Mapped[str] = mapped_column(Text, nullable=False)
    main_conflict: Mapped[str] = mapped_column(Text, nullable=False)
    innovation: Mapped[str] = mapped_column(Text, nullable=False)
    extra_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    total_chapters: Mapped[int] = mapped_column(Integer, nullable=False)
    min_words_per_chapter: Mapped[int] = mapped_column(Integer, nullable=False)
    target_words_per_chapter: Mapped[int] = mapped_column(Integer, nullable=False)
    auto_publish: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    pause_after_planning: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    plan_approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sign_pattern: Mapped[str] = mapped_column(String(1), nullable=False, default="1")
    platform_category_id: Mapped[str | None] = mapped_column(String(60))
    platform_category_name: Mapped[str | None] = mapped_column(String(120))
    platform_labels: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list, nullable=False)
    platform_protagonist_1: Mapped[str] = mapped_column(String(5), nullable=False, default="")
    platform_protagonist_2: Mapped[str] = mapped_column(String(5), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="draft")
    plan_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    characters_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    style_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    outline_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    style_calibration_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    outline_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    writing_plan_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    calendar_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    plan_input_hash: Mapped[str | None] = mapped_column(String(64))
    fanqie_book_id: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)

    chapters: Mapped[list["Chapter"]] = relationship(
        back_populates="book",
        cascade="all, delete-orphan",
        order_by="Chapter.chapter_number",
    )
    jobs: Mapped[list["Job"]] = relationship(
        back_populates="book", cascade="all, delete-orphan"
    )


class Chapter(Base):
    __tablename__ = "chapters"
    __table_args__ = (UniqueConstraint("book_id", "chapter_number", name="uq_book_chapter"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    file_name: Mapped[str] = mapped_column(String(200), nullable=False)
    plan_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    draft_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    notes_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    word_count: Mapped[int | None] = mapped_column(Integer)
    word_count_pass: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_md: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    book: Mapped[Book] = relationship(back_populates="chapters")
    publication: Mapped["Publication | None"] = relationship(
        back_populates="chapter", cascade="all, delete-orphan", uselist=False
    )


class Publication(Base):
    __tablename__ = "publications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_id: Mapped[int] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    platform: Mapped[str] = mapped_column(String(30), nullable=False, default="fanqie")
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    content_html: Mapped[str] = mapped_column(Text, nullable=False)
    content_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued", index=True)
    fanqie_item_id: Mapped[str | None] = mapped_column(String(100))
    volume_id: Mapped[str | None] = mapped_column(String(100))
    volume_name: Mapped[str | None] = mapped_column(String(200))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    queued_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    chapter: Mapped[Chapter] = relationship(back_populates="publication")


class PublicationReceipt(Base):
    """远端副作用的持久回执；不挂级联外键，即使本地作品/发布记录消失也保留结果。"""

    __tablename__ = "publication_receipts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    publication_id: Mapped[int | None] = mapped_column(Integer, index=True)
    book_id: Mapped[int | None] = mapped_column(Integer, index=True)
    chapter_number: Mapped[int | None] = mapped_column(Integer)
    job_id: Mapped[int | None] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(30), nullable=False)
    outcome: Mapped[str] = mapped_column(String(30), nullable=False, default="succeeded")
    remote_book_id: Mapped[str | None] = mapped_column(String(100))
    remote_item_id: Mapped[str | None] = mapped_column(String(100))
    volume_id: Mapped[str | None] = mapped_column(String(100))
    volume_name: Mapped[str | None] = mapped_column(String(200))
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index(
            "uq_jobs_active_book",
            "book_id",
            unique=True,
            sqlite_where=text(
                "status IN ('queued', 'running', 'waiting_approval', 'paused')"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued", index=True)
    pause_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    plan_approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_publish: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    current_stage: Mapped[str] = mapped_column(String(40), nullable=False, default="等待开始")
    current_chapter: Mapped[int | None] = mapped_column(Integer)
    plan_input_hash: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    book: Mapped[Book] = relationship(back_populates="jobs")
    events: Mapped[list["JobEvent"]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="JobEvent.id"
    )


class JobEvent(Base):
    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_number: Mapped[int | None] = mapped_column(Integer)
    level: Mapped[str] = mapped_column(String(10), nullable=False, default="info")
    step: Mapped[str] = mapped_column(String(40), nullable=False, default="system")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    job: Mapped[Job] = relationship(back_populates="events")
