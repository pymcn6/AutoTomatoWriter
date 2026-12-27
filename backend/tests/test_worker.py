"""后台任务与发布流程测试。

全部使用模拟模型（真实 Mock 提供方）、内存替身与可控字数计数，不访问真实网络、
不使用真实账号凭据，也不读写工作区之外的数据。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.bootstrap import initial_code_path
from app.config import Settings
from app.errors import ServiceError
from app.main import create_app
from app.models import Book, Chapter, Job, JobEvent, Publication, utcnow
from app.services.llm import LLMResult, LLMService
from app.services.mock_llm import mock_content
from app.services.novel import DraftRevision, render_chapter
from app.services.wordcount import WordCountResult

REPO_ROOT = Path(__file__).resolve().parents[2]
H = {"X-Requested-With": "AutoTomatoWriter"}
NEW_CODE = "Tomato-Worker-2026!"
SYNOPSIS = (
    "盛夏的临港市，旧书修复师林见夏在整理一批受潮的旧信时，发现每封信的邮戳都来自尚未到来的明天。"
    "她与落魄记者周行舟循着信里的线索追查，却一步步揭开这座城市被潮声掩埋多年的秘密。"
)
ROLES = ["planner", "writer", "repair", "summary", "calendar"]
MIN_WORDS = 1200


# --------------------------------------------------------------------------- #
# 测试配置与替身
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    data_dir = tmp_path / "data"
    base = Settings(
        repo_root=REPO_ROOT,
        data_dir=data_dir,
        database_url="sqlite:///" + (data_dir / "autotomato.db").as_posix(),
        node_binary="node",
        upstream_root=REPO_ROOT / "backend" / "upstream",
        frontend_dist=REPO_ROOT / "frontend" / "dist",
        bundled_rules_path=REPO_ROOT / "rules" / "fanqie.json",
        rule_feed_url="https://rules.example.test/rules.json",
        rule_refresh_hours=0.0,
        worker_enabled=False,
        cookie_secure=False,
        session_days=7,
        session_cookie_name="atw_session",
        max_request_bytes=1_048_576,
    )
    return replace(base, **overrides)


class FakeWordCount:
    """可调系数的字数替身：真实读取章节文件，但不启动 Node 子进程。"""

    def __init__(self, factor: float = 1.0) -> None:
        self.factor = factor
        self.count_calls: list[tuple[Path, int]] = []
        self.validate_calls: list[Path] = []

    async def count(self, file_path: Path, minimum: int) -> WordCountResult:
        path = Path(file_path)
        self.count_calls.append((path, minimum))
        if not path.is_file():
            return WordCountResult(word_count=0, passed=False, exists=False, message="章节文件不存在。")
        text = path.read_text(encoding="utf-8")
        raw = sum(1 for ch in text if not ch.isspace())
        words = int(raw * self.factor)
        passed = words >= minimum
        message = "字数校验通过。" if passed else f"当前字数 {words}，不足最低要求 {minimum} 字。"
        return WordCountResult(word_count=words, passed=passed, exists=True, message=message)

    async def validate_project(self, project_dir: Path) -> dict[str, Any]:
        self.validate_calls.append(Path(project_dir))
        return {"_exit_code": 0, "summary": {"failed": 0, "errors": []}, "checks": []}


class FanqieWorld:
    """模拟番茄平台：记录调用参数，可按阶段注入失败或阻塞。"""

    def __init__(self) -> None:
        self.seq = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.book_ids: list[str] = []
        self.article_ids: list[str] = []
        self.errors: dict[str, list[ServiceError]] = {}

    def kind_calls(self, kind: str) -> list[tuple[str, dict[str, Any]]]:
        return [call for call in self.calls if call[0] == kind]

    def fail(self, kind: str, error: ServiceError) -> None:
        self.errors.setdefault(kind, []).append(error)


class StubFanqie:
    """与 FanqieService 供 worker 使用的异步表面一致的内存替身。"""

    def __init__(self, world: FanqieWorld) -> None:
        self.world = world

    async def create_book(self, **kwargs: Any) -> str:
        world = self.world
        world.calls.append(("create_book", kwargs))
        errors = world.errors.get("create_book")
        if errors:
            raise errors.pop(0)
        world.seq += 1
        book_id = f"fb-{world.seq}"
        world.book_ids.append(book_id)
        return book_id

    async def create_article(self, book_id: str) -> dict[str, str]:
        world = self.world
        world.calls.append(("create_article", {"book_id": book_id}))
        errors = world.errors.get("create_article")
        if errors:
            raise errors.pop(0)
        world.seq += 1
        item_id = f"item-{world.seq}"
        world.article_ids.append(item_id)
        return {"item_id": item_id, "volume_id": "vol-1", "volume_name": "第一卷 潮声"}

    async def publish_article(
        self,
        *,
        book_id: str,
        item_id: str,
        title: str,
        content_html: str,
        volume_id: str = "",
        volume_name: str = "",
    ) -> str:
        world = self.world
        world.calls.append(
            (
                "publish_article",
                {
                    "book_id": book_id,
                    "item_id": item_id,
                    "title": title,
                    "content_html": content_html,
                    "volume_id": volume_id,
                    "volume_name": volume_name,
                },
            )
        )
        errors = world.errors.get("publish_article")
        if errors:
            error = errors.pop(0)
            if error is not None:
                raise error
        return item_id


class GatedLLM(LLMService):
    """在真实 Mock 提供方之上加一道闸门，便于在模型调用进行中发出暂停/取消请求。"""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.kinds: list[str] = []
        self._gate_kind: str | None = None

    def arm(self, kind: str) -> None:
        self.kinds = []
        self.entered.clear()
        self.release.clear()
        self._gate_kind = kind

    async def complete_with_model(
        self,
        model,
        messages,
        *,
        mock_kind: str = "test",
        mock_context: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        json_mode: bool = True,
        thinking: bool | None = None,
        reasoning_effort: str | None = None,
        thinking_effort: str | None = None,
    ) -> LLMResult:
        self.kinds.append(mock_kind)
        if self._gate_kind == mock_kind:
            self.entered.set()
            while not self.release.is_set():
                await asyncio.sleep(0.01)
        return await super().complete_with_model(
            model,
            messages,
            mock_kind=mock_kind,
            mock_context=mock_context,
            max_tokens=max_tokens,
            json_mode=json_mode,
            thinking=thinking,
            reasoning_effort=reasoning_effort,
            thinking_effort=thinking_effort,
        )


def build_app(
    settings: Settings,
    world: FanqieWorld,
    wc: FakeWordCount,
    *,
    llm: LLMService | None = None,
    retries: int = 3,
    real_fanqie: bool = False,
):
    factory = None if real_fanqie else (lambda rules, credentials: StubFanqie(world))
    return create_app(
        settings,
        llm_service=llm,
        fanqie_factory=factory,
        word_count_service=wc,
        worker_enabled=True,
        worker_poll_interval=0.02,
        max_word_count_retries=retries,
    )


# --------------------------------------------------------------------------- #
# 接口辅助
# --------------------------------------------------------------------------- #


def login(client: TestClient, settings: Settings) -> None:
    code = initial_code_path(settings).read_text(encoding="utf-8").strip()
    response = client.post("/api/auth/login", json={"access_code": code})
    assert response.status_code == 200, response.text
    changed = client.post(
        "/api/auth/change-code",
        json={"current_code": code, "new_code": NEW_CODE},
        headers=H,
    )
    assert changed.status_code == 200, changed.text


def login_with_current_code(client: TestClient, code: str = NEW_CODE) -> None:
    """在已修改过初始授权码的数据目录上重新登录。"""
    response = client.post("/api/auth/login", json={"access_code": code})
    assert response.status_code == 200, response.text


def configure_mock_routes(client: TestClient) -> int:
    created = client.post(
        "/api/models",
        json={"name": "模拟模型", "provider": "mock", "model_name": "mock-model"},
        headers=H,
    )
    assert created.status_code == 201, created.text
    model_id = created.json()["id"]
    saved = client.put("/api/routes", json={"routes": {role: [model_id] for role in ROLES}}, headers=H)
    assert saved.status_code == 200, saved.text
    return model_id


def configure_fanqie(client: TestClient) -> None:
    # 这条测试只准备已配置状态，不验证登录接口；接口本身由 test_api 用假服务覆盖。
    # 不能在这里真实联网验证，因为部分用例使用真实 FanqieService 和假站点路由。
    with client.app.state.session_factory() as db:
        client.app.state.fanqie_account.save(
            db,
            cookie="sessionid=test-session-value; uid=123456",
            csrf_token="csrf-test-token",
        )


def create_book(client: TestClient, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": "潮声旧信",
        "synopsis": SYNOPSIS,
        "genre": "都市脑洞",
        "audience": "male",
        "tone": "克制而温暖",
        "core_hook": "来自明天的旧信",
        "setting": "临港市旧书街与潮汐广播站",
        "protagonist": "林见夏，旧书修复师，细心执拗",
        "supporting": "周行舟，落魄记者，嘴硬心软",
        "main_conflict": "追查旧信来源与保护城市秘密之间的冲突",
        "innovation": "用邮戳日期推进悬念",
        "extra_notes": "",
        "total_chapters": 5,
        "target_words_per_chapter": 1500,
        "min_words_per_chapter": 1200,
        "auto_publish": False,
        "pause_after_planning": False,
        "sign_pattern": "1",
    }
    payload.update(overrides)
    response = client.post("/api/books", json=payload, headers=H)
    assert response.status_code == 201, response.text
    return response.json()


def wait_for(check: Callable[[], Any], *, timeout: float = 40.0, interval: float = 0.05, message: str = "等待条件超时") -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        time.sleep(interval)


def wait_job(client: TestClient, job_id: int, statuses: set[str], timeout: float = 40.0) -> dict[str, Any]:
    def check() -> Any:
        body = client.get(f"/api/jobs/{job_id}").json()
        return body if body.get("status") in statuses else None

    return wait_for(check, timeout=timeout, message=f"任务 {job_id} 未进入状态 {sorted(statuses)}")


def chapter_card(client: TestClient, book_id: int, number: int) -> dict[str, Any] | None:
    detail = client.get(f"/api/books/{book_id}").json()
    for item in detail["chapters"]:
        if item["chapter_number"] == number:
            return item
    return None


def wait_chapter(client: TestClient, book_id: int, number: int, statuses: set[str], timeout: float = 40.0) -> dict[str, Any]:
    def check() -> Any:
        item = chapter_card(client, book_id, number)
        return item if item and item.get("status") in statuses else None

    return wait_for(check, timeout=timeout, message=f"第 {number} 章未进入状态 {sorted(statuses)}")


def wait_publication(client: TestClient, book_id: int, number: int, statuses: set[str], timeout: float = 30.0) -> dict[str, Any]:
    def check() -> Any:
        item = chapter_card(client, book_id, number)
        if item and item.get("publication") and item["publication"]["status"] in statuses:
            return item["publication"]
        return None

    return wait_for(check, timeout=timeout, message=f"第 {number} 章发布未进入状态 {sorted(statuses)}")


def error_of(response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}, body
    error = body["error"]
    assert set(error) == {"code", "message", "extra"}, error
    return error


# --------------------------------------------------------------------------- #
# 用例
# --------------------------------------------------------------------------- #


def test_worker_full_flow_plan_approval_writing_and_auto_publish(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc, retries=3)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(
            client,
            title="潮声旧信",
            total_chapters=5,
            auto_publish=True,
            pause_after_planning=True,
            platform_category_id="cat-1",
            platform_category_name="都市脑洞",
            platform_labels=[{"id": "lbl-1", "name": "系统"}],
            platform_protagonist_1="林见夏",
            platform_protagonist_2="周行舟",
        )
        book_id = book["id"]
        created_job = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert created_job.status_code == 201, created_job.text
        job_id = created_job.json()["id"]

        # 规划完成后停在等待确认，不写正文、不创建作品、不发布。
        job = wait_job(client, job_id, {"waiting_approval", "failed"})
        assert job["status"] == "waiting_approval", job
        assert job["plan_approved"] is False and job["error_code"] is None
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "waiting_approval"
        plan = detail["plan"]
        assert [c["chapterNumber"] for c in plan["outline"]["chapters"]] == [1, 2, 3, 4, 5]
        assert plan["writing_plan"]["chapters"]
        # 更新日历在规划确认后生成，等待确认阶段仍为空。
        assert plan["calendar"] is None
        assert [(c["chapter_number"], c["status"]) for c in detail["chapters"]] == [
            (number, "pending") for number in range(1, 6)
        ]
        assert detail["latest_job"]["id"] == job_id and detail["latest_job"]["status"] == "waiting_approval"
        assert world.calls == []
        root = settings.workspaces_root / f"book-{book_id}"
        for name in (
            "00-书籍设置.json",
            "00-书籍设置.md",
            "01-大纲.md",
            "02-写作计划.json",
            "03-人物档案.md",
            "04-文风基准.md",
            "05-伏笔追踪.md",
            "06-章节摘要.md",
            "07-番茄发布参数.md",
        ):
            assert (root / name).is_file(), name
        assert not (root / "08-完稿报告.json").exists()
        assert not (root / "09-更新日历.json").exists()
        assert "潮声初起" in (root / "01-大纲.md").read_text(encoding="utf-8")

        # 确认规划后继续写作：初稿不足触发一次扩写，达标后写摘要并自动发布。
        approved = client.post(f"/api/jobs/{job_id}/approve-plan", headers=H)
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "queued" and approved.json()["plan_approved"] is True

        done = wait_job(client, job_id, {"completed", "failed"}, timeout=180.0)
        assert done["status"] == "completed", done
        assert done["error_code"] is None and done["plan_approved"] is True
        assert done["current_chapter"] is None and done["finished_at"].endswith("Z")

        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "completed" and detail["completed_at"].endswith("Z")
        assert detail["fanqie_book_id"] == world.book_ids[0] == "fb-1"
        assert detail["plan_approved"] is True
        chapters = detail["chapters"]
        assert [c["status"] for c in chapters] == ["completed"] * 5
        for c in chapters:
            assert c["word_count"] >= MIN_WORDS and c["word_count_pass"] is True
            assert c["retry_count"] == 1
            assert c["summary"] and "林见夏" in c["summary"]
            assert c["last_error"] is None
            pub = c["publication"]
            assert pub["status"] == "published" and pub["attempts"] == 1
            assert pub["error_code"] is None and pub["fanqie_item_id"] in world.article_ids
            body = client.get(f"/api/books/{book_id}/chapters/{c['chapter_number']}").json()
            assert "## 正文" in body["content_md"] and len(body["content_md"]) > 1500

        # 番茄：只建一本作品、五章各建一次、各提交一次。
        create_book_calls = world.kind_calls("create_book")
        assert len(create_book_calls) == 1
        kwargs = create_book_calls[0][1]
        assert kwargs["book_name"] == "潮声旧信"
        assert kwargs["gender"] == "1"
        assert kwargs["abstract"] == " ".join(SYNOPSIS.split()) and "\n" not in kwargs["abstract"]
        assert kwargs["category_id"] == "cat-1"
        assert kwargs["label_ids"] == ["lbl-1"]
        assert kwargs["protagonist_1"] == "林见夏" and kwargs["protagonist_2"] == "周行舟"
        assert kwargs["sign_pattern"] == "1"
        assert [c[1]["book_id"] for c in world.kind_calls("create_article")] == ["fb-1"] * 5
        publish_calls = world.kind_calls("publish_article")
        assert len(publish_calls) == 5
        assert len(world.article_ids) == 5
        assert {c[1]["item_id"] for c in publish_calls} == set(world.article_ids)
        expected_titles = [
            "第一章 潮声初起",
            "第二章 旧信重逢",
            "第三章 雨夜来客",
            "第四章 灯火背后",
            "第五章 一封回信",
        ]
        assert [c[1]["title"] for c in publish_calls] == expected_titles
        for (_, call), heading in zip(publish_calls, expected_titles):
            assert call["book_id"] == "fb-1" and call["volume_id"] == "vol-1" and call["volume_name"] == "第一卷 潮声"
            assert call["content_html"].startswith("<p>") and "第一声汽笛穿过晨雾" in call["content_html"]
            assert not call["content_html"].startswith(f"<p>{heading}")
            assert "## 正文" not in call["content_html"]

        with app.state.session_factory() as db:
            pubs = list(db.scalars(select(Publication).order_by(Publication.id)))
            assert len(pubs) == 5
            assert {p.fanqie_item_id for p in pubs} == set(world.article_ids)
            for pub in pubs:
                assert pub.title in expected_titles
                assert pub.volume_id == "vol-1" and pub.volume_name == "第一卷 潮声"
                assert pub.status == "published" and pub.attempts == 1
                assert pub.content_html.startswith("<p>") and "<p>" in pub.content_html
                assert not pub.content_text.lstrip().startswith(pub.title)
                assert not pub.content_html.startswith(f"<p>{pub.title}")
                assert "## 正文" not in pub.content_html
                assert "\n" not in pub.content_html

        # 工作区产物：摘要、伏笔、正文文件与完稿报告。
        assert (root / "08-完稿报告.json").is_file()
        assert json.loads((root / "09-更新日历.json").read_text(encoding="utf-8"))["windows"]
        assert detail["plan"]["calendar"]["windows"]
        report = json.loads((root / "08-完稿报告.json").read_text(encoding="utf-8"))
        assert report["summary"]["failed"] == 0
        assert wc.validate_calls and wc.validate_calls[-1] == root
        summary_md = (root / "06-章节摘要.md").read_text(encoding="utf-8")
        assert "林见夏" in summary_md
        assert "没有署名的信" in (root / "05-伏笔追踪.md").read_text(encoding="utf-8")
        assert len(list((root / "04-正文").glob("*.md"))) == 5

        # 任务日志记录规划、写作、扩写、摘要、发布与完成。
        events = client.get(f"/api/jobs/{job_id}").json()["events"]
        assert all(e["created_at"].endswith("Z") for e in events)
        messages = "\n".join(e["message"] for e in events)
        assert "定向扩写" in messages and "摘要" in messages and "已发布到番茄" in messages
        assert any(e["step"] == "done" for e in events)
        assert any(e["step"] == "publish" and e["level"] == "info" and e["message"].startswith("第1章已发布到番茄") for e in events)

        # 已完成后不能再次入队（无活动任务时新建任务会直接完成且不重复发布）。
        second = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert second.status_code == 201, second.text
        second_done = wait_job(client, second.json()["id"], {"completed", "failed"}, timeout=30.0)
        assert second_done["status"] == "completed", second_done
        assert len(world.kind_calls("publish_article")) == 5
        assert len(world.kind_calls("create_article")) == 5
        assert len(world.kind_calls("create_book")) == 1


def test_manual_publish_after_auto_publish_disabled_and_no_duplicate(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(
            client,
            title="旧信重逢",
            total_chapters=5,
            auto_publish=False,
            pause_after_planning=False,
            platform_category_id="cat-9",
            platform_category_name="都市脑洞",
            platform_labels=[{"id": "lbl-9", "name": "成长"}],
            platform_protagonist_1="林见夏",
            platform_protagonist_2="周行舟",
            sign_pattern="0",
        )
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=180.0)
        assert done["status"] == "completed", done
        assert done["auto_publish"] is False
        assert world.calls == []

        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "completed" and detail["fanqie_book_id"] is None
        chapter = detail["chapters"][0]
        assert chapter["status"] == "completed" and chapter["publication"] is None
        chapter_id = chapter["id"]

        # 未配置番茄账号时可以入队，但执行发布时必须明确失败而不是静默丢失。
        first = client.post(f"/api/chapters/{chapter_id}/publish", headers=H)
        assert first.status_code == 201, first.text
        pub = first.json()
        pub_id = pub["id"]
        assert pub["status"] in ("queued", "publishing")
        assert pub["title"] == "第一章 潮声初起" and pub["chapter_number"] == 1
        assert pub["chapter_id"] == chapter_id
        failed = wait_publication(client, book_id, 1, {"failed"})
        assert failed["id"] == pub_id and failed["error_code"] == "FANQIE_NOT_CONFIGURED" and failed["attempts"] == 1
        assert "番茄账号" in failed["error_message"]
        assert world.calls == []
        # 发布失败不会把已完成的书籍改回未完成。
        assert client.get(f"/api/books/{book_id}").json()["status"] == "completed"

        # 配置账号后重试同一条发布记录。
        configure_fanqie(client)
        retried = client.post(f"/api/publications/{pub_id}/retry", headers=H)
        assert retried.status_code == 200, retried.text
        assert retried.json()["id"] == pub_id and retried.json()["status"] in ("queued", "publishing")
        published = wait_publication(client, book_id, 1, {"published"}, timeout=30.0)
        assert published["attempts"] == 2 and published["error_code"] is None
        assert published["fanqie_item_id"] in world.article_ids
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 1
        assert len(world.kind_calls("publish_article")) == 1

        book_kwargs = world.kind_calls("create_book")[0][1]
        assert book_kwargs["book_name"] == "旧信重逢" and book_kwargs["gender"] == "1"
        assert book_kwargs["category_id"] == "cat-9" and book_kwargs["label_ids"] == ["lbl-9"]
        assert book_kwargs["protagonist_1"] == "林见夏" and book_kwargs["sign_pattern"] == "0"
        assert book_kwargs["abstract"] == " ".join(SYNOPSIS.split())

        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["fanqie_book_id"] == world.book_ids[0]
        assert detail["status"] == "completed"
        pub_after = detail["chapters"][0]["publication"]
        assert pub_after["status"] == "published" and pub_after["attempts"] == 2

        # 再次点击发布：返回已有记录，不重复建书、建章或提交发布。
        again = client.post(f"/api/chapters/{chapter_id}/publish", headers=H)
        assert again.status_code == 200, again.text
        assert again.json()["id"] == pub_id
        assert again.json()["attempts"] == 2 and again.json()["status"] == "published"
        retry_again = client.post(f"/api/publications/{pub_id}/retry", headers=H)
        assert retry_again.status_code == 409
        assert error_of(retry_again)["code"] == "ALREADY_PUBLISHED"
        # 整本发布只选择尚未发布成功的已完成章节：第 1 章已发布，跳过，其余 4 章入队。
        batch = client.post(f"/api/books/{book_id}/publish", headers=H)
        assert batch.status_code == 200, batch.text
        queued = batch.json()["queued"]
        assert sorted(item["chapter_number"] for item in queued) == [2, 3, 4, 5]
        assert all(item["status"] == "queued" and item["attempts"] == 0 for item in queued)
        for number in (2, 3, 4, 5):
            item_pub = wait_publication(client, book_id, number, {"published"}, timeout=30.0)
            assert item_pub["fanqie_item_id"] in world.article_ids
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 5
        assert len(world.kind_calls("publish_article")) == 5
        assert len(world.article_ids) == 5
        finished = client.get(f"/api/books/{book_id}").json()
        assert finished["status"] == "completed"
        assert all(c["publication"]["status"] == "published" for c in finished["chapters"])
        assert [c["publication"]["attempts"] for c in finished["chapters"]] == [2, 1, 1, 1, 1]
        # 全部章节发布成功后再次整本发布：没有可入队的章节。
        assert client.post(f"/api/books/{book_id}/publish", headers=H).json() == {"queued": []}
        time.sleep(0.15)
        assert len(world.kind_calls("publish_article")) == 5

        # 未写完的书籍：整本发布不选任何章节，显式指定章节号则拒绝。
        draft = create_book(client, title="尚未动笔", total_chapters=5, auto_publish=False)
        empty = client.post(f"/api/books/{draft['id']}/publish", headers=H)
        assert empty.status_code == 200 and empty.json() == {"queued": []}
        missing = client.post(f"/api/books/{draft['id']}/publish", headers=H, json={"chapter_numbers": [1]})
        assert missing.status_code == 404
        assert error_of(missing)["code"] == "CHAPTER_NOT_FOUND"


def test_unknown_publish_outcome_stops_needs_attention_and_never_auto_retries(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    world.fail(
        "publish_article",
        ServiceError(
            "FANQIE_OUTCOME_UNKNOWN",
            "提交发布时连接中断，平台是否已接收无法确认。",
            needs_attention=True,
            outcome_unknown=True,
        ),
    )
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(
            client,
            title="结果待核对",
            total_chapters=5,
            auto_publish=True,
            platform_category_id="cat-1",
            platform_category_name="都市脑洞",
            platform_protagonist_1="林见夏",
            platform_protagonist_2="周行舟",
        )
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        failed_job = wait_job(client, job_id, {"failed", "completed"}, timeout=180.0)
        assert failed_job["status"] == "failed", failed_job
        assert failed_job["error_code"] == "FANQIE_OUTCOME_UNKNOWN"
        assert failed_job["error_message"] and "核对" in failed_job["error_message"]
        assert "第1章" in failed_job["error_message"]

        pub = wait_publication(client, book_id, 1, {"needs_attention"})
        pub_id = pub["id"]
        assert pub["error_code"] == "FANQIE_OUTCOME_UNKNOWN" and pub["attempts"] == 1
        assert pub["fanqie_item_id"] in world.article_ids
        assert "平台是否已接收无法确认" in pub["error_message"]

        book_now = client.get(f"/api/books/{book_id}").json()
        assert book_now["status"] == "failed"
        assert book_now["fanqie_book_id"] == world.book_ids[0]
        assert book_now["chapters"][0]["status"] == "completed"
        assert book_now["chapters"][0]["last_error"] is None
        assert [c["status"] for c in book_now["chapters"][1:]] == ["pending"] * 4
        chapter_id = book_now["chapters"][0]["id"]
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 1
        assert len(world.kind_calls("publish_article")) == 1

        job_detail = client.get(f"/api/jobs/{job_id}").json()
        assert any(e["level"] == "error" and e["step"] == "error" and "核对" in e["message"] for e in job_detail["events"])

        # 失败任务不能恢复；新建续跑任务也不能自动重试结果不明的发布。
        assert client.post(f"/api/jobs/{job_id}/resume", headers=H).status_code == 409
        second = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert second.status_code == 201, second.text
        second_done = wait_job(client, second.json()["id"], {"failed", "completed"}, timeout=30.0)
        assert second_done["status"] == "failed"
        assert second_done["error_code"] == "FANQIE_OUTCOME_UNKNOWN"
        again = wait_publication(client, book_id, 1, {"needs_attention"})
        assert again["id"] == pub_id and again["attempts"] == 1
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 1
        assert len(world.kind_calls("publish_article")) == 1

        # 未确认前：单条重试与整本发布都不能重新入队。
        blocked = client.post(f"/api/publications/{pub_id}/retry", headers=H)
        assert blocked.status_code == 409
        assert error_of(blocked)["code"] == "CONFIRMATION_REQUIRED"
        assert blocked.json()["error"]["extra"].get("requires_confirmation") is True
        assert client.post(f"/api/publications/{pub_id}/retry", headers=H, json={"confirm_unknown": False}).status_code == 409
        assert client.post(f"/api/books/{book_id}/publish", headers=H).json() == {"queued": []}
        time.sleep(0.15)
        still = client.get(f"/api/books/{book_id}").json()["chapters"][0]["publication"]
        assert still["status"] == "needs_attention" and still["attempts"] == 1
        assert len(world.kind_calls("publish_article")) == 1

        # 用户核对后确认重试：沿用同一作品与章节，不重复建书、不重复建章，只重试提交发布。
        confirmed = client.post(f"/api/publications/{pub_id}/retry", headers=H, json={"confirm_unknown": True})
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["id"] == pub_id and confirmed.json()["status"] in ("queued", "publishing")
        published = wait_publication(client, book_id, 1, {"published"}, timeout=30.0)
        assert published["attempts"] == 2 and published["error_code"] is None
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 1
        publish_calls = world.kind_calls("publish_article")
        assert len(publish_calls) == 2
        first_call, second_call = publish_calls[0][1], publish_calls[1][1]
        assert first_call["item_id"] == second_call["item_id"] == published["fanqie_item_id"]
        assert first_call["title"] == second_call["title"]
        assert first_call["content_html"] == second_call["content_html"]
        assert first_call["book_id"] == second_call["book_id"] == world.book_ids[0]
        assert second_call["volume_id"] == "vol-1" and second_call["volume_name"] == "第一卷 潮声"

        # 发布成功后重新续跑：全书完成，且不会重复提交已成功的章节。
        third = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert third.status_code == 201, third.text
        third_done = wait_job(client, third.json()["id"], {"completed", "failed"}, timeout=180.0)
        assert third_done["status"] == "completed", third_done
        final_book = client.get(f"/api/books/{book_id}").json()
        assert final_book["status"] == "completed" and final_book["completed_at"]
        # 第 1 章只重试了提交发布（2 次），其余 4 章各写入并发布一次：合计 6 次提交、5 个平台章节。
        publish_all = world.kind_calls("publish_article")
        assert len(publish_all) == 6
        assert sum(1 for _, call in publish_all if call["item_id"] == pub["fanqie_item_id"]) == 2
        assert len(set(world.article_ids)) == 5
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 5
        assert all(c["status"] == "completed" for c in final_book["chapters"])
        assert [c["publication"]["status"] for c in final_book["chapters"]] == ["published"] * 5
        assert [c["publication"]["attempts"] for c in final_book["chapters"]] == [2, 1, 1, 1, 1]
        final_pub = final_book["chapters"][0]["publication"]
        assert final_pub["status"] == "published" and final_pub["attempts"] == 2
        # 已完成章节再次手动入队仍返回原记录。
        again_resp = client.post(f"/api/chapters/{chapter_id}/publish", headers=H)
        assert again_resp.status_code == 200 and again_resp.json()["id"] == pub_id
        assert again_resp.json()["attempts"] == 2


def test_pause_resume_checkpoints_skip_completed_chapters(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.1)  # 初稿计数 1265 ≥ 1200，直接通过字数要求
    llm = GatedLLM(settings)
    app = build_app(settings, world, wc, llm=llm)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="暂停续写测试", total_chapters=5, auto_publish=False)
        book_id = book["id"]
        llm.arm("draft")
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        try:
            assert llm.entered.wait(20), "后台任务未开始撰写第 1 章"
            running = client.get(f"/api/jobs/{job_id}").json()
            assert running["status"] == "running" and running["current_chapter"] == 1
            paused_resp = client.post(f"/api/jobs/{job_id}/pause", headers=H)
            assert paused_resp.status_code == 200, paused_resp.text
            assert paused_resp.json()["status"] == "running" and paused_resp.json()["pause_requested"] is True
            # 运行中重复请求暂停保持幂等。
            again = client.post(f"/api/jobs/{job_id}/pause", headers=H)
            assert again.status_code == 200 and again.json()["pause_requested"] is True
        finally:
            llm.release.set()

        paused = wait_job(client, job_id, {"paused", "failed", "completed"}, timeout=40.0)
        assert paused["status"] == "paused", paused
        assert paused["pause_requested"] is False
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "paused"
        assert [c["status"] for c in detail["chapters"]] == ["completed"] + ["pending"] * 4
        assert detail["chapters"][0]["summary"]
        chapter1_content = client.get(f"/api/books/{book_id}/chapters/1").json()["content_md"]
        assert "## 正文" in chapter1_content
        assert llm.kinds.count("draft") == 1 and llm.kinds.count("summary") == 1
        # 暂停期间不自动继续。
        time.sleep(0.25)
        assert client.get(f"/api/jobs/{job_id}").json()["status"] == "paused"
        assert llm.kinds.count("draft") == 1
        # 暂停状态下不能确认规划，也不能重复入队。
        assert client.post(f"/api/jobs/{job_id}/approve-plan", headers=H).status_code == 409
        assert client.post(f"/api/books/{book_id}/jobs", headers=H).status_code == 409

        resumed = client.post(f"/api/jobs/{job_id}/resume", headers=H)
        assert resumed.status_code == 200 and resumed.json()["status"] == "queued"
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=180.0)
        assert done["status"] == "completed", done
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "completed"
        assert [c["status"] for c in detail["chapters"]] == ["completed"] * 5
        # 已完成且已有摘要的第 1 章在续跑时直接跳过，不重复调用写作或摘要模型。
        assert llm.kinds.count("draft") == 5
        assert llm.kinds.count("summary") == 5
        assert llm.kinds.count("expand") == 0
        assert llm.kinds.count("repair") == 0
        # 一次轻量蓝图 + 一次分章批次（共 5 章，只需一个批次）。
        assert llm.kinds.count("plan") == 2
        assert client.get(f"/api/books/{book_id}/chapters/1").json()["content_md"] == chapter1_content
        assert world.calls == []
        events = client.get(f"/api/jobs/{job_id}").json()["events"]
        messages = "\n".join(e["message"] for e in events)
        assert "已暂停" in messages
        assert any(e["step"] == "done" for e in events)


def test_cancel_running_job_keeps_generated_content_and_new_job_resumes(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)  # 初稿 1150 < 1200，取消会落在扩写前的检查点
    llm = GatedLLM(settings)
    app = build_app(settings, world, wc, llm=llm)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="取消保留测试", total_chapters=5, auto_publish=False)
        book_id = book["id"]
        llm.arm("draft")
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        try:
            assert llm.entered.wait(20), "后台任务未开始撰写第 1 章"
            cancelled_resp = client.post(f"/api/jobs/{job_id}/cancel", headers=H)
            assert cancelled_resp.status_code == 200, cancelled_resp.text
            assert cancelled_resp.json()["status"] == "running" and cancelled_resp.json()["cancel_requested"] is True
        finally:
            llm.release.set()

        cancelled = wait_job(client, job_id, {"cancelled", "failed", "completed"}, timeout=40.0)
        assert cancelled["status"] == "cancelled", cancelled
        assert cancelled["cancel_requested"] is True and cancelled["finished_at"].endswith("Z")
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "cancelled" and detail["completed_at"] is None
        ch1 = detail["chapters"][0]
        assert ch1["status"] != "completed" and ch1["summary"] is None
        assert ch1["word_count"] > 0 and ch1["word_count_pass"] is False
        assert ch1["publication"] is None
        partial = client.get(f"/api/books/{book_id}/chapters/1").json()
        assert "第一声汽笛穿过晨雾" in partial["content_md"]
        assert llm.kinds.count("draft") == 1 and llm.kinds.count("expand") == 0
        # 已取消的任务不能恢复。
        assert client.post(f"/api/jobs/{job_id}/resume", headers=H).status_code == 409

        # 新建续跑任务：未写完的第 1 章重新生成初稿并继续扩写，其余章节依次完成。
        resumed = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert resumed.status_code == 201, resumed.text
        new_job_id = resumed.json()["id"]
        assert new_job_id != job_id
        done = wait_job(client, new_job_id, {"completed", "failed"}, timeout=180.0)
        assert done["status"] == "completed", done
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "completed" and detail["completed_at"]
        assert [c["status"] for c in detail["chapters"]] == ["completed"] * 5
        # 首次运行的初稿因取消未完成，续跑时 5 章各重新生成一次初稿并扩写、写摘要。
        assert llm.kinds.count("draft") == 6
        assert llm.kinds.count("expand") == 5
        assert llm.kinds.count("repair") == 0
        assert llm.kinds.count("summary") == 5
        assert detail["chapters"][0]["retry_count"] == 1
        assert detail["chapters"][1]["retry_count"] == 1
        assert all(c["word_count"] >= MIN_WORDS and c["word_count_pass"] for c in detail["chapters"])
        events = client.get(f"/api/jobs/{job_id}").json()["events"]
        assert any("取消" in e["message"] for e in events)


def test_word_count_retry_exhaustion_fails_with_clear_reason(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=0.05)
    llm = LLMService(settings)
    # 统计 Mock 调用种类，确认修复模型被调用了有限次。
    kinds: list[str] = []
    original = llm.complete_with_model

    async def counting(*args: Any, **kwargs: Any) -> LLMResult:
        kinds.append(kwargs.get("mock_kind", "test"))
        return await original(*args, **kwargs)

    llm.complete_with_model = counting  # type: ignore[method-assign]
    app = build_app(settings, world, wc, llm=llm, retries=3)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="字数不足测试", total_chapters=5, auto_publish=True)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        failed = wait_job(client, job_id, {"failed", "completed"}, timeout=60.0)
        assert failed["status"] == "failed", failed
        assert failed["error_code"] == "WORD_COUNT_UNMET"
        assert "最低要求" in failed["error_message"] and "第1章" in failed["error_message"]

        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "failed"
        ch = detail["chapters"][0]
        assert ch["status"] != "completed" and ch["word_count_pass"] is False
        assert ch["word_count"] < MIN_WORDS
        assert ch["retry_count"] == 3
        assert ch["last_error"] and "最低" in ch["last_error"]
        assert ch["summary"] is None and ch["publication"] is None and detail["fanqie_book_id"] is None
        # 蓝图 + 分章各 1 次、1 次日历、1 次初稿 + 3 次修订（第 1 次整章扩写、后 2 次只补新增段落），之后不再调用。
        assert kinds == ["plan", "plan", "calendar", "draft", "expand", "addition", "addition"], kinds
        assert world.calls == []
        assert detail["plan"]["calendar"] is not None


def test_word_count_repair_appends_only_new_prose_and_accumulates(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    # 初稿 574 字、首次整章扩写后 1166 字，都离最低要求 1200 字只差一点；
    # 新版第二轮只请求新增段落 614 字，渲染后有效字数应跨过门槛。
    wc = FakeWordCount(factor=0.5)
    llm = LLMService(settings)
    kinds: list[str] = []
    original = llm.complete_with_model

    async def counting(*args: Any, **kwargs: Any) -> LLMResult:
        kinds.append(kwargs.get("mock_kind", "test"))
        return await original(*args, **kwargs)

    llm.complete_with_model = counting  # type: ignore[method-assign]
    app = build_app(settings, world, wc, llm=llm, retries=3)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="增量扩写测试", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"failed", "completed"}, timeout=60.0)
        assert done["status"] == "completed", done
        assert kinds == ["plan", "plan", "calendar", "draft", "expand", "addition", "polish", "summary"], kinds

        detail = client.get(f"/api/books/{book_id}").json()
        chapter = detail["chapters"][0]
        assert detail["status"] == "completed"
        assert chapter["status"] == "completed" and chapter["word_count_pass"] is True
        assert chapter["word_count"] >= MIN_WORDS
        # 一次整章扩写 + 一次只增补正文段落；没有把新增段落当作另一轮改写覆盖原稿。
        assert chapter["retry_count"] == 2
        content = client.get(f"/api/books/{book_id}/chapters/1").json()["content_md"]
        original_marker = "这是第1章的演示正文。"
        addition_marker = "第1章第2轮补写的第1个细节"
        ending_hook = "门外传来约定好的两下敲门声"
        assert content.count(original_marker) == 1
        assert content.count(addition_marker) == 1
        assert content.index(original_marker) < content.index(addition_marker) < content.rindex(ending_hook)
        messages = "\n".join(event["message"] for event in done["events"])
        assert "只新增正文段落" in messages
        assert "第1章第 2 次补写完成" in messages
        assert world.calls == []


def test_duplicate_only_addition_is_rejected_and_retried_without_appending(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=0.5)

    class DuplicateAdditionLLM(LLMService):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings)
            self.addition_calls = 0

        async def complete_with_model(
            self,
            model,
            messages,
            *,
            mock_kind: str = "test",
            mock_context: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> LLMResult:
            if mock_kind == "addition":
                self.addition_calls += 1
                if self.addition_calls == 1:
                    # 模拟 -3026 的真实触发方式：只把当前章节开头的长段落
                    # 再一次放进 addition，整份返回文本并不等于旧 body。
                    draft = json.loads(mock_content("draft", {"chapter_number": 1}))
                    old_paragraph = draft["body"].split("\n\n")[0]
                    return LLMResult(
                        text=json.dumps(
                            {"addition": old_paragraph, "change_note": "重复已有段落"},
                            ensure_ascii=False,
                        ),
                        model_id=1,
                        model_name="mock",
                        provider="mock",
                        finish_reason="stop",
                    )
            return await super().complete_with_model(
                model,
                messages,
                mock_kind=mock_kind,
                mock_context=mock_context,
                **kwargs,
            )

    llm = DuplicateAdditionLLM(settings)
    app = build_app(settings, world, wc, llm=llm, retries=3)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="拒绝重复补写测试", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"failed", "completed"}, timeout=60.0)
        assert done["status"] == "completed", done
        assert llm.addition_calls == 2
        messages = "\n".join(event["message"] for event in done["events"])
        assert "新增段落只包含已写过的内容，没有新增正文，未写入" in messages
        assert "正在重试" in messages

        detail = client.get(f"/api/books/{book_id}").json()
        chapter = detail["chapters"][0]
        assert chapter["status"] == "completed" and chapter["word_count_pass"] is True
        assert chapter["retry_count"] == 2
        content = client.get(f"/api/books/{book_id}/chapters/1").json()["content_md"]
        assert content.count("这是第1章的演示正文。") == 1
        assert content.count("第1章第2轮补写的第1个细节") == 1
        assert world.calls == []


def test_mixed_addition_keeps_only_new_prose_and_logs_duplicate_cleanup(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=0.5)
    llm = LLMService(settings)
    kinds: list[str] = []
    original = llm.complete_with_model
    first_draft = json.loads(mock_content("draft", {"chapter_number": 1}))
    existing_paragraph = first_draft["body"].split("\n\n")[0]
    normal_addition = json.loads(
        mock_content("addition", {"chapter_number": 1, "required_words": 700, "revision": 2})
    )["addition"]

    async def copying_once(*args: Any, **kwargs: Any) -> LLMResult:
        kind = kwargs.get("mock_kind", "test")
        kinds.append(kind)
        if kind == "addition":
            return LLMResult(
                text=json.dumps(
                    {
                        "addition": f"{existing_paragraph}\n\n{normal_addition}",
                        "change_note": "夹带旧段",
                    },
                    ensure_ascii=False,
                ),
                model_id=1,
                model_name="mock",
                provider="mock",
                finish_reason="stop",
            )
        return await original(*args, **kwargs)

    llm.complete_with_model = copying_once  # type: ignore[method-assign]
    app = build_app(settings, world, wc, llm=llm, retries=3)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="混合补写去重", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"failed", "completed"}, timeout=60.0)
        assert done["status"] == "completed", done
        assert kinds == ["plan", "plan", "calendar", "draft", "expand", "addition", "polish", "summary"], kinds

        content = client.get(f"/api/books/{book_id}/chapters/1").json()["content_md"]
        assert content.count(existing_paragraph) == 1
        assert content.count("这是第1章第2轮补写的第1个细节") == 1
        messages = "\n".join(event["message"] for event in done["events"])
        assert "第1章补写稿含 1 个重复长段落" in messages
        assert "保留首次出现" in messages
        assert world.calls == []


def test_failed_publication_retry_refreshes_stale_snapshot_and_removes_duplicates(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="旧快照重试保护", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            assert chapter is not None and chapter.draft_json is not None
            duplicated = str(chapter.draft_json["body"]).split("\n\n")[0]
            original_markdown = chapter.content_md or ""
            notes_at = original_markdown.index("## 章节备注")
            chapter.content_md = (
                original_markdown[:notes_at]
                + duplicated
                + "\n\n"
                + duplicated
                + "\n\n"
                + original_markdown[notes_at:]
            )
            chapter_title = chapter.title
            pub = Publication(
                book_id=book_id,
                chapter_id=chapter.id,
                title="旧快照标题",
                content_text="旧快照正文",
                content_html="<p>旧快照正文</p>",
                status="failed",
                attempts=1,
                error_code="FANQIE_API_ERROR",
                error_message="文章内容有大段落重复",
                queued_at=utcnow(),
            )
            db.add(pub)
            db.commit()
            pub_id = pub.id

        retried = client.post(f"/api/publications/{pub_id}/retry", headers=H)
        assert retried.status_code == 200, retried.text
        published = wait_publication(client, book_id, 1, {"published"}, timeout=30.0)
        assert published["attempts"] == 2
        sent = world.kind_calls("publish_article")[-1][1]
        assert sent["title"] == f"第一章 {chapter_title}"
        assert sent["content_html"].count(duplicated) == 1
        assert "旧快照" not in sent["content_html"]
        with app.state.session_factory() as db:
            stored = db.get(Publication, pub_id)
            assert stored is not None and stored.status == "published"
            assert stored.title == f"第一章 {chapter_title}"
            assert stored.content_text.count(duplicated) == 1
            assert stored.content_html.count(duplicated) == 1
            assert "旧快照" not in stored.content_text


def test_publish_repairs_legacy_completed_chapter_before_auto_publishing(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="旧章自动修复", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        first_job = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, first_job, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            book_row = db.get(Book, book_id)
            assert chapter is not None and chapter.draft_json is not None and book_row is not None
            draft_data = dict(chapter.draft_json)
            duplicated = str(draft_data["body"]).split("\n\n")[0]
            draft_data["body"] = f"{draft_data['body']}\n\n{duplicated}"
            chapter.draft_json = draft_data
            original_markdown = chapter.content_md or ""
            notes_at = original_markdown.index("## 章节备注")
            chapter.content_md = (
                original_markdown[:notes_at]
                + duplicated
                + "\n\n"
                + original_markdown[notes_at:]
            )
            job = Job(
                book_id=book_id,
                status="running",
                auto_publish=True,
                plan_approved=True,
                plan_input_hash=book_row.plan_input_hash,
            )
            db.add(job)
            db.commit()
            repair_job_id = job.id

        worker = app.state.worker
        assert asyncio.run(worker._repair_duplicate_prose(repair_job_id, 1)) is True
        assert asyncio.run(worker._repair_duplicate_prose(repair_job_id, 1)) is False
        with app.state.session_factory() as db:
            repaired = db.get(Chapter, chapter.id)
            assert repaired is not None and repaired.draft_json is not None
            assert repaired.content_md is not None
            assert repaired.content_md.count(duplicated) == 1
            assert str(repaired.draft_json["body"]).count(duplicated) == 1
            assert repaired.word_count_pass is True
            assert repaired.last_error is None
            events = list(db.scalars(select(JobEvent).where(JobEvent.job_id == repair_job_id)))
            assert any(
                event.step == "validation" and "发布前发现并移除 1 个重复长段落" in event.message
                for event in events
            )
        assert world.calls == []


def test_legacy_completed_chapter_is_repaired_once_before_publish(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="旧稿发布前修复", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            job = db.get(Job, job_id)
            assert chapter is not None and job is not None
            original_content = chapter.content_md
            assert original_content and chapter.draft_json
            original_draft = dict(chapter.draft_json)
            repeated = str(original_draft["body"]).split("\n\n")[0]
            assert len([char for char in repeated if char.isalnum()]) >= 30
            duplicated_draft = dict(original_draft)
            duplicated_draft["body"] = f"{original_draft['body']}\n\n{repeated}"
            legacy = DraftRevision.model_validate(duplicated_draft)
            chapter.draft_json = duplicated_draft
            chapter.content_md = render_chapter(legacy, 1, chapter.title)
            job.status = "running"
            db.commit()

        repaired = asyncio.run(app.state.worker._repair_duplicate_prose(job_id, 1))

        assert repaired is True
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            assert chapter is not None
            assert chapter.content_md == original_content
            assert chapter.draft_json is not None
            assert chapter.draft_json["body"] == original_draft["body"]
            assert chapter.word_count_pass is True
            events = list(db.scalars(select(JobEvent).where(JobEvent.job_id == job_id)))
            assert any("发布前发现并移除 1 个重复长段落" in event.message for event in events)
        assert world.calls == []


def test_legacy_completed_chapter_with_blank_hook_is_repaired_before_publish(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="旧稿空悬念兼容修复", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            job = db.get(Job, job_id)
            assert chapter is not None and job is not None
            original_draft = dict(chapter.draft_json or {})
            original_body = str(original_draft["body"])
            repeated = original_body.split("\n\n")[0]
            assert len("".join(char for char in repeated if char.isalnum())) >= 30
            # v1.0.8 生产旧稿存在空 ending_hook；不能因此跳过去重与真实字数复验。
            legacy = DraftRevision.model_validate(original_draft).model_copy(
                update={"ending_hook": "", "body": f"{original_body}\n\n{repeated}"}
            )
            chapter.draft_json = legacy.model_dump(exclude={"change_note"})
            chapter.content_md = render_chapter(legacy, 1, chapter.title)
            job.status = "running"
            db.commit()

        repaired = asyncio.run(app.state.worker._repair_duplicate_prose(job_id, 1))

        assert repaired is True
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            assert chapter is not None and chapter.draft_json is not None
            assert chapter.draft_json["ending_hook"] == ""
            assert str(chapter.draft_json["body"]).count(repeated) == 1
            assert chapter.content_md and chapter.content_md.count(repeated) == 1
            assert chapter.word_count_pass is True
        assert world.calls == []


def test_legacy_repair_accepts_completed_draft_without_ending_hook(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="旧草稿兼容修复", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            job = db.get(Job, job_id)
            assert chapter is not None and job is not None and chapter.draft_json
            original_draft = dict(chapter.draft_json)
            repeated = str(original_draft["body"]).split("\n\n")[0]
            legacy = DraftRevision.model_validate(original_draft).model_copy(
                update={
                    "body": f"{original_draft['body']}\n\n{repeated}",
                    "ending_hook": "",
                }
            )
            chapter.draft_json = legacy.model_dump()
            chapter.content_md = render_chapter(legacy, 1, chapter.title)
            job.status = "running"
            db.commit()
            chapter_id = chapter.id

        repaired = asyncio.run(app.state.worker._repair_duplicate_prose(job_id, 1))

        assert repaired is True
        with app.state.session_factory() as db:
            chapter = db.get(Chapter, chapter_id)
            assert chapter is not None and chapter.draft_json is not None
            assert chapter.draft_json["ending_hook"] == ""
            assert str(chapter.draft_json["body"]).count(repeated) == 1
            assert chapter.content_md is not None and chapter.content_md.count(repeated) == 1
            assert chapter.word_count_pass is True
            events = list(db.scalars(select(JobEvent).where(JobEvent.job_id == job_id)))
            assert any("发布前发现并移除 1 个重复长段落" in event.message for event in events)
        assert world.calls == []


def test_manual_retry_refreshes_stale_failed_publication_snapshot(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="旧快照重试", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            assert chapter is not None and chapter.content_md and chapter.draft_json
            repeated = str(chapter.draft_json["body"]).split("\n\n")[0]
            assert len([char for char in repeated if char.isalnum()]) >= 30
            chapter_title = chapter.title
            # 模拟旧版留存的重复结构化草稿、空悬念和失败快照；手动重试也必须
            # 真正修复原章稿，而不是只临时清洗发布快照。
            legacy = DraftRevision.model_validate(chapter.draft_json).model_copy(
                update={
                    "body": f"{chapter.draft_json['body']}\n\n{repeated}",
                    "ending_hook": "",
                }
            )
            chapter.draft_json = legacy.model_dump(exclude={"change_note"})
            chapter.content_md = render_chapter(legacy, 1, chapter_title)
            stale = Publication(
                book_id=book_id,
                chapter_id=chapter.id,
                platform="fanqie",
                title="旧快照标题",
                content_html=f"<p>{repeated}</p><p>{repeated}</p>",
                content_text=f"{repeated}\n\n{repeated}",
                status="failed",
                error_code="FANQIE_API_ERROR",
                error_message="文章内容有大段落重复",
                attempts=1,
            )
            db.add(stale)
            db.commit()
            stale_id = stale.id

        retried = client.post(f"/api/publications/{stale_id}/retry", headers=H)
        assert retried.status_code == 200, retried.text
        published = wait_publication(client, book_id, 1, {"published"}, timeout=30.0)

        assert published["attempts"] == 2
        call = world.kind_calls("publish_article")[0][1]
        assert call["title"] == f"第一章 {chapter_title}"
        assert call["content_html"].count(repeated) == 1
        assert "旧快照标题" not in call["content_html"]
        with app.state.session_factory() as db:
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            assert chapter is not None and chapter.draft_json is not None
            assert chapter.draft_json["ending_hook"] == ""
            assert str(chapter.draft_json["body"]).count(repeated) == 1
            assert chapter.content_md is not None and chapter.content_md.count(repeated) == 1
            assert chapter.word_count_pass is True


def test_worker_fails_when_required_model_route_missing(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)

    # 先在禁用 worker 的应用里准备数据：任务入队时路由齐全，之后撤掉正文等角色，仅保留 planner。
    setup_app = create_app(settings)
    with TestClient(setup_app) as client:
        login(client, settings)
        planner = configure_mock_routes(client)
        book = create_book(client, title="缺少路由测试", total_chapters=5, auto_publish=False)
        book_id = book["id"]
        created = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        # 清空除规划外的全部角色路由（PUT 只替换请求中出现的角色）。
        saved = client.put(
            "/api/routes",
            json={
                "routes": {
                    "planner": [planner],
                    "writer": [],
                    "repair": [],
                    "summary": [],
                    "calendar": [],
                }
            },
            headers=H,
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["routes"]["writer"] == []

        # 路由不全时接口层直接拒绝新建任务并给出清晰原因。
        rejected = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert rejected.status_code == 409  # 已有排队中的任务

    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login_with_current_code(client)
        failed = wait_job(client, job_id, {"failed", "completed"}, timeout=40.0)
        assert failed["status"] == "failed", failed
        assert failed["error_code"] == "MODEL_NOT_CONFIGURED"
        assert "正文" in failed["error_message"]
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["status"] == "failed"
        events = client.get(f"/api/jobs/{job_id}").json()["events"]
        assert any(e["level"] == "error" and "模型" in e["message"] for e in events)

        # 另一本书在路由不全时直接新建任务：接口层拒绝，不创建任务。
        other = create_book(client, title="接口拒绝测试", total_chapters=5, auto_publish=False)
        refused = client.post(f"/api/books/{other['id']}/jobs", headers=H)
        assert refused.status_code == 400
        error = error_of(refused)
        assert error["code"] == "MODEL_NOT_CONFIGURED" and "正文" in error["message"]
        assert client.get("/api/jobs?scope=active").json() == []


def test_worker_recover_requeues_running_jobs_and_flags_interrupted_publish(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    world = FanqieWorld()
    wc = FakeWordCount(factor=1.0)

    setup_app = create_app(settings)
    with TestClient(setup_app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="重启恢复测试", total_chapters=5, auto_publish=True)
        book_id = book["id"]
        other = create_book(client, title="重启取消测试", total_chapters=1, auto_publish=False)
        other_book_id = other["id"]
    titles = ["潮声初起", "旧信重逢", "雨夜来客", "灯火背后", "一封回信"]
    with setup_app.state.session_factory() as db:
        book_row = db.get(Book, book_id)
        assert book_row is not None
        now = utcnow()
        book_row.status = "writing"
        book_row.fanqie_book_id = "fb-old"
        # 模拟规划与日历已生成并批准，恢复后应直接从章节检查点续跑。
        book_row.plan_approved = True
        book_row.outline_json = {"chapters": [{"chapterNumber": n, "title": t} for n, t in enumerate(titles, 1)]}
        book_row.calendar_json = {"windows": [{"time_window": "全书", "conflict": "旧信", "hook": "真相"}]}
        job = Job(
            book_id=book_id,
            status="running",
            plan_approved=True,
            auto_publish=True,
            current_stage="撰写第1章",
            current_chapter=1,
            started_at=now,
        )
        db.add(job)
        db.flush()
        for index, title in enumerate(titles, 1):
            first = index == 1
            db.add(
                Chapter(
                    book_id=book_id,
                    chapter_number=index,
                    title=title,
                    file_name=f"04-正文/第{index:02d}章-{title}.md",
                    status="completed" if first else "pending",
                    content_md="## 正文\n\n已完成正文。" if first else None,
                    word_count=1500 if first else 0,
                    word_count_pass=first,
                    summary="已完成章节摘要。" if first else None,
                    notes_json=(
                        {
                            "chapter_summary": "已完成章节摘要。",
                            "key_events": ["收到旧信"],
                            "character_states": "林见夏决定查下去。",
                            "open_threads": ["旧信来自哪里"],
                        }
                        if first
                        else None
                    ),
                )
            )
        db.flush()
        chapter = db.scalars(
            select(Chapter).where(Chapter.book_id == book_id, Chapter.chapter_number == 1)
        ).one()
        pub = Publication(
            book_id=book_id,
            chapter_id=chapter.id,
            job_id=job.id,
            platform="fanqie",
            title="潮声初起",
            status="publishing",
            attempts=1,
            fanqie_item_id="item-old",
            volume_id="vol-1",
            volume_name="第一卷 潮声",
            content_text="已完成正文。",
            content_html="<p>已完成正文。</p>",
            started_at=now,
        )
        db.add(pub)
        cancelled_job = Job(
            book_id=other_book_id,
            status="running",
            cancel_requested=True,
            plan_approved=True,
            auto_publish=True,
            started_at=now,
        )
        db.add(cancelled_job)
        db.commit()
        job_id, pub_id, cancelled_id = job.id, pub.id, cancelled_job.id

    app = build_app(settings, world, wc)
    with TestClient(app) as client:
        login_with_current_code(client)
        # 启动恢复：未知发布结果不会自动重试，running 任务重新排队并最终因发布待核对而停止。
        wait_for(lambda: client.get(f"/api/jobs/{job_id}").json()["status"] == "failed", timeout=20.0)
        failed = client.get(f"/api/jobs/{job_id}").json()
        assert failed["error_code"] == "PUBLISH_INTERRUPTED"
        assert "核对" in failed["error_message"]
        detail = client.get(f"/api/books/{book_id}").json()
        pub_state = detail["chapters"][0]["publication"]
        assert pub_state["id"] == pub_id and pub_state["status"] == "needs_attention"
        assert pub_state["error_code"] == "PUBLISH_INTERRUPTED" and pub_state["attempts"] == 1
        assert detail["fanqie_book_id"] == "fb-old"
        assert detail["chapters"][0]["status"] == "completed"
        assert detail["chapters"][1]["status"] == "pending"
        assert world.calls == []
        cancelled = client.get(f"/api/jobs/{cancelled_id}").json()
        assert cancelled["status"] == "cancelled" and cancelled["cancel_requested"] is True


def test_invalid_platform_fields_fail_without_network_and_create_timeout_needs_confirmation(tmp_path: Path) -> None:
    # 1) 使用默认真实 FanqieService：缺少分类时在联网之前就明确失败。
    settings = make_settings(tmp_path / "first")
    wc = FakeWordCount(factor=1.0)
    app = build_app(settings, FanqieWorld(), wc, real_fanqie=True)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(client, title="缺少分类测试", total_chapters=5, auto_publish=True)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        failed = wait_job(client, job_id, {"failed", "completed"}, timeout=180.0)
        assert failed["status"] == "failed", failed
        assert failed["error_code"] == "FANQIE_CATEGORY_MISSING"
        detail = client.get(f"/api/books/{book_id}").json()
        pub = detail["chapters"][0]["publication"]
        assert pub["status"] == "failed" and pub["error_code"] == "FANQIE_CATEGORY_MISSING"
        assert pub["attempts"] == 1 and detail["fanqie_book_id"] is None
        assert "番茄分类" in detail["chapters"][0]["publication"]["error_message"]
        # 该发布保持 failed，可由用户补齐平台字段后手动重试；此处不再次入队，避免真实服务访问外网。
        retry_requires_fields = client.get(f"/api/books/{book_id}").json()["chapters"][0]["publication"]
        assert retry_requires_fields["status"] == "failed" and retry_requires_fields["error_code"] == "FANQIE_CATEGORY_MISSING"

    # 2) create_article 超时（结果不明）：发布转人工核对，确认后沿用同一作品只重试建章。
    settings2 = make_settings(tmp_path / "second")
    world = FanqieWorld()
    world.fail(
        "create_article",
        ServiceError("FANQIE_TIMEOUT", "创建章节请求超时，平台可能已经建章。", retryable=True),
    )
    wc2 = FakeWordCount(factor=1.0)
    app2 = build_app(settings2, world, wc2)
    with TestClient(app2) as client:
        login(client, settings2)
        configure_mock_routes(client)
        configure_fanqie(client)
        book = create_book(
            client,
            title="建章超时测试",
            total_chapters=5,
            auto_publish=True,
            platform_category_id="cat-1",
            platform_category_name="都市脑洞",
            platform_protagonist_1="林见夏",
            platform_protagonist_2="周行舟",
        )
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        failed = wait_job(client, job_id, {"failed", "completed"}, timeout=180.0)
        assert failed["status"] == "failed", failed
        assert failed["error_code"] == "FANQIE_TIMEOUT"
        pub = wait_publication(client, book_id, 1, {"needs_attention"})
        assert pub["error_code"] == "FANQIE_TIMEOUT" and pub["attempts"] == 1
        assert pub["fanqie_item_id"] is None
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["fanqie_book_id"] == "fb-1"
        assert len(world.kind_calls("create_book")) == 1 and len(world.kind_calls("create_article")) == 1
        assert world.kind_calls("publish_article") == []
        assert client.post(f"/api/publications/{pub['id']}/retry", headers=H).status_code == 409

        confirmed = client.post(f"/api/publications/{pub['id']}/retry", headers=H, json={"confirm_unknown": True})
        assert confirmed.status_code == 200, confirmed.text
        published = wait_publication(client, book_id, 1, {"published"}, timeout=30.0)
        assert published["attempts"] == 2 and published["error_code"] is None
        assert published["fanqie_item_id"] == world.article_ids[0]
        # 作品已创建：确认重试只重新建章并发布，不重复建书，也不重复调用已成功的步骤。
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 2
        assert len(world.kind_calls("publish_article")) == 1
        detail = client.get(f"/api/books/{book_id}").json()
        assert detail["fanqie_book_id"] == "fb-1"
        assert detail["status"] == "failed"  # 原任务已失败，需新建任务完成收尾
        assert [c["status"] for c in detail["chapters"]] == ["completed"] + ["pending"] * 4
        third = client.post(f"/api/books/{book_id}/jobs", headers=H)
        assert third.status_code == 201
        done = wait_job(client, third.json()["id"], {"completed", "failed"}, timeout=180.0)
        assert done["status"] == "completed", done
        # 第 1 章只重试了建章与发布，后续 4 章各建章并发布一次；全程只建一本作品。
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 6
        assert len(world.kind_calls("publish_article")) == 5
        final_detail = client.get(f"/api/books/{book_id}").json()
        assert final_detail["status"] == "completed"
        assert [c["publication"]["status"] for c in final_detail["chapters"]] == ["published"] * 5
        assert [c["publication"]["attempts"] for c in final_detail["chapters"]] == [2, 1, 1, 1, 1]


def test_polish_stage_runs_bounded_fidelity_edit_after_wordcount(tmp_path: Path) -> None:
    """正常达标章只多一次自然叙事审校；候选通过字数后才成为最终稿。"""

    class CapturePolishLLM(LLMService):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings)
            self.polish_messages: list[list[dict[str, str]]] = []

        async def complete_with_model(self, model, messages, **kwargs: Any) -> LLMResult:
            if kwargs.get("mock_kind") == "polish":
                self.polish_messages.append(messages)
            return await super().complete_with_model(model, messages, **kwargs)

    settings = make_settings(tmp_path)
    llm = CapturePolishLLM(settings)
    wc = FakeWordCount(factor=1.1)  # 初稿已达标，不应进入扩写/修复。
    app = build_app(settings, FanqieWorld(), wc, llm=llm)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="定稿审校测试", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        detail = client.get(f"/api/books/{book_id}").json()
        chapter = detail["chapters"][0]
        assert chapter["status"] == "completed" and chapter["summary"]
        assert chapter["retry_count"] == 0
        # 演示模式的审校输出比初稿多出后段句子，确认验收的是审校稿而非只记录了事件。
        content = client.get(f"/api/books/{book_id}/chapters/1").json()["content_md"]
        assert "日志最后一页夹着另一把钥匙" in content
        events = client.get(f"/api/jobs/{job_id}").json()["events"]
        assert any(e["step"] == "polish" and "已应用保真修订" in e["message"] for e in events)
        assert len(llm.polish_messages) == 1
        prompt = "\n".join(item["content"] for item in llm.polish_messages[0])
        for needle in ("表达层", "场景层", "局部因果层", "保留全部已发生事件", "不新增事件"):
            assert needle in prompt


def test_polish_candidate_below_wordcount_is_discarded_without_failing_chapter(tmp_path: Path) -> None:
    """可选审校失败必须保留已通过检查的原稿，不增加修订次数，也不阻塞完成。"""

    class RejectPolishWordCount(FakeWordCount):
        async def count(self, file_path: Path, minimum: int) -> WordCountResult:
            result = await super().count(file_path, minimum)
            if ".polish.tmp.md" in Path(file_path).name:
                return WordCountResult(
                    word_count=max(0, minimum - 1),
                    passed=False,
                    exists=True,
                    message="模拟审校稿字数不足。",
                )
            return result

    settings = make_settings(tmp_path)
    wc = RejectPolishWordCount(factor=1.1)
    app = build_app(settings, FanqieWorld(), wc)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="审校回退测试", total_chapters=1, auto_publish=False)
        book_id = book["id"]
        job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        detail = client.get(f"/api/books/{book_id}").json()
        chapter = detail["chapters"][0]
        assert chapter["status"] == "completed" and chapter["word_count_pass"] is True
        assert chapter["retry_count"] == 0 and chapter["summary"]
        content = client.get(f"/api/books/{book_id}/chapters/1").json()["content_md"]
        assert "第一声汽笛穿过晨雾" in content
        assert "日志最后一页夹着另一把钥匙" not in content
        events = client.get(f"/api/jobs/{job_id}").json()["events"]
        messages = "\n".join(e["message"] for e in events)
        assert "自然叙事审校未应用，保留原稿" in messages
        assert not any(".polish.tmp.md" in str(path) and path.exists() for path, _ in wc.count_calls)


def test_polish_cannot_clear_or_rewrite_chapter_notes(tmp_path: Path) -> None:
    """审校模型漏返回或改写备注时，只采用正文，原伏笔/术语/预告必须原样保留。"""

    class IncompletePolishedNotesLLM(LLMService):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings)
            self.original_notes: dict[str, str] | None = None

        async def complete_with_model(self, model, messages, **kwargs: Any) -> LLMResult:
            result = await super().complete_with_model(model, messages, **kwargs)
            kind = kwargs.get("mock_kind")
            payload = json.loads(result.text)
            if kind == "draft":
                self.original_notes = payload["notes"]
            elif kind == "polish":
                # 缺 foreshadowing/new_terms，且 next_preview 被改写；结构校验仍会通过。
                payload["notes"] = {"next_preview": "模型试图覆盖的下章预告"}
                return replace(result, text=json.dumps(payload, ensure_ascii=False))
            return result

    settings = make_settings(tmp_path)
    llm = IncompletePolishedNotesLLM(settings)
    app = build_app(settings, FanqieWorld(), FakeWordCount(factor=1.1), llm=llm)
    with TestClient(app) as client:
        login(client, settings)
        configure_mock_routes(client)
        book = create_book(client, title="保留章节备注", total_chapters=1, auto_publish=False)
        job_id = client.post(f"/api/books/{book['id']}/jobs", headers=H).json()["id"]
        done = wait_job(client, job_id, {"completed", "failed"}, timeout=60.0)
        assert done["status"] == "completed", done
        detail = client.get(f"/api/books/{book['id']}").json()
        assert detail["chapters"][0]["status"] == "completed"
        content = client.get(f"/api/books/{book['id']}/chapters/1").json()["content_md"]
        assert "日志最后一页夹着另一把钥匙" in content

    assert llm.original_notes is not None
    with sqlite3.connect(settings.data_dir / "autotomato.db") as db:
        raw = db.execute("SELECT draft_json FROM chapters WHERE chapter_number = 1").fetchone()[0]
    assert json.loads(raw)["notes"] == llm.original_notes
