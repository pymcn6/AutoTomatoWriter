from __future__ import annotations

import shutil
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..constants import ACTIVE_JOB_STATUSES, ROLES
from ..db import begin_write
from ..deps import get_app_settings, get_db, require_ready_principal
from ..errors import ApiError
from ..models import (
    PLAN_INPUT_FIELDS,
    PLAN_WORD_COUNT_FIELDS,
    Book,
    Chapter,
    Job,
    JobEvent,
    Publication,
    plan_input_digest,
    plan_is_current,
    utcnow,
)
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


def _active_job(db: Session, book_id: int) -> Job | None:
    return db.scalar(
        select(Job)
        .where(Job.book_id == book_id, Job.status.in_(ACTIVE_JOB_STATUSES))
        .limit(1)
    )


def _has_active_job(db: Session, book_id: int) -> bool:
    return _active_job(db, book_id) is not None


def _ensure_no_active_job(db: Session, book: Book) -> None:
    if _has_active_job(db, book.id):
        raise ApiError(
            409,
            "JOB_ACTIVE",
            "该作品有进行中的任务，请先等待任务完成或取消任务后再操作。",
        )


def _publications_for_book(db: Session, book_id: int) -> list[Publication]:
    return list(
        db.scalars(
            select(Publication)
            .where(Publication.book_id == book_id)
            .order_by(Publication.id.asc())
        ).all()
    )


def _ensure_no_patch_blocking_publication(
    db: Session, book: Book, *, content_change: bool
) -> None:
    publications = _publications_for_book(db, book.id)
    if any(pub.status in ("queued", "publishing") for pub in publications):
        raise ApiError(
            409,
            "PUBLICATION_ACTIVE",
            "该作品有排队中或发布中的发布记录，请等待发布结果后再修改作品设置。",
        )
    if any(pub.status == "needs_attention" for pub in publications):
        raise ApiError(
            409,
            "PUBLICATION_NEEDS_ATTENTION",
            "该作品有结果待核对的发布记录，请先到番茄作家后台核对并处理后再修改作品设置。",
        )
    if content_change and (
        book.fanqie_book_id
        or any(
            pub.status == "published" or pub.fanqie_item_id or pub.volume_id
            for pub in publications
        )
    ):
        raise ApiError(
            409,
            "BOOK_HAS_PUBLISHED_CHAPTERS",
            "作品已有远端发布记录。修改书名、设定、章数等正文相关设置会使本地内容与远端不一致，"
            "当前不能修改；请先保留已发布记录并按需新建作品。",
        )


def _invalidate_book_content(db: Session, book: Book) -> None:
    """作废旧规划与旧章节，确保新任务只能按新输入重新规划和写作。"""
    had_content = bool(
        book.outline_json
        or book.plan_input_hash
        or book.writing_plan_json
        or book.calendar_json
        or book.chapters
    )
    for chapter in list(book.chapters):
        db.delete(chapter)
    db.flush()
    db.expire(book, ["chapters"])
    book.plan_approved = False
    book.plan_input_hash = None
    for old_job in list(book.jobs):
        old_job.plan_approved = False
        old_job.plan_input_hash = None
    book.outline_json = None
    book.writing_plan_json = None
    book.calendar_json = None
    book.plan_md = ""
    book.outline_md = ""
    book.characters_md = ""
    book.style_md = ""
    book.style_calibration_md = ""
    if had_content:
        book.status = "draft"
        book.completed_at = None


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
    begin_write(db)
    book = _book_or_404(db, book_id)
    active_job = _active_job(db, book.id)
    if active_job is not None and active_job.status != "paused":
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
        elif requested > target:
            raise ApiError(
                400,
                "INVALID_WORD_COUNT",
                "每章最低字数必须为 0（按目标字数的 80% 自动计算），"
                "或不能高于每章目标字数。",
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
        normalized_labels: list[dict[str, str]] = []
        for item in fields["platform_labels"]:
            label = {
                "id": str(item["id"]),
                "name": str(item.get("name", "")),
            }
            for key in ("group_id", "group_name"):
                if item.get(key):
                    label[key] = str(item[key])
            normalized_labels.append(label)
        fields["platform_labels"] = normalized_labels
    content_change = any(
        key in fields and getattr(book, key) != fields[key]
        for key in PLAN_INPUT_FIELDS
    )
    changed_plan_fields = {
        key
        for key in PLAN_INPUT_FIELDS
        if key in fields and getattr(book, key) != fields[key]
    }
    publication_content_change = content_change
    if active_job is not None:
        # 只有稳定暂停（不是运行中等待落检查点）才允许编辑。运行中的请求
        # 可能仍在写入章节；先完成暂停，HTTP 会返回明确的 JOB_ACTIVE。
        locked_fields = changed_plan_fields - set(PLAN_WORD_COUNT_FIELDS)
        if locked_fields:
            raise ApiError(
                409,
                "PLAN_LOCKED_WHILE_PAUSED",
                "任务已暂停且已有写作规划，不能修改会影响大纲和已写正文的设定"
                "（书名、简介、类型、读者频向、设定、总章数、签约方式等）。"
                "可以调整每章字数、自动发布或平台分类、标签和主角名；"
                "如需大改故事设定，请保留已写内容并新建作品。",
            )
        # 篇幅是后续写作参数，不会改写已发布正文的结构或设定；即使已有
        # 远端发布记录，暂停时仍可调整。其他规划字段在上方已被拒绝。
        publication_content_change = bool(locked_fields)
    _ensure_no_patch_blocking_publication(
        db, book, content_change=publication_content_change
    )
    previous_plan_hash = book.plan_input_hash
    previous_plan_current = plan_is_current(book)
    for key, value in fields.items():
        setattr(book, key, value)
    if content_change:
        if active_job is not None:
            # 暂停编辑只放行 PLAN_WORD_COUNT_FIELDS。字数上下限是后续写作
            # 提示词和字数校验使用的运行时参数，大纲、人物、章数均未变。
            # 把仍然有效的原规划明确重锚到新篇幅设置，保留已有章节和审批；
            # 若进入编辑前摘要就已失效，则不作重锚，继续交给正常安全栅栏。
            if previous_plan_current and book.plan_approved:
                new_hash = plan_input_digest(book)
                book.plan_input_hash = new_hash
                if (
                    active_job.plan_approved
                    and active_job.plan_input_hash == previous_plan_hash
                ):
                    active_job.plan_input_hash = new_hash
        else:
            _invalidate_book_content(db, book)
    if active_job is not None and "auto_publish" in fields:
        # 自动发布沿用任务快照；暂停期间修改后要让恢复执行立即采用新值。
        active_job.auto_publish = bool(fields["auto_publish"])
    book.updated_at = utcnow()
    db.commit()
    db.refresh(book)
    db.expire(book, ["chapters"])
    return book_detail(db, book)


@router.delete("/books/{book_id}")
def delete_book(
    book_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    begin_write(db)
    book = _book_or_404(db, book_id)
    _ensure_no_active_job(db, book)
    publications = _publications_for_book(db, book.id)
    if any(pub.status in ("queued", "publishing") for pub in publications):
        raise ApiError(
            409,
            "PUBLICATION_ACTIVE",
            "该作品有排队中或发布中的发布记录，可能已经或正在操作远端，当前不能删除。",
        )
    if any(pub.status == "needs_attention" for pub in publications):
        raise ApiError(
            409,
            "PUBLICATION_NEEDS_ATTENTION",
            "该作品有发布结果待人工核对的记录，请先核对远端状态并处理后再删除。",
        )
    if (
        book.fanqie_book_id
        or any(
            pub.status == "published" or pub.fanqie_item_id or pub.volume_id
            for pub in publications
        )
    ):
        raise ApiError(
            409,
            "PUBLICATION_EXISTS",
            "该作品已经产生远端发布记录，删除本地作品会丢失远端作品/章节对应关系，当前不能删除。",
        )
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
    begin_write(db)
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
    current_plan = plan_is_current(book)
    approved = bool(book.plan_approved and current_plan)
    if book.plan_approved and not current_plan:
        book.plan_approved = False
    job = Job(
        book_id=book.id,
        status="queued",
        auto_publish=bool(book.auto_publish),
        plan_approved=approved,
        plan_input_hash=book.plan_input_hash if approved else None,
        current_stage="等待开始",
        pause_requested=False,
        cancel_requested=False,
    )
    book.status = "queued"
    book.updated_at = utcnow()
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if _has_active_job(db, book_id):
            raise ApiError(
                409,
                "JOB_ACTIVE",
                "该作品已有进行中的任务（并发创建已被数据库唯一约束拦截），请刷新后查看。",
            )
        raise ApiError(409, "JOB_CONFLICT", "任务创建发生并发冲突，请刷新后重试。")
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
    begin_write(db)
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
    begin_write(db)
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
    begin_write(db)
    job = _job_or_404(db, job_id)
    if job.status != "waiting_approval":
        raise ApiError(409, "INVALID_JOB_STATE", "只有等待确认规划的任务可以确认规划。")
    book = db.get(Book, job.book_id)
    if book is None or not plan_is_current(book):
        job.plan_approved = False
        job.plan_input_hash = None
        if book is not None:
            book.plan_approved = False
        db.commit()
        raise ApiError(
            409,
            "PLAN_STALE",
            "规划对应的作品设定已变化或规划不完整，旧规划已失效，请取消本任务后重新启动。",
        )
    now = utcnow()
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == "waiting_approval")
        .values(
            status="queued",
            plan_approved=True,
            plan_input_hash=book.plan_input_hash,
            current_stage="规划已确认，等待继续",
            updated_at=now,
        )
    )
    if not result.rowcount:
        raise ApiError(409, "INVALID_JOB_STATE", "任务状态已变化，请刷新后重试。")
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
    begin_write(db)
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
        queued_pubs = db.scalars(
            select(Publication).where(
                Publication.job_id == job_id, Publication.status == "queued"
            )
        ).all()
        for pub in queued_pubs:
            pub.status = "cancelled"
            pub.error_code = "JOB_CANCELLED"
            pub.error_message = "任务已请求取消，尚未开始的发布未执行。"
            pub.finished_at = now
            pub.updated_at = now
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
