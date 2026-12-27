from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import begin_write
from ..deps import get_db, require_ready_principal
from ..errors import ApiError
from ..models import (
    Book,
    Chapter,
    Publication,
    chapter_in_current_plan,
    plan_is_current,
    planned_chapter_numbers,
    utcnow,
)
from ..schemas import PublicationRetryRequest, PublishBookRequest
from ..serializers import publication_detail
from ..worker import build_publication

router = APIRouter(
    prefix="/api",
    tags=["发布"],
    dependencies=[Depends(require_ready_principal)],
)

_CONFIRM_MESSAGE = (
    "该章节上次发布结果不明，请先到番茄作家后台核对是否已经发布，"
    "确认未发布后再手动确认重试。"
)


def _wake_publications(request: Request) -> None:
    worker = getattr(request.app.state, "worker", None)
    if worker is not None:
        worker.wake_publications()


def _requeue(pub: Publication, book: Book, chapter: Chapter) -> None:
    fresh = build_publication(book, chapter)
    now = utcnow()
    pub.title = fresh.title
    # 老版本保存的快照可能已经含重复正文；重试前从当前章稿重建并去重，
    # 不改动已完成章稿，也不重发已经成功发布的章节。
    pub.content_text = fresh.content_text
    pub.content_html = fresh.content_html
    pub.status = "queued"
    pub.error_code = None
    pub.error_message = None
    pub.finished_at = None
    pub.queued_at = now
    pub.updated_at = now
    # 手动重试不再归属旧任务；自动任务发布时由 worker 重新绑定。
    pub.job_id = None


def _pub_or_404(db: Session, publication_id: int) -> Publication:
    pub = db.get(Publication, publication_id)
    if pub is None:
        raise ApiError(404, "PUBLICATION_NOT_FOUND", "发布记录不存在或已被删除。")
    return pub


def _ensure_chapter_on_current_plan(book: Book, chapter: Chapter) -> None:
    if not book.plan_approved or not plan_is_current(book):
        raise ApiError(
            409,
            "PLAN_NOT_CURRENT",
            "作品当前没有有效的已批准规划，旧章节不能发布；请重新启动任务生成当前规划。",
        )
    if not chapter_in_current_plan(book, chapter.chapter_number):
        raise ApiError(
            409,
            "CHAPTER_NOT_IN_CURRENT_PLAN",
            f"第 {chapter.chapter_number} 章不属于当前规划，不能发布。",
        )


@router.post("/chapters/{chapter_id}/publish")
def publish_chapter(
    chapter_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    begin_write(db)
    chapter = db.get(Chapter, chapter_id)
    if chapter is None:
        raise ApiError(404, "CHAPTER_NOT_FOUND", "章节不存在或已被删除。")
    book = db.get(Book, chapter.book_id)
    if book is None:
        raise ApiError(404, "BOOK_NOT_FOUND", "作品不存在或已被删除。")
    if chapter.status != "completed":
        raise ApiError(409, "CHAPTER_NOT_READY", "章节尚未写完，不能发布。")
    _ensure_chapter_on_current_plan(book, chapter)
    pub = chapter.publication
    if pub is None:
        new_pub = build_publication(book, chapter, job_id=None)
        db.add(new_pub)
        try:
            db.commit()
        except IntegrityError:
            # 后台任务刚好为同一章节创建了发布记录，返回已有记录即可。
            db.rollback()
            existing = db.scalar(
                select(Publication).where(Publication.chapter_id == chapter_id)
            )
            if existing is None:
                raise ApiError(409, "PUBLICATION_CONFLICT", "发布记录正在创建，请稍后重试。")
            return JSONResponse(publication_detail(existing), status_code=200)
        db.refresh(new_pub)
        _wake_publications(request)
        return JSONResponse(publication_detail(new_pub), status_code=201)
    if pub.status in ("published", "queued", "publishing"):
        return JSONResponse(publication_detail(pub), status_code=200)
    if pub.status == "needs_attention":
        raise ApiError(409, "CONFIRMATION_REQUIRED", _CONFIRM_MESSAGE, extra={"requires_confirmation": True})
    _requeue(pub, book, chapter)
    db.commit()
    db.refresh(pub)
    _wake_publications(request)
    return JSONResponse(publication_detail(pub), status_code=200)


@router.post("/publications/{publication_id}/retry")
def retry_publication(
    publication_id: int,
    request: Request,
    payload: PublicationRetryRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> dict:
    begin_write(db)
    pub = _pub_or_404(db, publication_id)
    if pub.status == "published":
        raise ApiError(409, "ALREADY_PUBLISHED", "该章节已发布成功，无需重试。")
    if pub.status in ("queued", "publishing"):
        return publication_detail(pub)
    if pub.status == "needs_attention" and not (payload is not None and payload.confirm_unknown):
        raise ApiError(
            409,
            "CONFIRMATION_REQUIRED",
            _CONFIRM_MESSAGE,
            extra={"requires_confirmation": True},
        )
    chapter = db.get(Chapter, pub.chapter_id)
    if chapter is None or chapter.status != "completed":
        raise ApiError(409, "CHAPTER_NOT_READY", "章节尚未写完，不能发布。")
    book = db.get(Book, pub.book_id)
    if book is None or chapter.book_id != book.id:
        raise ApiError(409, "CHAPTER_NOT_IN_CURRENT_PLAN", "章节所属作品已变化，不能重试发布。")
    _ensure_chapter_on_current_plan(book, chapter)
    _requeue(pub, book, chapter)
    db.commit()
    db.refresh(pub)
    _wake_publications(request)
    return publication_detail(pub)


@router.post("/books/{book_id}/publish")
def publish_book(
    book_id: int,
    request: Request,
    payload: PublishBookRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> dict:
    begin_write(db)
    book = db.get(Book, book_id)
    if book is None:
        raise ApiError(404, "BOOK_NOT_FOUND", "作品不存在或已被删除。")
    allowed_numbers = (
        planned_chapter_numbers(book)
        if book.plan_approved and plan_is_current(book)
        else []
    )
    allowed_set = set(allowed_numbers)
    by_number = {
        chapter.chapter_number: chapter
        for chapter in book.chapters
        if chapter.chapter_number in allowed_set
    }
    ordered = sorted(by_number.values(), key=lambda item: item.chapter_number)
    if payload is not None and payload.chapter_numbers is not None:
        targets: list[Chapter] = []
        for number in payload.chapter_numbers:
            chapter = by_number.get(number)
            if chapter is None:
                if any(item.chapter_number == number for item in book.chapters):
                    raise ApiError(
                        409,
                        "CHAPTER_NOT_IN_CURRENT_PLAN",
                        f"第 {number} 章不属于当前规划，不能发布。",
                    )
                raise ApiError(404, "CHAPTER_NOT_FOUND", f"第 {number} 章不存在。")
            if chapter.status != "completed":
                raise ApiError(409, "CHAPTER_NOT_READY", f"第 {number} 章尚未写完，不能发布。")
            targets.append(chapter)
    else:
        targets = [chapter for chapter in ordered if chapter.status == "completed"]
    queued: list[Publication] = []
    changed = False
    for chapter in targets:
        pub = chapter.publication
        if pub is None:
            candidate = build_publication(book, chapter, job_id=None)
            db.add(candidate)
            try:
                db.commit()
            except IntegrityError:
                # 后台任务同时创建了发布记录：重新读取后按实际状态决定是否排队。
                db.rollback()
                pub = db.scalar(
                    select(Publication).where(Publication.chapter_id == chapter.id)
                )
            else:
                db.refresh(candidate)
                queued.append(candidate)
                changed = True
                continue
        if pub is None:
            continue
        # 已发布成功、已排队或结果待核对的记录不会在这里被自动重试。
        if pub.status in ("published", "queued", "publishing", "needs_attention"):
            continue
        _requeue(pub, book, chapter)
        db.commit()
        db.refresh(pub)
        queued.append(pub)
        changed = True
    if changed:
        _wake_publications(request)
    return {"queued": [publication_detail(pub) for pub in queued]}
