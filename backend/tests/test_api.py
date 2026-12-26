"""接口层测试：认证、书籍、任务、模型、规则与番茄账号。

全部使用临时数据目录与内存替身，不访问真实网络、不使用真实凭据。
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.bootstrap import INITIAL_CODE_FILENAME, initial_code_path
from app.config import Settings
from app.errors import ServiceError
from app.main import create_app
from app.models import (
    AppSetting,
    Book,
    Chapter,
    Job,
    JobEvent,
    LLMModel,
    Publication,
    RoleRoute,
    RuleVersion,
    User,
    UserSession,
    plan_input_digest,
)
from app.rules import rule_refresh_loop
from app.security import new_access_code
from app.serializers import utc_text
from app.services.fanqie import FanqieAccountService
from app.services.llm import LLMResult, LLMService, resolve_models_for_role
from app.services.model_security import MODEL_KEY_TOKEN_PREFIX, BoundModelKeyBox

REPO_ROOT = Path(__file__).resolve().parents[2]
H = {"X-Requested-With": "AutoTomatoWriter"}
NEW_CODE = "Tomato-Backend-2026!"
CSRF_HEADER = "X-Requested-With"


# --------------------------------------------------------------------------- #
# 夹具与工具
# --------------------------------------------------------------------------- #


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """构造指向临时目录的测试配置，禁用后台循环。"""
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


@pytest.fixture()
def api_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture()
def api_app(api_settings: Settings):
    return create_app(api_settings)


@pytest.fixture()
def client(api_app) -> Iterator[TestClient]:
    with TestClient(api_app) as test_client:
        yield test_client


def error_of(response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}, body
    error = body["error"]
    assert set(error) == {"code", "message", "extra"}, error
    assert isinstance(error["message"], str) and error["message"]
    return error


def read_code(settings: Settings) -> str:
    return initial_code_path(settings).read_text(encoding="utf-8").strip()


def login(client: TestClient, settings: Settings, *, change: bool = False) -> str:
    code = read_code(settings)
    response = client.post("/api/auth/login", json={"access_code": code})
    assert response.status_code == 200, response.text
    assert response.json() == {"authenticated": True, "must_change_code": True}
    if change:
        changed = client.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": code, "new_code": NEW_CODE},
        )
        assert changed.status_code == 200, changed.text
        assert changed.json() == {"ok": True}
        assert not initial_code_path(settings).exists()
        return NEW_CODE
    return code


def book_payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "title": "旧书会说话",
        "synopsis": (
            "普通青年林川在旧货市场淘到一本会说话的旧书，书中预言接连应验，"
            "他也因此被卷入一场横跨两代人的秘密争夺。他必须在理想、友情与真相之间做出选择，"
            "并守住身边最重要的人。"
        ),
        "genre": "都市脑洞",
        "audience": "male",
        "tone": "轻松幽默，节奏明快，偶尔温情。",
        "core_hook": "一本会预言并且会吐槽的旧书。",
        "setting": "现代南方小城，旧书市场与老街。",
        "protagonist": "林川，二十五岁旧书店店员，嘴硬心软。",
        "supporting": "苏晓，报社记者；老周，旧书店老板。",
        "main_conflict": "旧书的预言被人利用，林川必须在真相与安稳生活之间抉择。",
        "innovation": "每一章旧书的预言都会以意想不到的方式应验。",
    }
    data.update(overrides)
    return data


# --------------------------------------------------------------------------- #
# 启动引导与认证
# --------------------------------------------------------------------------- #


def test_bootstrap_creates_single_admin_rules_and_code_file_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings(tmp_path)
    with caplog.at_level(logging.WARNING, logger="autotomato.bootstrap"):
        app = create_app(settings)
        with TestClient(app) as first:
            status = first.get("/api/auth/status")
            assert status.status_code == 200
            assert status.json() == {"authenticated": False, "must_change_code": False}

    path = initial_code_path(settings)
    assert path.is_file()
    code = path.read_text(encoding="utf-8").strip()
    assert len(code) >= 12
    assert any(code in record.getMessage() for record in caplog.records)

    with app.state.session_factory() as db:
        users = list(db.scalars(select(User)))
        assert len(users) == 1
        assert users[0].must_change_code is True
        assert users[0].access_code_hash.startswith("$argon2")
        assert code not in users[0].access_code_hash
        active_rules = list(db.scalars(select(RuleVersion).where(RuleVersion.is_active.is_(True))))
        assert len(active_rules) == 1
        assert active_rules[0].source == "bundled"
        assert active_rules[0].revision >= 1
        # 不自动写入示例书、示例章节、预置模型或路由。
        assert list(db.scalars(select(Book))) == []
        assert list(db.scalars(select(Chapter))) == []
        assert list(db.scalars(select(LLMModel))) == []
        assert list(db.scalars(select(RoleRoute))) == []

    original = path.read_text(encoding="utf-8")
    assert original.strip() == code

    second_app = create_app(settings)
    with TestClient(second_app) as second:
        assert second.get("/api/health").json() == {"status": "ok"}
    # 再次启动不重置初始码、不重复创建管理员或规则版本。
    assert path.read_text(encoding="utf-8") == original
    with second_app.state.session_factory() as db:
        assert len(list(db.scalars(select(User)))) == 1
        assert len(list(db.scalars(select(RuleVersion)))) == 1


def test_login_cookie_csrf_and_change_code_flow(api_settings: Settings, client: TestClient) -> None:
    code = read_code(api_settings)

    # 未登录访问受保护接口。
    for method, path in (
        ("get", "/api/books"),
        ("get", "/api/jobs"),
        ("get", "/api/models"),
        ("get", "/api/routes"),
        ("get", "/api/rules"),
        ("get", "/api/fanqie/status"),
        ("post", "/api/rules/refresh"),
    ):
        response = getattr(client, method)(path)
        assert response.status_code == 401, path
        assert error_of(response)["code"] == "UNAUTHORIZED"

    # 健康检查无需登录。
    assert client.get("/api/health").json() == {"status": "ok"}

    wrong = client.post("/api/auth/login", json={"access_code": "not-the-right-code"})
    assert wrong.status_code == 401
    assert error_of(wrong)["code"] == "INVALID_ACCESS_CODE"

    response = client.post("/api/auth/login", json={"access_code": code})
    assert response.status_code == 200
    assert response.json() == {"authenticated": True, "must_change_code": True}
    set_cookie = response.headers.get("set-cookie", "")
    lowered = set_cookie.lower()
    assert set_cookie.startswith(f"{api_settings.session_cookie_name}=")
    assert "httponly" in lowered and "samesite=lax" in lowered and "path=/" in lowered
    assert f"max-age={api_settings.session_days * 86400}" in lowered
    assert "secure" not in lowered

    # 未修改初始码时仅认证接口可用。
    for path in ("/api/books", "/api/jobs", "/api/models", "/api/rules", "/api/fanqie/status"):
        blocked = client.get(path)
        assert blocked.status_code == 403, path
        assert error_of(blocked)["code"] == "PASSWORD_CHANGE_REQUIRED"
    status = client.get("/api/auth/status").json()
    assert status == {"authenticated": True, "must_change_code": True}
    assert initial_code_path(api_settings).exists()

    # 写请求缺少来源校验头被拒绝。
    missing_header = client.post(
        "/api/auth/change-code", json={"current_code": code, "new_code": NEW_CODE}
    )
    assert missing_header.status_code == 403
    assert error_of(missing_header)["code"] == "CSRF_REJECTED"
    assert initial_code_path(api_settings).exists()

    bad_current = client.post(
        "/api/auth/change-code",
        headers=H,
        json={"current_code": "definitely-wrong", "new_code": NEW_CODE},
    )
    assert bad_current.status_code == 400
    assert error_of(bad_current)["code"] == "INVALID_CURRENT_CODE"

    same = client.post(
        "/api/auth/change-code",
        headers=H,
        json={"current_code": code, "new_code": code},
    )
    assert same.status_code == 400
    assert error_of(same)["code"] == "NEW_CODE_SAME"

    too_short = client.post(
        "/api/auth/change-code",
        headers=H,
        json={"current_code": code, "new_code": "short"},
    )
    assert too_short.status_code == 422
    assert error_of(too_short)["code"] == "VALIDATION_ERROR"

    changed = client.post(
        "/api/auth/change-code",
        headers=H,
        json={"current_code": code, "new_code": NEW_CODE},
    )
    assert changed.status_code == 200
    assert changed.json() == {"ok": True}
    assert not initial_code_path(api_settings).exists()
    assert client.get("/api/auth/status").json() == {
        "authenticated": True,
        "must_change_code": False,
    }
    # 改密后原会话仍然有效，受保护接口可访问。
    assert client.get("/api/books").status_code == 200

    # 旧码不能登录，新码可以。
    with TestClient(client.app) as other:
        old_login = other.post("/api/auth/login", json={"access_code": code})
        assert old_login.status_code == 401
        assert error_of(old_login)["code"] == "INVALID_ACCESS_CODE"
        new_login = other.post("/api/auth/login", json={"access_code": NEW_CODE})
        assert new_login.status_code == 200
        assert new_login.json() == {"authenticated": True, "must_change_code": False}

    # 退出需要来源校验头，退出后会话失效。
    assert client.post("/api/auth/logout").status_code == 403
    out = client.post("/api/auth/logout", headers=H)
    assert out.status_code == 200
    assert out.json() == {"ok": True}
    assert client.get("/api/auth/status").json() == {
        "authenticated": False,
        "must_change_code": False,
    }
    assert client.get("/api/books").status_code == 401

    # 已改密后初始码文件不会被重新生成。
    with TestClient(create_app(api_settings)) as restarted:
        assert not initial_code_path(api_settings).exists()
        assert restarted.post("/api/auth/login", json={"access_code": NEW_CODE}).status_code == 200


def test_change_code_revokes_other_sessions(api_settings: Settings, api_app) -> None:
    with TestClient(api_app) as first, TestClient(api_app) as second:
        code = read_code(api_settings)
        assert first.post("/api/auth/login", json={"access_code": code}).status_code == 200
        assert second.post("/api/auth/login", json={"access_code": code}).status_code == 200
        assert first.get("/api/books").status_code == 403
        assert second.get("/api/books").status_code == 403

        changed = first.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": code, "new_code": NEW_CODE},
        )
        assert changed.status_code == 200
        # 当前会话保留，另一个会话被吊销。
        assert first.get("/api/books").status_code == 200
        assert first.get("/api/auth/status").json()["authenticated"] is True
        revoked = second.get("/api/books")
        assert revoked.status_code == 401
        assert error_of(revoked)["code"] == "UNAUTHORIZED"
        assert second.get("/api/auth/status").json()["authenticated"] is False


def test_login_is_throttled_after_five_failures(api_settings: Settings) -> None:
    app = create_app(api_settings)
    with TestClient(app) as client:
        assert client.get("/api/auth/status").status_code == 200
        for _ in range(5):
            response = client.post("/api/auth/login", json={"access_code": "wrong-code"})
            assert response.status_code == 401
            assert error_of(response)["code"] == "INVALID_ACCESS_CODE"

        locked = client.post("/api/auth/login", json={"access_code": read_code(api_settings)})
        assert locked.status_code == 429
        error = error_of(locked)
        assert error["code"] == "LOGIN_THROTTLED"
        assert error["extra"]["retry_after"] >= 1
        assert int(locked.headers["retry-after"]) >= 1

        # 锁定期内即使授权码正确也拒绝；锁过期后恢复。
        app.state.login_throttle._locked_until.clear()
        ok = client.post("/api/auth/login", json={"access_code": read_code(api_settings)})
        assert ok.status_code == 200


# --------------------------------------------------------------------------- #
# 规则
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text
        self.content = text.encode("utf-8")
        self.headers = {"content-type": "application/json"}


def _fake_rule_feed(
    monkeypatch: pytest.MonkeyPatch,
    *,
    payload: Any = None,
    status_code: int = 200,
    exc: Exception | None = None,
) -> list[str]:
    import app.rules as rules_module

    calls: list[str] = []

    class FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "FakeAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResponse:
            calls.append(str(url))
            if exc is not None:
                raise exc
            text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            return _FakeResponse(status_code, text)

    monkeypatch.setattr(rules_module.httpx, "AsyncClient", FakeAsyncClient)
    return calls


def test_rules_meta_content_and_mocked_refresh(
    api_settings: Settings, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(client, api_settings, change=True)

    meta_response = client.get("/api/rules")
    assert meta_response.status_code == 200
    meta = meta_response.json()
    for key in (
        "revision",
        "updated_at",
        "installed_at",
        "source",
        "sha256",
        "feed_url",
        "last_checked_at",
        "last_check_status",
        "last_check_message",
    ):
        assert key in meta, key
    assert meta["source"] == "bundled"
    assert meta["revision"] >= 1
    assert meta["last_check_status"] == "never"
    assert meta["last_checked_at"] is None
    assert meta["feed_url"] == api_settings.rule_feed_url
    original_revision = meta["revision"]

    content = client.get("/api/rules/content").json()
    assert content["revision"] == original_revision
    assert isinstance(content["rules"], dict)
    bundled_text = api_settings.bundled_rules_path.read_text(encoding="utf-8")
    bundled = json.loads(bundled_text)
    assert content["rules"] == bundled

    # 同一份原文：已是最新。
    calls = _fake_rule_feed(monkeypatch, payload=bundled_text)
    same = client.post("/api/rules/refresh", headers=H)
    assert same.status_code == 200, same.text
    same_body = same.json()
    assert same_body["ok"] is True and same_body["updated"] is False
    assert same_body["revision"] == original_revision
    assert "最新" in same_body["message"]
    assert same_body["checked_at"].endswith("Z")
    assert calls == [api_settings.rule_feed_url]

    # 新 revision：更新并立即生效。
    new_feed = json.loads(json.dumps(bundled, ensure_ascii=False))
    new_revision = int(original_revision) + 1
    new_feed["revision"] = new_revision
    feed_text = json.dumps(new_feed, ensure_ascii=False)
    calls = _fake_rule_feed(monkeypatch, payload=feed_text)
    updated = client.post("/api/rules/refresh", headers=H)
    assert updated.status_code == 200
    body = updated.json()
    assert body["ok"] is True and body["updated"] is True
    assert body["revision"] == new_revision
    assert "已更新" in body["message"]
    assert body["checked_at"].endswith("Z")
    assert calls == [api_settings.rule_feed_url]

    meta_after = client.get("/api/rules").json()
    assert meta_after["revision"] == new_revision
    assert meta_after["source"] == api_settings.rule_feed_url
    assert meta_after["last_check_status"] == "ok"
    assert meta_after["last_check_message"] == body["message"]
    assert meta_after["last_checked_at"].endswith("Z")
    content_after = client.get("/api/rules/content").json()
    assert content_after["rules"]["revision"] == new_revision
    assert content_after["rules"]["updated_at"] == new_feed["updated_at"]

    # 更新后再次返回同一新版本原文。
    _fake_rule_feed(monkeypatch, payload=feed_text)
    repeat = client.post("/api/rules/refresh", headers=H).json()
    assert repeat["ok"] is True and repeat["updated"] is False
    assert repeat["revision"] == new_revision
    assert "最新" in repeat["message"]

    # 同一 revision 却内容不同：拒绝覆盖。
    tampered = dict(new_feed)
    tampered["updated_at"] = "2099-01-01T00:00:00"
    _fake_rule_feed(monkeypatch, payload=tampered)
    rejected = client.post("/api/rules/refresh", headers=H)
    assert rejected.status_code == 200
    rejected_body = rejected.json()
    assert rejected_body["ok"] is False and rejected_body["updated"] is False
    assert rejected_body["revision"] == new_revision
    assert "同一 revision" in rejected_body["message"]
    assert client.get("/api/rules").json()["revision"] == new_revision

    # 旧版本回退：忽略。
    older = dict(new_feed)
    older["revision"] = original_revision
    _fake_rule_feed(monkeypatch, payload=json.dumps(older, ensure_ascii=False))
    old = client.post("/api/rules/refresh", headers=H).json()
    assert old["ok"] is False and old["updated"] is False
    assert old["revision"] == new_revision
    assert "低于当前版本" in old["message"]
    assert client.get("/api/rules").json()["revision"] == new_revision

    # 更新源 HTTP 错误：记录 error，但当前规则继续可用。
    _fake_rule_feed(monkeypatch, payload="upstream down", status_code=503)
    failed = client.post("/api/rules/refresh", headers=H)
    assert failed.status_code == 200
    failed_body = failed.json()
    assert failed_body["ok"] is False and failed_body["updated"] is False
    assert failed_body["revision"] == new_revision
    assert "检查失败" in failed_body["message"] and "HTTP 503" in failed_body["message"]
    assert "当前规则继续可用" in failed_body["message"]
    failed_meta = client.get("/api/rules").json()
    assert failed_meta["revision"] == new_revision
    assert failed_meta["last_check_status"] == "error"
    assert "HTTP 503" in failed_meta["last_check_message"]
    assert client.get("/api/rules/content").json()["rules"]["revision"] == new_revision

    # 网络异常：同样不抛出 500。
    _fake_rule_feed(monkeypatch, exc=httpx.ConnectError("connection refused"))
    network = client.post("/api/rules/refresh", headers=H).json()
    assert network["ok"] is False and network["updated"] is False
    assert network["revision"] == new_revision
    assert "无法连接规则更新源" in network["message"]
    network_meta = client.get("/api/rules").json()
    assert network_meta["last_check_status"] == "error"
    assert "无法连接规则更新源" in network_meta["last_check_message"]

    # 无效 JSON：拒绝并保留当前版本。
    _fake_rule_feed(monkeypatch, payload="{not valid json")
    bad_json = client.post("/api/rules/refresh", headers=H).json()
    assert bad_json["ok"] is False and bad_json["revision"] == new_revision
    assert client.get("/api/rules").json()["revision"] == new_revision


async def test_rule_refresh_loop_checks_immediately_and_cancels_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []

    class FakeRuleService:
        async def refresh(self, db: Any) -> dict[str, Any]:
            import time

            calls.append(time.monotonic())
            await asyncio.sleep(0)
            return {"ok": True}

    task = asyncio.create_task(
        rule_refresh_loop(FakeRuleService(), lambda: nullcontext(None), 24)  # type: ignore[arg-type]
    )
    try:
        for _ in range(200):
            if calls:
                break
            await asyncio.sleep(0.01)
        assert len(calls) == 1
        await asyncio.sleep(0.05)
        # 间隔为 24 小时，不会紧接着重复请求。
        assert len(calls) == 1
        assert not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# --------------------------------------------------------------------------- #
# 书籍 / 任务
# --------------------------------------------------------------------------- #


def test_books_crud_validation_and_min_words(api_settings: Settings, client: TestClient) -> None:
    login(client, api_settings, change=True)

    assert client.get("/api/books").json() == []

    # 缺字段与非法长度：统一 422 信封。
    invalid = client.post("/api/books", headers=H, json={"title": "短", "synopsis": "太短"})
    assert invalid.status_code == 422
    invalid_error = error_of(invalid)
    assert invalid_error["code"] == "VALIDATION_ERROR"
    assert isinstance(invalid_error["extra"], dict)

    # 不再设置 5–200 章、至少 1000 字等业务上限；0 章和非正目标字数仍无意义。
    for invalid_counts in (
        {"total_chapters": 0},
        {"target_words_per_chapter": 0},
        {"min_words_per_chapter": -1},
        {"min_words_per_chapter": 3000, "target_words_per_chapter": 2000},
    ):
        invalid_numbers = client.post(
            "/api/books", headers=H, json=book_payload(**invalid_counts)
        )
        assert invalid_numbers.status_code == 422
        assert error_of(invalid_numbers)["code"] == "VALIDATION_ERROR"

    created_response = client.post("/api/books", headers=H, json=book_payload())
    assert created_response.status_code == 201, created_response.text
    created = created_response.json()
    book_id = created["id"]
    assert created["title"] == "旧书会说话"
    assert created["audience"] == "male"
    assert created["total_chapters"] == 30
    assert created["target_words_per_chapter"] == 2000
    assert created["min_words_per_chapter"] == 1600  # 0 → 目标字数的 80%
    assert created["auto_publish"] is True
    assert created["pause_after_planning"] is False
    assert created["sign_pattern"] == "1"
    assert created["status"] == "draft"
    assert created["plan_approved"] is False
    assert created["created_at"].endswith("Z") and created["updated_at"].endswith("Z")
    assert created["completed_at"] is None and created["fanqie_book_id"] is None
    assert created["platform_labels"] == []
    assert created["chapters"] == []
    assert created["latest_job"] is None
    assert "progress" not in created  # 进度只在列表项中返回
    assert created["plan"] == {
        "outline": None,
        "writing_plan": None,
        "calendar": None,
        "outline_md": "",
        "characters_md": "",
        "style_md": "",
    }
    assert created["extra_notes"] == ""

    # 用户的长篇参数可直接创建：600 章、每章目标 4000、最低 3600、低至 500 的最低保底。
    long_book = client.post(
        "/api/books",
        headers=H,
        json=book_payload(
            title="长篇无上限",
            total_chapters=600,
            target_words_per_chapter=4000,
            min_words_per_chapter=3600,
        ),
    )
    assert long_book.status_code == 201, long_book.text
    assert long_book.json()["total_chapters"] == 600
    assert long_book.json()["target_words_per_chapter"] == 4000
    assert long_book.json()["min_words_per_chapter"] == 3600
    assert client.delete(f"/api/books/{long_book.json()['id']}", headers=H).status_code == 200

    listing = client.get("/api/books").json()
    assert [item["id"] for item in listing] == [book_id]
    assert listing[0]["latest_job"] is None
    assert listing[0]["progress"] == {
        "completed_chapters": 0,
        "published_chapters": 0,
        "total_chapters": 30,
    }
    assert "chapters" not in listing[0]

    # 部分更新。
    patched_response = client.patch(
        f"/api/books/{book_id}",
        headers=H,
        json={
            "title": "旧书会说话啦",
            "total_chapters": 8,
            "target_words_per_chapter": 3000,
            "auto_publish": False,
            "pause_after_planning": True,
            "sign_pattern": "0",
            "platform_category_id": "123",
            "platform_category_name": "都市",
            "platform_labels": [{"id": 7, "name": "脑洞"}, {"id": "8", "name": "系统"}],
            "platform_protagonist_1": "林川",
            "platform_protagonist_2": "苏晓",
        },
    )
    assert patched_response.status_code == 200, patched_response.text
    patched = patched_response.json()
    assert patched["title"] == "旧书会说话啦"
    assert patched["total_chapters"] == 8
    assert patched["target_words_per_chapter"] == 3000
    assert patched["min_words_per_chapter"] == 2400  # 未显式设置时随目标字数联动
    assert patched["auto_publish"] is False
    assert patched["pause_after_planning"] is True
    assert patched["sign_pattern"] == "0"
    assert patched["platform_category_id"] == "123"
    assert patched["platform_category_name"] == "都市"
    assert patched["platform_labels"] == [{"id": "7", "name": "脑洞"}, {"id": "8", "name": "系统"}]
    assert patched["platform_protagonist_1"] == "林川"
    assert patched["platform_protagonist_2"] == "苏晓"
    assert patched["synopsis"] == created["synopsis"]
    assert patched["status"] == "draft"

    # 显式最低字数不再要求至少 1000；只需不为负且不高于目标字数。
    explicit_min = client.patch(
        f"/api/books/{book_id}", headers=H, json={"min_words_per_chapter": 2000}
    )
    assert explicit_min.status_code == 200
    assert explicit_min.json()["min_words_per_chapter"] == 2000

    lower_min = client.patch(
        f"/api/books/{book_id}", headers=H, json={"min_words_per_chapter": 500}
    )
    assert lower_min.status_code == 200
    assert lower_min.json()["min_words_per_chapter"] == 500

    higher_min = client.patch(
        f"/api/books/{book_id}", headers=H, json={"min_words_per_chapter": 2800}
    )
    assert higher_min.status_code == 200 and higher_min.json()["min_words_per_chapter"] == 2800

    target_below_min = client.patch(
        f"/api/books/{book_id}", headers=H, json={"target_words_per_chapter": 2500}
    )
    assert target_below_min.status_code == 400
    assert error_of(target_below_min)["code"] == "INVALID_WORD_COUNT"
    assert client.get(f"/api/books/{book_id}").json()["target_words_per_chapter"] == 3000

    reset_min = client.patch(
        f"/api/books/{book_id}",
        headers=H,
        json={"min_words_per_chapter": 0, "target_words_per_chapter": 2200},
    )
    assert reset_min.status_code == 200
    assert reset_min.json()["min_words_per_chapter"] == 1760

    # 超过旧上限的每章目标/最低字数同样允许保存。
    above_old_limits = client.patch(
        f"/api/books/{book_id}",
        headers=H,
        json={"target_words_per_chapter": 12000, "min_words_per_chapter": 11000},
    )
    assert above_old_limits.status_code == 200
    assert above_old_limits.json()["target_words_per_chapter"] == 12000
    assert above_old_limits.json()["min_words_per_chapter"] == 11000

    below_old_limits = client.patch(
        f"/api/books/{book_id}",
        headers=H,
        json={"target_words_per_chapter": 200, "min_words_per_chapter": 100},
    )
    assert below_old_limits.status_code == 200
    assert below_old_limits.json()["target_words_per_chapter"] == 200
    assert below_old_limits.json()["min_words_per_chapter"] == 100

    # 600 章的全量发布清单不被旧的 500 项/100000 序号上限拦截。
    from app.schemas import PublishBookRequest

    publish_all = PublishBookRequest(chapter_numbers=list(range(1, 601)))
    assert publish_all.chapter_numbers is not None and len(publish_all.chapter_numbers) == 600

    bad_patch = client.patch(f"/api/books/{book_id}", headers=H, json={"title": "x"})
    assert bad_patch.status_code == 422
    assert error_of(bad_patch)["code"] == "VALIDATION_ERROR"

    # 不存在的书籍与非法路径参数。
    missing = client.get("/api/books/999999")
    assert missing.status_code == 404
    assert error_of(missing)["code"] == "BOOK_NOT_FOUND"
    assert client.patch("/api/books/999999", headers=H, json={"title": "新书名"}).status_code == 404
    assert client.delete("/api/books/999999", headers=H).status_code == 404
    not_number = client.get("/api/books/not-a-number")
    assert not_number.status_code == 422
    assert error_of(not_number)["code"] == "VALIDATION_ERROR"
    assert client.get("/api/books/999999/chapters/1").status_code == 404
    assert client.get(f"/api/books/{book_id}/chapters/1").status_code == 404

    # 删除书籍同时清理工作区目录。
    workspace_dir = api_settings.workspaces_root / f"book-{book_id}"
    workspace_dir.mkdir(parents=True, exist_ok=True)
    (workspace_dir / "示例.txt").write_text("x", encoding="utf-8")
    deleted = client.delete(f"/api/books/{book_id}", headers=H)
    assert deleted.status_code == 200 and deleted.json() == {"ok": True}
    assert client.get(f"/api/books/{book_id}").status_code == 404
    assert client.get("/api/books").json() == []
    assert not workspace_dir.exists()


def _create_mock_model(client: TestClient, name: str = "模拟创作模型") -> int:
    response = client.post(
        "/api/models",
        headers=H,
        json={"name": name, "provider": "mock", "model_name": "mock-writer"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_jobs_require_configured_routes_and_respect_active_guards(
    api_settings: Settings, client: TestClient
) -> None:
    login(client, api_settings, change=True)
    book = client.post(
        "/api/books", headers=H, json=book_payload(title="任务守卫测试", total_chapters=5)
    ).json()
    book_id = book["id"]

    # 未配置任何模型路由：拒绝创建任务并给出明确原因，不产生任务或改书状态。
    missing = client.post(f"/api/books/{book_id}/jobs", headers=H)
    assert missing.status_code == 400
    error = error_of(missing)
    assert error["code"] == "MODEL_NOT_CONFIGURED"
    assert "规划" in error["message"] and "正文" in error["message"]
    assert client.get("/api/jobs").json() == []
    assert client.get(f"/api/books/{book_id}").json()["status"] == "draft"

    mock_id = _create_mock_model(client)
    only_planner = client.put(
        "/api/routes", headers=H, json={"routes": {"planner": [mock_id]}}
    )
    assert only_planner.status_code == 200
    still_missing = client.post(f"/api/books/{book_id}/jobs", headers=H)
    assert still_missing.status_code == 400
    assert error_of(still_missing)["code"] == "MODEL_NOT_CONFIGURED"
    assert "正文" in error_of(still_missing)["message"]
    assert client.get("/api/jobs").json() == []

    both = client.put(
        "/api/routes", headers=H, json={"routes": {"planner": [mock_id], "writer": [mock_id]}}
    )
    assert both.status_code == 200

    created_response = client.post(f"/api/books/{book_id}/jobs", headers=H)
    assert created_response.status_code == 201, created_response.text
    job = created_response.json()
    job_id = job["id"]
    assert job["book_id"] == book_id
    assert job["status"] == "queued"
    assert job["auto_publish"] is True
    assert job["plan_approved"] is False
    assert job["pause_requested"] is False and job["cancel_requested"] is False
    assert job["error_code"] is None and job["error_message"] is None
    assert job["finished_at"] is None
    assert job["created_at"].endswith("Z")

    detail = client.get(f"/api/books/{book_id}").json()
    assert detail["status"] == "queued"
    assert detail["latest_job"]["id"] == job_id
    assert detail["latest_job"]["status"] == "queued"

    # 活动任务期间禁止重复创建、编辑和删除书籍。
    duplicate = client.post(f"/api/books/{book_id}/jobs", headers=H)
    assert duplicate.status_code == 409 and error_of(duplicate)["code"] == "JOB_ACTIVE"
    edit_blocked = client.patch(f"/api/books/{book_id}", headers=H, json={"title": "禁止编辑"})
    assert edit_blocked.status_code == 409 and error_of(edit_blocked)["code"] == "JOB_ACTIVE"
    delete_blocked = client.delete(f"/api/books/{book_id}", headers=H)
    assert delete_blocked.status_code == 409 and error_of(delete_blocked)["code"] == "JOB_ACTIVE"

    # 列表与详情。
    all_jobs = client.get("/api/jobs").json()
    assert [item["id"] for item in all_jobs] == [job_id]
    assert all_jobs[0]["book_title"] == "任务守卫测试"
    assert [item["id"] for item in client.get("/api/jobs?scope=all").json()] == [job_id]
    assert [item["id"] for item in client.get("/api/jobs?scope=active").json()] == [job_id]
    assert client.get("/api/jobs?scope=bogus").status_code == 422
    job_detail = client.get(f"/api/jobs/{job_id}").json()
    assert job_detail["id"] == job_id and job_detail["book_title"] == "任务守卫测试"
    assert isinstance(job_detail["events"], list)
    assert client.get("/api/jobs/999999").status_code == 404

    # 排队中任务：暂停 → 已是暂停再暂停非法；批准规划非法；恢复后取消。
    paused = client.post(f"/api/jobs/{job_id}/pause", headers=H)
    assert paused.status_code == 200 and paused.json()["status"] == "paused"
    assert client.get(f"/api/books/{book_id}").json()["status"] == "paused"
    again = client.post(f"/api/jobs/{job_id}/pause", headers=H)
    assert again.status_code == 409 and error_of(again)["code"] == "INVALID_JOB_STATE"
    assert client.post(f"/api/jobs/{job_id}/approve-plan", headers=H).status_code == 409
    assert client.get("/api/jobs?scope=active").json()[0]["id"] == job_id

    resumed = client.post(f"/api/jobs/{job_id}/resume", headers=H)
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "queued" and resumed.json()["pause_requested"] is False
    assert client.get(f"/api/books/{book_id}").json()["status"] == "queued"
    assert client.post(f"/api/jobs/{job_id}/resume", headers=H).status_code == 409

    cancelled = client.post(f"/api/jobs/{job_id}/cancel", headers=H)
    assert cancelled.status_code == 200
    cancelled_job = cancelled.json()
    assert cancelled_job["status"] == "cancelled"
    assert cancelled_job["cancel_requested"] is True
    assert cancelled_job["finished_at"] and cancelled_job["finished_at"].endswith("Z")
    assert client.get(f"/api/books/{book_id}").json()["status"] == "cancelled"
    assert client.get("/api/jobs?scope=active").json() == []
    assert [item["id"] for item in client.get("/api/jobs?scope=all").json()] == [job_id]
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=H).status_code == 409
    assert client.post(f"/api/jobs/{job_id}/resume", headers=H).status_code == 409
    assert client.post("/api/jobs/999999/pause", headers=H).status_code == 404

    events = client.get(f"/api/jobs/{job_id}").json()["events"]
    assert events
    for event in events:
        assert set(event) == {"id", "chapter_number", "level", "step", "message", "created_at"}
        assert event["created_at"].endswith("Z")
    assert any("暂停" in event["message"] for event in events)
    assert any("取消" in event["message"] for event in events)

    # 任务结束后书籍恢复可编辑、可删除，也可以再次入队。
    editable = client.patch(
        f"/api/books/{book_id}",
        headers=H,
        json={"title": "任务守卫测试二", "auto_publish": False},
    )
    assert editable.status_code == 200
    assert editable.json()["status"] == "cancelled"  # 编辑不重置既有状态
    second_job = client.post(f"/api/books/{book_id}/jobs", headers=H)
    assert second_job.status_code == 201
    assert second_job.json()["auto_publish"] is False
    # 新任务自动发布开关取书籍当前设置。
    assert client.delete(f"/api/books/{book_id}", headers=H).status_code == 409
    client.post(f"/api/jobs/{second_job.json()['id']}/cancel", headers=H)
    assert client.delete(f"/api/books/{book_id}", headers=H).status_code == 200
    assert client.get(f"/api/books/{book_id}").status_code == 404


def test_approve_plan_only_from_waiting_approval(api_settings: Settings, client: TestClient) -> None:
    login(client, api_settings, change=True)
    book = client.post(
        "/api/books", headers=H, json=book_payload(title="规划审批测试", total_chapters=5)
    ).json()
    book_id = book["id"]
    mock_id = _create_mock_model(client)
    assert client.put(
        "/api/routes", headers=H, json={"routes": {"planner": [mock_id], "writer": [mock_id]}}
    ).status_code == 200
    job_id = client.post(f"/api/books/{book_id}/jobs", headers=H).json()["id"]

    # 排队中的任务不能批准规划。
    assert client.post(f"/api/jobs/{job_id}/approve-plan", headers=H).status_code == 409

    # 模拟 worker 已进入等待确认状态。
    with client.app.state.session_factory() as db:
        row = db.get(Job, job_id)
        row.status = "waiting_approval"
        row.current_stage = "等待确认规划"
        book_row = db.get(Book, book_id)
        book_row.status = "waiting_approval"
        book_row.outline_json = {
            "chapters": [
                {"chapterNumber": number}
                for number in range(1, book_row.total_chapters + 1)
            ]
        }
        book_row.plan_input_hash = plan_input_digest(book_row)
        db.commit()

    approved = client.post(f"/api/jobs/{job_id}/approve-plan", headers=H)
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "queued"
    assert body["plan_approved"] is True
    detail = client.get(f"/api/books/{book_id}").json()
    assert detail["status"] == "queued"
    assert detail["plan_approved"] is True
    assert detail["latest_job"]["plan_approved"] is True
    assert client.post(f"/api/jobs/{job_id}/approve-plan", headers=H).status_code == 409
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=H).status_code == 200


def test_api_smoke_all_read_endpoints_after_login(api_settings: Settings, client: TestClient) -> None:
    login(client, api_settings, change=True)
    for path in (
        "/api/health",
        "/api/auth/status",
        "/api/books",
        "/api/jobs",
        "/api/jobs?scope=active",
        "/api/jobs?scope=all",
        "/api/models",
        "/api/routes",
        "/api/fanqie/status",
        "/api/rules",
        "/api/rules/content",
    ):
        response = client.get(path)
        assert response.status_code == 200, (path, response.status_code, response.text)
    assert client.get("/api/routes").json()["routes"] == {
        "planner": [],
        "writer": [],
        "repair": [],
        "summary": [],
        "calendar": [],
    }
    # /api 下的未知路径始终返回 JSON 错误信封，不落入 SPA。
    unknown_get = client.get("/api/definitely-not-here")
    assert unknown_get.status_code == 404
    assert unknown_get.headers["content-type"].startswith("application/json")
    assert error_of(unknown_get)["code"] == "NOT_FOUND"
    unknown_post = client.post("/api/definitely-not-here", headers=H, json={})
    assert unknown_post.status_code == 404
    assert error_of(unknown_post)["code"] == "NOT_FOUND"


# --------------------------------------------------------------------------- #
# 模型与路由
# --------------------------------------------------------------------------- #


def test_model_secret_storage_updates_and_routes(
    api_settings: Settings, client: TestClient
) -> None:
    login(client, api_settings, change=True)

    assert client.get("/api/models").json() == []
    assert client.get("/api/routes").json() == {
        "roles": ["planner", "writer", "repair", "summary", "calendar"],
        "routes": {"planner": [], "writer": [], "repair": [], "summary": [], "calendar": []},
        "route_entries": {
            "planner": [],
            "writer": [],
            "repair": [],
            "summary": [],
            "calendar": [],
        },
    }

    mock_response = client.post(
        "/api/models",
        headers=H,
        json={"name": "模拟模型", "provider": "mock", "model_name": "", "base_url": "https://ignored.example"},
    )
    assert mock_response.status_code == 201, mock_response.text
    mock_model = mock_response.json()
    mock_id = mock_model["id"]
    assert mock_model["provider"] == "mock"
    assert mock_model["base_url"] == "mock://local"
    assert mock_model["model_name"] == "mock-writer"
    assert mock_model["has_key"] is False and mock_model["key_hint"] == ""
    assert mock_model["enabled"] is True and mock_model["roles"] == []
    assert "api_key" not in mock_model and "api_key_encrypted" not in mock_model

    missing_key = client.post(
        "/api/models",
        headers=H,
        json={"name": "缺密钥", "provider": "deepseek", "model_name": "deepseek-chat"},
    )
    assert missing_key.status_code == 422
    assert error_of(missing_key)["code"] == "VALIDATION_ERROR"

    custom_without_url = client.post(
        "/api/models",
        headers=H,
        json={
            "name": "自定义",
            "provider": "custom",
            "model_name": "my-model",
            "api_key": "sk-custom-secret-0001",
        },
    )
    assert custom_without_url.status_code == 400
    assert error_of(custom_without_url)["code"] == "INVALID_MODEL_CONFIG"

    secret = "sk-super-secret-value-123456"
    real_response = client.post(
        "/api/models",
        headers=H,
        json={
            "name": "DeepSeek 主力",
            "provider": "deepseek",
            "model_name": "deepseek-chat",
            "api_key": secret,
            "temperature": 0.5,
            "timeout_seconds": 90,
            "max_output_tokens": 2048,
            "context_window": 65536,
        },
    )
    assert real_response.status_code == 201, real_response.text
    assert secret not in real_response.text
    real = real_response.json()
    real_id = real["id"]
    assert real["provider"] == "deepseek"
    assert real["base_url"] == "https://api.deepseek.com/v1"
    assert real["has_key"] is True
    assert real["key_hint"] and real["key_hint"] != secret
    assert real["key_hint"].endswith("3456")
    assert real["temperature"] == 0.5 and real["timeout_seconds"] == 90
    assert real["context_window"] == 65536 and real["max_output_tokens"] == 2048
    assert "api_key" not in real and "api_key_encrypted" not in real
    assert real["roles"] == []

    # 数据库中只保存密文，且可用主密钥解密回原文。
    with client.app.state.session_factory() as db:
        row = db.get(LLMModel, real_id)
        assert row is not None
        assert row.api_key_encrypted and secret not in row.api_key_encrypted
        assert row.api_key_encrypted.startswith(MODEL_KEY_TOKEN_PREFIX)
        assert (
            BoundModelKeyBox(api_settings.master_key_path).decrypt(
                row.api_key_encrypted,
                model_id=real_id,
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
            )
            == secret
        )
    assert api_settings.master_key_path.is_file()

    # 列表与详情都不含明文密钥。
    listing = client.get("/api/models")
    assert secret not in listing.text
    assert [item["id"] for item in listing.json()] == [mock_id, real_id]

    # 留空 api_key 的更新保留旧密钥。
    hint_before = real["key_hint"]
    patched = client.patch(
        f"/api/models/{real_id}",
        headers=H,
        json={
            "name": "DeepSeek 备用",
            "model_name": "deepseek-reasoner",
            "temperature": 1.1,
            "api_key": "",
        },
    )
    assert patched.status_code == 200, patched.text
    patched_body = patched.json()
    assert patched_body["name"] == "DeepSeek 备用"
    assert patched_body["model_name"] == "deepseek-reasoner"
    assert patched_body["temperature"] == 1.1
    assert patched_body["has_key"] is True
    assert patched_body["key_hint"] == hint_before

    # 提供新密钥后轮换。
    rotated_secret = "sk-rotated-key-value-987654"
    rotated = client.patch(
        f"/api/models/{real_id}", headers=H, json={"api_key": rotated_secret}
    )
    assert rotated.status_code == 200
    assert rotated_secret not in rotated.text
    assert rotated.json()["key_hint"] != hint_before
    assert rotated.json()["key_hint"].endswith("7654")
    with client.app.state.session_factory() as db:
        row = db.get(LLMModel, real_id)
        assert (
            BoundModelKeyBox(api_settings.master_key_path).decrypt(
                row.api_key_encrypted,
                model_id=real_id,
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
            )
            == rotated_secret
        )

    # 切换真实供应商必须显式提供新密钥，且失败时原记录不被修改。
    switch_without_key = client.patch(
        f"/api/models/{real_id}",
        headers=H,
        json={"provider": "openai", "model_name": "gpt-4o-mini", "base_url": "https://api.openai.com/v1"},
    )
    assert switch_without_key.status_code == 400
    assert error_of(switch_without_key)["code"] == "MODEL_KEY_REQUIRED"
    with client.app.state.session_factory() as db:
        row = db.get(LLMModel, real_id)
        assert row.provider == "deepseek" and row.model_name == "deepseek-reasoner"

    switched = client.patch(
        f"/api/models/{real_id}",
        headers=H,
        json={"provider": "openai", "model_name": "gpt-4o-mini", "api_key": "sk-openai-key-abcdef"},
    )
    assert switched.status_code == 200, switched.text
    switched_body = switched.json()
    assert switched_body["provider"] == "openai"
    assert switched_body["base_url"] == "https://api.openai.com/v1"
    assert switched_body["model_name"] == "gpt-4o-mini"
    assert switched_body["key_hint"].endswith("cdef")
    assert "sk-openai-key-abcdef" not in switched.text

    # 角色路由：只允许启用中的模型；未知角色或不存在模型返回 400。
    disabled = client.patch(f"/api/models/{real_id}", headers=H, json={"enabled": False})
    assert disabled.status_code == 200 and disabled.json()["enabled"] is False
    disabled_route = client.put("/api/routes", headers=H, json={"routes": {"planner": [real_id]}})
    assert disabled_route.status_code == 400
    assert error_of(disabled_route)["code"] == "MODEL_DISABLED"

    unknown_role = client.put("/api/routes", headers=H, json={"routes": {"editor": [mock_id]}})
    assert unknown_role.status_code == 400
    assert error_of(unknown_role)["code"] == "INVALID_ROLE"

    unknown_model = client.put("/api/routes", headers=H, json={"routes": {"planner": [999999]}})
    assert unknown_model.status_code == 400
    assert error_of(unknown_model)["code"] == "MODEL_NOT_FOUND"

    enabled_again = client.patch(f"/api/models/{real_id}", headers=H, json={"enabled": True})
    assert enabled_again.status_code == 200 and enabled_again.json()["enabled"] is True

    saved = client.put(
        "/api/routes",
        headers=H,
        json={"routes": {"planner": [real_id, mock_id, real_id], "writer": [mock_id]}},
    )
    assert saved.status_code == 200, saved.text
    saved_routes = saved.json()["routes"]
    assert saved_routes["planner"] == [real_id, mock_id]  # 去重且保留优先级顺序
    assert saved_routes["writer"] == [mock_id]
    assert saved_routes["repair"] == [] and saved_routes["summary"] == [] and saved_routes["calendar"] == []

    models = {item["id"]: item for item in client.get("/api/models").json()}
    assert models[real_id]["roles"] == ["planner"]
    assert models[mock_id]["roles"] == ["planner", "writer"]

    # 部分更新：只替换传入的角色，其余保持不变。
    partial = client.put("/api/routes", headers=H, json={"routes": {"writer": []}})
    assert partial.status_code == 200
    assert partial.json()["routes"]["writer"] == []
    assert partial.json()["routes"]["planner"] == [real_id, mock_id]

    # 调整优先级顺序后按顺序解析。
    reordered = client.put(
        "/api/routes", headers=H, json={"routes": {"planner": [mock_id, real_id]}}
    )
    assert reordered.status_code == 200
    assert reordered.json()["routes"]["planner"] == [mock_id, real_id]
    with client.app.state.session_factory() as db:
        resolved = resolve_models_for_role(db, "planner")
        assert [model.id for model in resolved] == [mock_id, real_id]
        assert resolve_models_for_role(db, "writer") == []
        priorities = list(
            db.scalars(select(RoleRoute.priority).where(RoleRoute.role == "planner").order_by(RoleRoute.priority))
        )
        assert priorities == [1, 2]

    # 删除模型同时清理其路由。
    removed = client.delete(f"/api/models/{real_id}", headers=H)
    assert removed.status_code == 200 and removed.json() == {"ok": True}
    routes_after = client.get("/api/routes").json()["routes"]
    assert routes_after["planner"] == [mock_id]
    assert client.delete("/api/models/999999", headers=H).status_code == 404
    assert client.patch("/api/models/999999", headers=H, json={"name": "x"}).status_code == 404


def test_model_connectivity_test_endpoint(api_settings: Settings, client: TestClient) -> None:
    login(client, api_settings, change=True)
    mock_id = _create_mock_model(client, name="模拟测试模型")

    ok = client.post(f"/api/models/{mock_id}/test", headers=H, json={})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["ok"] is True
    assert body["text"] == "模拟模型连接成功。"
    assert isinstance(body["latency_ms"], int) and body["latency_ms"] >= 0
    assert body["model_name"] == "mock-writer"

    # 带自定义提示词同样走模拟模型，不产生外部请求。
    with_prompt = client.post(
        f"/api/models/{mock_id}/test", headers=H, json={"prompt": "请回复你好"}
    )
    assert with_prompt.status_code == 200
    assert with_prompt.json()["ok"] is True

    missing = client.post("/api/models/999999/test", headers=H, json={})
    assert missing.status_code == 404

    # 真实模型：用替身替换底层调用，验证失败/空响应/成功三种映射，不访问网络。
    real = client.post(
        "/api/models",
        headers=H,
        json={
            "name": "OpenAI 测试",
            "provider": "openai",
            "model_name": "gpt-4o-mini",
            "api_key": "sk-test-only-0001",
        },
    ).json()
    real_id = real["id"]
    llm: LLMService = client.app.state.llm_service
    original = llm.complete_with_model
    captured: list[dict[str, Any]] = []

    async def fake_complete(model, messages, **kwargs):
        captured.append({"model_id": model.id, "messages": messages, **kwargs})
        mode = fake_complete.mode  # type: ignore[attr-defined]
        if mode == "error":
            raise ServiceError("LLM_NETWORK_ERROR", "无法连接模型服务，请检查网络或 Base URL。")
        if mode == "empty":
            return LLMResult(text="   ", model_id=model.id, model_name=model.model_name, provider=model.provider)
        return LLMResult(text="模型连接正常", model_id=model.id, model_name=model.model_name, provider=model.provider)

    fake_complete.mode = "error"  # type: ignore[attr-defined]
    llm.complete_with_model = fake_complete  # type: ignore[method-assign]
    try:
        failed = client.post(f"/api/models/{real_id}/test", headers=H, json={})
        assert failed.status_code == 502
        error = error_of(failed)
        assert error["code"] == "MODEL_TEST_FAILED"
        assert "模型测试失败" in error["message"] and "无法连接模型服务" in error["message"]

        fake_complete.mode = "empty"  # type: ignore[attr-defined]
        empty = client.post(f"/api/models/{real_id}/test", headers=H, json={})
        assert empty.status_code == 502
        assert error_of(empty)["code"] == "MODEL_TEST_FAILED"
        assert "空内容" in error_of(empty)["message"]

        fake_complete.mode = "ok"  # type: ignore[attr-defined]
        good = client.post(f"/api/models/{real_id}/test", headers=H, json={})
        assert good.status_code == 200
        assert good.json()["ok"] is True and good.json()["text"] == "模型连接正常"
        assert good.json()["model_name"] == "gpt-4o-mini"
    finally:
        llm.complete_with_model = original  # type: ignore[method-assign]

    assert captured and all(call["model_id"] == real_id for call in captured)
    assert captured[0]["json_mode"] is False
    assert any("连接成功" in str(message.get("content", "")) for message in captured[0]["messages"])


# --------------------------------------------------------------------------- #
# 番茄账号
# --------------------------------------------------------------------------- #


class StubFanqie:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.probe_error: Exception | None = None
        self.list_error: Exception | None = None
        self.csrf_token = "auto-csrf-token-456"
        self.csrf_error: Exception | None = None

    async def fetch_csrf_token(self) -> str:
        self.calls.append(("csrf", None))
        if self.csrf_error is not None:
            raise self.csrf_error
        return self.csrf_token

    async def probe(self) -> dict[str, Any]:
        self.calls.append(("probe", None))
        if self.probe_error is not None:
            raise self.probe_error
        return {"ok": True, "book_count": 3}

    async def list_categories(self, gender: str) -> list[dict[str, Any]]:
        self.calls.append(("categories", gender))
        if self.list_error is not None:
            raise self.list_error
        return [{"id": 101, "name": f"分类-{gender}"}, {"id": 102, "name": "都市"}]

    async def list_labels(self, gender: str) -> list[dict[str, Any]]:
        self.calls.append(("labels", gender))
        if self.list_error is not None:
            raise self.list_error
        return [{"id": 7, "name": "脑洞", "group_id": "g1", "group_name": "脑洞", "max_count": "3", "required": False}]

    async def list_books(self, *, fallback: bool = False) -> list[dict[str, Any]]:
        self.calls.append(("books", fallback))
        if self.list_error is not None:
            raise self.list_error
        return [{"id": 9001, "name": "测试作品"}]


@pytest.fixture()
def stub_state() -> dict[str, StubFanqie]:
    return {"stub": StubFanqie()}


@pytest.fixture()
def fanqie_client(api_settings: Settings, stub_state):
    app = create_app(api_settings, fanqie_factory=lambda rules, creds: stub_state["stub"])
    with TestClient(app) as test_client:
        yield test_client


def test_fanqie_account_status_credentials_probe_and_queries(
    api_settings: Settings, fanqie_client: TestClient, stub_state
) -> None:
    client = fanqie_client
    stub = stub_state["stub"]
    login(client, api_settings, change=True)

    status = client.get("/api/fanqie/status").json()
    assert status == {
        "configured": False,
        "updated_at": None,
        "last_checked_at": None,
        "last_check_status": "never",
        "last_check_message": "尚未配置番茄账号。",
    }

    for path in ("/api/fanqie/categories", "/api/fanqie/labels", "/api/fanqie/books"):
        response = client.get(path)
        assert response.status_code == 409, path
        assert error_of(response)["code"] == "FANQIE_NOT_CONFIGURED"
    invalid_gender = client.get("/api/fanqie/categories?gender=other")
    assert invalid_gender.status_code == 400
    assert error_of(invalid_gender)["code"] == "FANQIE_GENDER_INVALID"

    unconfigured_probe = client.post("/api/fanqie/probe", headers=H)
    assert unconfigured_probe.status_code == 200
    assert unconfigured_probe.json()["configured"] is False
    assert unconfigured_probe.json()["last_check_status"] == "never"
    assert stub.calls == []

    # 非法格式被服务层拒绝，状态不变。
    bad_cookie = client.post(
        "/api/fanqie/credentials", headers=H, json={"cookie": "no-equals-sign-here", "csrf_token": "csrf-token-123"}
    )
    assert bad_cookie.status_code == 400
    assert error_of(bad_cookie)["code"] == "FANQIE_CREDENTIAL_INVALID"
    # 中文/NBSP 等非请求头字符必须在输入校验阶段变成 400，不能拖到构造 HTTP 请求时 500。
    bad_ascii_cookie = client.post(
        "/api/fanqie/credentials",
        headers=H,
        json={"cookie": "sessionid=abc123; note=中\u00a0文", "csrf_token": "csrf-token-123"},
    )
    assert bad_ascii_cookie.status_code == 400
    assert error_of(bad_ascii_cookie)["code"] == "FANQIE_CREDENTIAL_INVALID"
    bad_csrf = client.post(
        "/api/fanqie/credentials", headers=H, json={"cookie": "sessionid=abc123; uid=42", "csrf_token": "bad token with spaces"}
    )
    assert bad_csrf.status_code == 400
    assert error_of(bad_csrf)["code"] == "FANQIE_CREDENTIAL_INVALID"
    assert client.get("/api/fanqie/status").json()["configured"] is False

    cookie = "sessionid=abc123; uid=42"
    saved = client.post("/api/fanqie/credentials", headers=H, json={"cookie": cookie})
    assert saved.status_code == 200, saved.text
    saved_status = saved.json()
    assert saved_status["configured"] is True
    assert saved_status["last_check_status"] == "ok"
    assert saved_status["last_check_message"] == "连接成功，已读取到 3 本作品。"
    assert saved_status["updated_at"].endswith("Z")
    assert saved_status["last_checked_at"].endswith("Z")
    assert "sessionid=abc123" not in saved.text and stub.csrf_token not in saved.text
    # 新建 Cookie 登录会先向 /api/author 申请写令牌，再探测登录状态，全部成功才保存。
    assert stub.calls == [("csrf", None), ("probe", None)]

    # 凭据以密文保存，设置表中不出现明文。
    with client.app.state.session_factory() as db:
        rows = list(db.scalars(select(AppSetting)))
        values = "\n".join(row.value for row in rows)
        assert "sessionid=abc123" not in values and stub.csrf_token not in values
        assert any("gAAAA" in row.value for row in rows)
        assert isinstance(client.app.state.fanqie_account, FanqieAccountService)
        stored = client.app.state.fanqie_account.load(db)
        assert stored is not None
        assert stored.cookie == cookie and stored.csrf_token == stub.csrf_token

    # 再探测一次：ok + “连接成功，已读取到 N 本作品。”并顺带读取分类/标签。
    stub.calls.clear()
    probe = client.post("/api/fanqie/probe", headers=H)
    assert probe.status_code == 200, probe.text
    probe_status = probe.json()
    assert probe_status["configured"] is True
    assert probe_status["last_check_status"] == "ok"
    assert probe_status["last_check_message"] == "连接成功，已读取到 3 本作品。"
    assert probe_status["last_checked_at"].endswith("Z")
    assert stub.calls == [
        ("probe", None),
        ("categories", "1"),
        ("labels", "1"),
        ("categories", "0"),
        ("labels", "0"),
    ]

    categories = client.get("/api/fanqie/categories")
    assert categories.status_code == 200
    assert categories.json() == [
        {"id": "101", "name": "分类-1"},
        {"id": "102", "name": "都市"},
    ]
    assert stub.calls[-1] == ("categories", "1")

    female_categories = client.get("/api/fanqie/categories?gender=female")
    assert female_categories.status_code == 200
    assert female_categories.json()[0] == {"id": "101", "name": "分类-0"}
    assert stub.calls[-1] == ("categories", "0")

    labels = client.get("/api/fanqie/labels?gender=male")
    assert labels.status_code == 200
    assert labels.json() == [
        {"id": "7", "name": "脑洞", "group_id": "g1", "group_name": "脑洞", "max_count": 3, "required": False}
    ]
    assert stub.calls[-1] == ("labels", "1")

    books = client.get("/api/fanqie/books")
    assert books.status_code == 200
    assert books.json() == [{"id": "9001", "name": "测试作品"}]
    assert stub.calls[-1] == ("books", False)

    fallback_books = client.get("/api/fanqie/books?fallback=true")
    assert fallback_books.status_code == 200
    assert stub.calls[-1] == ("books", True)

    # 探测失败不返回 500，而是把状态写入账号状态。
    stub.probe_error = ServiceError("FANQIE_AUTH", "登录状态已失效，请重新获取 Cookie。", needs_attention=True)
    stub.calls.clear()
    auth_failed = client.post("/api/fanqie/probe", headers=H)
    assert auth_failed.status_code == 200
    assert auth_failed.json()["last_check_status"] == "auth_error"
    assert auth_failed.json()["last_check_message"] == "登录状态已失效，请重新获取 Cookie。"
    assert stub.calls == [("probe", None)]
    assert client.get("/api/fanqie/status").json()["last_check_status"] == "auth_error"

    stub.probe_error = ServiceError("FANQIE_RATE_LIMITED", "请求过于频繁，请稍后再试。")
    limited = client.post("/api/fanqie/probe", headers=H)
    assert limited.status_code == 200 and limited.json()["last_check_status"] == "rate_limited"

    stub.probe_error = ServiceError("FANQIE_NETWORK_ERROR", "无法连接番茄，请检查网络。")
    network_failed = client.post("/api/fanqie/probe", headers=H)
    assert network_failed.status_code == 200
    assert network_failed.json()["last_check_status"] == "error"
    assert network_failed.json()["last_check_message"] == "无法连接番茄，请检查网络。"

    stub.probe_error = RuntimeError("unexpected probe failure")
    unexpected = client.post("/api/fanqie/probe", headers=H)
    assert unexpected.status_code == 200
    assert unexpected.json()["last_check_status"] == "error"
    assert "未预期错误" in unexpected.json()["last_check_message"]
    stub.probe_error = None

    # 平台调用失败映射为对应 HTTP 状态与错误码。
    stub.list_error = ServiceError("FANQIE_AUTH", "登录状态已失效，请重新获取 Cookie。", needs_attention=True)
    auth_error = client.get("/api/fanqie/books")
    assert auth_error.status_code == 401 and error_of(auth_error)["code"] == "FANQIE_AUTH"
    stub.list_error = ServiceError("FANQIE_RATE_LIMITED", "请求过于频繁，请稍后再试。")
    rate_error = client.get("/api/fanqie/categories")
    assert rate_error.status_code == 429 and error_of(rate_error)["code"] == "FANQIE_RATE_LIMITED"
    stub.list_error = ServiceError("FANQIE_NETWORK_ERROR", "无法连接番茄，请检查网络。")
    net_error = client.get("/api/fanqie/books")
    assert net_error.status_code == 502 and error_of(net_error)["code"] == "FANQIE_NETWORK_ERROR"
    stub.list_error = None

    # 清除凭据后回到未配置状态。
    cleared = client.delete("/api/fanqie/credentials", headers=H)
    assert cleared.status_code == 200
    cleared_status = cleared.json()
    assert cleared_status["configured"] is False
    assert cleared_status["last_check_status"] == "never"
    assert cleared_status["last_checked_at"] is None
    with client.app.state.session_factory() as db:
        assert client.app.state.fanqie_account.load(db) is None
    assert client.get("/api/fanqie/categories").status_code == 409

    # 凭据接口同样要求来源校验头。
    no_csrf = client.post(
        "/api/fanqie/credentials", json={"cookie": "sessionid=abc123", "csrf_token": "csrf-token-123"}
    )
    assert no_csrf.status_code == 403
    assert error_of(no_csrf)["code"] == "CSRF_REJECTED"


def test_fanqie_cookie_login_failure_keeps_previous_credentials(
    api_settings: Settings, fanqie_client: TestClient, stub_state
) -> None:
    client = fanqie_client
    stub = stub_state["stub"]
    login(client, api_settings, change=True)

    initial = client.post(
        "/api/fanqie/credentials",
        headers=H,
        json={"cookie": "sessionid=old-session; uid=42", "csrf_token": "old-csrf-token"},
    )
    assert initial.status_code == 200, initial.text
    baseline = client.get("/api/fanqie/status").json()
    with client.app.state.session_factory() as db:
        before = client.app.state.fanqie_account.load(db)
        assert before is not None
        old_cookie, old_csrf = before.cookie, before.csrf_token

    # Cookie 已拿到写令牌但登录验证失败：不保存新的 Cookie，也不破坏旧凭据。
    stub.calls.clear()
    stub.probe_error = ServiceError(
        "FANQIE_AUTH", "登录信息已失效，请重新登录番茄作家后台。", needs_attention=True
    )
    rejected = client.post(
        "/api/fanqie/credentials", headers=H, json={"cookie": "sessionid=new-session; uid=43"}
    )
    assert rejected.status_code == 401
    assert error_of(rejected)["code"] == "FANQIE_AUTH"
    assert "new-session" not in rejected.text
    assert stub.calls == [("csrf", None), ("probe", None)]
    assert client.get("/api/fanqie/status").json() == baseline

    # 申请写令牌失败：不保存任何候选凭据。
    stub.probe_error = None
    stub.csrf_error = ServiceError("FANQIE_CSRF_FAILED", "未能从番茄自动取得写令牌。", retryable=True)
    stub.calls.clear()
    csrf_failed = client.post(
        "/api/fanqie/credentials", headers=H, json={"cookie": "sessionid=new-session; uid=43"}
    )
    assert csrf_failed.status_code == 502
    assert error_of(csrf_failed)["code"] == "FANQIE_CSRF_FAILED"
    assert stub.calls == [("csrf", None)]
    assert client.get("/api/fanqie/status").json() == baseline

    stub.csrf_error = ServiceError("FANQIE_RATE_LIMITED", "请求过于频繁，请稍后重试。", retryable=True)
    stub.calls.clear()
    limited = client.post(
        "/api/fanqie/credentials", headers=H, json={"cookie": "sessionid=new-session; uid=43"}
    )
    assert limited.status_code == 429
    assert error_of(limited)["code"] == "FANQIE_RATE_LIMITED"
    assert stub.calls == [("csrf", None)]

    stub.csrf_error = ServiceError(
        "FANQIE_AUTH", "番茄登录状态可能已失效：申请写令牌时被拒绝。", needs_attention=True
    )
    stub.calls.clear()
    csrf_denied = client.post(
        "/api/fanqie/credentials", headers=H, json={"cookie": "sessionid=new-session; uid=43"}
    )
    assert csrf_denied.status_code == 401
    assert error_of(csrf_denied)["code"] == "FANQIE_AUTH"
    assert stub.calls == [("csrf", None)]

    with client.app.state.session_factory() as db:
        after = client.app.state.fanqie_account.load(db)
        assert after is not None
        assert (after.cookie, after.csrf_token) == (old_cookie, old_csrf)
        values = "\n".join(row.value for row in db.scalars(select(AppSetting)))
        assert "new-session" not in values
    assert client.get("/api/fanqie/status").json() == baseline


def test_fanqie_cookie_login_accepts_manual_csrf_fallback(
    api_settings: Settings, fanqie_client: TestClient, stub_state
) -> None:
    client = fanqie_client
    stub = stub_state["stub"]
    login(client, api_settings, change=True)

    cookie = "sessionid=manual-session; uid=7"
    csrf = "manual-csrf-token-789"
    stub.calls.clear()
    saved = client.post(
        "/api/fanqie/credentials",
        headers=H,
        json={"cookie": f"  {cookie}  ", "csrf_token": f"  {csrf}  "},
    )
    assert saved.status_code == 200, saved.text
    # 手动提供写令牌时只校验格式、不再向番茄申请，但仍必须先验证 Cookie。
    # 保存接口不执行建书/发布来验证写权限，因此这里不把写令牌标记为已验证。
    assert stub.calls == [("probe", None)]
    assert saved.json()["last_check_status"] == "ok"
    assert cookie not in saved.text and csrf not in saved.text

    with client.app.state.session_factory() as db:
        stored = client.app.state.fanqie_account.load(db)
        assert stored is not None
    assert (stored.cookie, stored.csrf_token) == (cookie, csrf)


def test_fanqie_cookie_login_is_atomic_when_probe_record_fails(
    api_settings: Settings, fanqie_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = fanqie_client
    login(client, api_settings, change=True)
    initial = client.post(
        "/api/fanqie/credentials",
        headers=H,
        json={"cookie": "sessionid=old-session; uid=42", "csrf_token": "old-csrf-token"},
    )
    assert initial.status_code == 200, initial.text
    baseline = client.get("/api/fanqie/status").json()
    account = client.app.state.fanqie_account

    def fail_record(*args, **kwargs) -> None:
        raise RuntimeError("simulated probe-record failure")

    original = account.record_probe
    monkeypatch.setattr(account, "record_probe", fail_record)
    with pytest.raises(RuntimeError, match="simulated probe-record failure"):
        client.post(
            "/api/fanqie/credentials", headers=H, json={"cookie": "sessionid=new-session; uid=43"}
        )
    monkeypatch.setattr(account, "record_probe", original)

    # save(commit=False) 的修改必须随请求会话的回滚一起消失，旧凭据和旧状态原样保留。
    with client.app.state.session_factory() as db:
        stored = account.load(db)
        assert stored is not None and stored.cookie == "sessionid=old-session; uid=42"
    assert client.get("/api/fanqie/status").json() == baseline


def test_fanqie_retired_qr_login_routes_are_gone(
    api_settings: Settings, fanqie_client: TestClient
) -> None:
    login(fanqie_client, api_settings, change=True)
    assert fanqie_client.post("/api/fanqie/login/start", headers=H).status_code == 404
    assert fanqie_client.delete("/api/fanqie/login", headers=H).status_code == 404


def test_fanqie_startup_discards_legacy_qr_pending(
    api_settings: Settings, stub_state
) -> None:
    factory = lambda rules, creds: stub_state["stub"]  # noqa: E731
    app = create_app(api_settings, fanqie_factory=factory)
    with app.state.session_factory() as db:
        db.add(AppSetting(key="fanqie_login_pending_encrypted", value="gAAAA-legacy-pending"))
        db.commit()
    app.state.engine.dispose()

    restarted = create_app(api_settings, fanqie_factory=factory)
    with restarted.state.session_factory() as db:
        assert db.get(AppSetting, "fanqie_login_pending_encrypted") is None
    restarted.state.engine.dispose()
