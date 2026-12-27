from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from ..config import Settings
from ..models import Book
from .writing_rules import CHARACTER_DEPTH_RULES, NATURAL_PROSE_RULES


@lru_cache(maxsize=64)
def _doc_cached(root: str, relative: str) -> str:
    from pathlib import Path

    path = Path(root) / relative
    return path.read_text(encoding="utf-8").strip()


def doc(settings: Settings, relative: str) -> str:
    return _doc_cached(str(settings.upstream_root / "novelist"), relative)


def book_brief(book: Book) -> dict[str, Any]:
    return {
        "title": book.title,
        "synopsis": book.synopsis,
        "genre": book.genre,
        "audience": "男频" if book.audience == "male" else "女频",
        "tone": book.tone,
        "core_hook": book.core_hook,
        "setting": book.setting,
        "protagonist": book.protagonist,
        "supporting": book.supporting,
        "main_conflict": book.main_conflict,
        "innovation": book.innovation,
        "extra_notes": book.extra_notes,
        "total_chapters": book.total_chapters,
        "min_words_per_chapter": book.min_words_per_chapter,
        "target_words_per_chapter": book.target_words_per_chapter,
        "sign_pattern": "完结签约，最后一章应完成主线并收束主要伏笔"
        if book.sign_pattern == "1"
        else "连载签约，本卷末要有阶段收束并保留继续追读的动力",
    }


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _system(docs: list[str]) -> str:
    return (
        "你是 AutoTomatoWriter 的中文长篇小说写作代理。以下内置的是上游 chinese-novelist-skill 的写作规则，"
        "必须遵守。现在由网站自动执行流程：用户不会在对话中出现，不要提问、不要等待确认、不要输出 TODO。\n"
        "输出必须是可被程序解析的单个 JSON 对象，禁止 Markdown 代码块、前后说明或注释。\n"
        "文字自然、具体、克制；不要堆砌形容词和空泛总结。下面的方法用于提高叙事质量，"
        "不是禁词表，也不作任何“AI 检测”承诺。\n\n"
        + "\n\n".join(docs)
    )


PLAN_SHAPE = {
    "main_suspense": "贯穿全书的主悬念（1-3 句）",
    "world_rules": "世界运行规则、时空背景、限制与代价（具体可执行）",
    "style_guide": "可执行的文风基准：视角、人物声纹区分、句式和节奏变化、对话作用、具体场景约束；避免机械排比与空泛升华",
    "characters": [
        {
            "name": "姓名",
            "role": "主角/搭档/对手等",
            "identity": "身份",
            "appearance": "可说清的特征",
            "personality": "性格与行为习惯，不用单一标签概括",
            "contradiction": "内在矛盾：外在想要与内心恐惧/真实需要如何拉扯（必须具体）",
            "flaw": "会付代价的缺陷或错误信念：它如何妨碍目标或伤害关系",
            "habit": "压力下才出现的可观察习惯或重复错误；它如何暴露缺陷、让人付出代价",
            "voice": "声纹：面对不同身份关系/压力时的句长、用词、称呼、会回避的话题、狠话与软话",
            "boundary": "底线与可能越界的条件：什么绝不会做，什么压力会让他破例",
            "motivation": "眼下最想得到或保住的具体目标，不写抽象愿望",
            "fear": "最怕失去/暴露什么；这会让他回避、撒谎或先发制人地做什么",
            "arc": "人物弧光",
            "relationships": "与主要人物的关系",
            "notes": "备注，可为空字符串",
        }
    ],
    "foreshadowing_overview": "计划埋设与回收的伏笔",
    "chapters": [
        {
            "chapterNumber": 1,
            "title": "2-24 字的章标题，不要带第N章前缀",
            "core_event": "本章核心事件，只写本章发生的事",
            "emotional_arc": "本章情绪变化",
            "chapter_goal": "本章要完成的剧情或人物目标",
            "reader_expectation": "读者读完本章想继续看什么",
            "suspense_hook": "章末钩子",
            "ending_state": "结尾时人物关系、信息差或处境的变化",
        }
    ],
}

BLUEPRINT_SHAPE = {
    "main_suspense": "贯穿全书的主悬念（1-3 句）",
    "world_rules": "世界运行规则、时空背景、限制与代价（具体可执行）",
    "style_guide": PLAN_SHAPE["style_guide"],
    "characters": PLAN_SHAPE["characters"],
    "foreshadowing_overview": "计划埋设与回收的伏笔",
    "story_arcs": [
        {
            "title": "本剧情阶段的标题，2-24 字",
            "summary": "本阶段主线的推进、冲突升级与关键转折，80-180 字",
            "key_events": ["本阶段不可省略的里程碑事件，3-5 项，每项一句"],
            "ending_state": "本阶段结束时的人物关系、信息差、处境和未决悬念，30-80 字",
        }
    ],
}

CHAPTER_BATCH_SHAPE = {
    "chapters": [
        {
            "chapterNumber": "目标范围内连续且唯一的整数章节号",
            "title": "2-24 字的章标题，不要带第N章前缀",
            "core_event": "只写本章发生的事，35-70 字",
            "emotional_arc": "本章情绪如何变化，10-25 字，不能只写一个词",
            "chapter_goal": "本章要完成的剧情或人物目标，15-40 字",
            "reader_expectation": "读者读完本章想继续看什么，15-40 字",
            "suspense_hook": "章末的具体钩子，15-40 字",
            "ending_state": "结尾时人物关系、信息差或处境的变化，15-40 字",
        }
    ]
}

CHAPTER_SHAPE = {
    "opening": "50-150 字左右的章首引子，制造悬念",
    "body": "正文，使用中文段落和对话，段落之间用 \\n\\n 分隔",
    "ending_hook": "一句话或一小段章末钩子，会另外附在正文之后",
    "notes": {
        "next_preview": "下章预告，1-2 句",
        "foreshadowing": "本章埋下或推进的伏笔，没有就写无",
        "new_terms": "本章首次出现的设定名词，没有就写无",
    },
}

REVISION_SHAPE = {
    "opening": "修订后的章首引子",
    "body": "修订后的完整正文",
    "ending_hook": "修订后的章末钩子",
    "notes": {"next_preview": "下章预告", "foreshadowing": "伏笔标记", "new_terms": "新名词登记"},
    "change_note": "一句话说明改了什么",
}

ADDITION_SHAPE = {
    "addition": "只写要新增的正文段落（不是重写后的全章），段落之间用 \\n\\n 分隔",
    "change_note": "一句话说明补写了哪些动作、对话或细节",
}


def planning_messages(book: Book, settings: Settings) -> list[dict[str, str]]:
    docs = _planning_docs(settings)
    instructions = (
        "\n\n## 本次任务\n"
        "用户已经完成书籍配置，请直接生成全书设定和分章规划。不要重新提问，不要要求确认，不要调用工具。\n"
        f"必须输出恰好 {book.total_chapters} 章，chapterNumber 从 1 连续到 {book.total_chapters}。"
        "每章只承担该章自己的推进，不把同一事件重复写成多章。所有主要人物的小传与动机要能支撑全书；"
        "contradiction、flaw、habit、voice、boundary、fear 六项必须写出该人物独有的具体内容，"
        "不能只填“复杂”“沉默寡言”“有底线”之类的空标签。\n"
        "请只输出以下结构的 JSON（示例中的文字必须换成你的创作）：\n"
        + _json(PLAN_SHAPE)
    )
    user = (
        "书籍设置：\n" + _json(book_brief(book))
        + "\n\n写作计划要求：章节大纲请覆盖完整的起承转合；最后一章必须对应签约模式的要求。"
    )
    return [
        {"role": "system", "content": _system(docs) + instructions},
        {"role": "user", "content": user},
    ]


def _planning_docs(settings: Settings) -> list[str]:
    return [
        doc(settings, "SKILL.md"),
        doc(settings, "references/flows/phase2-planning.md"),
        doc(settings, "references/guides/outline-template.md"),
        doc(settings, "references/guides/character-template.md"),
        doc(settings, "references/guides/character-building.md"),
        doc(settings, "references/guides/title-guide.md"),
        CHARACTER_DEPTH_RULES,
        NATURAL_PROSE_RULES,
    ]


def blueprint_messages(
    book: Book, settings: Settings, segments: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """第一步：只生成全局设定和逐段剧情蓝图，不要求一次输出数百章。"""

    instructions = (
        "\n\n## 本次任务：全书蓝图（第一步）\n"
        "用户已经完成书籍配置，请直接生成全书设定与剧情阶段蓝图。不要重新提问，不要要求确认，不要调用工具。\n"
        f"必须返回恰好 {len(segments)} 个 story_arcs，与用户给出的章节分段逐项一一对应；不得增删、合并或调整顺序。"
        "各阶段连起来必须覆盖完整起承转合，前后因果衔接，最后一阶段必须完成签约模式要求。"
        "这一步只输出蓝图，不要输出 chapters。\n"
        "为后续分章保持一致：人物动机、世界规则与关键伏笔必须明确，阶段里程碑不能互相重复。"
        "每个人物的 contradiction、flaw、habit、voice、boundary、fear 都必须具体到能指导正文写作，"
        "不能只填性格标签；style_guide 要写明如何让不同人物说不同的话、如何用选择和行动表现性格。\n"
        "请只输出以下结构的 JSON（示例文字必须换成你的创作）：\n"
        + _json(BLUEPRINT_SHAPE)
    )
    user = (
        "书籍设置：\n"
        + _json(book_brief(book))
        + "\n\n全书章节分段（story_arcs 的次序和数量必须与此完全一致）：\n"
        + _json(segments)
        + "\n\n写作计划要求：章节大纲覆盖完整起承转合；最后一阶段必须对应签约模式的要求。"
    )
    return [
        {"role": "system", "content": _system(_planning_docs(settings)) + instructions},
        {"role": "user", "content": user},
    ]


def chapter_batch_messages(
    book: Book,
    settings: Settings,
    blueprint: dict[str, Any],
    segments: list[dict[str, Any]],
    range_index: int,
    *,
    target_override: dict[str, Any] | None = None,
    feedback: str = "",
) -> list[dict[str, str]]:
    """第二步：固定只展开一个连续章节区间，失败时也只需重做本批。"""

    target = target_override or segments[range_index]
    instructions = (
        "\n\n## 本次任务：分批生成分章规划（第二步）\n"
        "全书设定和阶段蓝图已经确定。现在只生成本次目标范围内的分章规划，不要重写蓝图，不要输出目标范围之外的章节。\n"
        f"必须返回 chapters 数组，恰好 {target['chapter_count']} 项，chapterNumber 从 "
        f"{target['chapter_start']} 连续到 {target['chapter_end']}，不得跳号、重复或越界。\n"
        "每一章只承担自己的推进，不把同一事件拆成多章；开头承接上一阶段结束状态，结尾为下一阶段留下合理入口。"
        "标题与各梗概必须具体，不能空泛重复。\n"
        "这是分章提纲不是正文，请控制延迟与冗余：每章全部字段合计约 120-220 个汉字；"
        "core_event 35-70 字，emotional_arc 10-25 字，其余字段各 15-40 字。"
        "所有字符串必须非空且至少 2 个字符；emotional_arc 必须写出情绪变化，不能只填一个词。"
        "章标题 2-24 字，不带“第N章”前缀。\n"
        "请只输出以下结构的 JSON：\n"
        + _json(CHAPTER_BATCH_SHAPE)
    )
    arcs = blueprint.get("story_arcs", [])
    previous_stage = (
        {
            "title": segments[range_index - 1].get("title", ""),
            "ending_state": arcs[range_index - 1].get("ending_state", ""),
        }
        if range_index > 0
        else None
    )
    next_stage = (
        {
            "title": segments[range_index + 1].get("title", ""),
            "summary": arcs[range_index + 1].get("summary", ""),
        }
        if range_index + 1 < len(segments)
        else None
    )
    user = (
        "书籍设置：\n"
        + _json(book_brief(book))
        + "\n\n已确定的全书蓝图：\n"
        + _json(blueprint)
        + "\n\n本次目标范围：\n"
        + _json(target)
        + "\n\n相邻阶段参考（只用于衔接，不要提前写它们的内容）：\n"
        + _json({"previous": previous_stage, "next": next_stage})
    )
    messages = [
        {"role": "system", "content": _system(_planning_docs(settings)) + instructions},
        {"role": "user", "content": user},
    ]
    if feedback:
        messages.append(
            {
                "role": "user",
                "content": (
                    "上一轮输出未通过程序校验："
                    + feedback[:700]
                    + "。请修正上述问题，重新输出本范围的完整 JSON 对象；不要解释，不要输出 Markdown。"
                ),
            }
        )
    return messages


def _previous_block(previous_summaries: list[dict[str, Any]]) -> str:
    if not previous_summaries:
        return "这是第一章，没有前情摘要。"
    lines = []
    for entry in previous_summaries[-5:]:
        lines.append(
            f"- 第{entry.get('chapter_number')}章《{entry.get('title', '')}》："
            f"{entry.get('chapter_summary', '')} 关键事件："
            f"{'；'.join(entry.get('key_events', []) or [])}。"
            f"人物状态：{entry.get('character_states', '')}。"
            f"未解线索：{entry.get('open_threads', '') or '无'}。"
        )
    return "\n".join(lines)


def _chapter_context(
    book: Book,
    story_plan: dict[str, Any],
    chapter_plan: dict[str, Any],
    previous_summaries: list[dict[str, Any]],
    foreshadowing_excerpt: str = "",
) -> str:
    characters = [
        {
            "name": c.get("name"),
            "role": c.get("role"),
            "identity": c.get("identity"),
            "personality": c.get("personality"),
            "contradiction": c.get("contradiction", ""),
            "flaw": c.get("flaw", ""),
            "habit": c.get("habit", ""),
            "voice": c.get("voice", ""),
            "boundary": c.get("boundary", ""),
            "motivation": c.get("motivation"),
            "fear": c.get("fear", ""),
            "arc": c.get("arc"),
            "relationships": c.get("relationships"),
        }
        for c in story_plan.get("characters", [])
    ]
    titles = [
        f"第{c.get('chapterNumber')}章 {c.get('title')}"
        for c in story_plan.get("chapters", [])
    ]
    payload = {
        "book": book_brief(book),
        "main_suspense": story_plan.get("main_suspense", ""),
        "world_rules": story_plan.get("world_rules", ""),
        "style_guide": story_plan.get("style_guide", ""),
        "foreshadowing_overview": story_plan.get("foreshadowing_overview", ""),
        "characters": characters,
        "all_chapter_titles": titles,
        "current_chapter": chapter_plan,
    }
    context = _json(payload)
    extras = (
        "\n\n最近几章摘要（保持事实、称呼、关系与线索连续）：\n"
        + _previous_block(previous_summaries)
    )
    if foreshadowing_excerpt:
        extras += "\n\n伏笔追踪摘录（只承接已发生的事实，不要机械复述）：\n" + foreshadowing_excerpt
    return context + extras


def writer_messages(
    book: Book,
    story_plan: dict[str, Any],
    chapter_plan: dict[str, Any],
    previous_summaries: list[dict[str, Any]],
    foreshadowing_excerpt: str,
    settings: Settings,
) -> list[dict[str, str]]:
    docs = [
        doc(settings, "SKILL.md"),
        doc(settings, "references/guides/chapter-guide.md"),
        doc(settings, "references/guides/chapter-template.md"),
        CHARACTER_DEPTH_RULES,
        NATURAL_PROSE_RULES,
    ]
    n = int(chapter_plan["chapterNumber"])
    min_words = int(book.min_words_per_chapter)
    target_words = int(book.target_words_per_chapter)
    instructions = (
        f"\n\n## 本次写作任务\n现在只写第 {n} 章《{chapter_plan.get('title')}》。严格按当前分章规划、人物设定与文风基准写。"
        "不要写后续章节，不要复述上一章，不要把大纲原句当正文。\n"
        f"本章正文必须达到 {min_words} 字以上，请以约 {target_words} 字为写作目标，"
        f"尽量写到 {target_words} 字上下，不要卡着 {min_words} 字的底线收尾。字数由独立脚本判定；"
        "在动笔前先给关键冲突、人物反应、环境细节和对话留足篇幅，宁可把已规划的情节写充分，"
        "也不要因提前收束导致不足。不要为凑字数堆叠无意义重复；每个场景和段落只写一次，"
        "不能把已写过的长段落或其近义改写再次放进 opening、body 或 ending_hook。\n"
        "章首引子要制造进入本章的悬念，正文要有具体的动作、环境、对话与人物反应，结尾必须留下明确的追读钩子。\n"
        "只输出以下结构的 JSON：\n" + _json(CHAPTER_SHAPE)
    )
    user = _chapter_context(book, story_plan, chapter_plan, previous_summaries, foreshadowing_excerpt)
    return [
        {"role": "system", "content": _system(docs) + instructions},
        {"role": "user", "content": user},
    ]


def expand_messages(
    book: Book,
    story_plan: dict[str, Any],
    chapter_plan: dict[str, Any],
    previous_summaries: list[dict[str, Any]],
    foreshadowing_excerpt: str,
    current_draft: dict[str, Any],
    current_words: int,
    goal_words: int,
    settings: Settings,
) -> list[dict[str, str]]:
    docs = [
        doc(settings, "SKILL.md"),
        doc(settings, "references/guides/content-expansion.md"),
        doc(settings, "references/guides/chapter-template.md"),
        CHARACTER_DEPTH_RULES,
        NATURAL_PROSE_RULES,
    ]
    n = int(chapter_plan["chapterNumber"])
    instructions = (
        f"\n\n## 本次任务：定向扩充第 {n} 章\n当前纯正文有效字数约 {current_words}，本书下限 {book.min_words_per_chapter}，"
        f"规划目标约 {book.target_words_per_chapter}。请在保留现有情节、事实和有效文字的前提下扩写，"
        f"使至少 {goal_words} 字，且绝不低于 {book.min_words_per_chapter} 字。\n"
        "优先补足：人物在冲突中的具体反应、动作与感官细节、有潜台词的对话、场景中的阻力、因果衔接。"
        "不要复述大纲，不要增加与后续章节冲突的新事件，不要机械重复句子。"
        "保留原有内容时只出现一次，不复制旧段落，也不要把同一段换几个词再次写一遍。\n"
        "返回修订后的完整章节（不是增量片段），只输出以下结构的 JSON：\n" + _json(REVISION_SHAPE)
    )
    context = _chapter_context(book, story_plan, chapter_plan, previous_summaries, foreshadowing_excerpt)
    user = context + "\n\n当前章节草稿（JSON）：\n" + _json(current_draft)
    return [
        {"role": "system", "content": _system(docs) + instructions},
        {"role": "user", "content": user},
    ]


def repair_messages(
    book: Book,
    story_plan: dict[str, Any],
    chapter_plan: dict[str, Any],
    previous_summaries: list[dict[str, Any]],
    foreshadowing_excerpt: str,
    current_draft: dict[str, Any],
    feedback: str,
    settings: Settings,
) -> list[dict[str, str]]:
    docs = [
        doc(settings, "SKILL.md"),
        doc(settings, "references/guides/chapter-guide.md"),
        doc(settings, "references/guides/chapter-template.md"),
        CHARACTER_DEPTH_RULES,
        NATURAL_PROSE_RULES,
    ]
    n = int(chapter_plan["chapterNumber"])
    instructions = (
        f"\n\n## 本次任务：修正第 {n} 章\n独立质量检查未通过，问题如下：\n{feedback}\n"
        "只修正这些问题，尽量保留原有情节与有效文字。若涉及字数不足，必须保留原有正文并作定向扩充。"
        "不要增加超出当前章节规划的重大事件，不要改变已确定的人物动机。"
        "每个长段落只能出现一次；已有段落不能复制到其他位置，也不要只改标点或少量措辞重复提交。\n"
        "返回修订后的完整章节，只输出以下结构的 JSON：\n" + _json(REVISION_SHAPE)
    )
    context = _chapter_context(book, story_plan, chapter_plan, previous_summaries, foreshadowing_excerpt)
    user = context + "\n\n当前章节草稿（JSON）：\n" + _json(current_draft)
    return [
        {"role": "system", "content": _system(docs) + instructions},
        {"role": "user", "content": user},
    ]


def addition_messages(
    book: Book,
    story_plan: dict[str, Any],
    chapter_plan: dict[str, Any],
    previous_summaries: list[dict[str, Any]],
    foreshadowing_excerpt: str,
    current_draft: dict[str, Any],
    current_words: int,
    goal_words: int,
    required_words: int,
    settings: Settings,
) -> list[dict[str, str]]:
    """字数不足且整章重写增益很小时，只请求可接在正文末尾的新增段落。"""

    docs = [
        doc(settings, "SKILL.md"),
        doc(settings, "references/guides/content-expansion.md"),
        doc(settings, "references/guides/chapter-template.md"),
        CHARACTER_DEPTH_RULES,
        NATURAL_PROSE_RULES,
    ]
    n = int(chapter_plan["chapterNumber"])
    instructions = (
        f"\n\n## 本次任务：只补写第 {n} 章缺少的正文\n"
        f"当前完整章节的有效字数 {current_words}，未达到最低要求 {book.min_words_per_chapter}；"
        f"规划目标约 {book.target_words_per_chapter}，本轮应让全章至少达到 {goal_words} 字。\n"
        "上一轮修订对现有正文的提升不足。本轮不要重写、复述或压缩现有章稿，"
        "只写准备接在现有正文末尾、章末钩子之前的新增段落。\n"
        "请阅读当前草稿的结尾与章末钩子，紧接现有最后一个场面继续推进本章已规划的情节。"
        f"新增文本本身必须至少含 {required_words} 个有效汉字，建议略多写一些留出余量"
        "（标点、空白、字段名不计）。\n"
        "必须写出实际发生的动作、带有目的的对话、人物反应、环境与感官细节和因果推进；"
        "不能只给提纲、总结、重复句或一两句短话。不要新增超出本章规划的重大事件或设定。"
        "逐段核对当前草稿的 opening、body、ending_hook：同一段、换几个词的段落、只改标点的段落"
        "都算重复，绝不能再次放进 addition；也不要把原稿改写后伪装成新增内容。\n"
        "只输出以下结构的 JSON，addition 只包含新增正文，不包含 opening、ending_hook 或原有正文：\n"
        + _json(ADDITION_SHAPE)
    )
    context = _chapter_context(book, story_plan, chapter_plan, previous_summaries, foreshadowing_excerpt)
    user = context + "\n\n当前章节草稿（JSON）：\n" + _json(current_draft)
    return [
        {"role": "system", "content": _system(docs) + instructions},
        {"role": "user", "content": user},
    ]


def polish_messages(
    book: Book,
    story_plan: dict[str, Any],
    chapter_plan: dict[str, Any],
    previous_summaries: list[dict[str, Any]],
    foreshadowing_excerpt: str,
    current_draft: dict[str, Any],
    settings: Settings,
) -> list[dict[str, str]]:
    """定稿前的保真编辑：不负责加剧情或凑字数，只消除确实存在的模板化表达。"""

    n = int(chapter_plan["chapterNumber"])
    instructions = (
        f"\n\n## 本次任务：第 {n} 章自然叙事审校（定稿编辑，不是扩写或重写）\n"
        "先读懂本章要办的事、在场人物各自想要什么/怕什么，再按表达、场景、局部因果三层检查。"
        "只修有原文证据且确实影响阅读的问题，采用最小改法；没有问题的句子和段落原样保留，"
        "不要为了显得改得多而重写，也不按词表机械替换。\n"
        "检查顺序：\n"
        "- 表达层：删去空泛升华、同义情绪总结、复述、元话语、机械排比、说明书式对白和无来源的装饰细节。"
        "动作和上下文已说清情绪时停在动作上；但动作说不出的必要心理（权衡、误判、隐瞒）必须保留，不能为了“去味”删光心理。\n"
        "- 场景层：若关键冲突或选择只用概述带过，可把本章已经确定的行动写成具体场面，补入视角人物会注意的一两个准确细节、"
        "带目的的对话或阻力。不新增事件、后果、人物或设定，不把每件小事都拉成长场景；该概述的过场仍概述。\n"
        "- 局部因果层：看人物是否只依据自己已知的信息行动，决定是否有前文动机或当下压力支撑，时间、伤势、物件与关系有无跳步。"
        "若只需一句已可推知的桥接可以补；若必须新增秘密、事件或改变后续才能修，保留原稿，不要偷偷改写。\n"
        "硬约束：\n"
        "1. 保留全部已发生事件、事实、数字、时间顺序、否定与因果；不新增事件、角色、设定、线索、回忆或结局，不改章末状态与钩子。\n"
        "2. 保持视角人物的知识边界和叙述人称，不突然全知、不替人物解释其没意识到的真相；不改称呼、关系、人物动机。\n"
        "3. 保留三个部分的全部有效信息与字段结构，notes 中已登记的伏笔、预告、新词不得丢失；不得用概括句替换完整场景。\n"
        "4. 可以删去重复解释、空泛升华、元话语、机械排比和同义堆叠，但不能把字数压到最低要求以下，"
        "也不得靠新增无意义细节补长度。发现同一长段落在不同位置重复时，只保留最适合的一处，"
        "不要用改写后的副本保留两遍。若没有足够把握既提质又保真，直接原样返回。\n"
        "5. 优先处理：已成段、反复出现、最影响自然度或人物可信度的问题，而不是孤立的标点、单个词或有意排比。"
        "保留有效冲突、潜台词、爽点和人物自己的语气；不确定是否更好就保持原样。\n\n"
        "只输出一个修订后的完整 JSON 对象：\n"
        + _json(REVISION_SHAPE)
        + "\nchange_note 用一句话说明实际修改；未改动时写“保留原稿”。"
    )
    context = _chapter_context(book, story_plan, chapter_plan, previous_summaries, foreshadowing_excerpt)
    user = context + "\n\n待审校的当前章节草稿（JSON）：\n" + _json(current_draft)
    return [
        {
            "role": "system",
            "content": (
                "你是长篇小说定稿前的自然叙事编辑。"
                + _system([NATURAL_PROSE_RULES, CHARACTER_DEPTH_RULES])
                + instructions
            ),
        },
        {"role": "user", "content": user},
    ]


def summary_messages(
    book: Book,
    chapter_plan: dict[str, Any],
    chapter_markdown: str,
    settings: Settings,
) -> list[dict[str, str]]:
    template = doc(settings, "references/guides/summary-template.md")
    shape = {
        "chapter_summary": "本章事实摘要 100-250 字",
        "key_events": ["关键事件，2-6 条"],
        "character_states": "人物状态与关系变化",
        "new_settings": "新增设定或名词，没有写无",
        "open_threads": "尚未回收的伏笔与悬念",
    }
    system = (
        "你负责维护长篇小说的事实摘要，供后续章节保持连续性。只记录已发生的事实，不推测后续剧情，不评价文笔。\n"
        "参考上游摘要模板：\n" + template + "\n\n只输出如下 JSON：\n" + _json(shape)
    )
    user = (
        f"书名：《{book.title}》\n第{chapter_plan['chapterNumber']}章《{chapter_plan['title']}》\n\n"
        + chapter_markdown
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def calendar_messages(
    book: Book,
    story_plan: dict[str, Any],
    approved_at: str,
    settings: Settings,
) -> list[dict[str, str]]:
    shape = {
        "windows": [
            {"time_window": "具体日期 + 时段", "conflict": "适合发布的情节冲突", "hook": "对应的追读钩子"}
        ]
    }
    system = (
        "你是网络小说的更新节奏编辑。请根据全书题材与章节安排，为批准日之后 7 天设计 3-5 个适合发布的时间窗口。"
        "只给发布节奏建议，不保证平台审核或流量结果。时区固定为 Asia/Shanghai。只输出 JSON：\n"
        + _json(shape)
    )
    titles = [c.get("title") for c in story_plan.get("chapters", [])[:20]]
    user = (
        f"批准时间：{approved_at}（Asia/Shanghai）\n书名：《{book.title}》\n题材：{book.genre}\n"
        f"基调：{book.tone}\n核心钩子：{book.core_hook}\n总章数：{book.total_chapters}\n前 20 章标题：{'、'.join(str(t) for t in titles)}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
