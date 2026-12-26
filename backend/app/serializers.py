from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .constants import ROLE_ORDER, THINKING_INHERIT
from .models import Book, Chapter, Job, JobEvent, LLMModel, Publication, RoleRoute


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.isoformat() + "Z"
    return value.isoformat()


def utc_text(value: str | None) -> str | None:
    """把服务层保存的无时区 UTC 文本时间补成带 Z 的 ISO 8601 文本。"""
    if not value:
        return value
    text = str(value)
    if text.endswith("Z") or text.endswith("+00:00"):
        return text
    return text + "Z"


BOOK_FIELDS = (
    "id",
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
    "auto_publish",
    "pause_after_planning",
    "sign_pattern",
    "platform_category_id",
    "platform_category_name",
    "platform_labels",
    "platform_protagonist_1",
    "platform_protagonist_2",
    "status",
    "created_at",
    "updated_at",
    "completed_at",
    "fanqie_book_id",
)


def book_base(book: Book) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for name in BOOK_FIELDS:
        value = getattr(book, name)
        if isinstance(value, datetime):
            value = iso(value)
        elif name == "platform_labels":
            labels: list[dict[str, str]] = []
            for item in value or []:
                if not isinstance(item, dict):
                    continue
                label = {
                    "id": str(item.get("id", "")),
                    "name": str(item.get("name", "")),
                }
                for key in ("group_id", "group_name"):
                    if item.get(key) not in (None, ""):
                        label[key] = str(item[key])[:120]
                labels.append(label)
            value = labels
        elif name == "platform_category_id":
            value = value or ""
        elif name == "platform_category_name":
            value = value or ""
        data[name] = value
    data["plan_approved"] = bool(book.plan_approved)
    return data


def publication_summary(pub: Publication | None) -> dict[str, Any] | None:
    if pub is None:
        return None
    return {
        "id": pub.id,
        "status": pub.status,
        "error_code": pub.error_code,
        "error_message": pub.error_message,
        "attempts": pub.attempts,
        "fanqie_item_id": pub.fanqie_item_id,
        "updated_at": iso(pub.updated_at),
    }


def publication_detail(pub: Publication) -> dict[str, Any]:
    return {
        "id": pub.id,
        "book_id": pub.book_id,
        "chapter_id": pub.chapter_id,
        "chapter_number": pub.chapter.chapter_number if pub.chapter is not None else None,
        "platform": pub.platform,
        "title": pub.title,
        "status": pub.status,
        "fanqie_item_id": pub.fanqie_item_id,
        "volume_id": pub.volume_id,
        "volume_name": pub.volume_name,
        "attempts": pub.attempts,
        "error_code": pub.error_code,
        "error_message": pub.error_message,
        "queued_at": iso(pub.queued_at),
        "started_at": iso(pub.started_at),
        "finished_at": iso(pub.finished_at),
        "updated_at": iso(pub.updated_at),
    }


def chapter_summary(chapter: Chapter) -> dict[str, Any]:
    return {
        "id": chapter.id,
        "book_id": chapter.book_id,
        "chapter_number": chapter.chapter_number,
        "title": chapter.title,
        "status": chapter.status,
        "word_count": chapter.word_count,
        "word_count_pass": bool(chapter.word_count_pass),
        "retry_count": chapter.retry_count,
        "last_error": chapter.last_error,
        "summary": chapter.summary,
        "publication": publication_summary(chapter.publication),
    }


def chapter_detail(chapter: Chapter) -> dict[str, Any]:
    data = chapter_summary(chapter)
    data["content_md"] = chapter.content_md or ""
    return data


def job_dict(job: Job, *, book_title: str | None = None, events: list[JobEvent] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": job.id,
        "book_id": job.book_id,
        "status": job.status,
        "pause_requested": bool(job.pause_requested),
        "cancel_requested": bool(job.cancel_requested),
        "plan_approved": bool(job.plan_approved),
        "auto_publish": bool(job.auto_publish),
        "current_stage": job.current_stage,
        "current_chapter": job.current_chapter,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "created_at": iso(job.created_at),
        "started_at": iso(job.started_at),
        "finished_at": iso(job.finished_at),
        "updated_at": iso(job.updated_at),
    }
    if book_title is not None:
        data["book_title"] = book_title
    if events is not None:
        data["events"] = [
            {
                "id": event.id,
                "chapter_number": event.chapter_number,
                "level": event.level,
                "step": event.step,
                "message": event.message,
                "created_at": iso(event.created_at),
            }
            for event in events
        ]
    return data


def latest_job_for_book(db: Session, book_id: int) -> Job | None:
    return db.scalar(
        select(Job).where(Job.book_id == book_id).order_by(Job.id.desc()).limit(1)
    )


def book_progress(db: Session, book: Book) -> dict[str, int]:
    completed = db.scalar(
        select(func.count()).select_from(Chapter).where(
            Chapter.book_id == book.id, Chapter.status == "completed"
        )
    ) or 0
    published = db.scalar(
        select(func.count()).select_from(Publication).where(
            Publication.book_id == book.id, Publication.status == "published"
        )
    ) or 0
    return {
        "completed_chapters": int(completed),
        "published_chapters": int(published),
        "total_chapters": int(book.total_chapters),
    }


def book_list_item(db: Session, book: Book) -> dict[str, Any]:
    data = book_base(book)
    data["progress"] = book_progress(db, book)
    job = latest_job_for_book(db, book.id)
    data["latest_job"] = job_dict(job) if job is not None else None
    return data


def book_detail(db: Session, book: Book) -> dict[str, Any]:
    data = book_base(book)
    data["chapters"] = [chapter_summary(chapter) for chapter in book.chapters]
    job = latest_job_for_book(db, book.id)
    data["latest_job"] = job_dict(job) if job is not None else None
    data["plan"] = {
        "outline": book.outline_json,
        "writing_plan": book.writing_plan_json,
        "calendar": book.calendar_json,
        "outline_md": book.outline_md,
        "characters_md": book.characters_md,
        "style_md": book.style_md,
    }
    return data


def model_roles(db: Session, model_id: int) -> list[str]:
    rows = db.scalars(select(RoleRoute.role).where(RoleRoute.model_id == model_id)).all()
    found = set(rows)
    return [role for role in ROLE_ORDER if role in found]


def model_dict(db: Session, model: LLMModel) -> dict[str, Any]:
    return {
        "id": model.id,
        "name": model.name,
        "provider": model.provider,
        "base_url": model.base_url,
        "model_name": model.model_name,
        "key_hint": model.key_hint or "",
        "has_key": bool(model.api_key_encrypted),
        "context_window": model.context_window,
        "max_output_tokens": model.max_output_tokens,
        "temperature": model.temperature,
        "timeout_seconds": model.timeout_seconds,
        "thinking_effort": model.thinking_effort,
        "enabled": bool(model.enabled),
        "roles": model_roles(db, model.id),
        "created_at": iso(model.created_at),
        "updated_at": iso(model.updated_at),
    }


def routes_payload(db: Session) -> dict[str, Any]:
    routes: dict[str, list[int]] = {role: [] for role in ROLE_ORDER}
    route_entries: dict[str, list[dict[str, Any]]] = {role: [] for role in ROLE_ORDER}
    rows = db.scalars(
        select(RoleRoute).order_by(RoleRoute.role, RoleRoute.priority.asc(), RoleRoute.id.asc())
    ).all()
    for row in rows:
        if row.role not in routes:
            continue
        # routes 保留旧版按模型 ID 去重的调用顺序；route_entries 是带思考挡位的完整路由。
        if row.model_id not in routes[row.role]:
            routes[row.role].append(row.model_id)
        route_entries[row.role].append(
            {
                "model_id": row.model_id,
                "thinking_effort": row.thinking_effort or THINKING_INHERIT,
            }
        )
    return {"roles": list(ROLE_ORDER), "routes": routes, "route_entries": route_entries}
