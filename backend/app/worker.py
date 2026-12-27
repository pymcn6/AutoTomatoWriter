from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .constants import ROLES
from .db import begin_write
from .errors import ServiceError
from .models import (
    Book,
    Chapter,
    Job,
    JobEvent,
    LLMModel,
    Publication,
    PublicationReceipt,
    chapter_in_current_plan,
    plan_input_digest,
    plan_is_current,
    planned_chapter_numbers,
    utcnow,
)
from .rules import RuleService, RuleSet
from .services.fanqie import (
    FanqieAccountService,
    FanqieCredentials,
    FanqieService,
    chapter_markdown_to_plain_text,
    plain_text_to_html,
)
from .services.content_quality import (
    PROSE_FIELDS,
    clean_prose_fields,
    find_duplicate_paragraphs,
    remove_duplicate_paragraphs,
)
from .services.llm import LLMResult, LLMService, resolve_route_candidates
from .services.novel import (
    CalendarOutline,
    ChapterNotes,
    ChapterSummary,
    DraftAddition,
    DraftPayload,
    DraftRevision,
    LegacyDraftRevision,
    book_title_for_platform,
    chapter_relative_path,
    chapter_title_for_platform,
    clean_title,
    parse_model,
    render_chapter,
    strip_leading_chapter_headings,
    summary_to_row,
    write_json_atomic,
)
from .services.planner import generate_story_plan
from .services.prompts import (
    addition_messages,
    calendar_messages,
    expand_messages,
    polish_messages,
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
    # 书稿模板的 H1 只供站内阅读；公开正文不得带章题。已有旧稿可能在引子
    # 内容中误写过章题，转换后统一清除开头残留，重试发布也必须得到相同正文。
    plain = strip_leading_chapter_headings(
        chapter_markdown_to_plain_text(chapter.content_md or "")
    )
    # 发布快照是最后一道防线：即使旧稿绕过了生成阶段的去重，也绝不把
    # 番茄 -3026 会拒绝的重复长段落发给平台。保留首次出现，短对白不受影响。
    plain, _ = remove_duplicate_paragraphs(plain)
    return Publication(
        book_id=book.id,
        chapter_id=chapter.id,
        platform="fanqie",
        title=chapter_title_for_platform(chapter.chapter_number, chapter.title),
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
        # 等待发布结果的安全上限；测试可调小以验证卡死后的待核对处理。
        self.publish_wait_timeout = 180.0
        # 无进程持有结果时，周期性把超龄 publishing 转为待核对。
        self.publication_stale_seconds = 300.0
        self._unsettled_settlements: dict[int, dict[str, Any]] = {}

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
                self._recover_stale_publications()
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

    def _cancel_queued_publications(
        self,
        db: Session,
        job_id: int,
        now: Any,
        *,
        code: str = "JOB_CANCELLED",
        message: str = "任务已取消，本次发布未执行。",
    ) -> None:
        rows = db.scalars(
            select(Publication).where(
                Publication.job_id == job_id, Publication.status == "queued"
            )
        ).all()
        for pub in rows:
            pub.status = "cancelled"
            pub.error_code = code
            pub.error_message = message
            pub.finished_at = now
            pub.updated_at = now

    def _recover_stale_publications(self) -> int:
        """进程内周期对账：长时间停留 publishing 的记录转人工核对，避免永久卡住。"""
        # 先重放之前未能落盘的待核对结果（含远端 ID），避免瞬态 DB 故障留下永久 publishing。
        for unsettled_id, settle_args in list(self._unsettled_settlements.items()):
            self._settle_publication(unsettled_id, **settle_args)
        recovered = 0
        with self.session_factory() as db:
            begin_write(db)
            now = utcnow()
            threshold = max(0.0, float(self.publication_stale_seconds))
            rows = db.scalars(
                select(Publication).where(Publication.status == "publishing")
            ).all()
            for pub in rows:
                stamp = pub.started_at or pub.updated_at
                if stamp is None:
                    continue
                age = (now - stamp).total_seconds()
                if age < threshold:
                    continue
                pub.status = "needs_attention"
                pub.error_code = "PUBLISH_STALE"
                pub.error_message = (
                    "发布长时间未写入最终结果，无法确认番茄是否已接收。"
                    "请先到番茄作家后台核对章节状态，再确认重试。"
                )
                pub.finished_at = now
                chapter = db.get(Chapter, pub.chapter_id)
                self._record_receipt(
                    db,
                    publication_id=pub.id,
                    book_id=pub.book_id,
                    chapter_number=chapter.chapter_number if chapter is not None else None,
                    job_id=pub.job_id,
                    stage="reconcile",
                    outcome="needs_attention",
                    remote_book_id="",
                    remote_item_id=pub.fanqie_item_id or "",
                    volume_id=pub.volume_id or "",
                    volume_name=pub.volume_name or "",
                    detail="PUBLISH_STALE: 发布状态超时未落盘，已转为待人工核对。",
                )
                recovered += 1
            if recovered:
                db.commit()
                logger.warning("已将 %s 条长期 publishing 的发布转为待人工核对", recovered)
            else:
                db.rollback()
        return recovered

    def _claim_next_job(self) -> int | None:
        with self.session_factory() as db:
            while True:
                begin_write(db)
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
                current_plan = plan_is_current(book)
                if job.plan_approved and not (
                    current_plan
                    and book.plan_approved
                    and job.plan_input_hash == book.plan_input_hash
                ):
                    job.plan_approved = False
                    job.plan_input_hash = None
                if book.plan_approved and not current_plan:
                    book.plan_approved = False
                job.status = "running"
                job.started_at = job.started_at or utcnow()
                job.finished_at = None
                job.error_code = None
                job.error_message = None
                job.pause_requested = False
                book.status = (
                    "writing"
                    if job.plan_approved and current_plan and book.plan_approved
                    else "planning"
                )
                db.commit()
                return job.id

    def _claim_next_publication(self) -> int | None:
        with self.session_factory() as db:
            while True:
                begin_write(db)
                pub = db.scalar(
                    select(Publication)
                    .where(Publication.status == "queued")
                    .order_by(Publication.id.asc())
                    .limit(1)
                )
                if pub is None:
                    return None
                chapter = db.get(Chapter, pub.chapter_id)
                book = db.get(Book, pub.book_id)
                job = db.get(Job, pub.job_id) if pub.job_id else None
                now = utcnow()
                if job is not None and (job.status == "cancelled" or job.cancel_requested):
                    pub.status = "cancelled"
                    pub.error_code = "JOB_CANCELLED"
                    pub.error_message = "任务已取消或已请求取消，本次发布未执行。"
                    pub.finished_at = now
                    pub.updated_at = now
                    db.commit()
                    continue
                if pub.job_id is not None and (job is None or job.status != "running"):
                    pub.status = "cancelled"
                    pub.error_code = "JOB_STOPPED"
                    pub.error_message = "所属任务已不在运行状态，本次发布未执行。"
                    pub.finished_at = now
                    pub.updated_at = now
                    db.commit()
                    continue
                if (
                    book is None
                    or chapter is None
                    or chapter.book_id != book.id
                    or pub.book_id != book.id
                    or not book.plan_approved
                    or not plan_is_current(book)
                    or not chapter_in_current_plan(book, chapter.chapter_number)
                ):
                    pub.status = "cancelled"
                    pub.error_code = "CHAPTER_NOT_IN_CURRENT_PLAN"
                    pub.error_message = "章节不属于当前有效的已批准规划，本次发布未执行。"
                    pub.finished_at = now
                    pub.updated_at = now
                    db.commit()
                    continue
                if chapter is None or chapter.status != "completed":
                    pub.status = "failed"
                    pub.error_code = "CHAPTER_NOT_READY"
                    pub.error_message = "章节尚未写完，无法发布。"
                    pub.finished_at = now
                    pub.updated_at = now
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
                pub.status = "publishing"
                pub.attempts = int(pub.attempts or 0) + 1
                pub.started_at = now
                pub.finished_at = None
                pub.error_code = None
                pub.error_message = None
                pub.updated_at = now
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
        job_id: int | None,
        step: str,
        message: str,
        *,
        level: str = "info",
        chapter_number: int | None = None,
    ) -> None:
        if job_id is None:
            logger.warning("第%s章 %s", chapter_number or "?", message)
            return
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
                now = utcnow()
                self._cancel_queued_publications(
                    db,
                    job_id,
                    now,
                    code="JOB_FAILED",
                    message="任务已停止，尚未开始的发布未执行。",
                )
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
        thinking: bool | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResult | None:
        """按角色路由顺序尝试模型；日历角色无可用模型时返回 None，其余缺失回退或报错。"""
        with self.session_factory() as db:
            candidates = resolve_route_candidates(db, role)
            if not candidates and role == "calendar":
                return None
            if not candidates and role in ("repair", "summary"):
                candidates = resolve_route_candidates(db, "writer")
            if not candidates:
                label = ROLES.get(role, {}).get("label", role)
                raise ServiceError(
                    "MODEL_NOT_CONFIGURED",
                    f"尚未为「{label}」角色配置可用模型，请先到模型设置中配置并启用。",
                )
            db.expunge_all()
        last_error: ServiceError | None = None
        for candidate in candidates:
            model = candidate.model
            effective = candidate.thinking_effort
            # phase 保留内置分阶段行为；模型或路由配置了明确挡位时，该挡位覆盖内置值。
            if effective == "phase":
                request_thinking, request_effort = thinking, reasoning_effort
            else:
                request_thinking, request_effort = None, None
            try:
                return await self.llm.complete_with_model(
                    model,
                    messages,
                    mock_kind=mock_kind,
                    mock_context=mock_context,
                    thinking=request_thinking,
                    reasoning_effort=request_effort,
                    thinking_effort=effective,
                )
            except ServiceError as exc:
                last_error = exc
                logger.warning(
                    "角色 %s 的模型「%s」（思考挡位 %s）调用失败：%s",
                    role,
                    model.name,
                    effective,
                    exc.code,
                )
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
            cancel_seen = False
            with self.session_factory() as db:
                job = db.get(Job, job_id)
                if job is None or job.status != "running":
                    return
                if job.cancel_requested:
                    cancel_seen = True
                    numbers = []
                else:
                    book = db.get(Book, job.book_id)
                    if (
                        book is None
                        or not book.plan_approved
                        or not plan_is_current(book)
                    ):
                        raise ServiceError(
                            "PLAN_STALE",
                            "当前规划已失效或未获批准，不能继续写作。",
                            needs_attention=True,
                        )
                    numbers = planned_chapter_numbers(book)
                    if numbers != list(range(1, int(book.total_chapters) + 1)):
                        raise ServiceError(
                            "PLAN_CHAPTER_MISMATCH",
                            "规划章节集合不连续或与总章数不一致，不能继续写作。",
                            needs_attention=True,
                        )
            if cancel_seen:
                self._checkpoint(job_id)
                return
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
        invalidated_remote = False
        with self.session_factory() as db:
            begin_write(db)
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return False
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            current_hash = plan_input_digest(book)
            plan_current = plan_is_current(book)
            if plan_current and job.plan_approved and job.plan_input_hash == current_hash:
                if not book.plan_approved:
                    book.plan_approved = True
                db.commit()
                return True
            if plan_current:
                job.plan_approved = False
                job.plan_input_hash = None
                if book.pause_after_planning:
                    job.status = "waiting_approval"
                    job.current_stage = "规划已就绪，等待确认"
                    job.current_chapter = None
                    book.plan_approved = False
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
                job.plan_input_hash = current_hash
                job.current_stage = "写作正文"
                book.plan_approved = True
                book.status = "writing"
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
            # 规划缺失、结构不完整或与当前输入摘要不一致：旧规划/审批立即作废。
            job.plan_approved = False
            job.plan_input_hash = None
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
            book.status = "planning"
            job.current_stage = "规划全书"
            job.current_chapter = None
            unsafe = bool(book.fanqie_book_id)
            if not unsafe:
                pubs = db.scalars(
                    select(Publication).where(Publication.book_id == book.id)
                ).all()
                unsafe = any(
                    pub.status
                    in ("queued", "publishing", "published", "needs_attention")
                    or bool(pub.fanqie_item_id)
                    or bool(pub.volume_id)
                    for pub in pubs
                )
            if unsafe:
                db.commit()
                invalidated_remote = True
            else:
                # 仅在没有远端痕迹时重建章节，绝不为了重规划而删除已发布记录。
                for row in list(book.chapters):
                    db.delete(row)
                db.flush()
                db.expire(book, ["chapters"])
                book.completed_at = None
                db.commit()
            book_snapshot = book
        if invalidated_remote:
            raise ServiceError(
                "PLAN_STALE_PUBLICATIONS",
                "作品设定已变化或旧规划已失效，且该作品已有远端发布记录；旧规划已作废，"
                "不会改写或自动发布旧章节。请先人工核对发布记录后处理。",
                needs_attention=True,
            )

        async def complete(
            messages: list[dict[str, str]], context: dict[str, Any]
        ) -> LLMResult:
            phase = context.get("phase")
            result = await self._llm(
                "planner",
                messages,
                mock_kind="plan",
                mock_context=context,
                # 按阶段自动（phase）时沿用内置策略：蓝图低思考，分章提纲关闭思考。
                # 模型默认值或路由条目指定了明确挡位时，由 _llm 覆盖这两个参数。
                thinking=False if phase == "chapters" else None,
                reasoning_effort="low" if phase == "blueprint" else None,
            )
            if result is None:
                raise ServiceError("MODEL_NOT_CONFIGURED", "尚未配置规划模型。")
            return result

        def plan_event(level: str, message: str) -> None:
            self._log_event(job_id, "plan", message, level=level)

        def plan_progress(done: int, total: int) -> None:
            self._update_job(job_id, current_stage=f"规划全书（已完成 {done}/{total} 章）")

        plan = await generate_story_plan(
            book_snapshot,
            self.settings,
            complete=complete,
            on_event=plan_event,
            on_progress=plan_progress,
        )

        with self.session_factory() as db:
            begin_write(db)
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return False
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            if plan_input_digest(book) != current_hash:
                raise ServiceError(
                    "PLAN_INPUT_CHANGED",
                    "规划期间作品设定发生变化，本次规划已作废，请重新启动任务。",
                )
            unsafe = bool(book.fanqie_book_id)
            if not unsafe:
                pubs = db.scalars(
                    select(Publication).where(Publication.book_id == book.id)
                ).all()
                unsafe = any(
                    pub.status
                    in ("queued", "publishing", "published", "needs_attention")
                    or bool(pub.fanqie_item_id)
                    or bool(pub.volume_id)
                    for pub in pubs
                )
            if unsafe:
                raise ServiceError(
                    "PLAN_STALE_PUBLICATIONS",
                    "规划期间出现了远端发布记录，新规划未保存，请人工核对后再处理。",
                    needs_attention=True,
                )
            for row in list(book.chapters):
                db.delete(row)
            db.flush()
            db.expire(book, ["chapters"])
            self.workspace.write_plan(book, plan)
            for item in plan.chapters:
                title = clean_title(item.title, item.chapterNumber) or item.title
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
            db.flush()
            db.expire(book, ["chapters"])
            chapters = list(book.chapters)
            self.workspace.write_project_plan(book, chapters)
            book.plan_input_hash = current_hash
            book.plan_approved = False
            job.plan_approved = False
            job.plan_input_hash = None
            self.workspace.write_book_settings(book)
            book.status = "writing"
            db.add(
                JobEvent(
                    job_id=job_id,
                    level="info",
                    step="plan",
                    message=f"全书规划已按当前设定生成，共 {len(plan.chapters)} 章。",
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
            job.plan_input_hash = current_hash
            book.plan_approved = True
            job.current_stage = "写作正文"
            db.commit()
        return True

    async def _ensure_calendar(self, job_id: int) -> None:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return
            if job.cancel_requested:
                return
            book = db.get(Book, job.book_id)
            if book is None or book.calendar_json:
                return
            if (
                not book.outline_json
                or not book.plan_approved
                or not plan_is_current(book)
            ):
                return
            snapshot = book
            snapshot_hash = plan_input_digest(book)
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
        saved = False
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running" or job.cancel_requested:
                return
            book = db.get(Book, snapshot.id)
            if (
                book is not None
                and not book.calendar_json
                and book.plan_approved
                and plan_is_current(book)
                and plan_input_digest(book) == snapshot_hash
            ):
                book.calendar_json = payload
                db.commit()
                saved = True
        if not saved:
            return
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
            if chapter.chapter_number < 1:
                continue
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
        cancel_seen = False
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            if job.cancel_requested:
                cancel_seen = True
            else:
                book = db.get(Book, job.book_id)
                if book is None:
                    raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
                if not book.plan_approved or not plan_is_current(book):
                    raise ServiceError(
                        "PLAN_STALE",
                        "当前规划已失效或未获批准，不能继续写作。",
                        needs_attention=True,
                    )
                if not chapter_in_current_plan(book, number):
                    raise ServiceError(
                        "CHAPTER_NOT_IN_CURRENT_PLAN",
                        f"第 {number} 章不属于当前已批准规划，不能继续处理。",
                        needs_attention=True,
                    )
                chapter = self._get_chapter(db, job.book_id, number)
                if chapter is None:
                    raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章的写作计划。")
                job.current_chapter = number
                job.current_stage = "整理写作上下文"
                db.commit()
                completed = chapter.status == "completed"
                has_summary = bool(
                    chapter.notes_json and chapter.notes_json.get("chapter_summary")
                )
        if cancel_seen:
            return self._checkpoint(job_id) or "cancelled"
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
        cancel_now = False
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            if job.cancel_requested:
                cancel_now = True
                auto_publish = False
            else:
                auto_publish = bool(job.auto_publish)
        if cancel_now:
            return self._checkpoint(job_id) or "cancelled"
        if auto_publish:
            return await self._publish_for_job(job_id, number)
        return None

    def _deduplicate_draft(
        self, draft: DraftPayload | DraftRevision | LegacyDraftRevision
    ) -> tuple[DraftPayload | DraftRevision | LegacyDraftRevision, list[Any]]:
        """Deterministically drop later copies of long paragraphs from model prose."""

        cleaned, removed = clean_prose_fields(
            {name: str(getattr(draft, name) or "") for name in PROSE_FIELDS}
        )
        if not removed:
            return draft, []
        return draft.model_copy(update=cleaned), removed

    def _log_duplicate_cleanup(
        self,
        job_id: int,
        number: int,
        stage: str,
        removed: list[Any],
        *,
        step: str,
    ) -> None:
        if not removed:
            return
        self._log_event(
            job_id,
            step,
            f"第{number}章{stage}含 {len(removed)} 个重复长段落，"
            "已移除后续副本并保留首次出现；不会把重复正文保存或提交发布。",
            level="warning",
            chapter_number=number,
        )

    async def _repair_duplicate_prose(
        self,
        job_id: int | None,
        number: int,
        *,
        book_id: int | None = None,
        publication_id: int | None = None,
    ) -> bool:
        """Repair completed legacy chapters before either automatic or manual publishing."""

        with self.session_factory() as db:
            if job_id is not None:
                job = db.get(Job, job_id)
                if job is None or job.status != "running":
                    return False
                book_id = job.book_id
            elif book_id is None:
                raise ValueError("Legacy repair requires a job or book id")
            book = db.get(Book, book_id)
            chapter = self._get_chapter(db, book_id, number)
            if book is None or chapter is None or chapter.status != "completed":
                return False
            pub = chapter.publication
            if pub is not None:
                if pub.status in ("published", "needs_attention"):
                    return False
                if pub.status == "publishing" and (
                    job_id is not None or publication_id != pub.id
                ):
                    return False
            current_markdown = chapter.content_md or ""
            duplicates = find_duplicate_paragraphs(
                chapter_markdown_to_plain_text(current_markdown)
            )
            if not duplicates:
                return False
            book_snapshot = book
            chapter_title = chapter.title
            min_words = int(book.min_words_per_chapter)
            draft_data = dict(chapter.draft_json or {})
        if not draft_data:
            self._log_event(
                job_id,
                "validation",
                f"第{number}章发布前发现 {len(duplicates)} 个重复长段落，"
                "但缺少可重建的结构化草稿；发布快照会自动去重，原章稿未改动。",
                level="warning",
                chapter_number=number,
            )
            return False
        try:
            parsed = DraftRevision.model_validate(draft_data)
        except ValueError:
            try:
                parsed = LegacyDraftRevision.model_validate(draft_data)
            except ValueError:
                self._log_event(
                    job_id,
                    "validation",
                    f"第{number}章发布前发现重复长段落，但结构化草稿无法读取；"
                    "发布快照会自动去重，原章稿未改动。",
                    level="warning",
                    chapter_number=number,
                )
                return False
        cleaned, removed = self._deduplicate_draft(parsed)
        if not isinstance(cleaned, (DraftRevision, LegacyDraftRevision)):
            return False
        candidate_markdown = render_chapter(cleaned, number, chapter_title)
        remaining = find_duplicate_paragraphs(
            chapter_markdown_to_plain_text(candidate_markdown)
        )
        if remaining:
            raise ServiceError(
                "DUPLICATE_PARAGRAPHS",
                f"第{number}章去除重复长段落后仍检测到重复正文，已停止发布，未提交番茄。",
                needs_attention=True,
            )
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".md", delete=False
        ) as handle:
            handle.write(candidate_markdown)
            candidate_path = Path(handle.name)
        try:
            wc = await self.wordcount.count(candidate_path, min_words)
        finally:
            candidate_path.unlink(missing_ok=True)
        if not wc.passed:
            raise ServiceError(
                "WORD_COUNT_UNMET",
                f"第{number}章去除 {len(removed)} 个重复长段落后有效字数 {wc.word_count}，"
                f"低于最低要求 {min_words} 字；原章稿保留，未提交番茄，请继续修订。",
            )
        with self.session_factory() as db:
            begin_write(db)
            job = db.get(Job, job_id) if job_id is not None else None
            book = db.get(Book, book_snapshot.id)
            chapter = self._get_chapter(db, book_snapshot.id, number)
            if (
                (job_id is not None and (job is None or job.status != "running"))
                or book is None
                or chapter is None
                or chapter.status != "completed"
            ):
                return False
            if job_id is None and (
                chapter.publication is None
                or chapter.publication.id != publication_id
                or chapter.publication.status != "publishing"
            ):
                return False
            if (
                not book.plan_approved
                or not plan_is_current(book)
                or not chapter_in_current_plan(book, number)
            ):
                raise ServiceError(
                    "PLAN_STALE",
                    f"第{number}章去重期间规划已失效，修订稿未保存、未发布。",
                    needs_attention=True,
                )
            self.workspace.write_chapter(book, chapter, candidate_markdown)
            chapter.content_md = candidate_markdown
            chapter.draft_json = cleaned.model_dump(exclude={"change_note"})
            chapter.word_count = wc.word_count
            chapter.word_count_pass = True
            chapter.last_error = None
            message = (
                f"第{number}章发布前发现并移除 {len(removed)} 个重复长段落的后续副本，"
                f"保留首次出现；去重后有效字数 {wc.word_count} 字，达到最低要求 {min_words} 字。"
            )
            if job_id is not None:
                db.add(
                    JobEvent(
                        job_id=job_id,
                        chapter_number=number,
                        level="warning",
                        step="validation",
                        message=message,
                    )
                )
            else:
                logger.warning(message)
            db.commit()
        return True

    async def _write_chapter(self, job_id: int, number: int) -> str | None:
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            if not book.plan_approved or not plan_is_current(book):
                raise ServiceError(
                    "PLAN_STALE",
                    "当前规划已失效或未获批准，不能撰写正文。",
                    needs_attention=True,
                )
            if not chapter_in_current_plan(book, number):
                raise ServiceError(
                    "CHAPTER_NOT_IN_CURRENT_PLAN",
                    f"第 {number} 章不属于当前已批准规划，不能撰写。",
                    needs_attention=True,
                )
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

        cleaned_draft, removed = self._deduplicate_draft(draft)
        draft = cast(DraftPayload, cleaned_draft)
        self._log_duplicate_cleanup(
            job_id, number, "初稿", removed, step="writer"
        )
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
                required_words = min(1200, max(360, goal_words - wc.word_count + 120))
                messages = addition_messages(
                    book_snapshot,
                    plan,
                    chapter_plan,
                    previous,
                    foreshadow,
                    current_draft,
                    wc.word_count,
                    goal_words,
                    required_words,
                    self.settings,
                )
                mock_kind = "addition"
                self._log_event(
                    job_id,
                    "repair",
                    f"第{number}章字数仍未达标（当前 {wc.word_count} 字），"
                    f"开始第 {revision} 次补写；本轮只新增正文段落，至少新增 {required_words} 个有效汉字。",
                    level="warning",
                    chapter_number=number,
                )
            mock_context = {
                "chapter_number": number,
                "minimum_words": goal_words,
                "revision": revision,
                "required_words": required_words if revision > 1 else 0,
            }
            revision_model: DraftRevision | None = None
            removed_for_revision: list[Any] = []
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
                    if revision == 1:
                        parsed_revision = cast(
                            DraftRevision,
                            parse_model(DraftRevision, result.text, context=f"第{number}章修订稿"),
                        )
                        cleaned_revision, removed_for_revision = self._deduplicate_draft(
                            parsed_revision
                        )
                        revision_model = cast(DraftRevision, cleaned_revision)
                    else:
                        addition = cast(
                            DraftAddition,
                            parse_model(DraftAddition, result.text, context=f"第{number}章新增段落"),
                        )
                        addition_text = addition.addition.strip()
                        base_parsed = DraftRevision.model_validate(current_draft)
                        base_cleaned, base_removed = self._deduplicate_draft(base_parsed)
                        if not isinstance(base_cleaned, DraftRevision):
                            raise ServiceError("DRAFT_INVALID", f"第{number}章当前草稿无法读取。")
                        original_body = base_cleaned.body.strip()
                        if not addition_text:
                            raise ServiceError(
                                "LLM_SCHEMA_INVALID",
                                f"第{number}章新增段落为空，未写入。",
                            )
                        merged = base_cleaned.model_dump(exclude={"change_note"})
                        merged["body"] = f"{original_body}\n\n{addition_text}".strip()
                        merged["change_note"] = addition.change_note
                        merged_revision = DraftRevision.model_validate(merged)
                        cleaned_revision, added_removed = self._deduplicate_draft(merged_revision)
                        if not isinstance(cleaned_revision, DraftRevision):
                            raise ServiceError("DRAFT_INVALID", f"第{number}章修订稿无法读取。")
                        if cleaned_revision.body.strip() == original_body:
                            raise ServiceError(
                                "LLM_SCHEMA_INVALID",
                                f"第{number}章新增段落只包含已写过的内容，没有新增正文，未写入。",
                            )
                        revision_model = cleaned_revision
                        removed_for_revision = base_removed + added_removed
                    break
                except ServiceError as exc:
                    last_error = exc
                    self._log_event(
                        job_id,
                        "repair",
                        f"第{number}章修订稿或新增段落不符合要求，正在重试（第 {attempt + 1} 次）：{exc.message}",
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
                if (
                    not book.plan_approved
                    or not plan_is_current(book)
                    or not chapter_in_current_plan(book, number)
                ):
                    raise ServiceError(
                        "PLAN_STALE",
                        "修订期间规划已失效，本次修订未保存。",
                        needs_attention=True,
                    )
                path = self.workspace.write_chapter(book, chapter, markdown)
                chapter.content_md = markdown
                chapter.draft_json = revision_model.model_dump(exclude={"change_note"})
                chapter.retry_count = int(chapter.retry_count or 0) + 1
                chapter.word_count_pass = False
                db.commit()
            self._log_duplicate_cleanup(
                job_id,
                number,
                "修订稿" if revision == 1 else "补写稿",
                removed_for_revision,
                step="repair",
            )
            self._update_job(job_id, current_stage=f"校验第{number}章字数")
            wc = await self.wordcount.count(path, min_words)
            self._store_word_count(book_id, number, wc)
            self._log_event(
                job_id,
                "repair",
                f"第{number}章第 {revision} 次{'修订' if revision == 1 else '补写'}完成，"
                f"当前有效字数 {wc.word_count} 字，最低要求 {min_words} 字。",
                level="info" if wc.passed else "warning",
                chapter_number=number,
            )

        polished_wc = await self._polish_chapter(
            job_id,
            number,
            book_snapshot,
            plan,
            chapter_plan,
            previous,
            foreshadow,
            path,
        )
        if polished_wc is not None:
            wc = polished_wc

        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            book = db.get(Book, job.book_id)
            if book is None:
                return "stopped"
            if not book.plan_approved or not plan_is_current(book):
                raise ServiceError(
                    "PLAN_STALE",
                    "保存章节前发现规划已失效，不能把旧设定章节标记为完成。",
                    needs_attention=True,
                )
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            if not chapter_in_current_plan(book, number):
                raise ServiceError(
                    "CHAPTER_NOT_IN_CURRENT_PLAN",
                    f"第 {number} 章不属于当前已批准规划，不能标记为完成。",
                    needs_attention=True,
                )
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

    async def _polish_chapter(
        self,
        job_id: int,
        number: int,
        book_snapshot: Book,
        story_plan: dict[str, Any],
        chapter_plan: dict[str, Any],
        previous: list[dict[str, Any]],
        foreshadow: str,
        current_path: Path,
    ) -> WordCountResult | None:
        """定稿前做一次可降级的保真编辑，仅接受仍满足字数下限的候选稿。

        这一步是可选增益，不参与重试计数，也不把字数不足、模型输出格式错误或
        模型调用失败升级为整章失败：任何未通过验证的候选都直接丢弃，保留已经
        通过字数检查的原稿。只有通过校验的候选才会写入数据库与章节文件。
        """

        with self.session_factory() as db:
            chapter = self._get_chapter(db, book_snapshot.id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            current_draft = dict(chapter.draft_json or {})
            chapter_title = chapter.title
        if not current_draft:
            return None
        min_words = int(book_snapshot.min_words_per_chapter)
        self._update_job(job_id, current_stage=f"自然叙事审校第{number}章")
        self._log_event(
            job_id,
            "polish",
            f"第{number}章已通过字数检查，开始定稿前的自然叙事审校（仅编辑表达，不改剧情）。",
            chapter_number=number,
        )
        messages = polish_messages(
            book_snapshot,
            story_plan,
            chapter_plan,
            previous,
            foreshadow,
            current_draft,
            self.settings,
        )
        # 审校只获准编辑正文呈现。备注字段带默认空字符串，模型漏返回或改写
        # 内容仍能通过结构校验；这里以原文备注为准，绝不随候选覆盖。
        original_notes = ChapterNotes.model_validate(current_draft.get("notes") or {})
        polished: DraftRevision | None = None
        removed_for_polish: list[Any] = []
        last_error = ""
        for _attempt in range(2):
            try:
                result = await self._llm(
                    "repair",
                    messages,
                    mock_kind="polish",
                    mock_context={"chapter_number": number, "minimum_words": min_words},
                )
            except ServiceError as exc:
                last_error = str(exc.message).replace("\n", " ")[:300]
                break
            if result is None:
                last_error = "没有可用的审校模型"
                break
            try:
                parsed_polished = cast(
                    DraftRevision,
                    parse_model(DraftRevision, result.text, context=f"第{number}章自然叙事审校稿"),
                )
                candidate_polished = parsed_polished.model_copy(update={"notes": original_notes})
                cleaned_polished, removed_for_polish = self._deduplicate_draft(
                    candidate_polished
                )
                polished = cast(DraftRevision, cleaned_polished)
                break
            except ServiceError as exc:
                last_error = str(exc.message).replace("\n", " ")[:300]
        if polished is None:
            self._log_event(
                job_id,
                "polish",
                f"第{number}章自然叙事审校未应用，保留原稿：{last_error or '审校稿无效'}。",
                level="warning",
                chapter_number=number,
            )
            return None

        candidate_markdown = render_chapter(polished, number, chapter_title)
        with self.session_factory() as db:
            chapter = self._get_chapter(db, book_snapshot.id, number)
            original_markdown = chapter.content_md if chapter is not None else ""
        if candidate_markdown.strip() == (original_markdown or "").strip():
            self._log_event(
                job_id,
                "polish",
                f"第{number}章自然叙事审校完成，保留原稿。",
                chapter_number=number,
            )
            return None

        candidate_path = current_path.with_name(f".{current_path.stem}.polish.tmp.md")
        try:
            candidate_path.write_text(candidate_markdown, encoding="utf-8")
            candidate_wc = await self.wordcount.count(candidate_path, min_words)
        except (OSError, ServiceError) as exc:
            detail = exc.message if isinstance(exc, ServiceError) else str(exc)
            self._log_event(
                job_id,
                "polish",
                f"第{number}章自然叙事审校未应用，保留原稿：审校稿字数校验失败（{detail[:240]}）。",
                level="warning",
                chapter_number=number,
            )
            return None
        finally:
            candidate_path.unlink(missing_ok=True)
        if not candidate_wc.passed:
            self._log_event(
                job_id,
                "polish",
                f"第{number}章自然叙事审校未应用，保留原稿：审校稿有效字数 {candidate_wc.word_count} 字，"
                f"低于最低要求 {min_words} 字。",
                level="warning",
                chapter_number=number,
            )
            return None

        with self.session_factory() as db:
            job = db.get(Job, job_id)
            book = db.get(Book, book_snapshot.id)
            chapter = self._get_chapter(db, book_snapshot.id, number)
            if job is None or book is None or chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            if job.status != "running":
                return None
            if (
                not book.plan_approved
                or not plan_is_current(book)
                or not chapter_in_current_plan(book, number)
            ):
                raise ServiceError(
                    "PLAN_STALE",
                    "审校期间规划已失效，本次审校稿未保存。",
                    needs_attention=True,
                )
            self.workspace.write_chapter(book, chapter, candidate_markdown)
            chapter.content_md = candidate_markdown
            chapter.draft_json = polished.model_dump(exclude={"change_note"})
            chapter.word_count_pass = False
            db.commit()
        self._store_word_count(book_snapshot.id, number, candidate_wc)
        self._log_duplicate_cleanup(
            job_id, number, "审校稿", removed_for_polish, step="polish"
        )
        self._log_event(
            job_id,
            "polish",
            f"第{number}章自然叙事审校完成，已应用保真修订，有效字数 {candidate_wc.word_count} 字。",
            chapter_number=number,
        )
        return candidate_wc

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
            if (
                not book.plan_approved
                or not plan_is_current(book)
                or not chapter_in_current_plan(book, number)
            ):
                raise ServiceError(
                    "PLAN_STALE",
                    "规划已失效，未保存不属于当前规划的章节草稿。",
                    needs_attention=True,
                )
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
            book = db.get(Book, book_id)
            if (
                book is None
                or not book.plan_approved
                or not plan_is_current(book)
                or not chapter_in_current_plan(book, number)
            ):
                return
            chapter = self._get_chapter(db, book_id, number)
            if chapter is None:
                return
            chapter.word_count = wc.word_count
            # 只有最终完成事务才能把 word_count_pass 置真，避免“通过字数但未完成”的可见窗口。
            chapter.word_count_pass = bool(wc.passed and chapter.status == "completed")
            chapter.last_error = (
                None
                if wc.passed
                else (wc.message or f"当前有效字数 {wc.word_count} 字，未达到最低要求。")
            )
            db.commit()

    async def _summarize_chapter(self, job_id: int, number: int) -> str | None:
        cancel_seen = False
        with self.session_factory() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            if job.cancel_requested:
                cancel_seen = True
            book = db.get(Book, job.book_id)
            if book is None:
                raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
            if not book.plan_approved or not plan_is_current(book):
                if not cancel_seen:
                    raise ServiceError(
                        "PLAN_STALE",
                        "当前规划已失效或未获批准，不能继续生成摘要。",
                        needs_attention=True,
                    )
            if not chapter_in_current_plan(book, number):
                if not cancel_seen:
                    raise ServiceError(
                        "CHAPTER_NOT_IN_CURRENT_PLAN",
                        f"第 {number} 章不属于当前已批准规划，不能生成摘要。",
                        needs_attention=True,
                    )
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None and not cancel_seen:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            chapter_plan = dict(chapter.plan_json or {}) if chapter is not None else {}
            markdown = chapter.content_md or "" if chapter is not None else ""
            book_snapshot = book
        if cancel_seen:
            return self._checkpoint(job_id) or "cancelled"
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
            if not book.plan_approved or not plan_is_current(book):
                raise ServiceError(
                    "PLAN_STALE",
                    "保存摘要前发现规划已失效，不能把旧规划结果写入当前章节。",
                    needs_attention=True,
                )
            chapter = self._get_chapter(db, book.id, number)
            if chapter is None:
                raise ServiceError("CHAPTER_NOT_FOUND", f"未找到第 {number} 章。")
            if not chapter_in_current_plan(book, number):
                raise ServiceError(
                    "CHAPTER_NOT_IN_CURRENT_PLAN",
                    f"第 {number} 章不属于当前已批准规划，不能保存摘要。",
                    needs_attention=True,
                )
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
        state = self._checkpoint(job_id)
        if state:
            return state
        await self._repair_duplicate_prose(job_id, number)
        pub_id: int | None = None
        cancel_seen = False
        with self.session_factory() as db:
            begin_write(db)
            job = db.get(Job, job_id)
            if job is None or job.status != "running":
                return "stopped"
            if job.cancel_requested:
                cancel_seen = True
            else:
                book = db.get(Book, job.book_id)
                if book is None:
                    raise ServiceError("BOOK_NOT_FOUND", "任务对应的作品不存在。")
                if not book.plan_approved or not plan_is_current(book):
                    raise ServiceError(
                        "PLAN_STALE",
                        "当前规划已失效或未获批准，不能发布。",
                        needs_attention=True,
                    )
                chapter = self._get_chapter(db, book.id, number)
                if chapter is None or chapter.status != "completed":
                    raise ServiceError("CHAPTER_NOT_READY", f"第{number}章尚未写完，不能发布。")
                if not chapter_in_current_plan(book, number):
                    raise ServiceError(
                        "CHAPTER_NOT_IN_CURRENT_PLAN",
                        f"第 {number} 章不属于当前已批准规划，不能发布。",
                        needs_attention=True,
                    )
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
                    fresh = build_publication(book, chapter, job_id=job_id)
                    pub.title = fresh.title
                    pub.content_text = fresh.content_text
                    pub.content_html = fresh.content_html
                    pub.status = "queued"
                    pub.job_id = job_id
                    pub.error_code = None
                    pub.error_message = None
                    pub.finished_at = None
                    pub.queued_at = utcnow()
                    pub.updated_at = utcnow()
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
                    if pub.status == "queued":
                        fresh = build_publication(book, chapter, job_id=job_id)
                        if (
                            fresh.content_text != pub.content_text
                            or fresh.title != pub.title
                        ):
                            pub.title = fresh.title
                            pub.content_text = fresh.content_text
                            pub.content_html = fresh.content_html
                            pub.updated_at = utcnow()
                            db.commit()
                    pub_id = pub.id
        if cancel_seen:
            return self._checkpoint(job_id) or "cancelled"
        if pub_id is None:
            return None
        self.wake_publications()
        self._update_job(
            job_id, current_chapter=number, current_stage=f"等待第{number}章发布结果"
        )
        deadline = time.monotonic() + max(0.05, float(self.publish_wait_timeout))
        while True:
            with self.session_factory() as db:
                pub = db.get(Publication, pub_id)
                if pub is None:
                    raise ServiceError(
                        "PUBLISH_RECORD_MISSING",
                        f"第{number}章发布记录在等待结果期间消失，无法确认远端状态；"
                        "请检查发布回执或到番茄作家后台核对。",
                        needs_attention=True,
                    )
                status = pub.status
                code = pub.error_code
                message = pub.error_message
                item_id = pub.fanqie_item_id
            if status not in ("queued", "publishing"):
                break
            retry_settle = self._unsettled_settlements.get(pub_id)
            if retry_settle is not None:
                self._settle_publication(pub_id, **retry_settle)
            if time.monotonic() >= deadline:
                timeout_message = (
                    "等待发布结果超过安全上限，无法确认番茄是否已接收。"
                    "请先到番茄作家后台核对章节状态，再确认重试。"
                )
                self._settle_publication(
                    pub_id,
                    status="needs_attention",
                    code="PUBLISH_RESULT_TIMEOUT",
                    message=timeout_message,
                )
                raise ServiceError(
                    "PUBLISH_RESULT_TIMEOUT",
                    f"第{number}章发布结果等待超时，已转入待人工核对。{timeout_message}",
                    needs_attention=True,
                )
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

    @staticmethod
    def _assert_complete_chapter_set(book: Book, chapters: list[Chapter]) -> None:
        if not book.plan_approved or not plan_is_current(book):
            raise ServiceError(
                "PLAN_STALE",
                "成稿校验时发现规划已失效或未获批准，任务不能结案。",
                needs_attention=True,
            )
        expected = list(range(1, int(book.total_chapters) + 1))
        actual = sorted(chapter.chapter_number for chapter in chapters)
        if (
            actual != expected
            or actual != planned_chapter_numbers(book)
            or len(set(actual)) != len(actual)
        ):
            raise ServiceError(
                "PLAN_CHAPTER_MISMATCH",
                f"实际章节集合 {actual} 与当前规划 {expected} 不一致，任务不能结案。",
                needs_attention=True,
            )
        if any(chapter.status != "completed" for chapter in chapters):
            raise ServiceError("PROJECT_NOT_COMPLETE", "仍有章节未完成，不能执行成稿校验。")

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
            self._assert_complete_chapter_set(book, chapters)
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
            chapters = list(book.chapters)
            self._assert_complete_chapter_set(book, chapters)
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

    def _record_receipt(
        self,
        db: Session,
        *,
        publication_id: int,
        book_id: int | None,
        chapter_number: int | None,
        job_id: int | None,
        stage: str,
        outcome: str,
        remote_book_id: str = "",
        remote_item_id: str = "",
        volume_id: str = "",
        volume_name: str = "",
        detail: str | None = None,
    ) -> None:
        db.add(
            PublicationReceipt(
                publication_id=publication_id,
                book_id=book_id,
                chapter_number=chapter_number,
                job_id=job_id,
                stage=stage,
                outcome=outcome,
                remote_book_id=(remote_book_id or None),
                remote_item_id=(remote_item_id or None),
                volume_id=(volume_id or None),
                volume_name=(volume_name or None),
                detail=(detail[:2000] if detail else None),
            )
        )

    def _settle_publication(
        self,
        pub_id: int,
        *,
        status: str,
        code: str,
        message: str,
        remote_book_id: str | None = None,
        remote_item_id: str | None = None,
        volume_id: str | None = None,
        volume_name: str | None = None,
    ) -> bool:
        """尽力落盘最终状态；失败时保留参数供等待循环/对账重试，绝不把不确定当安全失败。"""
        settle_args = {
            "status": status,
            "code": code,
            "message": message,
            "remote_book_id": remote_book_id,
            "remote_item_id": remote_item_id,
            "volume_id": volume_id,
            "volume_name": volume_name,
        }
        for attempt in range(3):
            try:
                with self.session_factory() as db:
                    pub = db.get(Publication, pub_id)
                    if pub is None:
                        logger.error(
                            "发布 %s 记录已不存在，无法写入结算状态 %s（作品=%s，章节=%s）",
                            pub_id,
                            status,
                            remote_book_id or "",
                            remote_item_id or "",
                        )
                        return False
                    now = utcnow()
                    pub.status = status
                    pub.error_code = (code or "PUBLISH_FAILED")[:80]
                    pub.error_message = (message or "发布失败。")[:2000]
                    pub.finished_at = now
                    pub.updated_at = now
                    book = db.get(Book, pub.book_id)
                    if remote_book_id:
                        if book is not None and not book.fanqie_book_id:
                            book.fanqie_book_id = remote_book_id
                    if remote_item_id:
                        pub.fanqie_item_id = remote_item_id
                    if volume_id:
                        pub.volume_id = volume_id
                    if volume_name:
                        pub.volume_name = volume_name
                    if status == "needs_attention" or remote_book_id or remote_item_id:
                        chapter = db.get(Chapter, pub.chapter_id)
                        self._record_receipt(
                            db,
                            publication_id=pub.id,
                            book_id=pub.book_id,
                            chapter_number=(
                                chapter.chapter_number if chapter is not None else None
                            ),
                            job_id=pub.job_id,
                            stage="settle",
                            outcome=status,
                            remote_book_id=(
                                remote_book_id
                                or (book.fanqie_book_id if book is not None else "")
                                or ""
                            ),
                            remote_item_id=remote_item_id or pub.fanqie_item_id or "",
                            volume_id=volume_id or pub.volume_id or "",
                            volume_name=volume_name or pub.volume_name or "",
                            detail=f"{code}: {message}",
                        )
                    db.commit()
                self._unsettled_settlements.pop(pub_id, None)
                return True
            except Exception:
                logger.exception(
                    "记录发布 %s 的结算状态 %s 时出错（第 %s 次）", pub_id, status, attempt + 1
                )
                if attempt < 2:
                    time.sleep(0.05 * (attempt + 1))
        self._unsettled_settlements[pub_id] = settle_args
        logger.critical(
            "发布 %s 的结算落盘暂时失败，已保留重试参数（目标状态=%s，作品=%s，章节=%s）",
            pub_id,
            status,
            remote_book_id or "",
            remote_item_id or "",
        )
        return False

    def _record_orphan_receipt(
        self,
        *,
        publication_id: int,
        book_id: int | None,
        chapter_number: int | None,
        job_id: int | None,
        stage: str,
        remote_book_id: str,
        remote_item_id: str = "",
        volume_id: str = "",
        volume_name: str = "",
        detail: str,
    ) -> bool:
        """远端已成功但本地发布记录消失时，把远端 ID 落入独立回执表供人工对账。"""
        for attempt in range(3):
            try:
                with self.session_factory() as db:
                    self._record_receipt(
                        db,
                        publication_id=publication_id,
                        book_id=book_id,
                        chapter_number=chapter_number,
                        job_id=job_id,
                        stage=stage,
                        outcome="orphaned",
                        remote_book_id=remote_book_id,
                        remote_item_id=remote_item_id,
                        volume_id=volume_id,
                        volume_name=volume_name,
                        detail=detail,
                    )
                    db.commit()
                logger.error(
                    "远端发布成功但本地记录已消失，已写入孤立回执（发布=%s，书=%s，章=%s，作品=%s，章节=%s）：%s",
                    publication_id,
                    book_id or "",
                    chapter_number if chapter_number is not None else "",
                    remote_book_id,
                    remote_item_id,
                    detail,
                )
                return True
            except Exception:
                logger.exception(
                    "写入孤立发布回执失败（发布=%s，作品=%s，章节=%s）",
                    publication_id,
                    remote_book_id,
                    remote_item_id,
                )
                if attempt < 2:
                    time.sleep(0.05 * (attempt + 1))
        logger.critical(
            "远端资源已成功但本地发布记录和回执均未能保存：发布=%s 作品=%s 章节=%s（%s）",
            publication_id,
            remote_book_id,
            remote_item_id or "未返回",
            detail,
        )
        return False

    def _persist_remote_book(
        self, pub_id: int, remote_book_id: str, snap: dict[str, Any]
    ) -> bool:
        with self.session_factory() as db:
            pub = db.get(Publication, pub_id)
            book = db.get(Book, snap["book_id"])
            if book is not None:
                book.fanqie_book_id = remote_book_id
            if pub is None or book is None:
                detail = (
                    f"create_book 已成功但本地记录不存在（发布={pub_id}，作品={snap['book_id']}）"
                )
                self._record_receipt(
                    db,
                    publication_id=pub_id,
                    book_id=snap["book_id"],
                    chapter_number=snap.get("chapter_number"),
                    job_id=snap.get("job_id"),
                    stage="create_book",
                    outcome="orphaned",
                    remote_book_id=remote_book_id,
                    detail=detail,
                )
                db.commit()
                logger.error(
                    "番茄作品已创建但本地作品/发布记录已消失：发布=%s 作品=%s 远端作品=%s",
                    pub_id,
                    snap["book_id"],
                    remote_book_id,
                )
                return False
            self._record_receipt(
                db,
                publication_id=pub_id,
                book_id=snap["book_id"],
                chapter_number=snap.get("chapter_number"),
                job_id=snap.get("job_id"),
                stage="create_book",
                outcome="succeeded",
                remote_book_id=remote_book_id,
                detail="番茄作品创建成功并已保存作品 ID。",
            )
            db.commit()
        return True

    def _persist_remote_article(
        self,
        pub_id: int,
        remote_book_id: str,
        item_id: str,
        volume_id: str,
        volume_name: str,
        snap: dict[str, Any],
    ) -> bool:
        with self.session_factory() as db:
            pub = db.get(Publication, pub_id)
            book = db.get(Book, snap["book_id"])
            if book is not None and not book.fanqie_book_id:
                book.fanqie_book_id = remote_book_id
            if pub is None or book is None:
                detail = (
                    f"create_article 已成功但本地记录不存在（发布={pub_id}，作品={snap['book_id']}，"
                    f"章节={item_id}）"
                )
                self._record_receipt(
                    db,
                    publication_id=pub_id,
                    book_id=snap["book_id"],
                    chapter_number=snap.get("chapter_number"),
                    job_id=snap.get("job_id"),
                    stage="create_article",
                    outcome="orphaned",
                    remote_book_id=remote_book_id,
                    remote_item_id=item_id,
                    volume_id=volume_id,
                    volume_name=volume_name,
                    detail=detail,
                )
                db.commit()
                logger.error(
                    "番茄章节草稿已创建但本地作品/发布记录已消失：发布=%s 作品=%s 章节=%s 远端作品=%s",
                    pub_id,
                    snap["book_id"],
                    item_id,
                    remote_book_id,
                )
                return False
            pub.fanqie_item_id = item_id
            pub.volume_id = volume_id or None
            pub.volume_name = volume_name or None
            self._record_receipt(
                db,
                publication_id=pub_id,
                book_id=snap["book_id"],
                chapter_number=snap.get("chapter_number"),
                job_id=snap.get("job_id"),
                stage="create_article",
                outcome="succeeded",
                remote_book_id=remote_book_id,
                remote_item_id=item_id,
                volume_id=volume_id,
                volume_name=volume_name,
                detail="番茄章节草稿创建成功并已保存章节 ID。",
            )
            db.commit()
        return True

    def _persist_published(
        self,
        pub_id: int,
        remote_book_id: str,
        item_id: str,
        volume_id: str,
        volume_name: str,
        snap: dict[str, Any],
    ) -> bool:
        with self.session_factory() as db:
            pub = db.get(Publication, pub_id)
            book = db.get(Book, snap["book_id"])
            if book is not None and not book.fanqie_book_id:
                book.fanqie_book_id = remote_book_id
            if pub is None:
                detail = (
                    f"publish_article 已成功但本地发布记录不存在（发布={pub_id}，作品={snap['book_id']}，"
                    f"章节={item_id}）"
                )
                self._record_receipt(
                    db,
                    publication_id=pub_id,
                    book_id=snap["book_id"],
                    chapter_number=snap.get("chapter_number"),
                    job_id=snap.get("job_id"),
                    stage="publish",
                    outcome="orphaned",
                    remote_book_id=remote_book_id,
                    remote_item_id=item_id,
                    volume_id=volume_id,
                    volume_name=volume_name,
                    detail=detail,
                )
                db.commit()
                logger.error(
                    "番茄章节已提交发布但本地发布记录已消失：发布=%s 第%s章 远端作品=%s 远端章节=%s",
                    pub_id,
                    snap.get("chapter_number"),
                    remote_book_id,
                    item_id,
                )
                return False
            now = utcnow()
            pub.status = "published"
            pub.fanqie_item_id = item_id
            pub.volume_id = volume_id or pub.volume_id
            pub.volume_name = volume_name or pub.volume_name
            pub.error_code = None
            pub.error_message = None
            pub.finished_at = now
            pub.updated_at = now
            self._record_receipt(
                db,
                publication_id=pub_id,
                book_id=snap["book_id"],
                chapter_number=snap.get("chapter_number"),
                job_id=snap.get("job_id"),
                stage="publish",
                outcome="published",
                remote_book_id=remote_book_id,
                remote_item_id=item_id,
                volume_id=volume_id,
                volume_name=volume_name,
                detail="publish_article 已成功，本地发布记录已提交。",
            )
            db.commit()
        return True

    def _publish_gate(
        self,
        pub_id: int,
        *,
        book_id: int,
        chapter_id: int,
        chapter_number: int,
        attempts: int,
        expected_book_id: str = "",
        expected_item_id: str = "",
    ) -> bool:
        """每次远端副作用前在数据库当前状态上重新确认主体、规划、任务与尝试号。"""
        invalid_code: str | None = None
        invalid_message = ""
        with self.session_factory() as db:
            pub = db.get(Publication, pub_id)
            if pub is None:
                logger.warning("发布 %s 在远端操作前已被删除，停止。", pub_id)
                return False
            if (
                pub.status != "publishing"
                or int(pub.attempts or 0) != attempts
                or pub.book_id != book_id
                or pub.chapter_id != chapter_id
            ):
                logger.warning(
                    "发布 %s 在远端操作前状态/尝试号已变化（状态=%s，尝试=%s），停止。",
                    pub_id,
                    pub.status,
                    pub.attempts,
                )
                return False
            book = db.get(Book, book_id)
            chapter = db.get(Chapter, chapter_id)
            job = db.get(Job, pub.job_id) if pub.job_id is not None else None
            if (
                book is None
                or chapter is None
                or chapter.book_id != book_id
                or chapter.chapter_number != chapter_number
                or chapter.status != "completed"
            ):
                invalid_code = "PUBLICATION_INVALIDATED"
                invalid_message = (
                    "发布前复核失败：作品、章节已不存在或章节状态已变化，本次远端操作未执行。"
                )
            elif (
                not book.plan_approved
                or not plan_is_current(book)
                or not chapter_in_current_plan(book, chapter_number)
            ):
                invalid_code = "PUBLICATION_INVALIDATED"
                invalid_message = (
                    "发布前复核失败：章节不属于当前有效的已批准规划，本次远端操作未执行。"
                )
            elif expected_book_id and (book.fanqie_book_id or "") != expected_book_id:
                invalid_code = "PUBLICATION_INVALIDATED"
                invalid_message = (
                    "发布前复核失败：远端作品绑定已变化，本次远端操作未执行，请人工核对。"
                )
            elif expected_item_id and (pub.fanqie_item_id or "") != expected_item_id:
                invalid_code = "PUBLICATION_INVALIDATED"
                invalid_message = (
                    "发布前复核失败：远端章节绑定已变化，本次远端操作未执行，请人工核对。"
                )
            elif pub.job_id is not None and (
                job is None or job.cancel_requested or job.status == "cancelled"
            ):
                invalid_code = "JOB_CANCELLED"
                invalid_message = (
                    "任务已请求取消，尚未开始下一步远端操作，本次发布已取消。"
                )
            elif pub.job_id is not None and job is not None and job.status != "running":
                invalid_code = "JOB_STOPPED"
                invalid_message = (
                    "所属任务已不在运行状态，尚未开始下一步远端操作，本次发布已停止。"
                )
        if invalid_code is not None:
            logger.warning("发布 %s 前置复核未通过：%s", pub_id, invalid_code)
            self._settle_publication(
                pub_id,
                status="cancelled",
                code=invalid_code,
                message=invalid_message,
            )
            return False
        return True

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
            if pub is None or pub.status != "publishing":
                return
            book = db.get(Book, pub.book_id)
            chapter = db.get(Chapter, pub.chapter_id)
            if book is None or chapter is None:
                logger.error("发布 %s 缺少作品或章节，无法取得远端调用快照。", pub_id)
                return
            snap = {
                "book_id": book.id,
                "chapter_id": chapter.id,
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
                "attempts": int(pub.attempts or 0),
            }
        job_id: int | None = snap["job_id"]
        number: int = snap["chapter_number"]
        gate_base = {
            "book_id": snap["book_id"],
            "chapter_id": snap["chapter_id"],
            "chapter_number": number,
            "attempts": snap["attempts"],
        }
        stage = "preflight"
        side_effect_attempted = False
        remote_book_id = ""
        item_id = ""
        volume_id = ""
        volume_name = ""
        try:
            if job_id is None:
                # Manual retries of old failures must leave the repaired chapter on
                # disk too, not just publish a cleaned transient snapshot.
                await self._repair_duplicate_prose(
                    None,
                    number,
                    book_id=snap["book_id"],
                    publication_id=pub_id,
                )
                with self.session_factory() as db:
                    pub = db.get(Publication, pub_id)
                    if pub is None or pub.status != "publishing":
                        return
                    book = db.get(Book, pub.book_id)
                    chapter = db.get(Chapter, pub.chapter_id)
                    if book is None or chapter is None:
                        raise ServiceError(
                            "PUBLICATION_SOURCE_MISSING",
                            "发布记录缺少作品或章节，未提交番茄。",
                        )
                    fresh = build_publication(book, chapter, job_id=None)
                    pub.title = fresh.title
                    pub.content_text = fresh.content_text
                    pub.content_html = fresh.content_html
                    db.commit()
                    snap["title"] = pub.title
                    snap["content_html"] = pub.content_html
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
                if not self._publish_gate(pub_id, **gate_base):
                    return
                stage = "create_book"
                label_ids = [
                    str(item.get("id"))
                    for item in snap["labels"]
                    if isinstance(item, dict) and item.get("id") is not None
                ]
                side_effect_attempted = True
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
                if not self._persist_remote_book(pub_id, remote_book_id, snap):
                    return
                self._publish_event(
                    job_id,
                    number,
                    "info",
                    f"已在番茄创建作品《{snap['book_title']}》，作品 ID：{remote_book_id}。",
                )
            if not item_id:
                if not self._publish_gate(
                    pub_id, **gate_base, expected_book_id=remote_book_id
                ):
                    return
                stage = "create_article"
                side_effect_attempted = True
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
                if not self._persist_remote_article(
                    pub_id,
                    remote_book_id,
                    item_id,
                    volume_id,
                    volume_name,
                    snap,
                ):
                    return
                self._publish_event(
                    job_id,
                    number,
                    "info",
                    f"第{number}章已在番茄创建章节草稿（章节 ID：{item_id}），准备提交发布。",
                )
            if not self._publish_gate(
                pub_id,
                **gate_base,
                expected_book_id=remote_book_id,
                expected_item_id=item_id,
            ):
                return
            stage = "publish"
            side_effect_attempted = True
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
            if not self._persist_published(
                pub_id,
                remote_book_id,
                item_id,
                volume_id,
                volume_name,
                snap,
            ):
                return
        except ServiceError as exc:
            logger.warning("发布 %s 失败：%s %s", pub_id, exc.code, exc.message)
            uncertain = self._is_uncertain(exc, stage)
            remote_context = []
            if remote_book_id:
                remote_context.append(f"远端作品 ID：{remote_book_id}")
            if item_id:
                remote_context.append(f"远端章节 ID：{item_id}")
            message = exc.message
            if uncertain and remote_context:
                message = f"{message}（{'；'.join(remote_context)}）"
            self._settle_publication(
                pub_id,
                status="needs_attention" if uncertain else "failed",
                code=exc.code,
                message=message,
                remote_book_id=remote_book_id or None,
                remote_item_id=item_id or None,
                volume_id=volume_id or None,
                volume_name=volume_name or None,
            )
            return
        except Exception as exc:
            logger.exception("发布 %s 发生未预期异常（阶段 %s）", pub_id, stage)
            if side_effect_attempted or remote_book_id or item_id:
                remote_context = []
                if remote_book_id:
                    remote_context.append(f"远端作品 ID：{remote_book_id}")
                if item_id:
                    remote_context.append(f"远端章节 ID：{item_id}")
                context_text = f"（{'；'.join(remote_context)}）" if remote_context else ""
                code = (
                    "PUBLISH_PERSIST_FAILED"
                    if remote_book_id or item_id
                    else "PUBLISH_ERROR"
                )
                self._settle_publication(
                    pub_id,
                    status="needs_attention",
                    code=code,
                    message=(
                        f"发布阶段发生未预期错误（{exc.__class__.__name__}），"
                        f"无法确认远端结果，请先到番茄作家后台核对是否已创建/发布{context_text}，"
                        "确认后再手动重试。"
                    ),
                    remote_book_id=remote_book_id or None,
                    remote_item_id=item_id or None,
                    volume_id=volume_id or None,
                    volume_name=volume_name or None,
                )
            else:
                self._settle_publication(
                    pub_id,
                    status="failed",
                    code="PUBLISH_ERROR",
                    message=(
                        f"发布前置步骤发生未预期错误（{exc.__class__.__name__}），"
                        "尚未调用远端发布接口，本章未发布，可重试。"
                    ),
                )
            return
