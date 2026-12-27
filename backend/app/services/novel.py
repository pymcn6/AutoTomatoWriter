from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..errors import ServiceError


class StoryCharacter(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    name: str = Field(min_length=1, max_length=60)
    role: str = Field(min_length=1, max_length=80)
    identity: str = Field(min_length=1, max_length=800)
    appearance: str = Field(min_length=1, max_length=800)
    personality: str = Field(min_length=1, max_length=800)
    # 新规划的六项由 planner._validate_blueprint 强制要求。这里保留空字符串
    # 默认值，以便旧已批准规划仍可通过 StoryPlan.model_validate 写项目计划。
    contradiction: str = Field(default="", max_length=800)
    flaw: str = Field(default="", max_length=800)
    habit: str = Field(default="", max_length=800)
    voice: str = Field(default="", max_length=800)
    boundary: str = Field(default="", max_length=800)
    motivation: str = Field(min_length=1, max_length=800)
    fear: str = Field(default="", max_length=800)
    arc: str = Field(min_length=1, max_length=800)
    relationships: str = Field(min_length=1, max_length=1000)
    notes: str = Field(default="", max_length=800)


class PlotChapter(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    chapterNumber: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=80)
    core_event: str = Field(min_length=2, max_length=1200)
    emotional_arc: str = Field(min_length=2, max_length=600)
    chapter_goal: str = Field(min_length=2, max_length=800)
    reader_expectation: str = Field(min_length=2, max_length=800)
    suspense_hook: str = Field(min_length=2, max_length=800)
    ending_state: str = Field(min_length=2, max_length=800)


class StoryPlan(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    main_suspense: str = Field(min_length=2, max_length=1500)
    world_rules: str = Field(min_length=2, max_length=2500)
    style_guide: str = Field(min_length=2, max_length=2500)
    characters: list[StoryCharacter] = Field(min_length=1, max_length=12)
    foreshadowing_overview: str = Field(min_length=2, max_length=2500)
    chapters: list[PlotChapter] = Field(min_length=1)


class StoryArc(BaseModel):
    """全书的一个连续剧情阶段；每段对应一次分章规划请求。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    title: str = Field(min_length=2, max_length=80)
    summary: str = Field(min_length=10, max_length=1200)
    key_events: list[str] = Field(min_length=2, max_length=8)
    ending_state: str = Field(min_length=2, max_length=600)


class StoryBlueprint(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    main_suspense: str = Field(min_length=2, max_length=1500)
    world_rules: str = Field(min_length=2, max_length=2500)
    style_guide: str = Field(min_length=2, max_length=2500)
    characters: list[StoryCharacter] = Field(min_length=1, max_length=12)
    foreshadowing_overview: str = Field(min_length=2, max_length=2500)
    story_arcs: list[StoryArc] = Field(min_length=1, max_length=60)


class ChapterBatch(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    chapters: list[PlotChapter] = Field(min_length=1)


class ChapterNotes(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    next_preview: str = Field(default="", max_length=1000)
    foreshadowing: str = Field(default="", max_length=1000)
    new_terms: str = Field(default="", max_length=1000)


class DraftPayload(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    opening: str = Field(min_length=10, max_length=1200)
    body: str = Field(min_length=30, max_length=60000)
    ending_hook: str = Field(min_length=2, max_length=1200)
    notes: ChapterNotes = Field(default_factory=ChapterNotes)


class DraftRevision(BaseModel):
    """Repair or expand returns the same shape, so one validator handles both."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    opening: str = Field(min_length=10, max_length=1200)
    body: str = Field(min_length=30, max_length=80000)
    ending_hook: str = Field(min_length=2, max_length=1200)
    notes: ChapterNotes = Field(default_factory=ChapterNotes)
    change_note: str = Field(default="", max_length=500)


class LegacyDraftRevision(BaseModel):
    """兼容读取旧版已完成草稿；只用于去重修复，不校验新模型输出。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    opening: str = ""
    body: str = ""
    ending_hook: str = ""
    notes: ChapterNotes = Field(default_factory=ChapterNotes)
    change_note: str = ""


class DraftAddition(BaseModel):
    """只补写尚未达到字数要求时新增的正文段落，避免重新输出整章。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    addition: str = Field(min_length=30, max_length=6000)
    change_note: str = Field(default="", max_length=500)


class ChapterSummary(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    chapter_summary: str = Field(min_length=5, max_length=1600)
    key_events: list[str] = Field(min_length=1, max_length=8)
    character_states: str = Field(min_length=2, max_length=1400)
    new_settings: str = Field(default="", max_length=1400)
    open_threads: str = Field(default="", max_length=1400)


class CalendarWindow(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    time_window: str = Field(min_length=2, max_length=120)
    conflict: str = Field(min_length=2, max_length=400)
    hook: str = Field(min_length=2, max_length=400)


class CalendarOutline(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    windows: list[CalendarWindow] = Field(min_length=2, max_length=8)


_PREFIX = re.compile(
    r"^\s*(?:第\s*[0-9零〇一二三四五六七八九十百千万两]+\s*章|chapter\s*\d+)[\s:：、.．\-—·]*",
    re.IGNORECASE,
)
_CHAPTER_HEADING_LINE = re.compile(
    r"^\s*(?:>\s*)?(?:#{1,6}[ \t]+)?(?:\*\*)?"
    r"(?:第\s*[0-9零〇一二三四五六七八九十百千万两]+\s*章|chapter\s*\d+)"
    r"(?:[ \t]+|[：:、.．·—\-]+)\s*\S.*$",
    re.IGNORECASE,
)
_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_CHINESE_DIGITS = "零一二三四五六七八九"
_CHINESE_FOUR_DIGIT_UNITS = ("", "十", "百", "千")
_CHINESE_SECTION_UNITS = ("", "万", "亿", "万亿")


def clean_title(title: str, chapter_number: int | None = None) -> str:
    value = _PREFIX.sub("", title.strip(), count=1).strip()
    value = re.sub(r"\s+", " ", value)
    if chapter_number is not None:
        value = value[:24].strip(" -—_:：")
    return value


def chinese_chapter_number(number: int) -> str:
    """将常见章节号写成不带“第/章”的中文数字，例如 101 -> 一百零一。"""

    if number < 0 or number > 9_999_999_999_999_999:
        return str(number)
    if number == 0:
        return _CHINESE_DIGITS[0]

    def four_digits(value: int) -> str:
        parts: list[str] = []
        zero_pending = False
        for position in range(3, -1, -1):
            digit = (value // (10**position)) % 10
            if digit == 0:
                if parts:
                    zero_pending = True
                continue
            if zero_pending:
                parts.append("零")
                zero_pending = False
            parts.append(_CHINESE_DIGITS[digit] + _CHINESE_FOUR_DIGIT_UNITS[position])
        return "".join(parts)

    sections: list[int] = []
    remaining = number
    while remaining:
        sections.append(remaining % 10_000)
        remaining //= 10_000

    parts: list[str] = []
    zero_pending = False
    for index in range(len(sections) - 1, -1, -1):
        section = sections[index]
        if section == 0:
            if parts:
                zero_pending = True
            continue
        if parts and (zero_pending or section < 1_000):
            parts.append("零")
        parts.append(four_digits(section) + _CHINESE_SECTION_UNITS[index])
        zero_pending = False
    value = "".join(parts)
    # 10–19 在序数中写“十、十一…”而不是“一十、一十一…”。
    if value.startswith("一十"):
        value = value[1:]
    return value


def chapter_heading(chapter_number: int, title: str) -> str:
    """返回内部书稿的一级章题，例如“第一百零一章 旧信”。"""

    number = int(chapter_number)
    cleaned = clean_title(title, number)
    return f"第{chinese_chapter_number(number)}章 {cleaned}".rstrip()


def strip_leading_chapter_headings(text: str) -> str:
    """移除正文开头误写的旧章题；公开正文与模型输出规范化共用。"""

    normalized = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .lstrip("\ufeff")
    )
    lines = normalized.split("\n")
    first = next((index for index, line in enumerate(lines) if line.strip()), None)
    if first is None or not _CHAPTER_HEADING_LINE.fullmatch(lines[first].strip()):
        return text
    cursor = first + 1
    while cursor < len(lines) and (
        not lines[cursor].strip() or _CHAPTER_HEADING_LINE.fullmatch(lines[cursor].strip())
    ):
        cursor += 1
    return "\n".join(lines[cursor:]).strip()


def load_json_object(text: str) -> dict[str, Any]:
    """Parses a JSON object from plain text or a single fenced block."""

    raw = text.strip().lstrip("\ufeff")
    if not raw:
        raise ServiceError("LLM_INVALID_JSON", "模型返回了空内容。")
    candidates = [raw]
    for fenced in re.finditer(r"```(?:json)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL):
        candidates.append(fenced.group(1).strip())
    value: Any = None
    saw_object = False
    for candidate in candidates:
        for cleaned in (candidate, _strip_trailing_commas(candidate)):
            try:
                value = json.loads(cleaned)
            except json.JSONDecodeError:
                # 即使前后有说明文字，也从首个完整对象解码，避免把结尾的说明一并当 JSON。
                start = cleaned.find("{")
                if start < 0:
                    continue
                try:
                    value, _ = json.JSONDecoder().raw_decode(cleaned, start)
                except json.JSONDecodeError:
                    continue
            if isinstance(value, dict):
                saw_object = True
                break
            # 有些兼容网关会把 JSON 再编码成字符串。
            if isinstance(value, str):
                try:
                    nested = json.loads(value)
                except json.JSONDecodeError:
                    continue
                if isinstance(nested, dict):
                    value = nested
                    saw_object = True
                    break
        if saw_object:
            break
    if saw_object and isinstance(value, dict):
        return value
    if value is not None and not isinstance(value, (dict, str)):
        raise ServiceError("LLM_INVALID_JSON", "模型返回的 JSON 顶层必须是对象。")
    raise ServiceError("LLM_INVALID_JSON", "模型没有返回可解析的 JSON 对象。")


def _strip_trailing_commas(text: str) -> str:
    """去掉字符串之外紧随 } 或 ] 的多余逗号，其余内容保持原样。"""

    pieces: list[str] = []
    in_string = False
    escaped = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            pieces.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            pieces.append(char)
        elif char == ",":
            ahead = index + 1
            while ahead < len(text) and text[ahead] in " \t\r\n":
                ahead += 1
            if ahead < len(text) and text[ahead] in "}]":
                index += 1
                continue
            pieces.append(char)
        else:
            pieces.append(char)
        index += 1
    return "".join(pieces)


def parse_model(model: type[BaseModel], text: str, *, context: str) -> BaseModel:
    payload = load_json_object(text)
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        fields = []
        for error in exc.errors()[:4]:
            location = ".".join(str(part) for part in error.get("loc", ()))
            fields.append(f"{location}: {error.get('msg', 'invalid')}")
        raise ServiceError(
            "LLM_SCHEMA_INVALID", f"{context}不符合约定格式：{'；'.join(fields)}"
        ) from exc


def validate_story_plan(plan: StoryPlan, total_chapters: int) -> StoryPlan:
    if len(plan.chapters) != total_chapters:
        raise ServiceError(
            "PLAN_CHAPTER_COUNT",
            f"规划返回 {len(plan.chapters)} 章，要求 {total_chapters} 章；未保存该规划。",
        )
    seen: set[int] = set()
    cleaned: list[PlotChapter] = []
    for item in sorted(plan.chapters, key=lambda x: x.chapterNumber):
        if item.chapterNumber in seen or item.chapterNumber > total_chapters:
            raise ServiceError("PLAN_CHAPTER_NUMBER", "规划中的章节号重复或越界。")
        seen.add(item.chapterNumber)
        title = clean_title(item.title, item.chapterNumber)
        if len(title) < 2:
            raise ServiceError(
                "PLAN_CHAPTER_TITLE", f"第 {item.chapterNumber} 章标题清理后不足 2 个字符。"
            )
        cleaned.append(item.model_copy(update={"title": title}))
    if seen != set(range(1, total_chapters + 1)):
        raise ServiceError("PLAN_CHAPTER_NUMBER", "规划必须连续覆盖第 1 章到最后一章。")
    plan = plan.model_copy(update={"chapters": cleaned})
    for character in plan.characters:
        character.name = character.name[:40]
    return plan


def _safe_component(value: str) -> str:
    return _UNSAFE_FILENAME.sub("_", value).strip(" .，。")[:40] or "未命名"


def chapter_filename(number: int, title: str) -> str:
    return f"第{number:03d}章-{_safe_component(clean_title(title, number))}.md"


def chapter_relative_path(number: int, title: str) -> str:
    return f"04-正文/{chapter_filename(number, title)}"


def render_outline(
    book: Any, plan: StoryPlan, chapter_file_paths: dict[int, str]
) -> str:
    lines = [
        f"# 《{book.title}》大纲",
        "",
        "## 作品信息",
        f"- 题材：{book.genre or '未指定'}",
        f"- 频道：{'男频' if book.audience == 'male' else '女频'}",
        f"- 章节数：{book.total_chapters}",
        f"- 每章目标字数：{book.target_words_per_chapter}",
        f"- 每章最低字数：{book.min_words_per_chapter}",
        f"- 故事简介：{book.synopsis}",
        f"- 核心钩子：{book.core_hook}",
        f"- 主角设定：{book.protagonist}",
        f"- 主要配角：{book.supporting}",
        f"- 核心冲突：{book.main_conflict}",
        f"- 创意增量：{book.innovation}",
        f"- 补充要求：{book.extra_notes or '无'}",
        "",
        "## 主线悬念",
        plan.main_suspense,
        "",
        "## 世界观与规则",
        plan.world_rules,
        "",
        "## 读者期待与情绪曲线",
        plan.style_guide,
        "",
        "## 伏笔总览",
        plan.foreshadowing_overview,
        "",
        "## 分章规划",
    ]
    for chapter in plan.chapters:
        rel = chapter_file_paths[chapter.chapterNumber]
        lines.extend(
            [
                "",
                f"### 第{chapter.chapterNumber}章：{chapter.title}",
                f"- 文件：{rel}",
                f"- 核心事件：{chapter.core_event}",
                f"- 情绪弧线：{chapter.emotional_arc}",
                f"- 本章目标：{chapter.chapter_goal}",
                f"- 读者期待：{chapter.reader_expectation}",
                f"- 悬念钩子：{chapter.suspense_hook}",
                f"- 结尾状态：{chapter.ending_state}",
            ]
        )
    return "\n".join(lines) + "\n"


def render_characters(book: Any, characters: list[StoryCharacter]) -> str:
    lines = [f"# 《{book.title}》人物档案", ""]
    for c in characters:
        lines.extend(
            [
                f"## {c.name}",
                f"- 角色定位：{c.role}",
                f"- 身份：{c.identity}",
                f"- 外貌：{c.appearance}",
                f"- 性格：{c.personality}",
                f"- 内在矛盾：{c.contradiction}",
                f"- 致命缺陷与代价：{c.flaw}",
                f"- 压力下的习惯或重复错误：{c.habit}",
                f"- 说话方式与声纹：{c.voice}",
                f"- 底线与可能越界的条件：{c.boundary}",
                f"- 核心欲望与当前目标：{c.motivation}",
                f"- 核心恐惧：{c.fear}",
                f"- 人物弧光：{c.arc}",
                f"- 人物关系：{c.relationships}",
                f"- 备注：{c.notes or '无'}",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def render_style_guide(book: Any, plan: StoryPlan) -> str:
    return (
        f"# 《{book.title}》文风基准\n\n"
        f"- 用户指定基调：{book.tone or '未指定，按题材自然表达'}\n"
        f"- 用户补充要求：{book.extra_notes or '无'}\n\n"
        "## AI 写作基准\n"
        f"{plan.style_guide}\n\n"
        "## 写作约束\n"
        "- 中文叙述，避免翻译腔和堆砌辞藻。\n"
        "- 动作、对话、细节服务冲突，不复述大纲，不提前写后续章节。\n"
        "- 不输出写作说明、免责声明或 Markdown 代码块。\n"
    )


def render_foreshadowing(plan: StoryPlan) -> str:
    return (
        "# 伏笔追踪\n\n## 总览\n"
        f"{plan.foreshadowing_overview}\n\n"
        "## 分章记录\n"
        "每章完成后，从章节备注与摘要中追加。未回收的伏笔由后续章节承接。\n"
    )


def render_chapter(draft: DraftPayload, chapter_number: int, title: str) -> str:
    heading = chapter_heading(chapter_number, title)
    # 章题只属于内部书稿的一级标题和番茄的 title 字段。模型或旧稿若在开头
    # 误写了章题，在渲染书稿时清除，绝不把第二份章题带入公开正文。
    opening_source = strip_leading_chapter_headings(draft.opening).strip()
    opening = "\n".join(
        f"> {line.strip()}" if line.strip() else ">" for line in opening_source.splitlines()
    )
    notes = draft.notes
    return (
        f"# {heading}\n\n"
        "## 本章概要\n"
        f"- **本章悬念**：{draft.ending_hook}\n\n"
        "---\n\n"
        "## 章首引子\n\n"
        f"{opening}\n\n"
        "---\n\n"
        "## 正文\n\n"
        f"{draft.body.strip()}\n\n"
        f"{draft.ending_hook.strip()}\n\n"
        "---\n\n"
        "## 章节备注\n"
        f"- 本章悬念：{draft.ending_hook.strip()}\n"
        f"- 下章预告：{notes.next_preview or '（未记录）'}\n"
        f"- 伏笔标记：{notes.foreshadowing or '无'}\n"
        f"- 新名词登记：{notes.new_terms or '无'}\n"
    )


def render_summary_table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# 章节摘要",
        "",
        "| 章节 | 标题 | 本章摘要 | 关键事件 | 人物状态 | 未解线索 |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        cells = [
            f"第{row['chapter_number']}章",
            _cell(row.get("title", "")),
            _cell(row.get("chapter_summary", "")),
            _cell("；".join(row.get("key_events", []))),
            _cell(row.get("character_states", "")),
            _cell(row.get("open_threads", "")),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def render_project_plan(
    book: Any,
    plan: StoryPlan,
    chapter_status: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    chapters = []
    for item in plan.chapters:
        status = (chapter_status or {}).get(item.chapterNumber, {})
        chapters.append(
            {
                "chapterNumber": item.chapterNumber,
                "title": item.title,
                "filePath": chapter_relative_path(item.chapterNumber, item.title),
                "status": status.get("status", "pending"),
                "retryCount": status.get("retry_count", 0),
                "wordCount": status.get("word_count"),
                "wordCountPass": status.get("word_count_pass"),
            }
        )
    return {
        "title": book.title,
        "minWordsPerChapter": book.min_words_per_chapter,
        "maxWordsPerChapter": book.target_words_per_chapter,
        "chapters": chapters,
    }


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    ) as handle:
        handle.write(text)
        temp = Path(handle.name)
    temp.replace(path)


def write_json_atomic(path: Path, payload: Any) -> None:
    write_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def book_title_for_platform(title: str) -> str:
    return re.sub(r"\s+", "", title).strip("《》\"'“”")[:15]


def chapter_title_for_platform(chapter_number: int, title: str) -> str:
    """生成番茄独立的章节标题字段，始终保留章号并限制为 30 个字符。"""

    number = int(chapter_number)
    prefix = f"第{chinese_chapter_number(number)}章"
    cleaned = clean_title(title, number)
    if not cleaned:
        return prefix[:30]
    available = 30 - len(prefix) - 1
    if available < 2:
        return prefix[:30]
    return f"{prefix} {cleaned[:available].rstrip(' -—_:：')}"[:30]


def sign_pattern_label(value: int) -> str:
    return "完结签约" if value == 1 else "连载签约"


def draft_from_raw(payload: dict[str, Any]) -> DraftPayload:
    return DraftPayload.model_validate(payload)


def summary_to_row(summary: ChapterSummary) -> dict[str, Any]:
    return {
        "chapter_summary": summary.chapter_summary,
        "key_events": summary.key_events,
        "character_states": summary.character_states,
        "new_settings": summary.new_settings,
        "open_threads": summary.open_threads,
    }
