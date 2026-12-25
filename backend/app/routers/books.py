from __future__ import annotations

import shutil
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..constants import ACTIVE_JOB_STATUSES, ROLES
from ..deps import get_app_settings, get_db, require_ready_principal
from ..errors import ApiError
from ..models import Book, Chapter, Job, JobEvent, Publication, utcnow
from ..schemas import BookInput, BookUpdate
from ..serializers import (
    book_detail,
    book_list_item,
    chapter_detail,
    job_dict,
)
from ..services.llm import resolve_models_for_role

router = APIRouter(
    prefix="/api",
    tags=["书籍与任务"],
    dependencies=[Depends(require_ready_principal)],
)


def _book_or_404(db: Session, book_id: int) -> Book:
    book = db.get(Book, book_id)
    if book is None:
        raise ApiError(404, "BOOK_NOT_FOUND", "作品不存在或已被删除。")
    return book


def _job_or_404(db: Session, job_id: int) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise ApiError(404, "JOB_NOT_FOUND", "任务不存在或已被删除。")
    return job


def _has_active_job(db: Session, book_id: int) -> bool:
    return (
        db.scalar(
            select(Job.id)
            .where(Job.book_id == book_id, Job.status.in_(ACTIVE_JOB_STATUSES))
            .limit(1)
        )
        is not None
    )


def _ensure_no_active_job(db: Session, book: Book) -> None:
    if _has_active_job(db, book.id):
        raise ApiError(
            409,
            "JOB_ACTIVE",
            "该作品有进行中的任务，请先等待任务完成或取消任务后再操作。",
        )


def _add_event(
    db: Session,
    job_id: int,
    level: str,
    step: str,
    message: str,
) -> None:
    db.add(JobEvent(job_id=job_id, level=level, step=step, message=message))


def _wake_jobs(request: Request) -> None:
    worker = getattr(request.app.state, "worker", None)
    if worker is not None:
        worker.wake_jobs()


def _refresh_job(db: Session, job_id: int) -> Job:
    db.expire_all()
    return _job_or_404(db, job_id)


@router.get("/books")
def list_books(db: Session = Depends(get_db)) -> list[dict]:
    books = db.scalars(
        select(Book).order_by(Book.updated_at.desc(), Book.id.desc())
    ).all()
    return [book_list_item(db, book) for book in books]


@router.post("/books", status_code=201)
def create_book(payload: BookInput, db: Session = Depends(get_db)) -> JSONResponse:
    data = payload.model_dump()
    requested_min = int(data["min_words_per_chapter"])
    target = int(data["target_words_per_chapter"])
    data["min_words_per_chapter"] = (
        int(target * 0.8) if requested_min == 0 else requested_min
    )
    book = Book(**data, status="draft")
    db.add(book)
    db.commit()
    db.refresh(book)
    return JSONResponse(book_detail(db, book), status_code=201)


@router.get("/books/{book_id}")
def get_book(book_id: int, db: Session = Depends(get_db)) -> dict:
    book = _book_or_404(db, book_id)
    return book_detail(db, book)


@router.patch("/books/{book_id}")
def update_book(
    book_id: int,
    payload: BookUpdate,
    db: Session = Depends(get_db),
) -> dict:
    book = _book_or_404(db, book_id)
    _ensure_no_active_job(db, book)
    fields = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    current_target = int(book.target_words_per_chapter)
    current_min = int(book.min_words_per_chapter)
    target = int(fields.get("target_words_per_chapter", current_target))
    old_derived = int(current_target * 0.8)
    if "min_words_per_chapter" in fields:
        requested = int(fields["min_words_per_chapter"])
        if requested == 0:
            new_min = int(target * 0.8)
        elif requested < 1000 or requested > target:
            raise ApiError(
                400,
                "INVALID_WORD_COUNT",
                "每章最低字数必须为 0（按目标字数的 80% 自动计算），"
                "或在 1000 到每章目标字数之间。",
            )
        else:
            new_min = requested
    elif target != current_target and current_min == old_derived:
        new_min = int(target * 0.8)
    else:
        new_min = current_min
        if new_min > target:
            raise ApiError(
                400,
                "INVALID_WORD_COUNT",
                f"每章最低字数（{new_min}）不能高于每章目标字数（{target}）。",
            )
    fields["min_words_per_chapter"] = new_min
    if "platform_labels" in fields:
        fields["platform_labels"] = [
            {"id": str(item["id"]), "name": str(item.get("name", ""))}
            for item in fields["platform_labels"]
        ]
    for key, value in fields.items():
        setattr(book, key, value)
    book.updated_at = utcnow()
    db.commit()
    db.refresh(book)
    return book_detail(db, book)


@router.delete("/books/{book_id}")
def delete_book(
    book_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    book = _book_or_404(db, book_id)
    _ensure_no_active_job(db, book)
    settings = get_app_settings(request)
    db.delete(book)
    db.commit()
    # 数据库记录删除成功后再尽力清理工作区文件。
    try:
        shutil.rmtree(settings.workspaces_root / f"book-{book_id}", ignore_errors=True)
    except OSError:
        pass
    return {"ok": True}


@router.get("/books/{book_id}/chapters/{chapter_number}")
def get_chapter(
    book_id: int,
    chapter_number: int,
    db: Session = Depends(get_db),
) -> dict:
    _book_or_404(db, book_id)
    chapter = db.scalar(
        select(Chapter).where(
            Chapter.book_id == book_id, Chapter.chapter_number == chapter_number
        )
    )
    if chapter is None:
        raise ApiError(404, "CHAPTER_NOT_FOUND", "章节不存在或规划尚未生成。")
    return chapter_detail(chapter)


@router.post("/books/{book_id}/jobs", status_code=201)
def create_job(
    book_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    book = _book_or_404(db, book_id)
    _ensure_no_active_job(db, book)
    missing = [
        ROLES[role]["label"]
        for role in ("planner", "writer")
        if not resolve_models_for_role(db, role)
    ]
    if missing:
        raise ApiError(
            400,
            "MODEL_NOT_CONFIGURED",
            "请先在模型设置中为以下角色配置并启用可用模型："
            + "、".join(missing)
            + "。",
        )
    job = Job(
        book_id=book.id,
        status="queued",
        auto_publish=bool(book.auto_publish),
        plan_approved=bool(book.plan_approved),
        current_stage="等待开始",
        pause_requested=False,
        cancel_requested=False,
    )
    book.status = "queued"
    book.updated_at = utcnow()
    db.add(job)
    db.commit()
    db.refresh(job)
    _wake_jobs(request)
    return JSONResponse(job_dict(job, book_title=book.title), status_code=201)


@router.get("/jobs")
def list_jobs(
    scope: Literal["all", "active"] = Query(default="all"),
    limit: int = Query(default=80, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[dict]:
    stmt = select(Job, Book.title).join(Book, Job.book_id == Book.id)
    if scope == "active":
        stmt = stmt.where(Job.status.in_(ACTIVE_JOB_STATUSES))
    stmt = stmt.order_by(Job.id.desc()).limit(limit)
    return [
        job_dict(job, book_title=title) for job, title in db.execute(stmt).all()
    ]


@router.get("/jobs/{job_id}")
def get_job(job_id: int, db: Session = Depends(get_db)) -> dict:
    job = _job_or_404(db, job_id)
    book = db.get(Book, job.book_id)
    events = list(
        db.scalars(
            select(JobEvent)
            .where(JobEvent.job_id == job.id)
            .order_by(JobEvent.id.asc())
        ).all()
    )
    return job_dict(job, book_title=book.title if book is not None else None, events=events)


@router.post("/jobs/{job_id}/pause")
def pause_job(job_id: int, db: Session = Depends(get_db)) -> dict:
    job = _job_or_404(db, job_id)
    now = utcnow()
    if job.status == "queued":
        result = db.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == "queued")
            .values(
                status="paused",
                pause_requested=False,
                current_stage="已暂停",
                updated_at=now,
            )
        )
        if result.rowcount:
            book = db.get(Book, job.book_id)
            if book is not None:
                book.status = "paused"
                book.updated_at = now
            _add_event(db, job_id, "info", "system", "任务已暂停，可从检查点继续。")
            db.commit()
            job = _refresh_job(db, job_id)
            book = db.get(Book, job.book_id)
            return job_dict(job, book_title=book.title if book is not None else None)
        # 排队期间被后台线程领取，按执行中任务处理。
        job = _refresh_job(db, job_id)
    if job.status == "running":
        if job.cancel_requested:
            raise ApiError(409, "INVALID_JOB_STATE", "任务正在停止，无法暂停。")
        result = db.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == "running")
            .values(pause_requested=True, updated_at=now)
        )
        if not result.rowcount:
            raise ApiError(409, "INVALID_JOB_STATE", "任务状态已变化，请刷新后重试。")
        _add_event(
            db, job_id, "info", "system", "已收到暂停请求，将在当前步骤完成后暂停。"
        )
        db.commit()
        job = _refresh_job(db, job_id)
        book = db.get(Book, job.book_id)
        return job_dict(job, book_title=book.title if book is not None else None)
    raise ApiError(409, "INVALID_JOB_STATE", "只有排队中或执行中的任务可以暂停。")


@router.post("/jobs/{job_id}/resume")
def resume_job(job_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    job = _job_or_404(db, job_id)
    if job.status != "paused":
        raise ApiError(409, "INVALID_JOB_STATE", "只有已暂停的任务可以继续。")
    now = utcnow()
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == "paused")
        .values(
            status="queued",
            pause_requested=False,
            current_stage="已重新排队",
            updated_at=now,
        )
    )
    if not result.rowcount:
        raise ApiError(409, "INVALID_JOB_STATE", "任务状态已变化，请刷新后重试。")
    book = db.get(Book, job.book_id)
    if book is not None:
        book.status = "queued"
        book.updated_at = now
    _add_event(db, job_id, "info", "system", "任务已继续，重新排队等待执行。")
    db.commit()
    job = _refresh_job(db, job_id)
    book = db.get(Book, job.book_id)
    _wake_jobs(request)
    return job_dict(job, book_title=book.title if book is not None else None)


@router.post("/jobs/{job_id}/approve-plan")
def approve_plan(job_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    job = _job_or_404(db, job_id)
    if job.status != "waiting_approval":
        raise ApiError(409, "INVALID_JOB_STATE", "只有等待确认规划的任务可以确认规划。")
    now = utcnow()
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == "waiting_approval")
        .values(
            status="queued",
            plan_approved=True,
            current_stage="规划已确认，等待继续",
            updated_at=now,
        )
    )
    if not result.rowcount:
        raise ApiError(409, "INVALID_JOB_STATE", "任务状态已变化，请刷新后重试。")
    book = db.get(Book, job.book_id)
    if book is not None:
        book.plan_approved = True
        book.status = "queued"
        book.updated_at = now
    _add_event(db, job_id, "info", "plan", "用户已确认规划，任务重新排队。")
    db.commit()
    job = _refresh_job(db, job_id)
    book = db.get(Book, job.book_id)
    _wake_jobs(request)
    return job_dict(job, book_title=book.title if book is not None else None)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, db: Session = Depends(get_db)) -> dict:
    job = _job_or_404(db, job_id)
    now = utcnow()
    if job.status in ("queued", "waiting_approval", "paused"):
        result = db.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.status.in_(("queued", "waiting_approval", "paused")),
            )
            .values(
                status="cancelled",
                cancel_requested=True,
                pause_requested=False,
                current_stage="已取消",
                finished_at=now,
                updated_at=now,
            )
        )
        if result.rowcount:
            book = db.get(Book, job.book_id)
            if book is not None:
                book.status = "cancelled"
                book.updated_at = now
            queued_pubs = db.scalars(
                select(Publication).where(
                    Publication.job_id == job_id, Publication.status == "queued"
                )
            ).all()
            for pub in queued_pubs:
                pub.status = "cancelled"
                pub.error_code = "JOB_CANCELLED"
                pub.error_message = "任务已取消，尚未开始的发布未执行。"
                pub.finished_at = now
                pub.updated_at = now
            _add_event(
                db, job_id, "warning", "system", "任务已取消，已生成的章节与检查点保留。"
            )
            db.commit()
            job = _refresh_job(db, job_id)
            book = db.get(Book, job.book_id)
            return job_dict(job, book_title=book.title if book is not None else None)
        job = _refresh_job(db, job_id)
    if job.status == "running":
        if job.cancel_requested:
            book = db.get(Book, job.book_id)
            return job_dict(job, book_title=book.title if book is not None else None)
        result = db.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == "running")
            .values(cancel_requested=True, updated_at=now)
        )
        if not result.rowcount:
            raise ApiError(409, "INVALID_JOB_STATE", "任务状态已变化，请刷新后重试。")
        _add_event(
            db,
            job_id,
            "warning",
            "system",
            "已收到取消请求，将在当前步骤完成后停止，已生成内容会保留。",
        )
        db.commit()
        job = _refresh_job(db, job_id)
        book = db.get(Book, job.book_id)
        return job_dict(job, book_title=book.title if book is not None else None)
    raise ApiError(409, "INVALID_JOB_STATE", "该任务当前状态不能取消。")
