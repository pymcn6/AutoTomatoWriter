from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import Settings
from ..errors import ServiceError


@dataclass
class WordCountResult:
    word_count: int
    passed: bool
    exists: bool
    message: str


class WordCountService:
    """Runs the writing skill's word-count and project validators unchanged."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        writing = settings.upstream_root / "novelist" / "scripts" / "writing"
        self.checker = writing / "check_chapter_wordcount.mjs"
        self.validator = writing / "validate_project.mjs"

    @staticmethod
    def _run(command: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ServiceError(
                "WORDCOUNT_RUNTIME_MISSING",
                "找不到 Node.js，无法运行上游字数校验脚本。请检查 ATW_NODE_BINARY。",
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ServiceError("WORDCOUNT_TIMEOUT", "上游字数校验超时。") from exc

    async def count(self, file_path: Path, minimum: int) -> WordCountResult:
        if not self.checker.exists():
            raise ServiceError(
                "WORDCOUNT_SCRIPT_MISSING", "缺少上游字数校验脚本，无法判断正文是否达标。"
            )
        cmd = [
            self.settings.node_binary,
            str(self.checker),
            str(file_path),
            str(minimum),
            "--json",
        ]
        result = await asyncio.to_thread(self._run, cmd)
        try:
            payload = json.loads(result.stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ServiceError(
                "WORDCOUNT_OUTPUT_INVALID",
                f"上游字数脚本没有返回有效结果（退出码 {result.returncode}）。",
            ) from exc
        if isinstance(payload, dict) and "error" in payload and "results" not in payload:
            raise ServiceError("WORDCOUNT_FAILED", str(payload["error"]))
        items = payload.get("results") if isinstance(payload, dict) else None
        if not items or not isinstance(items, list):
            raise ServiceError("WORDCOUNT_OUTPUT_INVALID", "上游字数脚本返回了空结果。")
        item = items[0]
        if not item.get("exists") or not isinstance(item.get("word_count"), int):
            raise ServiceError(
                "WORDCOUNT_FAILED",
                str(item.get("message") or "上游字数脚本无法读取当前章节。"),
            )
        if result.returncode not in (0, 1):
            raise ServiceError("WORDCOUNT_FAILED", "上游字数脚本执行失败。")
        return WordCountResult(
            word_count=item["word_count"],
            passed=item.get("status") == "pass" and item["word_count"] >= minimum,
            exists=True,
            message=str(item.get("message") or ""),
        )

    async def validate_project(self, project_dir: Path) -> dict[str, Any]:
        if not self.validator.exists():
            raise ServiceError("VALIDATOR_MISSING", "缺少上游项目校验脚本。")
        cmd = [self.settings.node_binary, str(self.validator), str(project_dir), "--json"]
        result = await asyncio.to_thread(self._run, cmd)
        try:
            payload = json.loads(result.stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ServiceError(
                "VALIDATOR_OUTPUT_INVALID",
                f"上游项目校验脚本没有返回有效结果（退出码 {result.returncode}）。",
            ) from exc
        if not isinstance(payload, dict):
            raise ServiceError("VALIDATOR_OUTPUT_INVALID", "上游项目校验脚本输出格式异常。")
        if "error" in payload and "summary" not in payload:
            raise ServiceError("VALIDATOR_FAILED", str(payload["error"]))
        payload["_exit_code"] = result.returncode
        return payload

