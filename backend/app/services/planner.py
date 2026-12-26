from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from ..errors import ServiceError
from ..models import Book
from .llm import LLMResult
from .novel import (
    ChapterBatch,
    PlotChapter,
    StoryBlueprint,
    StoryPlan,
    clean_title,
    parse_model,
    validate_story_plan,
)
from .prompts import blueprint_messages, chapter_batch_messages

logger = logging.getLogger(__name__)

# 这些数字直接决定规划延迟与单次输出的可恢复性，不是章节写作的批量大小。
PLANNING_BATCH_TARGET = 25
PLANNING_MAX_BATCHES = 60
PLANNING_CONCURRENCY = 8
PLANNING_MAX_ATTEMPTS = 3

_OUTPUT_RETRY_CODES = {
    "LLM_INVALID_JSON",
    "LLM_SCHEMA_INVALID",
    "LLM_OUTPUT_TRUNCATED",
    "LLM_EMPTY_RESPONSE",
}


@dataclass(frozen=True)
class ChapterRange:
    """连续章节闭区间；index 始终指向全书蓝图中的同一个剧情阶段。"""

    index: int
    start: int
    end: int

    @property
    def count(self) -> int:
        return self.end - self.start + 1

    def prompt_segment(self) -> dict[str, int]:
        return {
            "arc_index": self.index + 1,
            "chapter_start": self.start,
            "chapter_end": self.end,
            "chapter_count": self.count,
        }


@dataclass
class _BatchTask:
    range: ChapterRange
    attempts: int = 0
    feedback: str = ""


@dataclass
class _Metrics:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0

    def add(self, result: LLMResult) -> None:
        self.calls += 1
        self.prompt_tokens += int(result.prompt_tokens or 0)
        self.completion_tokens += int(result.completion_tokens or 0)
        self.reasoning_tokens += int(getattr(result, "reasoning_tokens", 0) or 0)


CompleteFn = Callable[[list[dict[str, str]], dict[str, Any]], Awaitable[LLMResult]]
EventFn = Callable[[str, str], None]
ProgressFn = Callable[[int, int], None]


def planning_ranges(total_chapters: int) -> list[ChapterRange]:
    """把 1..total 均匀切成至多 60 个连续区间，600 章时为 24 个 25 章批次。"""

    if total_chapters < 1:
        raise ServiceError("BOOK_INVALID", "总章数必须大于 0。")
    count = min(PLANNING_MAX_BATCHES, max(1, math.ceil(total_chapters / PLANNING_BATCH_TARGET)))
    base, remainder = divmod(total_chapters, count)
    ranges: list[ChapterRange] = []
    start = 1
    for index in range(count):
        size = base + (1 if index < remainder else 0)
        ranges.append(ChapterRange(index=index, start=start, end=start + size - 1))
        start += size
    return ranges


def _finish_reason_error(result: LLMResult, context: str) -> None:
    reason = (result.finish_reason or "").strip().lower()
    if reason in {"length", "max_tokens"}:
        raise ServiceError(
            "LLM_OUTPUT_TRUNCATED",
            f"{context}达到模型单次输出上限而被截断；请缩小本批章节范围，或提高规划模型的最大输出 tokens。",
        )
    if reason in {"content_filter", "safety"}:
        raise ServiceError("LLM_CONTENT_FILTER", f"{context}被模型安全策略拦截，请调整设定后重试。")


def _validate_blueprint(blueprint: StoryBlueprint, range_count: int) -> None:
    required_character_fields = (
        "contradiction",
        "flaw",
        "habit",
        "voice",
        "boundary",
        "fear",
    )
    for character in blueprint.characters:
        missing = [
            field
            for field in required_character_fields
            if len(str(getattr(character, field) or "").strip()) < 2
        ]
        if missing:
            raise ServiceError(
                "LLM_SCHEMA_INVALID",
                f"全书蓝图人物「{character.name}」缺少具体的{'、'.join(missing)}内容；"
                "候选必须分别写出内在矛盾、致命缺陷、压力习惯、声线、越界条件和核心恐惧，不能留空或只写空标签。",
            )
    if len(blueprint.story_arcs) != range_count:
        raise ServiceError(
            "LLM_SCHEMA_INVALID",
            f"全书蓝图返回 {len(blueprint.story_arcs)} 个剧情阶段，要求恰好 {range_count} 个且逐项对应章节分段。",
        )
    for index, arc in enumerate(blueprint.story_arcs, start=1):
        for event_index, event in enumerate(arc.key_events, start=1):
            if len(event.strip()) < 2:
                raise ServiceError(
                    "LLM_SCHEMA_INVALID",
                    f"全书蓝图第 {index} 阶段第 {event_index} 个关键事件为空，必须写出具体事件。",
                )


def _validate_batch(batch: ChapterBatch, start: int, end: int) -> list[PlotChapter]:
    expected = set(range(start, end + 1))
    numbers = [chapter.chapterNumber for chapter in batch.chapters]
    if len(numbers) != end - start + 1 or set(numbers) != expected or len(set(numbers)) != len(numbers):
        got = "、".join(str(number) for number in sorted(numbers[:12]))
        raise ServiceError(
            "LLM_SCHEMA_INVALID",
            f"章节批次必须恰好包含第 {start} 到 {end} 章（共 {end - start + 1} 章），且章节号连续唯一；实际为：{got or '空'}。",
        )
    cleaned: list[PlotChapter] = []
    for item in sorted(batch.chapters, key=lambda chapter: chapter.chapterNumber):
        title = clean_title(item.title, item.chapterNumber)
        if len(title) < 2:
            raise ServiceError(
                "LLM_SCHEMA_INVALID",
                f"第 {item.chapterNumber} 章标题去掉“第N章”前缀后不足 2 个字符，请换一个更具体的标题。",
            )
        cleaned.append(item.model_copy(update={"title": title}))
    return cleaned


def _error_short(exc: ServiceError) -> str:
    # 页面事件和重试反馈只需保留可操作的信息，避免把超长响应塞进数据库。
    return re.sub(r"\s+", " ", exc.message).strip()[:500]


async def generate_story_plan(
    book: Book,
    settings: Any,
    *,
    complete: CompleteFn,
    on_event: EventFn | None = None,
    on_progress: ProgressFn | None = None,
    concurrency: int = PLANNING_CONCURRENCY,
) -> StoryPlan:
    """先生成轻量蓝图，再只重做失败的分章批次，最终拼装成完整 StoryPlan。"""

    total = int(book.total_chapters)
    ranges = planning_ranges(total)
    metrics = _Metrics()
    event = on_event or (lambda level, message: None)
    progress = on_progress or (lambda done, total_count: None)
    prompt_segments = [item.prompt_segment() for item in ranges]

    # ---------- 第一步：全局设定 + 阶段蓝图（失败也只需重做蓝图）----------
    feedback = ""
    blueprint: StoryBlueprint | None = None
    blueprint_started = time.monotonic()
    for attempt in range(1, PLANNING_MAX_ATTEMPTS + 1):
        messages = blueprint_messages(book, settings, prompt_segments)
        if feedback:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "上一轮输出未通过程序校验："
                        + feedback[:700]
                        + "。请修正后重新输出完整 JSON 对象。"
                    ),
                }
            )
        try:
            result = await complete(
                messages,
                {
                    "phase": "blueprint",
                    "total_chapters": total,
                    "range_count": len(ranges),
                    "title": book.title,
                },
            )
            metrics.add(result)
            _finish_reason_error(result, "全书蓝图")
            parsed = parse_model(StoryBlueprint, result.text, context="全书蓝图")
            candidate = cast(StoryBlueprint, parsed)
            _validate_blueprint(candidate, len(ranges))
            blueprint = candidate
            break
        except ServiceError as exc:
            if exc.code not in _OUTPUT_RETRY_CODES or attempt >= PLANNING_MAX_ATTEMPTS:
                raise
            feedback = _error_short(exc)
            event("warning", f"全书蓝图未通过校验，仅重试蓝图（第 {attempt + 1}/{PLANNING_MAX_ATTEMPTS} 次）：{feedback}")
    if blueprint is None:
        raise ServiceError("PLAN_INVALID", "全书蓝图未生成，未保存该规划。")

    blueprint_dict = blueprint.model_dump()
    for index, arc in enumerate(blueprint.story_arcs):
        prompt_segments[index]["title"] = arc.title
        prompt_segments[index]["summary"] = arc.summary
    blueprint_seconds = time.monotonic() - blueprint_started
    event(
        "info",
        f"全书蓝图已生成：{len(ranges)} 个剧情阶段、{len(blueprint.characters)} 位人物（{blueprint_seconds:.1f} 秒）。"
        f"开始分 {len(ranges)} 批并行规划 {total} 章。",
    )

    # ---------- 第二步：每批只展开一个区间；失败仅重试该批或截断时对半拆分 ----------
    pending = [_BatchTask(range=item) for item in ranges]
    chapters_by_number: dict[int, PlotChapter] = {}
    last_error: ServiceError | None = None
    semaphore = asyncio.Semaphore(max(1, int(concurrency)))
    planning_started = time.monotonic()

    async def run_one(task: _BatchTask) -> list[PlotChapter] | ServiceError:
        async with semaphore:
            task.attempts += 1
            target = task.range.prompt_segment()
            target["title"] = prompt_segments[task.range.index].get("title", "")
            messages = chapter_batch_messages(
                book,
                settings,
                blueprint_dict,
                prompt_segments,
                task.range.index,
                target_override=target,
                feedback=task.feedback,
            )
            try:
                result = await complete(
                    messages,
                    {
                        "phase": "chapters",
                        "total_chapters": total,
                        "chapter_start": task.range.start,
                        "chapter_end": task.range.end,
                        "title": book.title,
                    },
                )
                metrics.add(result)
                _finish_reason_error(result, f"第 {task.range.start}-{task.range.end} 章规划")
                parsed = parse_model(
                    ChapterBatch,
                    result.text,
                    context=f"第 {task.range.start}-{task.range.end} 章规划",
                )
                return _validate_batch(cast(ChapterBatch, parsed), task.range.start, task.range.end)
            except ServiceError as exc:
                return exc

    # 同一批可连续重试 3 次；若每次都用满后截断，还要计入逐层对半拆分后的重试。
    # 按初始最大批次计算全局轮次预算，避免全局轮数先于单批的 3 次重试预算耗尽。
    max_split_depth = math.ceil(math.log2(max(item.count for item in ranges)))
    max_rounds = PLANNING_MAX_ATTEMPTS * (max_split_depth + 1)
    for round_no in range(1, max_rounds + 1):
        if not pending:
            break
        round_started = time.monotonic()
        outcomes = await asyncio.gather(*(run_one(task) for task in pending))
        next_pending: list[_BatchTask] = []
        round_failures = 0

        for task, outcome in zip(pending, outcomes):
            if not isinstance(outcome, ServiceError):
                for chapter in outcome:
                    chapters_by_number[chapter.chapterNumber] = chapter
                continue

            round_failures += 1
            last_error = outcome
            if outcome.code not in _OUTPUT_RETRY_CODES:
                raise outcome
            event(
                "warning",
                f"第 {task.range.start}-{task.range.end} 章规划未通过（第 {task.attempts} 次）：{_error_short(outcome)}"
                + ("，将仅重试这一批。" if task.attempts < PLANNING_MAX_ATTEMPTS else "。"),
            )
            if outcome.code == "LLM_OUTPUT_TRUNCATED" and task.range.count > 1:
                midpoint = (task.range.start + task.range.end) // 2
                next_pending.extend(
                    [
                        _BatchTask(
                            range=ChapterRange(task.range.index, task.range.start, midpoint),
                            feedback=_error_short(outcome),
                        ),
                        _BatchTask(
                            range=ChapterRange(task.range.index, midpoint + 1, task.range.end),
                            feedback=_error_short(outcome),
                        ),
                    ]
                )
            elif task.attempts < PLANNING_MAX_ATTEMPTS:
                next_pending.append(
                    _BatchTask(range=task.range, attempts=task.attempts, feedback=_error_short(outcome))
                )

        done = len(chapters_by_number)
        progress(done, total)
        event(
            "info",
            f"分章规划第 {round_no} 轮完成：已通过 {done}/{total} 章"
            f"（本轮 {time.monotonic() - round_started:.1f} 秒，{round_failures} 个批次待修正）。",
        )
        pending = next_pending
        if not pending and done < total:
            break

    if len(chapters_by_number) != total:
        error = last_error or ServiceError("PLAN_INVALID", "分章规划没有完整覆盖全部章节。")
        raise ServiceError(
            error.code,
            f"分章规划经局部重试后仍未完整（已通过 {len(chapters_by_number)}/{total} 章）。最后错误：{_error_short(error)}",
            needs_attention=error.needs_attention,
        )

    plan = StoryPlan(
        **blueprint.model_dump(exclude={"story_arcs"}),
        chapters=[chapters_by_number[number] for number in range(1, total + 1)],
    )
    plan = validate_story_plan(plan, total)
    elapsed = time.monotonic() - planning_started
    logger.info(
        "全书分层规划完成：chapters=%s ranges=%s calls=%s blueprint_seconds=%.2f chapter_seconds=%.2f "
        "prompt_tokens=%s completion_tokens=%s reasoning_tokens=%s",
        total,
        len(ranges),
        metrics.calls,
        blueprint_seconds,
        elapsed,
        metrics.prompt_tokens,
        metrics.completion_tokens,
        metrics.reasoning_tokens,
    )
    return plan
