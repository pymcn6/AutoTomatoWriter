from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.fanqie import (
    chapter_markdown_to_plain_text,
    draft_plain_text,
    plain_text_to_html,
)
from app.services.novel import (
    ChapterNotes,
    DraftPayload,
    chapter_heading,
    chapter_title_for_platform,
    chinese_chapter_number,
    render_chapter,
)
from app.worker import build_publication


def _nonblank_lines(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def _paragraphs(*texts: str) -> str:
    return "".join(f"<p>{text}</p>" for text in texts)


def test_template_chapter_snapshot_keeps_subheadings_lists_topics_and_ending_hook():
    draft = DraftPayload(
        opening=(
            "暴雨封城，<b>钟楼</b>下多了一封没有署名的信。\n"
            "## 引子里的二级标题\n"
            "#悬疑# #雨夜#"
        ),
        body="\n".join(
            [
                "第一段：她把信拆开，纸页上只有一句话。",
                "",
                "## 第一节 雨幕",
                "",
                "### 一、钟声",
                "",
                "钟楼里传来<回声> & “第十二下”。",
                "",
                "- 第一条线索：铜钥匙",
                "- 第二条线索：旧车票",
                "1. 第一个嫌疑人",
                "2. 第二个嫌疑人",
                "",
                "#悬疑# #都市奇谈#",
                "",
                "---",
                "",
                "***",
                "",
                "___",
                "",
                "- - -",
                "",
                "* * *",
                "",
                "_ _ _",
                "",
                "第二段正文：她沿着湿漉漉的台阶往上走，没有回头。",
            ]
        ),
        ending_hook="钟声停下时，她听见身后有人叫出了她从未告诉过任何人的名字。",
        notes=ChapterNotes(
            next_preview="下章预告：不要把这句话发布出去。",
            foreshadowing="伏笔：不要把这条备注发布出去。",
            new_terms="新名词：不要把这个登记发布出去。",
        ),
    )
    markdown = render_chapter(draft, 3, "雨夜来信")
    # 防止模板更名后回归测试悄悄失效。
    assert all(name in markdown for name in ("## 本章概要", "## 章首引子", "## 正文", "## 章节备注"))

    plain = chapter_markdown_to_plain_text(markdown)
    assert _nonblank_lines(plain) == [
        "> 暴雨封城，<b>钟楼</b>下多了一封没有署名的信。",
        "> ## 引子里的二级标题",
        "> #悬疑# #雨夜#",
        "第一段：她把信拆开，纸页上只有一句话。",
        "## 第一节 雨幕",
        "### 一、钟声",
        "钟楼里传来<回声> & “第十二下”。",
        "- 第一条线索：铜钥匙",
        "- 第二条线索：旧车票",
        "1. 第一个嫌疑人",
        "2. 第二个嫌疑人",
        "#悬疑# #都市奇谈#",
        "第二段正文：她沿着湿漉漉的台阶往上走，没有回头。",
        "钟声停下时，她听见身后有人叫出了她从未告诉过任何人的名字。",
    ]
    assert plain.rstrip().endswith(draft.ending_hook)
    assert "不要把" not in plain and "本章悬念" not in plain and "本章概要" not in plain

    rendered = plain_text_to_html(plain)
    assert rendered == _paragraphs(
        "暴雨封城，&lt;b&gt;钟楼&lt;/b&gt;下多了一封没有署名的信。",
        "引子里的二级标题",
        "#悬疑# #雨夜#",
        "第一段：她把信拆开，纸页上只有一句话。",
        "第一节 雨幕",
        "一、钟声",
        "钟楼里传来&lt;回声&gt; &amp; “第十二下”。",
        "第一条线索：铜钥匙",
        "第二条线索：旧车票",
        "第一个嫌疑人",
        "第二个嫌疑人",
        "#悬疑# #都市奇谈#",
        "第二段正文：她沿着湿漉漉的台阶往上走，没有回头。",
        draft.ending_hook,
    )
    assert rendered.endswith(f"<p>{draft.ending_hook}</p>")
    assert "\n" not in rendered and "<b>" not in rendered and "<回声>" not in rendered
    assert "&lt;b&gt;" in rendered and "&lt;回声&gt;" in rendered and "&amp;" in rendered
    assert all(f"<p>{marker}</p>" not in rendered for marker in ("---", "***", "___", "- - -"))
    assert "不要把" not in rendered and "本章悬念" not in rendered and "本章概要" not in rendered
    assert "#悬疑# #都市奇谈#" in rendered

    # 发布器实际使用的快照必须与上面逐字一致，而不只是“包含某段文字”。
    snapshot = build_publication(
        SimpleNamespace(id=41),
        SimpleNamespace(id=97, chapter_number=3, title="雨夜来信", content_md=markdown),
    )
    assert snapshot.title == "第三章 雨夜来信"
    assert snapshot.content_text == plain
    assert snapshot.content_html == rendered


def test_body_subheadings_do_not_switch_template_sections():
    markdown = (
        "# 第2章 试炼\n\n"
        "## 本章概要\n\n"
        "- **本章悬念**：概要里的秘密钩子。\n\n"
        "---\n\n"
        "## 章首引子\n\n"
        "> 引子第一行。\n\n"
        "> 引子第二行。\n\n"
        "---\n\n"
        "## 正文\n\n"
        "正文第一段。\n\n"
        "## 第一节 风起\n\n"
        "正文第二段。\n\n"
        "### 小节标题\n\n"
        "正文第三段。\n\n"
        "## 尾声\n\n"
        "正文第四段。\n\n"
        "## 另一个二级标题\n\n"
        "正文第五段。\n\n"
        "最后一句是结尾钩子。\n\n"
        "---\n\n"
        "## 章节备注\n\n"
        "- 备注不要发布。\n"
    )
    plain = chapter_markdown_to_plain_text(markdown)
    assert _nonblank_lines(plain) == [
        "> 引子第一行。",
        "> 引子第二行。",
        "正文第一段。",
        "## 第一节 风起",
        "正文第二段。",
        "### 小节标题",
        "正文第三段。",
        "## 尾声",
        "正文第四段。",
        "## 另一个二级标题",
        "正文第五段。",
        "最后一句是结尾钩子。",
    ]
    assert plain.rstrip().endswith("最后一句是结尾钩子。")
    assert "概要里的秘密钩子" not in plain and "备注不要发布" not in plain

    rendered = plain_text_to_html(plain)
    assert rendered == _paragraphs(
        "引子第一行。",
        "引子第二行。",
        "正文第一段。",
        "第一节 风起",
        "正文第二段。",
        "小节标题",
        "正文第三段。",
        "尾声",
        "正文第四段。",
        "另一个二级标题",
        "正文第五段。",
        "最后一句是结尾钩子。",
    )
    assert rendered.endswith("<p>最后一句是结尾钩子。</p>")
    assert "本章概要" not in rendered and "章节备注" not in rendered and "备注不要发布" not in rendered


def test_template_like_subheadings_inside_body_stay_in_the_body():
    markdown = (
        "# 第3章 回声\n\n"
        "## 本章概要\n\n"
        "- **本章悬念**：概要不应发布。\n\n"
        "## 章首引子\n\n"
        "> 引子。\n\n"
        "## 正文\n\n"
        "正文开始。\n\n"
        "## 正文\n\n"
        "这里的“正文”只是场景小标题。\n\n"
        "## 章首引子\n\n"
        "这里的“章首引子”也是正文小标题。\n\n"
        "## 本章概要\n\n"
        "这里的“本章概要”同样是正文小标题。\n\n"
        "## 尾声\n\n"
        "尾声仍然是正文。\n\n"
        "钩子必须在最后。\n\n"
        "## 章节备注\n\n"
        "- 作者备注不要发布。\n"
    )
    plain = chapter_markdown_to_plain_text(markdown)
    assert _nonblank_lines(plain) == [
        "> 引子。",
        "正文开始。",
        "## 正文",
        "这里的“正文”只是场景小标题。",
        "## 章首引子",
        "这里的“章首引子”也是正文小标题。",
        "## 本章概要",
        "这里的“本章概要”同样是正文小标题。",
        "## 尾声",
        "尾声仍然是正文。",
        "钩子必须在最后。",
    ]
    assert plain.rstrip().endswith("钩子必须在最后。")
    assert "概要不应发布" not in plain and "作者备注不要发布" not in plain
    assert plain_text_to_html(plain) == _paragraphs(
        "引子。",
        "正文开始。",
        "正文",
        "这里的“正文”只是场景小标题。",
        "章首引子",
        "这里的“章首引子”也是正文小标题。",
        "本章概要",
        "这里的“本章概要”同样是正文小标题。",
        "尾声",
        "尾声仍然是正文。",
        "钩子必须在最后。",
    )


def test_horizontal_rules_are_skipped_without_harming_dashes_or_lists():
    text = "\n".join(
        [
            "上一段。",
            "---",
            "***",
            "___",
            "- - -",
            "* * *",
            "_ _ _",
            "------",
            "  ---  ",
            "——破折号保留。",
            "他说---然后停住。",
            "---正文不是分隔线。",
            "- 连字符列表项。",
            "* 星号列表项。",
            "+ 加号列表项。",
            "1. 有序列表项。",
            "2) 括号有序列表项。",
            "下一段。",
        ]
    )
    rendered = plain_text_to_html(text)
    assert rendered == _paragraphs(
        "上一段。",
        "——破折号保留。",
        "他说---然后停住。",
        "---正文不是分隔线。",
        "连字符列表项。",
        "星号列表项。",
        "加号列表项。",
        "有序列表项。",
        "括号有序列表项。",
        "下一段。",
    )
    assert "——破折号保留。" in rendered and "他说---然后停住。" in rendered
    assert all(f"<p>{marker}</p>" not in rendered for marker in ("---", "***", "___", "------"))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# 一级标题", "<p>一级标题</p>"),
        ("## 第二节 风起", "<p>第二节 风起</p>"),
        ("### 一、钟声 ###", "<p>一、钟声</p>"),
        ("###### C#", "<p>C#</p>"),
        ("####### 不是标题", "<p>####### 不是标题</p>"),
        ("#逆袭#", "<p>#逆袭#</p>"),
        ("#逆袭# #都市#", "<p>#逆袭# #都市#</p>"),
        ("#逆袭# 新书上线", "<p>#逆袭# 新书上线</p>"),
        ("> ## 引用里的小标题", "<p>引用里的小标题</p>"),
        ("- ## 列表里的小标题", "<p>列表里的小标题</p>"),
        ("##", ""),
        ("###   ", ""),
    ],
)
def test_markdown_headings_and_topic_tags_become_safe_paragraph_text(source, expected):
    assert plain_text_to_html(source) == expected


def test_markdown_conversion_still_escapes_every_kind_of_html():
    text = "\n".join(
        [
            "## <img src=x onerror=alert(1)>",
            "### <script>alert('x')</script> & </p><p>注入</p>",
            "> <b>引用</b> & “引号”",
            "- <svg onload=alert(1)>",
            "#话题# <iframe src=//evil.example>",
            "<style>p{display:none}</style>",
            "---<script>alert(2)</script>",
            "---",
        ]
    )
    rendered = plain_text_to_html(text)
    assert rendered == _paragraphs(
        "&lt;img src=x onerror=alert(1)&gt;",
        "&lt;script&gt;alert('x')&lt;/script&gt; &amp; &lt;/p&gt;&lt;p&gt;注入&lt;/p&gt;",
        "&lt;b&gt;引用&lt;/b&gt; &amp; “引号”",
        "&lt;svg onload=alert(1)&gt;",
        "#话题# &lt;iframe src=//evil.example&gt;",
        "&lt;style&gt;p{display:none}&lt;/style&gt;",
        "---&lt;script&gt;alert(2)&lt;/script&gt;",
    )
    assert "&lt;script&gt;alert('x')&lt;/script&gt;" in rendered
    assert "<p>---&lt;script&gt;alert(2)&lt;/script&gt;</p>" in rendered
    inner = rendered.replace("<p>", "").replace("</p>", "")
    assert "<" not in inner and ">" not in inner


def test_draft_plain_text_keeps_opening_body_and_ending_hook_in_order():
    plain = draft_plain_text(" 引子。 ", "\n正文第一段。\n\n正文第二段。\n", " 钩子。 ")
    assert plain == "引子。\n\n正文第一段。\n\n正文第二段。\n\n钩子。"
    assert plain_text_to_html(plain) == _paragraphs(
        "引子。",
        "正文第一段。",
        "正文第二段。",
        "钩子。",
    )
    assert draft_plain_text(" ", "", "\n") == ""


def test_markdown_without_template_sections_is_still_published_as_paragraphs():
    markdown = "# 旧稿标题\n\n第一段。\n\n## 小标题\n\n第二段。\n"
    plain = chapter_markdown_to_plain_text(markdown)
    assert plain == markdown
    assert plain_text_to_html(plain) == _paragraphs("旧稿标题", "第一段。", "小标题", "第二段。")


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (1, "一"), (10, "十"), (11, "十一"), (20, "二十"), (21, "二十一"),
        (100, "一百"), (101, "一百零一"), (110, "一百一十"), (111, "一百一十一"),
        (1000, "一千"), (1001, "一千零一"), (1010, "一千零一十"),
        (10000, "一万"), (10001, "一万零一"), (10010, "一万零一十"),
        (10100, "一万零一百"), (11000, "一万一千"), (11001, "一万一千零一"),
        (100000, "十万"), (100001, "十万零一"), (110000, "十一万"),
        (1000001, "一百万零一"), (101000000, "一亿零一百万"),
    ],
)
def test_chinese_chapter_numbers_use_ordinal_reading(number, expected):
    assert chinese_chapter_number(number) == expected


@pytest.mark.parametrize(
    ("number", "title", "expected"),
    [
        (1, "初入雨夜", "第一章 初入雨夜"),
        (7, "你怕什么，本豪王怕你丑", "第七章 你怕什么，本豪王怕你丑"),
        (10, "第10章：回信", "第十章 回信"),
        (101, "旧信", "第一百零一章 旧信"),
    ],
)
def test_platform_title_contains_chapter_prefix_and_clean_title_only(number, title, expected):
    assert chapter_title_for_platform(number, title) == expected
    assert title == f"第{number}章" or len(expected) <= 30


def test_platform_title_keeps_chapter_prefix_when_title_must_be_shortened():
    title = "第9999章：" + "长" * 80
    actual = chapter_title_for_platform(9999, title)
    assert actual.startswith("第九千九百九十九章 ")
    assert len(actual) == 30
    assert "\n" not in actual


@pytest.mark.parametrize(
    "generated_opening",
    [
        "第3章：雨夜来信\n\n暴雨封城，钟楼下多了一封没有署名的信。",
        "# 第三章 雨夜来信\n\n暴雨封城，钟楼下多了一封没有署名的信。",
        "**第三章 雨夜来信**\n\n暴雨封城，钟楼下多了一封没有署名的信。",
    ],
)
def test_ai_heading_is_stripped_from_prose_and_rendered_only_in_title_fields(generated_opening):
    draft = DraftPayload(
        opening=generated_opening,
        body="她沿着湿漉漉的台阶往上走，身后的钟声停了。雨幕里有人叫出她从未告诉别人的名字。",
        ending_hook="那封信的落款，正是明天的她。",
    )
    markdown = render_chapter(draft, 3, "雨夜来信")
    assert markdown.startswith("# 第三章 雨夜来信\n\n")
    assert markdown.count("第三章 雨夜来信") == 1
    assert "> 暴雨封城" in markdown

    plain = chapter_markdown_to_plain_text(markdown)
    assert _nonblank_lines(plain)[0] == "> 暴雨封城，钟楼下多了一封没有署名的信。"
    assert "雨夜来信" not in plain
    html = plain_text_to_html(plain)
    assert html.startswith("<p>暴雨封城，钟楼下多了一封没有署名的信。</p>")
    assert "雨夜来信" not in html

    snapshot = build_publication(
        SimpleNamespace(id=41),
        SimpleNamespace(id=97, chapter_number=3, title="雨夜来信", content_md=markdown),
    )
    assert snapshot.title == "第三章 雨夜来信"
    assert snapshot.content_text == plain
    assert snapshot.content_html == html


def test_publication_puts_canonical_chapter_heading_in_title_not_body():
    markdown = (
        "# 第12章：旧信\n\n"
        "## 本章概要\n\n"
        "- **本章悬念**：不要发布。\n\n"
        "## 章首引子\n\n"
        "> 引子。\n\n"
        "## 正文\n\n"
        "正文第一段。\n"
    )
    snapshot = build_publication(
        SimpleNamespace(id=41),
        SimpleNamespace(id=97, chapter_number=12, title="旧信", content_md=markdown),
    )
    assert snapshot.title == "第十二章 旧信"
    assert snapshot.content_text == chapter_markdown_to_plain_text(markdown)
    assert _nonblank_lines(snapshot.content_text) == ["> 引子。", "正文第一段。"]
    assert "旧信" not in snapshot.content_text and "旧信" not in snapshot.content_html
    assert snapshot.content_html == _paragraphs("引子。", "正文第一段。")


def test_publication_cleans_heading_already_embedded_in_opening_by_v105():
    """v1.0.5 已保存的章节正文首行带旧章题；重试发布也不能再把它送进正文。"""

    markdown = (
        "# 第七章 你怕什么，本豪王怕你丑\n\n"
        "## 本章概要\n\n"
        "- **本章悬念**：不要发布。\n\n"
        "## 章首引子\n\n"
        "> 第七章 你怕什么，本豪王怕你丑\n>\n"
        "> 防火门缝里那句“票，不够”落地时，车厢的灯全灭了。\n\n"
        "## 正文\n\n"
        "他没来得及细想，灯灭了。\n"
    )
    snapshot = build_publication(
        SimpleNamespace(id=41),
        SimpleNamespace(id=97, chapter_number=7, title="你怕什么，本豪王怕你丑", content_md=markdown),
    )
    assert snapshot.title == "第七章 你怕什么，本豪王怕你丑"
    assert "第七章" not in snapshot.content_text
    assert "你怕什么，本豪王怕你丑" not in snapshot.content_text
    assert snapshot.content_html.startswith("<p>防火门缝里那句“票，不够”落地时，车厢的灯全灭了。</p>")
    assert "第七章" not in snapshot.content_html


def test_publication_snapshot_is_last_line_of_defense_against_repeated_long_paragraphs():
    repeated = (
        "检票小诡的爪子按在第六个名字上，没有挪开。它的指甲很短，边缘磨得发亮，"
        "按下去的时候布面陷出一个浅坑，红线跟着绷紧。"
    )
    markdown = (
        "# 第十八章 重复示例\n\n"
        "## 章首引子\n\n"
        f"> {repeated}\n\n"
        "## 正文\n\n"
        "林沂把票根翻到背面，看见了刚出现的红字。\n\n"
        f"{repeated}\n\n"
        "列车重新启动，他攥紧那张票根没有回头。\n"
    )
    snapshot = build_publication(
        SimpleNamespace(id=1),
        SimpleNamespace(id=18, chapter_number=18, title="重复示例", content_md=markdown),
    )

    assert snapshot.content_text.count(repeated) == 1
    assert snapshot.content_html.count(repeated) == 1
    assert "林沂把票根翻到背面" in snapshot.content_text
    assert "列车重新启动" in snapshot.content_text
    assert snapshot.title == "第十八章 重复示例"


def test_publication_removes_long_repeated_paragraphs_from_legacy_snapshot_source():
    repeated = (
        "检票小诡的爪子按在第六个名字上，没有挪开。它的指甲很短，边缘磨得发亮，"
        "按下去的时候布面陷出一个浅坑，红线跟着绷紧。"
    )
    markdown = (
        "# 第十八章 棉袄内衬上的名字\n\n"
        "## 本章概要\n\n"
        "- **本章悬念**：概要里的钩子不能进入公开正文。\n\n"
        "## 章首引子\n\n"
        "> 引子只出现一次。\n\n"
        "## 正文\n\n"
        f"{repeated}\n故事继续向前推进。\n{repeated}\n"
        "这是新的收束段落。\n\n"
        "## 章节备注\n\n"
        "- 本章悬念：备注里的钩子也不能进入公开正文。\n"
    )

    snapshot = build_publication(
        SimpleNamespace(id=1),
        SimpleNamespace(id=18, chapter_number=18, title="棉袄内衬上的名字", content_md=markdown),
    )

    assert snapshot.content_text.count(repeated) == 1
    assert snapshot.content_html.count(repeated) == 1
    assert snapshot.content_text.index("故事继续") < snapshot.content_text.index("这是新的收束段落")
    # 概要/备注里的钩子不参与公开正文，不能误判成跨区重复或泄漏到快照。
    assert "概要里的钩子" not in snapshot.content_text
    assert "备注里的钩子" not in snapshot.content_text
