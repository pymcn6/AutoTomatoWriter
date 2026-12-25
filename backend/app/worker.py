from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Callable, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .constants import ROLES
from .errors import ServiceError
from .models import Book, Chapter, Job, JobEvent, LLMModel, Publication, utcnow
from .rules import RuleService, RuleSet
from .services.fanqie import (
    FanqieAccountService,
    FanqieCredentials,
    FanqieService,
    chapter_markdown_to_plain_text,
    plain_text_to_html,
)
from .services.llm import LLMResult, LLMService, resolve_models_for_role
from .services.novel import (
    CalendarOutline,
    ChapterNotes,
    ChapterSummary,
    DraftPayload,
    DraftRevision,
    StoryPlan,
    book_title_for_platform,
    chapter_relative_path,
    chapter_title_for_platform,
    clean_title,
    parse_model,
    render_chapter,
    summary_to_row,
    validate_story_plan,
    write_json_atomic,
)
from .services.prompts import (
    calendar_messages,
    expand_messages,
    planning_messages,
    repair_messages,
    summary_messages,
    writer_messages,
)
from .services.wordcount import WordCountResult, WordCountService
from .services.workspaces import WorkspaceService

logger = logging.getLogger(__name__)

SessionFactory = sessionmaker[Session]
FanqieFactory = Callable[[RuleSet, FanqieCredentials], FanqieService]

_UNCERTAIN_CREATE_CODES = {
    "FANQIE_TIMEOUT",
    "FANQIE_NETWORK_ERROR",
    "FANQIE_HTTP_ERROR",
    "FANQIE_NON_JSON",
    "FANQIE_MALFORMED_RESPONSE",
    "FANQIE_RATE_LIMITED",
}


def build_publication(book: Book, chapter: Chapter, *, job_id: int | None = None) -> Publication:
    """为已写完的章节生成发布快照，供后台发布器与手动发布接口共用。"""
    plain = chapter_markdown_to_plain_text(chapter.content_md or "")
    return Publication(
        book_id=book.id,
        chapter_id=chapter.id,
        platform="fanqie",
        title=chapter_title_for_platform(chapter.title),
        content_text=plain,
        content_html=plain_text_to_html(plain),
        status="queued",
        job_id=job_id,
        attempts=0,
        queued_at=utcnow(),
    )


class JobWorker:
    """单进程后台执行器：写作任务循环与发布循环各自串行领取任务，状态全部写入数据库。"""

    def __init__(
        self,
        settings: Settings,
        session_factory: SessionFactory,
        llm_service: LLMService,
        workspace_service: WorkspaceService,
        rule_service: RuleService,
        fanqie_account: FanqieAccountService,
        *,
        fanqie_factory: FanqieFactory | None = None,
        word_count_service: WordCountService | None = None,
        poll_interval: float = 0.25,
        max_word_count_retries: int = 3,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.llm = llm_service
        self.workspace = workspace_service
        self.rules = rule_service
        self.fanqie_account = fanqie_account
        self.fanqie_factory: FanqieFactory = fanqie_factory or (
            lambda rules, credentials: FanqieService(settings, rules, credentials)
        )
        self.wordcount = word_count_service or WordCountService(settings)
        self.poll_interval = max(0.02, float(poll_interval))
        self.max_word_count_retries = max(0, int(max_word_count_retries))
        self._job_wake = asyncio.Event()
        self._pub_wake = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._stopping = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self.active_job_id: int | None = None

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if self._tasks:
            return
        self._stopping = False
        self._loop = asyncio.get_running_loop()
        self._tasks = [
            asyncio.create_task(self._job_loop(), name="autotomato-jobs"),
            asyncio.create_task(self._publication_loop(), name="autotomato-publications"),
        ]

    async def stop(self) -> None:
        self._stopping = True
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._loop = None
        self.active_job_id = None

    def _wake(self, event: asyncio.Event) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            event.set()
            return
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            event.set()
        else:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                event.set()

    def wake_jobs(self) -> None:
        self._wake(self._job_wake)

    def wake_publications(self) -> None:
        self._wake(self._pub_wake)

    async def _wait_for_wake(self, event: asyncio.Event) -> None:
        event.clear()
        try:
            await asyncio.wait_for(event.wait(), timeout=self.poll_interval)
        except asyncio.TimeoutError:
            return

    def recover(self) -> None:
        """服务启动时修复被中断的状态：执行中的任务重新排队，结果不明的发布转人工核对。"""
        now = utcnow()
        with self.session_factory() as db:
            jobs = db.scalars(select(Job).where(Job.status == "running").order_by(Job.id.asc())).all()
            for job in jobs:
                book = db.get(Book, job.book_id)
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.current_stage = "已取消"
                    job.finished_at = now
                    job.pause_requested = False
                    if book is not None:
                        book.status = "cancelled"
                    self._cancel_queued_publications(db, job.id, now)
                    db.add(
                        JobEvent(
                            job_id=job.id,
                            level="warning",
                            step="system",
                            message="服务重启时发现取消请求，任务已取消，已生成的章节与检查点保留。",
                        )
                    )
                else:
                    job.status = "queued"
                    job.current_stage = "服务重启，已重新排队"
                    job.pause_requested = False
                    if book is not None:
                        book.status = "queued"
                    db.add(
                        JobEvent(
                            job_id=job.id,
                            level="warning",
                            step="system",
                            message="服务重启，任务已从最近的检查点重新排队。",
                        )
                    )
            publications = db.scalars(
                select(Publication).where(Publication.status == "publishing")
            ).all()
            for pub in publications:
                pub.status = "needs_attention"
                pub.error_code = "PUBLISH_INTERRUPTED"
                pub.error_message = (
                    "服务在发布过程中重启，无法确认番茄是否已接收本章。"
                    "请先到番茄作家后台核对章节状态，再确认重试。"
                )
                pub.finished_at = now
            db.commit()

    # ------------------------------------------------------------------ 循环
    async def _job_loop(self) -> None:
        while not self._stopping:
            try:
                job_id = self._claim_next_job()
                if job_id is None:
                    await self._wait_for_wake(self._job_wake)
                    continue
                self.active_job_id = job_id
                try:
                    await self._run_job(job_id)
                finally:
                    self.active_job_id = None
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("写作任务循环发生异常")
                await asyncio.sleep(self.poll_interval)

    async def _publication_loop(self) -> None:
        while not self._stopping:
            try:
                pub_id = self._claim_next_publication()
                if pub_id is None:
                    await self._wait_for_wake(self._pub_wake)
                    continue
                await self._publish_one(pub_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("发布循环发生异常")
                await asyncio.sleep(self.poll_interval)

    def _cancel_queued_publications(self, db: Session, job_id: int, now: Any) -> None:
        rows = db.scalars(
            select(Publication).where(
                Publication.job_id == job_id, Publication.status == "queued"
            )
        ).all()
        for pub in rows:
            pub.status = "cancelled"
            pub.error_code = "JOB_CANCELLED"
            pub.error_message = "任务已取消，本次发布未执行。"
            pub.finished_at = now

    def _claim_next_job(self) -> int | None:
        with self.session_factory() as db:
            while True:
                job = db.scalar(
                    select(Job).where(Job.status == "queued").order_by(Job.id.asc()).limit(1)
                )
                if job is None:
                    return None
                book = db.get(Book, job.book_id)
                if book is None or job.cancel_requested:
                    now = utcnow()
                    job.status = "cancelled"
                    job.current_stage = "已取消"
                    job.finished_at = now
                    job.pause_requested = False
                    if book is not None:
                        book.status = "cancelled"
                    self._cancel_queued_publications(db, job.id, now)
                    db.commit()
                    continue
                job.status = "running"
                job.started_at = job.started_at or utcnow()
                job.finished_at = None
                job.error_code = None
                job.error_message = None
                job.pause_requested = False
                job.plan_approved = bool(job.plan_approved or book.plan_approved)
                book.status = (
                    "writing"
                    if job.plan_approved and book.outline_json and len((book.outline_json or {}).get("chapters") or []) == book.total_chapters
                    else "planning"
                )
                db.commit()
                return job.id

    def _claim_next_publication(self) -> int | None:
        with self.session_factory() as db:
            while True:
                pub = db.scalar(
                    select(Publication)
                    .where(Publication.status == "queued")
                    .order_by(Publication.id.asc())
                    .limit(1)
                )
                if pub is None:
                    return None
                chapter = db.get(Chapter, pub.chapter_id)
                job = db.get(Job, pub.job_id) if pub.job_id else None
                now = utcnow()
                if chapter is None or chapter.status != "completed":
                    pub.status = "failed"
                    pub.error_code = "CHAPTER_NOT_READY"
                    pub.error_message = "章节尚未写完，无法发布。"
                    pub.finished_at = now
                    if job is not None:
                        db.add(
                            JobEvent(
                                job_id=job.id,
                                chapter_number=chapter.chapter_number if chapter is not None else None,
                                level="error",
                                step="publish",
                                message="章节尚未写完，无法发布。",
                            )
                        )
                    db.commit()
                    continue
                if job is not None and job.status == "cancelled":
                    pub.status = "cancelled"
                    pub.error_code = "JOB_CANCELLED"
                    pub.error_message = "任务已取消，本次发布未执行。"
                    pub.finished_at = now
                    db.commit()
                    continue
                pub.status = "publishing"
                pub.attempts = int(pub.attempts or 0) + 1
                pub.started_at = now
                pub.finished_at = None
                pub.error_code = None
                pub.error_message = None
                if job is not None and job.status == "running":
                    db.add(
                        JobEvent(
                            job_id=job.id,
                            chapter_number=chapter.chapter_number,
                            level="info",
                            step="publish",
                            message=f"开始发布第{chapter.chapter_number}章到番茄（第 {pub.attempts} 次尝试）。",
                        )
                    )
                db.commit()
                return pub.id

    # ------------------------------------------------------------------ 小工具
    @staticmethod
    def _get_chapter(db: Session, book_id: int, number: int) -> Chapter | None:
        return db.scalar(
            select(Chapter).where(
                Chapter.book_id == book_id, Chapter.chapter_number == number
            )
        )

    def _log_event(
        self,
        job_id: int,
        step: str,
        message: str,
        *,
        level: str = "info",
        chapter_number: int | None = None,
    ) -> None:
        try:
            with self.session_factory() as db:
                job = db.get(Job, job_id)
                if job is None:
                    return
                db.add(
                    JobEvent(
                        job_id=job_id,
                        chapter_number=chapter_number,
                        level=level,
                        step=step,
                        message=message,
                    )
                )
                job.updated_at = utcnow()
                db.commit()
        except Exception:
            logger.exception("写入任务 %s 的事件失败", job_id)

    def _update_job(self, job_id: int, **fields: Any) -> None:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
            for key, value in fields.items():
                setattr(job, key, value)
            db.commit()

    def _fail_job(self, job_id: int, code: str, message: str) -> None:
        try:
            with self.session_factory() as db:
                job = db.get(Job, job_id)
                if job is None or job.status != "running":
                    return
                job.status = "failed"
                job.error_code = (code or "WORKER_ERROR")[:80]
                job.error_message = message
                job.current_stage = "执行失败"
                job.pause_requested = False
                job.finished_at = utcnow()
                book = db.get(Book, job.book_id)
                if book is not None:
                    book.status = "failed"
                db.add(
                    JobEvent(
                        job_id=job_id,
                        chapter_number=job.current_chapter,
                        level="error",
                        step="error",
                        message=message,
                    )
                )
                db.commit()
        except Exception:
            logger.exception("记录任务 %s 的失败状态时出错", job_id)

    def _checkpoint(self, job_id: int) -> str | None:
        """在步骤之间检查暂停与取消请求；返回非空字符串表示任务已离开运行状态。"""
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None:
                return "stopped"
            if job.status != "running":
                return job.status
            if job.cancel_requested:
                now = utcnow()
                self._cancel_queued_publications(db, job_id, now)
                job.status = "cancelled"
                job.current_stage = "已取消"
                job.finished_at = now
                job.pause_requested = False
                book = db.get(Book, job.book_id)
                if book is not None:
                    book.status = "cancelled"
                db.add(
                    JobEvent(
                        job_id=job_id,
                        level="warning",
                        step="system",
                        message="任务已按请求取消，已生成的章节与检查点保留。",
                    )
                )
                db.commit()
                return "cancelled"
            if job.pause_requested:
                job.status = "paused"
                job.pause_requested = False
                job.current_stage = "已暂停"
                book = db.get(Book, job.book_id)
                if book is not None:
                    book.status = "paused"
                db.add(
                    JobEvent(
                        job_id=job_id,
                        level="info",
                        step="system",
                        message="任务已暂停，可从检查点继续。",
                    )
                )
                db.commit()
                return "paused"
            return None

    async def _llm(
        self,
        role: str,
        messages: list[dict[str, str]],
        *,
        mock_kind: str,
        mock_context: dict[str, Any] | None = None,
    ) -> LLMResult | None:
        """按角色路由顺序尝试模型；日历角色无可用模型时返回 None，其余缺失回退或报错。"""
        with self.session_factory() as db:
            models = resolve_models_for_role(db, role)
            if not models and role == "calendar":
                return None
            if not models and role in ("repair", "summary"):
                models = resolve_models_for_role(db, "writer")
            if not models:
                label = ROLES.get(role, {}).get("label", role)
                raise ServiceError(
                    "MODEL_NOT_CONFIGURED",
                    f"尚未为「{label}」角色配置可用模型，请先到模型设置中配置并启用。",
                )
            db.expunge_all()
        last_error: ServiceError | None = None
        for model in models:
            try:
                return await self.llm.complete_with_model(
                    model,
                    messages,
                    mock_kind=mock_kind,
                    mock_context=mock_context,
                )
            except ServiceError as exc:
                last_error = exc
                logger.warning("角色 %s 的模型「%s」调用失败：%s", role, model.name, exc.code)
        if last_error is not None:
            raise ServiceError(
                last_error.code,
                f"所有可用模型均调用失败，最后一个错误：{last_error.message}",
                needs_attention=last_error.needs_attention,
            )
        raise ServiceError("MODEL_NOT_CONFIGURED", "没有可用模型，请先到模型设置中配置并启用。")

    # ------------------------------------------------------------------ 任务执行
    async def _run_job(self, job_id: int) -> None:
        try:
            with self.session_factory() as db:
                job = db.get(Job, job_id)
                if job is None or job.status != "running":
                    return
                if not job.plan_approved:
                    job.current_stage = "规划全书"
                    job.current_chapter = None
                    db.add(
                        JobEvent(
                            job_id=job_id,
                            level="info",
                            step="plan",
                            message="开始规划全书大纲、人物与文风。",
                        )
                    )
                else:
                    job.current_stage = "准备写作"
                db.commit()
            state = self._checkpoint(job_id)
            if state:
                return
            if not await self._ensure_plan(job_id):
                return
            state = self._checkpoint(job_id)
            if state:
                return
            await self._ensure_calendar(job_id)
            state = self._checkpoint(job_id)
            if state:
                return
            with self.session_factory() as db:
                job = db.get(Job, job_id)
                if job is None or job.status != "running":
                    return
                numbers = [
                    int(value)
                    for value in db.scalars(
                        select(Chapter.chapter_number)
                        .where(Chapter.book_id == job.book_id)
                        .order_by(Chapter.chapter_number.asc())
                    ).all()
                ]
            for number in numbers:
                state = self._checkpoint(job_id)
                if state:
                    return
                state = await self._process_chapter(job_id, number)
                if state:
                    return
            state = self._checkpoint(job_id)
            if state:
                return
            await self._finalize(job_id)
        except ServiceError as exc:
            logger.warning("任务 %s 停止：%s %s", job_id, exc.code, exc.message)
            self._fail_job(job_id, exc.code, exc.message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("任务 %s 执行异常", job_id)
            self._fail_job(
                job_id,
                "WORKER_ERROR",
                f"后台任务发生未预期异常（{exc.__class__.__name__}），请查看服务日志。",
            )

    async def _ensure_plan(self, job_id: int) -> bool:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return False
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            outline = book.outline_json or {}
            plan_ready = (
                isinstance(outline, dict)
                and len(outline.get("chapters") or []) == book.total_chapters
            )
            if plan_ready and job.plan_approved:
                if not book.plan_approved:
                    book.plan_approved = True
                    db.commit()
                return True
            if plan_ready and not job.plan_approved:
                if book.pause_after_planning:
                    job.status = "waiting_approval"
                    job.current_stage = "规划已就绪，等待确认"
                    job.current_chapter = None
                    book.status = "waiting_approval"
                    db.add(
                        JobEvent(
                            job_id=job_id,
                            level="info",
                            step="plan",
                            message="规划已就绪，等待确认后开始写作。",
                        )
                    )
                    db.commit()
                    return False
                job.plan_approved = True
                book.plan_approved = True
                db.add(
                    JobEvent(
                        job_id=job_id,
                        level="info",
                        step="plan",
                        message="沿用已生成的规划，自动确认并继续写作。",
                    )
                )
                db.commit()
                return True
            job.plan_approved = False
            book.plan_approved = False
            book.status = "planning"
            job.current_stage = "规划全书"
            job.current_chapter = None
            db.commit()
            book_snapshot = book

        messages = planning_messages(book_snapshot, self.settings)
        plan: StoryPlan | None = None
        last_error: ServiceError | None = None
        for attempt in range(2):
            result = await self._llm(
                "planner",
                messages,
                mock_kind="plan",
                mock_context={
                    "total_chapters": book_snapshot.total_chapters,
                    "title": book_snapshot.title,
                },
            )
            if result is None:
                raise ServiceError("MODEL_NOT_CONFIGURED", "尚未配置规划模型。")
            try:
                parsed = parse_model(StoryPlan, result.text, context="全书规划")
                plan = validate_story_plan(cast(StoryPlan, parsed), book_snapshot.total_chapters)
                break
            except ServiceError as exc:
                last_error = exc
                self._log_event(
                    job_id,
                    "plan",
                    f"规划结果不符合要求，正在重试（第 {attempt + 1} 次）：{exc.message}",
                    level="warning",
                )
        if plan is None:
            raise last_error or ServiceError("PLAN_INVALID", "规划结果无效，未保存该规划。")

        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return False
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            self.workspace.write_plan(book, plan)
            existing = {item.chapter_number: item for item in book.chapters}
            for item in plan.chapters:
                title = clean_title(item.title, item.chapterNumber) or item.title
                row = existing.get(item.chapterNumber)
                if row is None:
                    db.add(
                        Chapter(
                            book_id=book.id,
                            chapter_number=item.chapterNumber,
                            title=title,
                            file_name=chapter_relative_path(item.chapterNumber, title),
                            plan_json=item.model_dump(),
                            status="pending",
                        )
                    )
                elif row.status != "completed":
                    row.title = title
                    row.file_name = chapter_relative_path(item.chapterNumber, title)
                    row.plan_json = item.model_dump()
            db.flush()
            db.expire(book, ["chapters"])
            chapters = list(book.chapters)
            self.workspace.write_book_settings(book)
            self.workspace.write_project_plan(book, chapters)
            book.status = "writing"
            db.add(
                JobEvent(
                    job_id=job_id,
                    level="info",
                    step="plan",
                    message=f"全书规划已生成，共 {len(plan.chapters)} 章。",
                )
            )
            if book.pause_after_planning:
                job.status = "waiting_approval"
                job.current_stage = "规划已就绪，等待确认"
                job.current_chapter = None
                book.status = "waiting_approval"
                db.add(
                    JobEvent(
                        job_id=job_id,
                        level="info",
                        step="plan",
                        message="规划已就绪，等待确认后开始写作。",
                    )
                )
                db.commit()
                return False
            job.plan_approved = True
            book.plan_approved = True
            job.current_stage = "写作正文"
            db.commit()
        return True

    async def _ensure_calendar(self, job_id: int) -> None:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
            book = db.get(Book, job.book_id)
            if book is None or book.calendar_json:
                return
            if not book.outline_json:
                return
            snapshot = book
        approved_at = self._shanghai_now_text()
        try:
            messages = calendar_messages(snapshot, snapshot.outline_json or {}, approved_at, self.settings)
            result = await self._llm(
                "calendar",
                messages,
                mock_kind="calendar",
                mock_context={
                    "total_chapters": snapshot.total_chapters,
                    "title": snapshot.title,
                },
            )
            if result is None:
                self._log_event(
                    job_id,
                    "calendar",
                    "未配置日历模型，已跳过更新日历生成。",
                    level="warning",
                )
                return
            try:
                parsed = cast(
                    CalendarOutline, parse_model(CalendarOutline, result.text, context="更新日历")
                )
            except ServiceError as exc:
                self._log_event(
                    job_id, "calendar", f"更新日历未生成：{exc.message}", level="warning"
                )
                return
        except ServiceError as exc:
            self._log_event(
                job_id, "calendar", f"更新日历未生成：{exc.message}", level="warning"
            )
            return
        payload = parsed.model_dump()
        payload["generated_at"] = utcnow().isoformat()
        with self.session_factory() as db:
            book = db.get(Book, snapshot.id)
            if book is not None and not book.calendar_json:
                book.calendar_json = payload
                db.commit()
        try:
            write_json_atomic(self.workspace.root_for(snapshot.id) / "09-更新日历.json", payload)
        except OSError:
            logger.warning("写入更新日历文件失败", exc_info=True)
        self._log_event(
            job_id, "calendar", "已生成更新日历建议，保存在工作区 09-更新日历.json。"
        )

    @staticmethod
    def _shanghai_now_text() -> str:
        from datetime import datetime, timedelta, timezone

        local = datetime.now(timezone(timedelta(hours=8)))
        return local.strftime("%Y年%m月%d日 %H:%M")

    @staticmethod
    def _previous_summaries(chapters: list[Chapter], before_number: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for chapter in sorted(chapters, key=lambda item: item.chapter_number):
            if chapter.chapter_number >= before_number:
                break
            if chapter.status != "completed":
                continue
            notes = chapter.notes_json or {}
            if not notes.get("chapter_summary"):
                continue
            rows.append(
                {
                    "chapter_number": chapter.chapter_number,
                    "title": chapter.title,
                    "chapter_summary": notes.get("chapter_summary"),
                    "key_events": notes.get("key_events") or [],
                    "character_states": notes.get("character_states") or "",
                    "open_threads": notes.get("open_threads") or "",
                }
            )
        return rows[-5:]

    async def _process_chapter(self, job_id: int, number: int) -> str | None:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            chapter = self._get_chapter(db, job.book_id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章的写作计划。")
            job.current_chapter = number
            job.current_stage = "整理写作上下文"
            db.commit()
            completed = chapter.status == "completed"
            has_summary = bool(chapter.notes_json and chapter.notes_json.get("chapter_summary"))
        if not completed:
            state = await self._write_chapter(job_id, number)
            if state:
                return state
        elif not has_summary:
            state = self._checkpoint(job_id)
            if state:
                return state
            self._update_job(job_id, current_chapter=number, current_stage="补全章节摘要")
            self._log_event(
                job_id,
                "summary",
                f"第{number}章已完成，补全章节摘要。",
                chapter_number=number,
            )
        with self.session_factory() as db:
            chapter = self._get_chapter(db, job.book_id, number)
            has_summary = bool(
                chapter is not None
                and chapter.notes_json
                and chapter.notes_json.get("chapter_summary")
            )
        if not has_summary:
            state = await self._summarize_chapter(job_id, number)
            if state:
                return state
        state = self._checkpoint(job_id)
        if state:
            return state
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            auto_publish = bool(job.auto_publish)
        if auto_publish:
            return await self._publish_for_job(job_id, number)
        return None

    async def _write_chapter(self, job_id: int, number: int) -> str | None:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章的写作计划。")
            plan = dict(book.outline_json or {})
            chapter_plan = dict(chapter.plan_json or {})
            previous = self._previous_summaries(list(book.chapters), number)
            foreshadow = self.workspace.foreshadowing_excerpt(book, 3000)
            min_words = int(book.min_words_per_chapter)
            target_words = int(book.target_words_per_chapter)
            book_id = book.id
            chapter_title = chapter.title
            book_snapshot = book

        self._update_job(job_id, current_chapter=number, current_stage=f"撰写第{number}章")
        self._log_event(
            job_id,
            "writer",
            f"开始撰写第{number}章《{chapter_title}》，最低字数 {min_words} 字。",
            chapter_number=number,
        )

        messages = writer_messages(
            book_snapshot, plan, chapter_plan, previous, foreshadow, self.settings
        )
        draft: DraftPayload | None = None
        last_error: ServiceError | None = None
        for attempt in range(2):
            result = await self._llm(
                "writer",
                messages,
                mock_kind="draft",
                mock_context={"chapter_number": number},
            )
            if result is None:
                raise ServiceError("MODEL_NOT_CONFIGURED", "尚未配置正文模型。")
            try:
                draft = cast(
                    DraftPayload,
                    parse_model(DraftPayload, result.text, context=f"第{number}章初稿"),
                )
                break
            except ServiceError as exc:
                last_error = exc
                self._log_event(
                    job_id,
                    "writer",
                    f"第{number}章初稿格式不符合要求，正在重试（第 {attempt + 1} 次）：{exc.message}",
                    level="warning",
                    chapter_number=number,
                )
        if draft is None:
            raise last_error or ServiceError("DRAFT_INVALID", f"第{number}章初稿无效。")

        markdown = render_chapter(draft, number, chapter_title)
        path = self._save_chapter_draft(
            book_id,
            number,
            markdown=markdown,
            draft_json=draft.model_dump(),
            reset_retries=True,
        )
        self._update_job(job_id, current_stage=f"校验第{number}章字数")
        wc = await self.wordcount.count(path, min_words)
        self._store_word_count(book_id, number, wc)
        if wc.passed:
            self._log_event(
                job_id,
                "writer",
                f"第{number}章初稿已完成，有效字数 {wc.word_count} 字，达到最低要求 {min_words} 字。",
                chapter_number=number,
            )
        else:
            self._log_event(
                job_id,
                "writer",
                f"第{number}章初稿有效字数 {wc.word_count} 字，低于最低要求 {min_words} 字，准备修订。",
                level="warning",
                chapter_number=number,
            )

        goal_words = min(target_words, max(min_words, int(min_words * 1.1) + 50))
        revision = 0
        while not wc.passed:
            if revision >= self.max_word_count_retries:
                message = (
                    f"第{number}章经过 {revision} 次修订后字数为 {wc.word_count}，"
                    f"仍未达到最低要求 {min_words} 字。"
                )
                with self.session_factory() as db:
                    chapter = self._get_chapter(db, book_id, number)
                    if chapter is not None:
                        chapter.last_error = message
                        chapter.word_count = wc.word_count
                        chapter.word_count_pass = False
                        db.commit()
                raise ServiceError("WORD_COUNT_UNMET", message)
            state = self._checkpoint(job_id)
            if state:
                return state
            revision += 1
            self._update_job(
                job_id,
                current_chapter=number,
                current_stage=f"修订第{number}章（第 {revision} 次）",
            )
            with self.session_factory() as db:
                chapter = self._get_chapter(db, book_id, number)
                current_draft = dict(chapter.draft_json or {}) if chapter is not None else {}
            if revision == 1:
                messages = expand_messages(
                    book_snapshot,
                    plan,
                    chapter_plan,
                    previous,
                    foreshadow,
                    current_draft,
                    wc.word_count,
                    goal_words,
                    self.settings,
                )
                mock_kind = "expand"
                self._log_event(
                    job_id,
                    "repair",
                    f"第{number}章字数不足（当前 {wc.word_count} 字），开始第 {revision} 次定向扩写。",
                    level="warning",
                    chapter_number=number,
                )
            else:
                feedback = (
                    f"字数不足：当前有效字数 {wc.word_count} 字，本书最低要求 {min_words} 字，"
                    f"规划目标约 {target_words} 字。请保留现有情节并定向扩充，"
                    f"使修订后的有效正文至少达到 {goal_words} 字。"
                )
                messages = repair_messages(
                    book_snapshot,
                    plan,
                    chapter_plan,
                    previous,
                    foreshadow,
                    current_draft,
                    feedback,
                    self.settings,
                )
                mock_kind = "repair"
                self._log_event(
                    job_id,
                    "repair",
                    f"第{number}章字数仍未达标（当前 {wc.word_count} 字），开始第 {revision} 次修正。",
                    level="warning",
                    chapter_number=number,
                )
            mock_context = {"chapter_number": number, "minimum_words": goal_words}
            revision_model: DraftRevision | None = None
            last_error = None
            for attempt in range(2):
                result = await self._llm(
                    "repair",
                    messages,
                    mock_kind=mock_kind,
                    mock_context=mock_context,
                )
                if result is None:
                    raise ServiceError("MODEL_NOT_CONFIGURED", "尚未配置可用于修订的模型。")
                try:
                    revision_model = cast(
                        DraftRevision,
                        parse_model(DraftRevision, result.text, context=f"第{number}章修订稿"),
                    )
                    break
                except ServiceError as exc:
                    last_error = exc
                    self._log_event(
                        job_id,
                        "repair",
                        f"第{number}章修订稿格式不符合要求，正在重试（第 {attempt + 1} 次）：{exc.message}",
                        level="warning",
                        chapter_number=number,
                    )
            if revision_model is None:
                raise last_error or ServiceError("REVISION_INVALID", f"第{number}章修订稿无效。")
            markdown = render_chapter(revision_model, number, chapter_title)
            with self.session_factory() as db:
                book = db.get(Book, book_id)
                chapter = self._get_chapter(db, book_id, number)
                if book is None or chapter is None:
                    raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
                path = self.workspace.write_chapter(book, chapter, markdown)
                chapter.content_md = markdown
                chapter.draft_json = revision_model.model_dump(exclude={"change_note"})
                chapter.retry_count = int(chapter.retry_count or 0) + 1
                chapter.word_count_pass = False
                db.commit()
            self._update_job(job_id, current_stage=f"校验第{number}章字数")
            wc = await self.wordcount.count(path, min_words)
            self._store_word_count(book_id, number, wc)
            self._log_event(
                job_id,
                "repair",
                f"第{number}章第 {revision} 次修订完成，当前有效字数 {wc.word_count} 字，最低要求 {min_words} 字。",
                level="info" if wc.passed else "warning",
                chapter_number=number,
            )

        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            book = db.get(Book, job.book_id)
            if book is None:
                return "stopped"
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            chapter.status = "completed"
            chapter.word_count = wc.word_count
            chapter.word_count_pass = True
            chapter.completed_at = utcnow()
            chapter.last_error = None
            job.current_stage = f"保存第{number}章"
            book.status = "writing"
            self.workspace.write_project_plan(book, list(book.chapters))
            db.add(
                JobEvent(
                    job_id=job_id,
                    chapter_number=number,
                    level="info",
                    step="validation",
                    message=(
                        f"第{number}章已通过字数校验（{wc.word_count} 字，最低要求 {min_words} 字），"
                        "已保存完成检查点。"
                    ),
                )
            )
            db.commit()
        return None

    def _save_chapter_draft(
        self,
        book_id: int,
        number: int,
        *,
        markdown: str,
        draft_json: dict[str, Any],
        reset_retries: bool,
    ) -> Path:
        with self.session_factory() as db:
            book = db.get(Book, book_id)
            chapter = self._get_chapter(db, book_id, number)
            if book is None or chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            path = self.workspace.write_chapter(book, chapter, markdown)
            chapter.content_md = markdown
            chapter.draft_json = draft_json
            chapter.word_count_pass = False
            chapter.last_error = None
            if reset_retries:
                chapter.retry_count = 0
            db.commit()
            return path

    def _store_word_count(self, book_id: int, number: int, wc: WordCountResult) -> None:
        with self.session_factory() as db:
            chapter = self._get_chapter(db, book_id, number)
            if chapter is None:
                return
            chapter.word_count = wc.word_count
            chapter.word_count_pass = bool(wc.passed)
            chapter.last_error = (
                None
                if wc.passed
                else (wc.message or f"当前有效字数 {wc.word_count} 字，未达到最低要求。")
            )
            db.commit()

    async def _summarize_chapter(self, job_id: int, number: int) -> str | None:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            chapter_plan = dict(chapter.plan_json or {})
            markdown = chapter.content_md or ""
            book_snapshot = book
        self._update_job(job_id, current_chapter=number, current_stage=f"生成第{number}章摘要")
        messages = summary_messages(book_snapshot, chapter_plan, markdown, self.settings)
        summary: ChapterSummary | None = None
        last_error: ServiceError | None = None
        for attempt in range(2):
            result = await self._llm(
                "summary",
                messages,
                mock_kind="summary",
                mock_context={"chapter_number": number},
            )
            if result is None:
                raise ServiceError("MODEL_NOT_CONFIGURED", "尚未配置摘要模型。")
            try:
                summary = cast(
                    ChapterSummary,
                    parse_model(ChapterSummary, result.text, context=f"第{number}章摘要"),
                )
                break
            except ServiceError as exc:
                last_error = exc
                self._log_event(
                    job_id,
                    "summary",
                    f"第{number}章摘要格式不符合要求，正在重试（第 {attempt + 1} 次）：{exc.message}",
                    level="warning",
                    chapter_number=number,
                )
        if summary is None:
            raise last_error or ServiceError("SUMMARY_INVALID", f"第{number}章摘要无效。")
        row = summary_to_row(summary)
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            book = db.get(Book, job.book_id)
            if book is None:
                return "stopped"
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            chapter.notes_json = dict(row)
            chapter.summary = summary.chapter_summary
            book.status = "writing"
            chapters = list(book.chapters)
            self.workspace.write_summaries(book, chapters)
            self.workspace.write_project_plan(book, chapters)
            db.add(
                JobEvent(
                    job_id=job_id,
                    chapter_number=number,
                    level="info",
                    step="summary",
                    message=f"第{number}章摘要、伏笔与人物状态已保存。",
                )
            )
            db.commit()
        # 章节与摘要作为同一个检查点落库后，再响应暂停或取消请求。
        state = self._checkpoint(job_id)
        if state:
            return state
        return None

    async def _publish_for_job(self, job_id: int, number: int) -> str | None:
        pub_id: int | None = None
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None or chapter.status != "completed":
                raise ServiceError("CHAPTER_NOT_READY", f"第{number}章尚未写完，不能发布。")
            pub = chapter.publication
            if pub is not None and pub.status == "published":
                return None
            if pub is not None and pub.status == "needs_attention":
                raise ServiceError(
                    pub.error_code or "PUBLISH_NEEDS_ATTENTION",
                    f"第{number}章发布结果待核对：{pub.error_message or '无法确认平台是否已接收。'}"
                    "请先到番茄作家后台核对，再在发布记录中确认重试。",
                    needs_attention=True,
                )
            if pub is None:
                pub = build_publication(book, chapter, job_id=job_id)
                db.add(pub)
                db.flush()
                db.add(
                    JobEvent(
                        job_id=job_id,
                        chapter_number=number,
                        level="info",
                        step="publish",
                        message=f"第{number}章已加入发布队列。",
                    )
                )
                db.commit()
                pub_id = pub.id
            elif pub.status in ("failed", "cancelled"):
                previous_error = pub.error_message or pub.error_code or "未说明原因"
                pub.status = "queued"
                pub.job_id = job_id
                pub.error_code = None
                pub.error_message = None
                pub.finished_at = None
                pub.queued_at = utcnow()
                db.add(
                    JobEvent(
                        job_id=job_id,
                        chapter_number=number,
                        level="warning",
                        step="publish",
                        message=f"第{number}章上次发布未成功（{previous_error}），正在重新加入发布队列。",
                    )
                )
                db.commit()
                pub_id = pub.id
            else:
                pub_id = pub.id
        if pub_id is None:
            return None
        self.wake_publications()
        self._update_job(
            job_id, current_chapter=number, current_stage=f"等待第{number}章发布结果"
        )
        while True:
            with self.session_factory() as db:
                pub = db.get(Publication, pub_id)
                if pub is None:
                    raise ServiceError("PUBLISH_FAILED", f"第{number}章发布记录不存在。")
                status = pub.status
                code = pub.error_code
                message = pub.error_message
                item_id = pub.fanqie_item_id
            if status not in ("queued", "publishing"):
                break
            await asyncio.sleep(min(self.poll_interval, 0.1))
        state = self._checkpoint(job_id)
        if state:
            return state
        if status == "published":
            self._log_event(
                job_id,
                "publish",
                f"第{number}章已发布到番茄，平台章节 ID：{item_id or '未知'}。",
                chapter_number=number,
            )
            return None
        if status == "needs_attention":
            raise ServiceError(
                code or "PUBLISH_NEEDS_ATTENTION",
                f"第{number}章发布结果不明：{message or '无法确认平台是否已接收。'}"
                "请先到番茄作家后台核对，再在发布记录中确认重试。",
                needs_attention=True,
            )
        raise ServiceError(
            code or "PUBLISH_FAILED",
            f"第{number}章发布失败：{message or '平台未接受本次发布。'}",
        )

    async def _finalize(self, job_id: int) -> None:
        self._update_job(job_id, current_stage="校验全书成稿")
        self._log_event(job_id, "validation", "全部章节已生成，开始执行成稿校验。")
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            book_snapshot = book
            chapters = list(book.chapters)
        await self.workspace.final_validate(book_snapshot, chapters)
        state = self._checkpoint(job_id)
        if state:
            return
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
            book = db.get(Book, job.book_id)
            if book is None:
                return
            now = utcnow()
            job.status = "completed"
            job.current_stage = "已完成"
            job.current_chapter = None
            job.finished_at = now
            job.pause_requested = False
            job.error_code = None
            job.error_message = None
            book.status = "completed"
            book.completed_at = now
            db.add(
                JobEvent(
                    job_id=job_id,
                    level="info",
                    step="done",
                    message=f"全书 {book.total_chapters} 章已完成，任务结束。",
                )
            )
            db.commit()

    # ------------------------------------------------------------------ 发布执行
    @staticmethod
    def _is_uncertain(exc: ServiceError, stage: str) -> bool:
        if stage == "publish":
            if exc.outcome_unknown:
                return True
            return bool(exc.needs_attention) and exc.code != "FANQIE_AUTH"
        if stage in ("create_book", "create_article"):
            return bool(exc.needs_attention) or exc.code in _UNCERTAIN_CREATE_CODES
        return False

    def _settle_publication(self, pub_id: int, *, status: str, code: str, message: str) -> None:
        try:
            with self.session_factory() as db:
                pub = db.get(Publication, pub_id)
                if pub is None:
                    return
                pub.status = status
                pub.error_code = (code or "PUBLISH_FAILED")[:80]
                pub.error_message = (message or "发布失败。")[:2000]
                pub.finished_at = utcnow()
                db.commit()
        except Exception:
            logger.exception("记录发布 %s 的失败状态时出错", pub_id)

    def _publish_event(self, job_id: int | None, number: int, level: str, message: str) -> None:
        if job_id is None:
            return
        try:
            with self.session_factory() as db:
                job = db.get(Job, job_id)
                if job is None or job.status != "running":
                    return
                db.add(
                    JobEvent(
                        job_id=job_id,
                        chapter_number=number,
                        level=level,
                        step="publish",
                        message=message,
                    )
                )
                db.commit()
        except Exception:
            logger.exception("写入发布事件失败")

    async def _publish_one(self, pub_id: int) -> None:
        with self.session_factory() as db:
            pub = db.get(Publication, pub_id)
            if pub is None:
                return
            book = db.get(Book, pub.book_id)
            chapter = db.get(Chapter, pub.chapter_id)
            if book is None or chapter is None:
                return
            snap = {
                "book_id": book.id,
                "chapter_number": chapter.chapter_number,
                "book_title": book.title,
                "audience": book.audience,
                "synopsis": book.synopsis or "",
                "category_id": book.platform_category_id or "",
                "labels": book.platform_labels or [],
                "protagonist_1": book.platform_protagonist_1 or "",
                "protagonist_2": book.platform_protagonist_2 or "",
                "sign_pattern": book.sign_pattern or "1",
                "fanqie_book_id": book.fanqie_book_id,
                "title": pub.title,
                "content_html": pub.content_html,
                "fanqie_item_id": pub.fanqie_item_id,
                "volume_id": pub.volume_id or "",
                "volume_name": pub.volume_name or "",
                "job_id": pub.job_id,
            }
        job_id: int | None = snap["job_id"]
        number: int = snap["chapter_number"]
        stage = "preflight"
        try:
            with self.session_factory() as db:
                credentials = self.fanqie_account.load(db)
                try:
                    _, rules = self.rules.current(db)
                except ServiceError as exc:
                    raise ServiceError(
                        "RULES_UNAVAILABLE", f"发布规则不可用：{exc.message}"
                    ) from exc
            if credentials is None:
                raise ServiceError(
                    "FANQIE_NOT_CONFIGURED",
                    "尚未配置番茄账号 Cookie 与 CSRF Token，请先到“番茄账号”页填写并检测。",
                )
            fanqie = self.fanqie_factory(rules, credentials)
            remote_book_id = str(snap["fanqie_book_id"] or "")
            item_id = str(snap["fanqie_item_id"] or "")
            volume_id = str(snap["volume_id"] or "")
            volume_name = str(snap["volume_name"] or "")
            if not remote_book_id:
                stage = "create_book"
                label_ids = [
                    str(item.get("id"))
                    for item in snap["labels"]
                    if isinstance(item, dict) and item.get("id") is not None
                ]
                created_book = await fanqie.create_book(
                    book_name=book_title_for_platform(snap["book_title"]),
                    gender="1" if snap["audience"] == "male" else "0",
                    abstract=" ".join(str(snap["synopsis"]).split()),
                    category_id=str(snap["category_id"] or ""),
                    label_ids=label_ids,
                    protagonist_1=str(snap["protagonist_1"] or ""),
                    protagonist_2=str(snap["protagonist_2"] or ""),
                    sign_pattern=str(snap["sign_pattern"] or "1"),
                )
                remote_book_id = str(created_book or "")
                if not remote_book_id:
                    raise ServiceError(
                        "FANQIE_BOOK_ID_MISSING",
                        "番茄没有返回作品 ID，无法确认是否已创建作品，请到作家后台核对。",
                        needs_attention=True,
                    )
                with self.session_factory() as db:
                    book = db.get(Book, snap["book_id"])
                    if book is not None:
                        book.fanqie_book_id = remote_book_id
                        db.commit()
                self._publish_event(
                    job_id,
                    number,
                    "info",
                    f"已在番茄创建作品《{snap['book_title']}》，作品 ID：{remote_book_id}。",
                )
            if not item_id:
                stage = "create_article"
                created_article = await fanqie.create_article(remote_book_id)
                created_article = created_article or {}
                item_id = str(created_article.get("item_id") or "")
                volume_id = str(created_article.get("volume_id") or "")
                volume_name = str(created_article.get("volume_name") or "")
                if not item_id:
                    raise ServiceError(
                        "FANQIE_ITEM_ID_MISSING",
                        "番茄没有返回章节 ID，无法确认是否已创建章节，请到作家后台核对草稿。",
                        needs_attention=True,
                    )
                with self.session_factory() as db:
                    pub = db.get(Publication, pub_id)
                    if pub is not None:
                        pub.fanqie_item_id = item_id
                        pub.volume_id = volume_id or None
                        pub.volume_name = volume_name or None
                        db.commit()
                self._publish_event(
                    job_id,
                    number,
                    "info",
                    f"第{number}章已在番茄创建章节草稿（章节 ID：{item_id}），准备提交发布。",
                )
            stage = "publish"
            returned_id = await fanqie.publish_article(
                book_id=remote_book_id,
                item_id=item_id,
                title=str(snap["title"]),
                content_html=str(snap["content_html"]),
                volume_id=volume_id,
                volume_name=volume_name,
            )
            if returned_id:
                item_id = str(returned_id)
        except ServiceError as exc:
            logger.warning("发布 %s 失败：%s %s", pub_id, exc.code, exc.message)
            self._settle_publication(
                pub_id,
                status="needs_attention" if self._is_uncertain(exc, stage) else "failed",
                code=exc.code,
                message=exc.message,
            )
            return
        except Exception as exc:
            logger.exception("发布 %s 发生未预期异常（阶段 %s）", pub_id, stage)
            if stage == "publish":
                self._settle_publication(
                    pub_id,
                    status="needs_attention",
                    code="PUBLISH_ERROR",
                    message="提交发布时发生未预期错误，无法确认番茄是否已接收，请先到作家后台核对。",
                )
            else:
                self._settle_publication(
                    pub_id,
                    status="failed",
                    code="PUBLISH_ERROR",
                    message=f"发布前置步骤发生未预期错误（{exc.__class__.__name__}），本章未发布，可重试。",
                )
            return
        with self.session_factory() as db:
            pub = db.get(Publication, pub_id)
            if pub is None:
                return
            pub.status = "published"
            pub.fanqie_item_id = item_id
            pub.volume_id = volume_id or pub.volume_id
            pub.volume_name = volume_name or pub.volume_name
            pub.error_code = None
            pub.error_message = None
            pub.finished_at = utcnow()
            db.commit()
