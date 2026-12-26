from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.errors import ServiceError
from app.services.llm import LLMResult
from app.services.mock_llm import mock_content
from app.services.novel import load_json_object
from app.services.planner import generate_story_plan, planning_ranges

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = SimpleNamespace(upstream_root=ROOT / "backend" / "upstream")


def _book(total: int):
    return SimpleNamespace(
        title="潮声旧信",
        synopsis="旧书修复师从来自明天的信里追查一座海港的秘密。",
        genre="都市脑洞",
        audience="male",
        tone="克制而温暖",
        core_hook="来自明天的旧信",
        setting="临港市旧书街与潮汐广播站",
        protagonist="林见夏，旧书修复师，细心执拗",
        supporting="周行舟，落魄记者，嘴硬心软",
        main_conflict="追查旧信来源与保护城市秘密之间的冲突",
        innovation="用邮戳日期推进悬念",
        extra_notes="",
        total_chapters=total,
        min_words_per_chapter=1200,
        target_words_per_chapter=1500,
        sign_pattern="1",
    )


class ScriptedComplete:
    def __init__(self, responder=None) -> None:
        self.calls: list[tuple[list[dict[str, str]], dict[str, Any]]] = []
        self.responder = responder

    async def __call__(self, messages, context):
        self.calls.append((messages, context))
        if self.responder is not None:
            value = self.responder(messages, context)
            if isinstance(value, LLMResult):
                return value
            if isinstance(value, tuple):
                text, finish_reason = value
                return LLMResult(
                    text=text,
                    model_id=1,
                    model_name="fake",
                    provider="mock",
                    finish_reason=finish_reason,
                )
            return LLMResult(text=value, model_id=1, model_name="fake", provider="mock")
        return LLMResult(
            text=mock_content("plan", context),
            model_id=1,
            model_name="fake",
            provider="mock",
            finish_reason="stop",
        )


def _mock_result(context: dict[str, Any]) -> LLMResult:
    return LLMResult(
        text=mock_content("plan", context),
        model_id=1,
        model_name="fake",
        provider="mock",
        finish_reason="stop",
    )


def test_planning_ranges_cover_all_chapters_in_bounded_contiguous_batches() -> None:
    assert planning_ranges(5) == [planning_ranges(5)[0]]
    assert (planning_ranges(5)[0].start, planning_ranges(5)[0].end) == (1, 5)

    ranges = planning_ranges(600)
    assert len(ranges) == 24
    assert all(item.count == 25 for item in ranges)
    assert [item.start for item in ranges] == list(range(1, 601, 25))
    assert [item.end for item in ranges] == list(range(25, 601, 25))
    assert [item.index for item in ranges] == list(range(24))

    huge = planning_ranges(1501)
    assert len(huge) == 60 and huge[0].start == 1 and huge[-1].end == 1501
    assert sum(item.count for item in huge) == 1501
    assert all(left.end + 1 == right.start for left, right in zip(huge, huge[1:]))


def test_generate_story_plan_uses_blueprint_then_contiguous_batches() -> None:
    fake = ScriptedComplete()
    events: list[tuple[str, str]] = []
    progress: list[tuple[int, int]] = []
    plan = asyncio.run(
        generate_story_plan(
            _book(30),
            SETTINGS,
            complete=fake,
            on_event=lambda level, message: events.append((level, message)),
            on_progress=lambda done, total: progress.append((done, total)),
            concurrency=2,
        )
    )
    phases = [context["phase"] for _, context in fake.calls]
    assert phases == ["blueprint", "chapters", "chapters"]
    chapter_ranges = sorted(
        (context["chapter_start"], context["chapter_end"])
        for _, context in fake.calls
        if context["phase"] == "chapters"
    )
    assert chapter_ranges == [(1, 15), (16, 30)]
    assert [chapter.chapterNumber for chapter in plan.chapters] == list(range(1, 31))
    assert plan.chapters[0].title == "潮声初起"
    assert progress[-1] == (30, 30)
    assert any("全书蓝图已生成" in message for _, message in events)


def test_blueprint_count_error_retries_only_blueprint_and_passes_feedback() -> None:
    seen = {"blueprint": 0}

    def responder(messages, context):
        if context["phase"] != "blueprint":
            return _mock_result(context)
        seen["blueprint"] += 1
        value = json.loads(mock_content("plan", context))
        if seen["blueprint"] == 1:
            value["story_arcs"] = value["story_arcs"][:1]
            return json.dumps(value, ensure_ascii=False)
        return json.dumps(value, ensure_ascii=False)

    fake = ScriptedComplete(responder)
    events: list[tuple[str, str]] = []
    plan = asyncio.run(
        generate_story_plan(
            _book(30),
            SETTINGS,
            complete=fake,
            on_event=lambda level, message: events.append((level, message)),
            concurrency=2,
        )
    )
    assert seen["blueprint"] == 2
    assert len([context for _, context in fake.calls if context["phase"] == "chapters"]) == 2
    retry_messages = fake.calls[1][0]
    assert "上一轮输出未通过程序校验" in retry_messages[-1]["content"]
    assert any(level == "warning" and "仅重试蓝图" in message for level, message in events)
    assert len(plan.chapters) == 30


def test_invalid_chapter_batch_retries_only_that_batch_with_feedback() -> None:
    bad_once = {"value": True}

    def responder(messages, context):
        if (
            context["phase"] == "chapters"
            and context["chapter_start"] == 1
            and bad_once["value"]
        ):
            bad_once["value"] = False
            value = json.loads(mock_content("plan", context))
            value["chapters"][0]["emotional_arc"] = ""
            return json.dumps(value, ensure_ascii=False)
        return _mock_result(context)

    fake = ScriptedComplete(responder)
    events: list[tuple[str, str]] = []
    plan = asyncio.run(
        generate_story_plan(
            _book(30),
            SETTINGS,
            complete=fake,
            on_event=lambda level, message: events.append((level, message)),
            concurrency=2,
        )
    )
    chapter_calls = [
        (context["chapter_start"], context["chapter_end"])
        for _, context in fake.calls
        if context["phase"] == "chapters"
    ]
    assert chapter_calls.count((1, 15)) == 2
    assert chapter_calls.count((16, 30)) == 1
    retry_messages = fake.calls[-1][0]
    assert "emotional_arc" in retry_messages[-1]["content"]
    assert any("第 1-15 章规划未通过" in message for _, message in events)
    assert len(plan.chapters) == 30
    assert all(len(chapter.emotional_arc) >= 2 for chapter in plan.chapters)


def test_length_truncation_splits_failed_range_in_half() -> None:
    def responder(messages, context):
        if context["phase"] == "chapters" and (
            context["chapter_start"],
            context["chapter_end"],
        ) == (1, 15):
            return "", "length"
        return _mock_result(context)

    fake = ScriptedComplete(responder)
    plan = asyncio.run(
        generate_story_plan(
            _book(30),
            SETTINGS,
            complete=fake,
            concurrency=2,
        )
    )
    chapter_ranges = [
        (context["chapter_start"], context["chapter_end"])
        for _, context in fake.calls
        if context["phase"] == "chapters"
    ]
    assert chapter_ranges.count((1, 15)) == 1
    assert (1, 8) in chapter_ranges and (9, 15) in chapter_ranges
    assert [chapter.chapterNumber for chapter in plan.chapters] == list(range(1, 31))


def test_retry_and_split_budgets_do_not_exhaust_global_round_limit_early() -> None:
    attempts: dict[tuple[int, int], int] = {}

    def invalid(context: dict[str, Any]) -> str:
        value = json.loads(mock_content("plan", context))
        value["chapters"][0]["emotional_arc"] = ""
        return json.dumps(value, ensure_ascii=False)

    def responder(messages, context):
        if context["phase"] != "chapters":
            return _mock_result(context)
        key = (int(context["chapter_start"]), int(context["chapter_end"]))
        attempts[key] = attempts.get(key, 0) + 1
        count = key[1] - key[0] + 1
        if attempts[key] <= 2:
            return invalid(context)
        if count > 1:
            # 前两次格式校验失败、第三次输出截断，迫使规划器逐层拆分。
            return "", "length"
        return _mock_result(context)

    fake = ScriptedComplete(responder)
    events: list[tuple[str, str]] = []
    plan = asyncio.run(
        generate_story_plan(
            _book(8),
            SETTINGS,
            complete=fake,
            on_event=lambda level, message: events.append((level, message)),
            concurrency=8,
        )
    )
    chapter_calls = [context for _, context in fake.calls if context["phase"] == "chapters"]
    assert len(chapter_calls) == 45
    assert max(attempts.values()) == 3
    assert len(plan.chapters) == 8
    assert any("第 12 轮完成" in message for _, message in events)


def test_book_past_4800_chapters_allows_batch_width_above_80() -> None:
    fake = ScriptedComplete()
    plan = asyncio.run(
        generate_story_plan(
            _book(4801),
            SETTINGS,
            complete=fake,
            concurrency=8,
        )
    )
    ranges = planning_ranges(4801)
    assert len(ranges) == 60
    assert ranges[0].count == 81
    chapter_calls = [context for _, context in fake.calls if context["phase"] == "chapters"]
    assert len(chapter_calls) == 60
    assert max(context["chapter_end"] - context["chapter_start"] + 1 for context in chapter_calls) == 81
    assert len(plan.chapters) == 4801
    assert plan.chapters[-1].chapterNumber == 4801


def test_exhausted_batch_validation_fails_with_last_error_after_three_local_attempts() -> None:
    def responder(messages, context):
        if context["phase"] == "chapters":
            value = json.loads(mock_content("plan", context))
            for chapter in value["chapters"]:
                chapter["emotional_arc"] = ""
            return json.dumps(value, ensure_ascii=False)
        return _mock_result(context)

    fake = ScriptedComplete(responder)
    events: list[tuple[str, str]] = []
    with pytest.raises(ServiceError) as exc_info:
        asyncio.run(
            generate_story_plan(
                _book(5),
                SETTINGS,
                complete=fake,
                on_event=lambda level, message: events.append((level, message)),
                concurrency=1,
            )
        )
    assert exc_info.value.code == "LLM_SCHEMA_INVALID"
    assert "已通过 0/5 章" in exc_info.value.message
    assert len([context for _, context in fake.calls if context["phase"] == "chapters"]) == 3
    assert len([context for _, context in fake.calls if context["phase"] == "blueprint"]) == 1
    assert any(level == "warning" for level, _ in events)


def test_json_loader_accepts_fenced_prose_trailing_commas_and_double_encoding() -> None:
    assert load_json_object('说明：\n```json\n{"a": 1, "items": [1, 2,],}\n```\n完。') == {
        "a": 1,
        "items": [1, 2],
    }
    assert load_json_object('前缀 {"a": [1, 2,],} 后缀') == {"a": [1, 2]}
    encoded = json.dumps(json.dumps({"a": "中文"}, ensure_ascii=False), ensure_ascii=False)
    assert load_json_object(encoded) == {"a": "中文"}
    with pytest.raises(ServiceError) as exc_info:
        load_json_object('[{"a": 1}]')
    assert exc_info.value.code == "LLM_INVALID_JSON"
