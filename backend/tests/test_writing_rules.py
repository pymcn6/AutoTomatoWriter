"""写作规则升级的契约测试：规划字段、规则注入顺序与旧规划兼容。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.errors import ServiceError
from app.services.mock_llm import mock_content
from app.services.novel import (
    StoryBlueprint,
    StoryCharacter,
    StoryPlan,
    chapter_heading,
    render_characters,
)
from app.services.planner import _validate_blueprint
from app.services.prompts import (
    expand_messages,
    planning_messages,
    polish_messages,
    repair_messages,
    writer_messages,
)
from app.services.workspaces import WorkspaceService

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = SimpleNamespace(upstream_root=ROOT / "backend" / "upstream")


def _book() -> Any:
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
        total_chapters=1,
        min_words_per_chapter=1200,
        target_words_per_chapter=1500,
        sign_pattern="1",
    )


def _plan() -> dict[str, Any]:
    return json.loads(mock_content("plan", {"title": "潮声旧信", "total_chapters": 1}))


def _text(messages: list[dict[str, str]]) -> str:
    return "\n".join(message["content"] for message in messages)


def test_fresh_blueprint_requires_and_renders_character_pressure_fields() -> None:
    plan = StoryPlan.model_validate(_plan())
    for character in plan.characters:
        for field in ("contradiction", "flaw", "habit", "voice", "boundary", "fear"):
            assert getattr(character, field)
    rendered = render_characters(SimpleNamespace(title="潮声旧信"), plan.characters)
    for heading in ("内在矛盾", "致命缺陷与代价", "压力下的习惯或重复错误", "核心恐惧"):
        assert heading in rendered

    incomplete = plan.characters[0].model_dump()
    incomplete.pop("fear")
    # 数据模型允许读入旧档案；新规划在 planner 的语义校验才被强制补齐。
    assert StoryCharacter.model_validate(incomplete).fear == ""
    blueprint = StoryBlueprint.model_validate(
        json.loads(
            mock_content(
                "plan",
                {"phase": "blueprint", "total_chapters": 1, "range_count": 1},
            )
        )
    )
    with pytest.raises(ServiceError) as caught:
        bad = blueprint.model_copy(deep=True)
        bad.characters[0].fear = ""
        _validate_blueprint(bad, 1)
    assert caught.value.code == "LLM_SCHEMA_INVALID"
    assert "fear" in caught.value.message and "核心恐惧" in caught.value.message


def test_planning_injects_character_guide_and_new_schema_fields() -> None:
    messages = planning_messages(_book(), SETTINGS)
    prompt = _text(messages)
    assert "矛盾创造深度" in prompt  # 此前未注入的已打包 character-building 指南现已实际进入提示。
    assert "人物驱动规则" in prompt and "自然叙事与修订规则" in prompt
    for field in ("contradiction", "flaw", "habit", "voice", "boundary", "fear"):
        assert field in prompt
    assert "不能只填" in prompt and "最怕失去/暴露什么" in prompt


def test_draft_and_revision_prompts_carry_character_and_natural_prose_rules() -> None:
    book = _book()
    plan = _plan()
    chapter = plan["chapters"][0]
    plan["chapters"] = [chapter]
    draft = json.loads(mock_content("draft", {"chapter_number": 1}))
    common = (_book(), plan, chapter, [], "")
    writer_prompt = _text(writer_messages(*common, SETTINGS))
    expected_heading = chapter_heading(1, chapter["title"])
    for label in ("人物驱动规则", "自然叙事与修订规则", "性格藏在选择里", "对白要做事，潜台词要有条件"):
        assert label in writer_prompt
    assert "请以约 1500 字为写作目标" in writer_prompt
    assert "不要卡着 1200 字的底线收尾" in writer_prompt
    assert "若只达到下限但情节已经很完整" not in writer_prompt
    assert f"“{expected_heading}”" in writer_prompt
    assert "opening 字段的第一行必须原样写" in writer_prompt
    assert "空格接标题" in writer_prompt
    for key in ('"fear":', '"habit":', '"voice":', '"boundary":'):
        assert key in writer_prompt

    expand_prompt = _text(expand_messages(*common, draft, 800, 1200, SETTINGS))
    repair_prompt = _text(repair_messages(*common, draft, "字数不足", SETTINGS))
    polish_prompt = _text(polish_messages(*common, draft, SETTINGS))
    for prompt in (expand_prompt, repair_prompt, polish_prompt):
        assert "自然叙事与修订规则" in prompt
        assert f"“{expected_heading}”" in prompt
    for layer in ("表达层", "场景层", "局部因果层"):
        assert layer in polish_prompt
    assert "不新增事件" in polish_prompt and "不得用概括句替换完整场景" in polish_prompt
    assert "直接原样返回" in polish_prompt


def test_old_approved_plan_without_new_fields_still_builds_writer_context(tmp_path: Path) -> None:
    book = _book()
    plan = _plan()
    plan["chapters"] = [plan["chapters"][0]]
    for character in plan["characters"]:
        for field in ("contradiction", "flaw", "habit", "voice", "boundary", "fear"):
            character.pop(field, None)
    # 每章完成时 WorkspaceService.write_project_plan 会重新校验旧大纲，不能因此失败。
    assert StoryPlan.model_validate(plan).chapters[0].chapterNumber == 1
    book.id = 1
    book.outline_json = plan
    workspace = WorkspaceService(SimpleNamespace(upstream_root=ROOT / "backend" / "upstream", workspaces_root=tmp_path))
    project = workspace.write_project_plan(book, [])
    assert book.writing_plan_json is project
    assert project["chapters"][0]["chapterNumber"] == 1
    assert (tmp_path / "book-1" / "02-写作计划.json").is_file()
    messages = writer_messages(book, plan, plan["chapters"][0], [], "", SETTINGS)
    prompt = _text(messages)
    # 旧已批准规划不强制回写、不报错；缺失字段为空，新规则仍要求保持既有动机。
    assert '"contradiction": ""' in prompt
    assert "人物驱动规则" in prompt
    assert "不要让人物为了推进大纲突然做不符合动机的事" in prompt
