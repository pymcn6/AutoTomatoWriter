from __future__ import annotations

from app.services.content_quality import (
    clean_prose_fields,
    find_duplicate_paragraphs,
    remove_duplicate_paragraphs,
)

REPEATED = "检票小诡的爪子按在第六个名字上，没有挪开。它的指甲很短，边缘磨得发亮，按下去的时候布面陷出一个浅坑，红线跟着绷紧。"


def test_duplicate_long_paragraphs_are_removed_but_first_occurrence_is_kept() -> None:
    text = "\n".join([REPEATED, "短句。", "新的一段正文继续推进。", REPEATED])

    duplicates = find_duplicate_paragraphs(text)

    assert len(duplicates) == 1
    assert duplicates[0].line_number == 4
    assert duplicates[0].first_line_number == 1
    assert duplicates[0].preview.startswith("检票小诡的爪子")
    clean, removed = remove_duplicate_paragraphs(text)
    assert len(removed) == 1
    assert clean == "\n".join([REPEATED, "短句。", "新的一段正文继续推进。"])


def test_punctuation_whitespace_and_markdown_differences_still_count_as_copies() -> None:
    changed = (
        "  检票小诡的爪子按在第六个名字上 没有挪开——它的指甲很短，边缘磨得发亮，"
        "按下去的时候布面陷出一个浅坑，红线跟着绷紧！ "
    )
    clean, removed = remove_duplicate_paragraphs(f"{REPEATED}\n{changed}")

    assert clean == REPEATED
    assert len(removed) == 1
    assert removed[0].line_number == 2


def test_short_dialogue_and_paragraphs_are_never_removed() -> None:
    text = "“上一趟。”\n林沂把这三个字念了一遍。\n“上一趟。”\n林沂把这三个字念了一遍。"

    clean, removed = remove_duplicate_paragraphs(text)

    assert clean == text
    assert removed == []


def test_duplicate_across_opening_body_and_ending_hook_is_removed_from_later_field() -> None:
    fields = {
        "opening": f"真正的开头句子。\n{REPEATED}",
        "body": f"{REPEATED}\n身体继续向前扑出，撞开了那扇门。",
        "ending_hook": REPEATED,
    }

    clean, removed = clean_prose_fields(fields)

    assert len(removed) == 2
    assert fields["opening"].endswith(REPEATED)
    assert REPEATED not in clean["body"]
    assert clean["ending_hook"] == ""
    assert clean["body"] == "身体继续向前扑出，撞开了那扇门。"
    assert clean["opening"] == fields["opening"]
    assert [item.line_number for item in removed] == [1, 1]
