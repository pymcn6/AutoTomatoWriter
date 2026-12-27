from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

PROSE_FIELDS = ("opening", "body", "ending_hook")

# 番茄 -3026 会拒绝正文中成段复制的长段落。阈值按有效字符（忽略空白、
# Markdown 标记和标点）计算，不把“好。”“走！”这类有意重复的短对白当故障。
MIN_DUPLICATE_PARAGRAPH_CHARS = 30
_SIGNIFICANT = re.compile(r"[\W_]+", re.UNICODE)


@dataclass(frozen=True)
class DuplicateParagraph:
    line_number: int
    first_line_number: int
    chars: int
    preview: str


def paragraph_signature(line: str) -> str:
    return _SIGNIFICANT.sub("", line).casefold()


def find_duplicate_paragraphs(text: str) -> list[DuplicateParagraph]:
    """Return later occurrences of long paragraphs whose effective text repeats."""

    _, duplicates = remove_duplicate_paragraphs(text)
    return duplicates


def remove_duplicate_paragraphs(
    text: str, *, seen: dict[str, int] | None = None
) -> tuple[str, list[DuplicateParagraph]]:
    """Remove later copies of repeated long paragraphs, preserving the first.

    Line splitting matches the Fanqie publisher: each non-empty line becomes a
    paragraph. Punctuation-only and whitespace-only differences are ignored when
    comparing, because they do not make a copied paragraph substantively new.
    Short paragraphs are never removed. ``seen`` can be shared across opening,
    body and ending_hook so a paragraph repeated across fields is also caught.
    """

    remembered = seen if seen is not None else {}
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    duplicates: list[DuplicateParagraph] = []
    paragraph_number = 0
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line:
            kept.append(raw_line)
            continue
        paragraph_number += 1
        signature = paragraph_signature(line)
        if len(signature) < MIN_DUPLICATE_PARAGRAPH_CHARS:
            kept.append(raw_line)
            continue
        first = remembered.get(signature)
        if first is not None:
            duplicates.append(
                DuplicateParagraph(
                    line_number=paragraph_number,
                    first_line_number=first,
                    chars=len(signature),
                    preview=line[:80],
                )
            )
            continue
        remembered[signature] = paragraph_number
        kept.append(raw_line)
    if not duplicates:
        return text, []
    cleaned = "\n".join(kept)
    cleaned = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", cleaned).strip()
    return cleaned, duplicates


def clean_prose_fields(
    fields: Mapping[str, str],
    *,
    names: tuple[str, ...] = PROSE_FIELDS,
) -> tuple[dict[str, str], list[DuplicateParagraph]]:
    """Remove duplicates across the ordered public prose fields of a draft."""

    seen: dict[str, int] = {}
    cleaned: dict[str, str] = {}
    removed: list[DuplicateParagraph] = []
    for name in names:
        value, duplicates = remove_duplicate_paragraphs(str(fields.get(name) or ""), seen=seen)
        cleaned[name] = value
        removed.extend(duplicates)
    return cleaned, removed
