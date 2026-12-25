from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..config import Settings
from ..errors import ServiceError
from ..models import Book, Chapter
from .novel import (
    StoryPlan,
    chapter_relative_path,
    render_characters,
    render_foreshadowing,
    render_outline,
    render_project_plan,
    render_style_guide,
    render_summary_table,
    write_atomic,
    write_json_atomic,
)
from .wordcount import WordCountService


class WorkspaceService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.wordcount = WordCountService(settings)

    def root_for(self, book_id: int) -> Path:
        return self.settings.workspaces_root / f"book-{book_id}"

    @staticmethod
    def _chapter_rows(chapters: list[Chapter]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for chapter in sorted(chapters, key=lambda item: item.chapter_number):
            if chapter.notes_json and chapter.notes_json.get("chapter_summary"):
                row = dict(chapter.notes_json)
                row["chapter_number"] = chapter.chapter_number
                row["title"] = chapter.title
                rows.append(row)
        return rows

    def write_book_settings(self, book: Book) -> None:
        root = self.root_for(book.id)
        root.mkdir(parents=True, exist_ok=True)
        brief = {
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
            "sign_pattern": "完结签约" if book.sign_pattern == "1" else "连载签约",
        }
        write_json_atomic(
            root / "00-书籍设置.json",
            {"note": "此目录由 AutoTomatoWriter 生成，可整包下载后交给 chinese-novelist-skill 继续工作。", "book": brief},
        )

    def write_plan(self, book: Book, plan: StoryPlan) -> None:
        root = self.root_for(book.id)
        root.mkdir(parents=True, exist_ok=True)
        paths = {
            item.chapterNumber: chapter_relative_path(item.chapterNumber, item.title)
            for item in plan.chapters
        }
        outline = render_outline(book, plan, paths)
        characters = render_characters(book, plan.characters)
        style = render_style_guide(book, plan)
        foreshadowing = render_foreshadowing(plan)
        book.outline_md = outline
        book.plan_md = outline
        book.characters_md = characters
        book.style_md = style
        book.style_calibration_md = style
        book.outline_json = plan.model_dump()
        write_atomic(root / "00-书籍设置.md", self._settings_markdown(book))
        write_atomic(root / "01-大纲.md", outline)
        write_atomic(root / "03-人物档案.md", characters)
        write_atomic(root / "04-文风基准.md", style)
        write_atomic(root / "05-伏笔追踪.md", foreshadowing)
        write_atomic(root / "06-章节摘要.md", render_summary_table([]))
        write_atomic(root / "07-番茄发布参数.md", self._publish_markdown(book))

    @staticmethod
    def _settings_markdown(book: Book) -> str:
        return (
            f"# 《{book.title}》书籍设置\n\n"
            f"- 简介：{book.synopsis}\n"
            f"- 题材：{book.genre}\n"
            f"- 频道：{'男频' if book.audience == 'male' else '女频'}\n"
            f"- 基调：{book.tone}\n"
            f"- 核心钩子：{book.core_hook}\n"
            f"- 世界观：{book.setting}\n"
            f"- 主角：{book.protagonist}\n"
            f"- 主要配角：{book.supporting}\n"
            f"- 核心冲突：{book.main_conflict}\n"
            f"- 创意增量：{book.innovation}\n"
            f"- 补充要求：{book.extra_notes or '无'}\n"
            f"- 计划章数：{book.total_chapters}\n"
            f"- 单章字数：至少 {book.min_words_per_chapter}，目标 {book.target_words_per_chapter}\n"
        )

    @staticmethod
    def _publish_markdown(book: Book) -> str:
        labels = "、".join(str(item.get("name", "")) for item in (book.platform_labels or []))
        return (
            f"# 《{book.title}》番茄发布参数\n\n"
            f"- 番茄书名：{book.title[:15]}\n"
            f"- 分类 ID：{book.platform_category_id or '未选择'}\n"
            f"- 分类名称：{book.platform_category_name or '未选择'}\n"
            f"- 标签：{labels or '未选择'}\n"
            f"- 签约模式：{'完结签约' if book.sign_pattern == '1' else '连载签约'}\n"
            f"- 主角名 1：{book.platform_protagonist_1 or '未填写'}\n"
            f"- 主角名 2：{book.platform_protagonist_2 or '未填写'}\n"
            f"- 番茄作品 ID：{book.fanqie_book_id or '尚未创建'}\n\n"
            "此文件不包含 Cookie、CSRF 令牌或模型密钥。\n"
        )

    def write_chapter(self, book: Book, chapter: Chapter, content: str) -> Path:
        root = self.root_for(book.id)
        relative = chapter.file_name or chapter_relative_path(chapter.chapter_number, chapter.title)
        target = (root / relative).resolve()
        if root.resolve() not in target.parents:
            raise ServiceError("WORKSPACE_PATH_INVALID", "章节路径超出了本书工作目录。")
        write_atomic(target, content)
        return target

    def read_chapter(self, book: Book, chapter: Chapter) -> str:
        root = self.root_for(book.id)
        target = (root / chapter.file_name).resolve()
        if root.resolve() not in target.parents:
            raise ServiceError("WORKSPACE_PATH_INVALID", "章节路径超出了本书工作目录。")
        if not target.exists():
            raise ServiceError("CHAPTER_FILE_MISSING", "章节文件不存在，请重新生成该章。")
        return target.read_text(encoding="utf-8")

    def write_project_plan(self, book: Book, chapters: list[Chapter]) -> dict[str, Any]:
        status = {
            item.chapter_number: {
                "status": item.status,
                "retry_count": item.retry_count,
                "word_count": item.word_count,
                "word_count_pass": item.word_count_pass,
            }
            for item in chapters
        }
        plan = StoryPlan.model_validate(book.outline_json)
        project = render_project_plan(book, plan, status)
        write_json_atomic(self.root_for(book.id) / "02-写作计划.json", project)
        book.writing_plan_json = project
        return project

    def write_summaries(self, book: Book, chapters: list[Chapter]) -> None:
        root = self.root_for(book.id)
        write_atomic(root / "06-章节摘要.md", render_summary_table(self._chapter_rows(chapters)))
        self._write_foreshadowing(book, chapters)
        write_atomic(root / "07-番茄发布参数.md", self._publish_markdown(book))

    def _write_foreshadowing(self, book: Book, chapters: list[Chapter]) -> None:
        plan = book.outline_json or {}
        lines = ["# 伏笔追踪", "", "## 总览", str(plan.get("foreshadowing_overview", "")), "", "## 分章记录"]
        for chapter in sorted(chapters, key=lambda item: item.chapter_number):
            if chapter.status not in {"completed", "published"} and not chapter.word_count_pass:
                continue
            draft = chapter.draft_json or {}
            notes = draft.get("notes") or {}
            lines.append(f"- 第{chapter.chapter_number}章：{notes.get('foreshadowing') or '无'}")
        if len(lines) == 6:
            lines.append("尚未记录。")
        write_atomic(self.root_for(book.id) / "05-伏笔追踪.md", "\n".join(lines) + "\n")

    def foreshadowing_excerpt(self, book: Book, max_chars: int = 3000) -> str:
        path = self.root_for(book.id) / "05-伏笔追踪.md"
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")[-max_chars:]

    def summary_for(self, chapter: Chapter) -> str:
        return chapter.summary or ""

    async def final_validate(self, book: Book, chapters: list[Chapter]) -> dict[str, Any]:
        project = self.write_project_plan(book, chapters)
        if any(item.get("status") != "completed" for item in project["chapters"]):
            raise ServiceError("PROJECT_NOT_COMPLETE", "仍有章节未完成，不能执行成稿校验。")
        report = await self.wordcount.validate_project(self.root_for(book.id))
        summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
        if report.get("_exit_code") != 0 or summary.get("failed") or summary.get("errors"):
            raise ServiceError(
                "PROJECT_VALIDATION_FAILED",
                "上游成稿校验未通过，请查看成稿报告中的未通过章节。",
                needs_attention=True,
            )
        report["project"] = "本书工作目录"
        write_json_atomic(self.root_for(book.id) / "08-完稿报告.json", report)
        return report

    def excerpt(self, book: Book, limit: int = 1800) -> str:
        text = book.outline_md or ""
        return re.sub(r"\s+", " ", text)[:limit]

    def artifact_names(self, book_id: int) -> list[str]:
        root = self.root_for(book_id)
        if not root.exists():
            return []
        return sorted(
            str(path.relative_to(root)).replace("\\", "/")
            for path in root.rglob("*")
            if path.is_file()
        )

