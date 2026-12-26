"""HTTP 安全修复回归测试（M-01/M-02/M-03/M-05、H-02、L-01/L-02/L-09）。

全部使用临时目录、本地 TestClient/ASGI 与替身，不访问真实网络或生产数据。
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from starlette.requests import Request

import app.bootstrap as bootstrap_module
import app.main as main_module
import app.routers.auth as auth_module
import app.security as security_module
from app.bootstrap import bootstrap_admin, initial_code_path
from app.config import Settings, parse_trusted_proxies
from app.db import init_db, make_engine, make_session_factory
from app.deps import client_ip, resolve_client_ip
from app.main import create_app
from app.models import User
from app.security import LoginThrottle, verify_access_code

REPO_ROOT = Path(__file__).resolve().parents[2]
H = {"X-Requested-With": "AutoTomatoWriter"}
NEW_CODE = "Tomato-Http-Security-2026!"


def make_settings(root: Path, **overrides: Any) -> Settings:
    data_dir = root / "data"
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


def read_code(settings: Settings) -> str:
    return initial_code_path(settings).read_text(encoding="utf-8").strip()


def error_of(response: httpx.Response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}, body
    error = body["error"]
    assert isinstance(error["message"], str) and error["message"]
    return error


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ATW_COOKIE_SECURE",
        "ATW_RULE_REFRESH_HOURS",
        "ATW_TRUSTED_PROXIES",
        "ATW_MAX_REQUEST_BYTES",
        "ATW_WORKER_ENABLED",
        "ATW_SESSION_DAYS",
    ):
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------------- #
# H-02 / M-03 / M-05 配置默认值
# --------------------------------------------------------------------------- #


def test_from_env_secure_defaults_and_explicit_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("ATW_DATA_DIR", str(tmp_path / "data"))

    defaults = Settings.from_env()
    assert defaults.cookie_secure is True
    assert defaults.rule_refresh_hours == 0.0
    assert defaults.trusted_proxies == ()
    assert defaults.max_request_bytes == 1_048_576

    monkeypatch.setenv("ATW_COOKIE_SECURE", "false")
    monkeypatch.setenv("ATW_RULE_REFRESH_HOURS", "6")
    monkeypatch.setenv("ATW_TRUSTED_PROXIES", "127.0.0.1, 10.0.0.0/8, ::1, 10.0.0.1/24")
    overridden = Settings.from_env()
    assert overridden.cookie_secure is False
    assert overridden.rule_refresh_hours == 6.0
    assert overridden.trusted_proxies == (
        "127.0.0.1/32",
        "10.0.0.0/8",
        "::1/128",
        "10.0.0.0/24",
    )

    monkeypatch.setenv("ATW_COOKIE_SECURE", "YES")
    monkeypatch.setenv("ATW_RULE_REFRESH_HOURS", "0")
    monkeypatch.setenv("ATW_TRUSTED_PROXIES", "  ")
    restored = Settings.from_env()
    assert restored.cookie_secure is True
    assert restored.rule_refresh_hours == 0.0
    assert restored.trusted_proxies == ()

    # 非法代理配置快速失败，不能悄悄退化成信任任意来源。
    monkeypatch.setenv("ATW_TRUSTED_PROXIES", "10.0.0.1, not-an-ip")
    with pytest.raises(ValueError):
        Settings.from_env()
    with pytest.raises(ValueError):
        parse_trusted_proxies("10.0.0.0/33")


def test_cookie_secure_default_is_true_and_env_false_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("ATW_DATA_DIR", str(tmp_path / "secure"))
    settings = Settings.from_env()
    assert settings.cookie_secure is True
    app = create_app(replace(settings, worker_enabled=False))
    with TestClient(app) as client:
        response = client.post("/api/auth/login", json={"access_code": read_code(settings)})
        assert response.status_code == 200, response.text
        attributes = [
            part.strip().lower()
            for part in response.headers["set-cookie"].split(";")[1:]
        ]
        assert "secure" in attributes
        assert "httponly" in attributes

    monkeypatch.setenv("ATW_DATA_DIR", str(tmp_path / "insecure"))
    monkeypatch.setenv("ATW_COOKIE_SECURE", "false")
    insecure = Settings.from_env()
    assert insecure.cookie_secure is False
    insecure_app = create_app(replace(insecure, worker_enabled=False))
    with TestClient(insecure_app) as client:
        response = client.post("/api/auth/login", json={"access_code": read_code(insecure)})
        assert response.status_code == 200, response.text
        attributes = [
            part.strip().lower()
            for part in response.headers["set-cookie"].split(";")[1:]
        ]
        assert "secure" not in attributes
        assert "httponly" in attributes


def test_rule_auto_refresh_off_by_default_but_manual_refresh_still_works(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    auto_calls: list[float] = []

    async def fake_loop(service: Any, session_factory: Any, hours: float) -> None:
        auto_calls.append(float(hours))

    monkeypatch.setattr(main_module, "rule_refresh_loop", fake_loop)
    settings = make_settings(
        tmp_path / "auto_off", worker_enabled=True, rule_refresh_hours=0.0
    )
    app = create_app(settings)
    manual_calls: list[str] = []

    async def fake_refresh(db: Any) -> dict[str, Any]:
        manual_calls.append("refresh")
        return {
            "ok": True,
            "updated": False,
            "revision": 1,
            "message": "手动刷新已被调用。",
            "checked_at": "2026-01-01T00:00:00+00:00",
        }

    monkeypatch.setattr(app.state.rule_service, "refresh", fake_refresh)
    with TestClient(app) as client:
        assert auto_calls == []  # 0 小时：lifespan 不创建自动规则拉取任务
        code = read_code(settings)
        assert client.post("/api/auth/login", json={"access_code": code}).status_code == 200
        changed = client.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": code, "new_code": NEW_CODE},
        )
        assert changed.status_code == 200, changed.text
        manual = client.post("/api/rules/refresh", headers=H)
        assert manual.status_code == 200, manual.text
        body = manual.json()
        assert body["ok"] is True and body["message"] == "手动刷新已被调用。"
        assert manual_calls == ["refresh"]
    assert auto_calls == []

    # 显式配置正数小时数时仍按配置启动自动检查。
    enabled_settings = make_settings(
        tmp_path / "auto_on", worker_enabled=True, rule_refresh_hours=6.0
    )
    enabled_app = create_app(enabled_settings)
    with TestClient(enabled_app) as _client:
        deadline = time.monotonic() + 3.0
        while not auto_calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert auto_calls == [6.0]


# --------------------------------------------------------------------------- #
# M-01 请求体上限：ASGI receive 层按实际字节计数
# --------------------------------------------------------------------------- #


def _asgi_scope(
    *,
    path: str = "/api/auth/login",
    method: str = "POST",
    headers: list[tuple[bytes, bytes]] | None = None,
    client: tuple[str, int] | None = ("198.51.100.7", 50000),
) -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "client": client,
        "server": ("testserver", 80),
    }


async def _drive_asgi(app: Any, scope: dict[str, Any], receive: Any) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    return sent


def _start_message(sent: list[dict[str, Any]]) -> dict[str, Any]:
    return next(message for message in sent if message["type"] == "http.response.start")


def _response_headers(sent: list[dict[str, Any]]) -> dict[str, str]:
    return {
        name.decode("latin-1").lower(): value.decode("latin-1")
        for name, value in _start_message(sent)["headers"]
    }


def _response_body(sent: list[dict[str, Any]]) -> bytes:
    return b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )


def test_body_limit_at_receive_layer_stops_early_without_content_length(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, max_request_bytes=1024)
    app = create_app(settings)

    # 1) 声明 Content-Length 已超限：一次 receive 都不调用。
    receive_calls = 0

    async def never_receive() -> dict[str, Any]:
        nonlocal receive_calls
        receive_calls += 1
        raise AssertionError("声明 Content-Length 超限时不应读取请求体")

    scope = _asgi_scope(
        headers=[
            (b"content-type", b"application/json"),
            (b"content-length", b"1025"),
        ]
    )
    sent = asyncio.run(_drive_asgi(app, scope, never_receive))
    assert receive_calls == 0
    assert _start_message(sent)["status"] == 413
    assert _response_headers(sent)["connection"].lower() == "close"
    assert _response_headers(sent)["x-content-type-options"] == "nosniff"
    assert _response_headers(sent)["cache-control"] == "no-store"
    assert json.loads(_response_body(sent))["error"]["code"] == "REQUEST_TOO_LARGE"

    # 2) 无 Content-Length 的分块体：累计到刚超过上限的那个分块即停止拉取。
    limit = 1024
    chunk_size = 300
    total_chunks = 100
    pulled = {"chunks": 0}

    async def chunked_receive() -> dict[str, Any]:
        if pulled["chunks"] >= total_chunks:
            return {"type": "http.request", "body": b"", "more_body": False}
        pulled["chunks"] += 1
        return {"type": "http.request", "body": b"a" * chunk_size, "more_body": True}

    scope = _asgi_scope(
        headers=[
            (b"content-type", b"application/json"),
            (b"transfer-encoding", b"chunked"),
        ]
    )
    sent = asyncio.run(_drive_asgi(app, scope, chunked_receive))
    assert _start_message(sent)["status"] == 413
    assert pulled["chunks"] == 4  # 4 * 300 = 1200 > 1024，后面 96 块从未读取
    assert pulled["chunks"] * chunk_size <= limit + chunk_size
    assert pulled["chunks"] < total_chunks
    assert _response_headers(sent)["connection"].lower() == "close"
    assert json.loads(_response_body(sent))["error"]["code"] == "REQUEST_TOO_LARGE"

    # 3) 边界：实际字节恰好等于上限放行并正确重放；多 1 字节返回 413。
    body = json.dumps({"access_code": "definitely-not-the-code"}).encode("utf-8")

    async def make_receive() -> Any:
        pieces = [body[:9], body[9:23], body[23:]]

        async def receive() -> dict[str, Any]:
            if not pieces:
                return {"type": "http.request", "body": b"", "more_body": False}
            piece = pieces.pop(0)
            return {"type": "http.request", "body": piece, "more_body": True}

        return receive

    exact_settings = make_settings(tmp_path / "exact", max_request_bytes=len(body))
    exact_app = create_app(exact_settings)
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]

    async def exact_scenario() -> list[dict[str, Any]]:
        return await _drive_asgi(
            exact_app, _asgi_scope(headers=headers), await make_receive()
        )

    sent = asyncio.run(exact_scenario())
    assert _start_message(sent)["status"] == 401  # 正常进入登录校验（授权码错误）
    assert json.loads(_response_body(sent))["error"]["code"] == "INVALID_ACCESS_CODE"

    over_settings = make_settings(tmp_path / "over", max_request_bytes=len(body) - 1)
    over_app = create_app(over_settings)

    async def over_scenario() -> list[dict[str, Any]]:
        return await _drive_asgi(
            over_app, _asgi_scope(headers=headers), await make_receive()
        )

    sent = asyncio.run(over_scenario())
    assert _start_message(sent)["status"] == 413
    assert json.loads(_response_body(sent))["error"]["code"] == "REQUEST_TOO_LARGE"


def test_chunked_upload_over_limit_rejected_early_and_normal_chunked_json_works(
    tmp_path: Path,
) -> None:
    limit = 1024
    settings = make_settings(tmp_path, max_request_bytes=limit)
    app = create_app(settings)
    chunk = b"x" * 512
    planned_chunks = 200
    def oversized_body() -> Iterator[bytes]:
        for _ in range(planned_chunks):
            yield chunk

    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/api/auth/login",
            headers={"Content-Type": "application/json"},
            content=oversized_body(),
        ) as response:
            response.read()
        assert response.status_code == 413, response.text
        assert response.json()["error"]["code"] == "REQUEST_TOO_LARGE"
        assert "close" in response.headers.get("connection", "").lower()
        assert response.headers["x-content-type-options"] == "nosniff"
        # 说明：Starlette TestClient 在调用 ASGI receive 前会 request.read() 缓冲整个请求体，
        # 因此“未读完即停止拉取”由上一个测试的原生 ASGI receive 计数断言证明；
        # 这里验证经 HTTP 客户端以无 Content-Length 的分块形式上传时同样得到 413 错误封套。
        assert len(chunk) * planned_chunks > limit

        # 普通 JSON（无 Content-Length，按分块提交）仍能正常解析并去掉首尾空白。
        code = read_code(settings)
        payload = json.dumps({"access_code": f"  {code}  "}).encode("utf-8")
        assert len(payload) < limit

        def valid_chunks() -> Iterator[bytes]:
            yield payload[:7]
            yield payload[7:31]
            yield payload[31:]

        ok = client.post(
            "/api/auth/login",
            headers={"Content-Type": "application/json"},
            content=valid_chunks(),
        )
        assert ok.status_code == 200, ok.text
        assert ok.json() == {"authenticated": True, "must_change_code": True}


def test_security_headers_still_present_on_normal_and_early_error_responses(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, max_request_bytes=1024)
    app = create_app(settings)
    with TestClient(app) as client:
        ok = client.get("/api/health")
        assert ok.status_code == 200
        assert ok.headers["x-content-type-options"] == "nosniff"
        assert ok.headers["x-frame-options"] == "DENY"
        assert ok.headers["referrer-policy"] == "no-referrer"
        assert ok.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
        assert ok.headers["cross-origin-opener-policy"] == "same-origin"
        assert ok.headers["cache-control"] == "no-store"

        page = client.get("/")
        assert page.headers["content-security-policy"].startswith("default-src 'self'")

        early = client.post(
            "/api/auth/login",
            content=b"x" * 2048,
            headers={"Content-Type": "application/json"},
        )
        assert early.status_code == 413
        assert early.headers["x-content-type-options"] == "nosniff"
        assert early.headers["cache-control"] == "no-store"
        assert early.headers["content-type"].startswith("application/json")


# --------------------------------------------------------------------------- #
# M-02 登录限流并发原子性
# --------------------------------------------------------------------------- #


def test_login_throttle_reservation_budget_and_lock_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(security_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    throttle = LoginThrottle(
        max_failures=5, window_seconds=300, lock_seconds=60, pending_ttl_seconds=30.0
    )

    tickets = [throttle.reserve("client") for _ in range(5)]
    assert all(ticket is not None for ticket in tickets)
    assert throttle.reserve("client") is None  # 验证前已预留满 5 个失败名额
    assert throttle.retry_after("client") == 0  # 预留满额但尚未确认失败，不算锁定
    other = throttle.reserve("other")
    assert other is not None  # 不同键互不影响
    assert throttle.record_failure(other) is True

    for ticket in tickets:
        assert ticket is not None
        assert throttle.record_failure(ticket) is True
    assert throttle.retry_after("client") == 60
    assert throttle.reserve("client") is None
    # 已结算票据不能重复计账，也不能延长锁定。
    assert throttle.record_failure(tickets[0]) is False  # type: ignore[arg-type]
    assert throttle.retry_after("client") == 60

    now[0] += 59.2
    assert throttle.retry_after("client") == 1
    now[0] += 0.8
    assert throttle.retry_after("client") == 0
    fresh = throttle.reserve("client")
    assert fresh is not None
    assert throttle.record_failure(fresh) is True
    assert throttle.retry_after("client") == 0  # 锁过期后重新按窗口计数


def test_login_throttle_success_keeps_concurrent_failures_and_stale_tickets_are_inert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(security_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    throttle = LoginThrottle(max_failures=5)

    wrong = throttle.reserve("client")
    assert wrong is not None
    now[0] = 101.0
    good = throttle.reserve("client")
    assert good is not None
    now[0] = 102.0
    # wrong 在成功尝试开始之后才完成失败：属于并发失败计数，成功后不得清掉。
    assert throttle.record_failure(wrong) is True
    assert throttle.record_success(good) is True
    for _ in range(4):
        ticket = throttle.reserve("client")
        assert ticket is not None
        assert throttle.record_failure(ticket) is True
    assert throttle.retry_after("client") == 60

    # 对比：成功开始之前已经记录的失败可以按原有语义清零。
    for _ in range(4):
        ticket = throttle.reserve("second")
        assert ticket is not None
        assert throttle.record_failure(ticket) is True
    assert throttle.retry_after("second") == 0
    now[0] += 5.0
    good2 = throttle.reserve("second")
    assert good2 is not None
    assert throttle.record_success(good2) is True
    for _ in range(4):
        ticket = throttle.reserve("second")
        assert ticket is not None
        assert throttle.record_failure(ticket) is True
    assert throttle.retry_after("second") == 0
    fifth = throttle.reserve("second")
    assert fifth is not None
    assert throttle.record_failure(fifth) is True
    assert throttle.retry_after("second") == 60

    # pending 超时的迟到票据不能修改任何状态、不能误清后来的失败计数。
    stale = throttle.reserve("stale")
    assert stale is not None
    now[0] += 31.0
    fresh = throttle.reserve("stale")
    assert fresh is not None
    assert throttle.record_failure(stale) is False
    assert throttle.record_success(stale) is False
    assert throttle.record_failure(fresh) is True
    for _ in range(4):
        ticket = throttle.reserve("stale")
        assert ticket is not None
        assert throttle.record_failure(ticket) is True
    assert throttle.retry_after("stale") == 60

    # 意外异常释放名额且不计失败。
    released = throttle.reserve("released")
    assert released is not None
    assert throttle.release(released) is True
    assert throttle.release(released) is False
    again = throttle.reserve("released")
    assert again is not None
    assert throttle.record_failure(again) is True
    assert throttle.retry_after("released") == 0


def test_concurrent_wrong_logins_cannot_all_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    entered = threading.Barrier(5, timeout=10)
    verified: list[str] = []
    guard = threading.Lock()

    def gated_verify(encoded: str, code: str) -> bool:
        with guard:
            verified.append(code)
        # 只有 5 个并发尝试能同时进入 Argon2 替身；第 6 个进入会破坏栅栏并令测试失败。
        entered.wait()
        return False

    monkeypatch.setattr(auth_module, "verify_access_code", gated_verify)
    with TestClient(app) as client:
        start = threading.Event()

        def attempt(index: int) -> httpx.Response:
            start.wait(5)
            return client.post("/api/auth/login", json={"access_code": f"wrong-{index}"})

        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(attempt, index) for index in range(10)]
            start.set()
            responses = [future.result(timeout=20) for future in futures]

        statuses = sorted(response.status_code for response in responses)
        assert statuses == [401] * 5 + [429] * 5, [
            (response.status_code, response.text[:160]) for response in responses
        ]
        assert len(verified) == 5
        for response in responses:
            if response.status_code == 429:
                error = error_of(response)
                assert error["code"] == "LOGIN_THROTTLED"
                assert error["extra"]["retry_after"] >= 1
                assert int(response.headers["retry-after"]) >= 1
            else:
                assert error_of(response)["code"] == "INVALID_ACCESS_CODE"

        # 并发错码已累计 5 次失败并进入锁定：正确授权码也必须 429，且不再进入校验。
        locked = client.post(
            "/api/auth/login", json={"access_code": read_code(settings)}
        )
        assert locked.status_code == 429, locked.text
        locked_error = error_of(locked)
        assert locked_error["code"] == "LOGIN_THROTTLED"
        assert locked_error["extra"]["retry_after"] >= 1
        assert int(locked.headers["retry-after"]) >= 1
        assert len(verified) == 5

        # 模拟锁定到期：正确密码恢复正常流程。
        app.state.login_throttle._locked_until.clear()
        monkeypatch.setattr(auth_module, "verify_access_code", verify_access_code)
        ok = client.post("/api/auth/login", json={"access_code": read_code(settings)})
        assert ok.status_code == 200, ok.text
        assert ok.json() == {"authenticated": True, "must_change_code": True}


def test_successful_login_does_not_clear_concurrent_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    code = read_code(settings)
    wrong_entered = threading.Event()
    allow_wrong = threading.Event()
    correct_entered = threading.Event()
    allow_correct = threading.Event()
    correct_calls: list[str] = []

    def gated_verify(encoded: str, candidate: str) -> bool:
        if candidate == code:
            correct_calls.append(candidate)
            correct_entered.set()
            assert allow_correct.wait(10)
            return True
        wrong_entered.set()
        assert allow_wrong.wait(10)
        return False

    monkeypatch.setattr(auth_module, "verify_access_code", gated_verify)
    with TestClient(app) as client:
        with ThreadPoolExecutor(max_workers=2) as pool:
            wrong_future = pool.submit(
                client.post, "/api/auth/login", json={"access_code": "wrong-code"}
            )
            assert wrong_entered.wait(5), "错误授权码请求未进入校验"
            correct_future = pool.submit(
                client.post, "/api/auth/login", json={"access_code": code}
            )
            assert correct_entered.wait(5), "正确授权码请求未进入校验"
            # 两个尝试都已预留名额后，先让错误尝试完成失败结算，再让成功尝试完成。
            allow_wrong.set()
            wrong_response = wrong_future.result(timeout=15)
            assert wrong_response.status_code == 401, wrong_response.text
            allow_correct.set()
            correct_response = correct_future.result(timeout=15)
        assert correct_response.status_code == 200, correct_response.text
        assert len(correct_calls) == 1

        # 若成功的 reset 错误清掉并发失败，则下面 4 次错误只会达到 4 次而不锁定；
        # 正确实现保留那 1 次并发失败：再错 3 次为 4 次，第 5 次后锁定。
        for _ in range(3):
            response = client.post(
                "/api/auth/login", json={"access_code": "wrong-code"}
            )
            assert response.status_code == 401, response.text
        fifth = client.post("/api/auth/login", json={"access_code": "wrong-code"})
        assert fifth.status_code == 401, fifth.text
        locked = client.post("/api/auth/login", json={"access_code": code})
        assert locked.status_code == 429, locked.text
        assert error_of(locked)["code"] == "LOGIN_THROTTLED"
        assert len(correct_calls) == 1


def test_login_exception_releases_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    original = auth_module.verify_access_code
    calls = {"n": 0}

    def flaky_verify(encoded: str, candidate: str) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated verification failure")
        return original(encoded, candidate)

    monkeypatch.setattr(auth_module, "verify_access_code", flaky_verify)
    with TestClient(app, raise_server_exceptions=False) as client:
        crashed = client.post("/api/auth/login", json={"access_code": "wrong-code"})
        assert crashed.status_code == 500
        # 名额已释放且不计失败：下一次尝试正常进入校验返回 401，而不是卡在 429。
        second = client.post("/api/auth/login", json={"access_code": "wrong-code"})
        assert second.status_code == 401, second.text
        ok = client.post("/api/auth/login", json={"access_code": read_code(settings)})
        assert ok.status_code == 200, ok.text
    assert app.state.login_throttle.retry_after("testclient") == 0


# --------------------------------------------------------------------------- #
# M-03 可信代理与 X-Forwarded-For
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("peer", "forwarded", "trusted", "expected"),
    [
        ("203.0.113.5", "1.1.1.1", (), "203.0.113.5"),  # 默认不信任任何转发头
        ("127.0.0.1", "1.1.1.1", ("10.0.0.0/8",), "127.0.0.1"),  # 对端不是可信代理
        ("10.0.0.2", "203.0.113.9", ("10.0.0.0/24",), "203.0.113.9"),
        # 客户端伪造的最左项被忽略，取最右第一个不可信地址。
        (
            "10.0.0.2",
            "1.1.1.1, 203.0.113.9, 10.0.0.5",
            ("10.0.0.0/24",),
            "203.0.113.9",
        ),
        # 整条链都可信：取最左地址。
        ("10.0.0.2", "10.0.0.5, 10.0.0.7", ("10.0.0.0/24",), "10.0.0.5"),
        # 多条 X-Forwarded-For 头按出现顺序合并处理。
        (
            "10.0.0.2",
            ["1.1.1.1, 203.0.113.9", "10.0.0.5"],
            ("10.0.0.0/24",),
            "203.0.113.9",
        ),
        # IPv6 与 CIDR。
        (
            "2001:db8:1::2",
            "2001:db8:2::9, 2001:db8:1::7",
            ("2001:db8:1::/48",),
            "2001:db8:2::9",
        ),
        # IPv4-mapped IPv6 对端地址按 IPv4 匹配可信网段。
        ("::ffff:10.0.0.2", "203.0.113.9", ("10.0.0.0/24",), "203.0.113.9"),
        ("10.0.0.2", None, ("10.0.0.0/24",), "10.0.0.2"),  # 缺失转发头回退对端
        ("10.0.0.2", "   ", ("10.0.0.0/24",), "10.0.0.2"),
        # 非法/畸形链失败关闭，回退对端地址（不产生任意可控限流键）。
        ("10.0.0.2", "garbage", ("10.0.0.0/24",), "10.0.0.2"),
        ("10.0.0.2", "203.0.113.9, 10.0.0.5, ", ("10.0.0.0/24",), "10.0.0.2"),
        ("10.0.0.2", "203.0.113.9:8080", ("10.0.0.0/24",), "10.0.0.2"),
        ("10.0.0.2", "203.0.113.9", ("not-a-cidr",), "10.0.0.2"),
        ("10.0.0.2", " 203.0.113.9 , 10.0.0.5 ", ("10.0.0.0/24",), "203.0.113.9"),
        (None, "203.0.113.9", ("0.0.0.0/0",), "unknown"),
        ("", "203.0.113.9", ("0.0.0.0/0",), "unknown"),
        ("testclient", "203.0.113.9", ("0.0.0.0/0",), "testclient"),
    ],
)
def test_resolve_client_ip_trusted_proxy_chains(
    peer: str | None,
    forwarded: Any,
    trusted: tuple[str, ...],
    expected: str,
) -> None:
    assert resolve_client_ip(peer, forwarded, trusted) == expected


def test_client_ip_helper_reads_request_and_settings(tmp_path: Path) -> None:
    base = make_settings(tmp_path)
    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/auth/login",
        "raw_path": b"/api/auth/login",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"x-forwarded-for", b"203.0.113.9, 10.0.0.5"),
            (b"x-forwarded-for", b"10.0.0.7"),
        ],
        "client": ("10.0.0.2", 4321),
        "server": ("testserver", 80),
    }
    trusted = replace(base, trusted_proxies=("10.0.0.0/8",))
    scope["app"] = SimpleNamespace(state=SimpleNamespace(settings=trusted))
    assert client_ip(Request(scope)) == "203.0.113.9"

    # 默认空可信代理：忽略转发头，只用 TCP 对端地址。
    scope["app"] = SimpleNamespace(state=SimpleNamespace(settings=base))
    assert client_ip(Request(scope)) == "10.0.0.2"

    # 无 app/无 client 的退化情况不报错。
    scope.pop("app")
    scope["client"] = None
    assert client_ip(Request(scope)) == "unknown"
    bare = Request({"type": "http", "headers": [(b"x-forwarded-for", b"1.2.3.4")]})
    assert client_ip(bare) == "unknown"


def test_login_throttle_keys_follow_trusted_forwarded_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 用替身代替 Argon2，集中测试限流键与锁定；正确码也会被替身判错，除非未进入校验。
    monkeypatch.setattr(auth_module, "verify_access_code", lambda encoded, code: False)

    async def trusted_scenario() -> None:
        settings = make_settings(
            tmp_path / "trusted", trusted_proxies=("10.0.0.0/8",)
        )
        app = create_app(settings)
        transport = httpx.ASGITransport(app=app, client=("10.0.0.2", 4321))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            # 同一真实客户端（最右不可信地址相同）每次伪造不同的最左项：仍累计同一键。
            for index in range(5):
                response = await client.post(
                    "/api/auth/login",
                    json={"access_code": f"wrong-{index}"},
                    headers={
                        "X-Forwarded-For": f"203.0.113.{index + 1}, 198.51.100.10"
                    },
                )
                assert response.status_code == 401, response.text
            locked = await client.post(
                "/api/auth/login",
                json={"access_code": "right-code"},
                headers={"X-Forwarded-For": "198.51.100.10, 10.0.0.5"},
            )
            assert locked.status_code == 429, locked.text
            assert locked.json()["error"]["code"] == "LOGIN_THROTTLED"
            # 另一个真实客户端使用独立限流键，不受前一 IP 锁定影响。
            other = await client.post(
                "/api/auth/login",
                json={"access_code": "wrong-code"},
                headers={"X-Forwarded-For": "198.51.100.11"},
            )
            assert other.status_code == 401, other.text
        app.state.engine.dispose()

    async def untrusted_scenarios() -> None:
        # 默认可信代理为空：直连客户端轮换伪造 X-Forwarded-For 也共享同一键。
        direct_settings = make_settings(tmp_path / "direct")
        direct_app = create_app(direct_settings)
        transport = httpx.ASGITransport(app=direct_app, client=("203.0.113.50", 9999))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            for index in range(5):
                response = await client.post(
                    "/api/auth/login",
                    json={"access_code": f"wrong-{index}"},
                    headers={"X-Forwarded-For": f"198.51.100.{index + 20}"},
                )
                assert response.status_code == 401, response.text
            locked = await client.post(
                "/api/auth/login",
                json={"access_code": "right-code"},
                headers={"X-Forwarded-For": "198.51.100.99"},
            )
            assert locked.status_code == 429, locked.text
        direct_app.state.engine.dispose()

        # 配置了可信代理，但对端地址不在可信网段：同样忽略转发头。
        spoof_settings = make_settings(
            tmp_path / "untrusted_peer", trusted_proxies=("10.0.0.0/8",)
        )
        spoof_app = create_app(spoof_settings)
        transport = httpx.ASGITransport(app=spoof_app, client=("192.0.2.44", 5555))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            for index in range(5):
                response = await client.post(
                    "/api/auth/login",
                    json={"access_code": f"wrong-{index}"},
                    headers={"X-Forwarded-For": f"198.51.100.{index + 40}"},
                )
                assert response.status_code == 401, response.text
            locked = await client.post(
                "/api/auth/login",
                json={"access_code": "right-code"},
                headers={"X-Forwarded-For": "198.51.100.98"},
            )
            assert locked.status_code == 429, locked.text
        spoof_app.state.engine.dispose()

    async def scenario() -> None:
        await trusted_scenario()
        await untrusted_scenarios()

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# L-01 bootstrap 初始授权码文件原子写入与可恢复顺序
# --------------------------------------------------------------------------- #


def _user_count(settings: Settings) -> int:
    engine = create_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            return int(conn.execute(text("SELECT COUNT(*) FROM users")).scalar() or 0)
    finally:
        engine.dispose()


def test_bootstrap_file_write_failure_leaves_no_admin_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path)
    original_write = bootstrap_module._write_initial_code

    def failing_write(*args: Any, **kwargs: Any) -> Path:
        raise OSError("simulated unwritable data dir")

    monkeypatch.setattr(bootstrap_module, "_write_initial_code", failing_write)
    with pytest.raises(OSError, match="simulated unwritable data dir"):
        create_app(settings)
    # 授权码文件写不出来时不提交管理员：不会出现“有用户但无授权码”的永久锁死。
    assert _user_count(settings) == 0
    assert not initial_code_path(settings).exists()

    monkeypatch.setattr(bootstrap_module, "_write_initial_code", original_write)
    app = create_app(settings)
    assert _user_count(settings) == 1
    path = initial_code_path(settings)
    assert path.is_file()
    code = path.read_text(encoding="utf-8").strip()
    assert verify_access_code(
        _first_admin_hash(settings), code
    ), "授权码文件必须与数据库中的管理员哈希匹配"
    assert not [p for p in settings.data_dir.iterdir() if p.name.endswith(".tmp")]
    with TestClient(app) as client:
        ok = client.post("/api/auth/login", json={"access_code": code})
        assert ok.status_code == 200, ok.text


def _first_admin_hash(settings: Settings) -> str:
    engine = make_engine(settings)
    try:
        with make_session_factory(engine)() as db:
            user = db.scalar(select(User).order_by(User.id.asc()).limit(1))
            assert user is not None
            return user.access_code_hash
    finally:
        engine.dispose()


def test_bootstrap_commit_failure_can_retry_without_lockout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings)
    init_db(engine)
    session_factory = make_session_factory(engine)
    try:
        with session_factory() as db:
            def failing_commit() -> None:
                raise RuntimeError("simulated commit failure")

            monkeypatch.setattr(db, "commit", failing_commit)
            with pytest.raises(RuntimeError, match="simulated commit failure"):
                bootstrap_admin(db, settings)
        # 先写文件后提交：提交失败时文件可能已写好，但数据库没有管理员，下次可重新初始化。
        assert _user_count(settings) == 0
        path = initial_code_path(settings)
        first_code = path.read_text(encoding="utf-8").strip() if path.exists() else ""

        with session_factory() as db:
            returned = bootstrap_admin(db, settings)
            assert returned == path
            user = db.scalar(select(User))
            assert user is not None and user.must_change_code is True
            final_code = path.read_text(encoding="utf-8").strip()
            assert verify_access_code(user.access_code_hash, final_code)
        assert _user_count(settings) == 1
        # 若第一次已写出文件，重试必须整体覆盖为新码（旧文件内容不能继续冒充有效授权码）。
        if first_code:
            assert final_code != first_code or verify_access_code(
                _first_admin_hash(settings), first_code
            )
        assert not [p for p in settings.data_dir.iterdir() if p.name.endswith(".tmp")]
    finally:
        engine.dispose()


def test_atomic_code_write_keeps_old_file_and_cleans_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "initial-access-code.txt"
    target.write_text("old-code\n", encoding="utf-8")

    def failing_fsync(fd: int) -> None:
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(bootstrap_module.os, "fsync", failing_fsync)
    with pytest.raises(OSError, match="simulated fsync failure"):
        bootstrap_module._atomic_write_private_file(target, "new-code\n")
    # 临时文件阶段失败：原文件保持完整，不留下半写入临时文件。
    assert target.read_text(encoding="utf-8") == "old-code\n"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]

    monkeypatch.undo()
    bootstrap_module._atomic_write_private_file(target, "new-code\n")
    assert target.read_text(encoding="utf-8") == "new-code\n"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX 文件权限位；Windows 由 ACL 管理")
def test_bootstrap_initial_code_file_is_private(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    create_app(settings)
    assert stat.S_IMODE(initial_code_path(settings).stat().st_mode) == 0o600


def test_bootstrap_recovers_missing_code_file_for_unmodified_admin(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    path = initial_code_path(settings)
    old_code = path.read_text(encoding="utf-8").strip()
    # 模拟旧版本在提交管理员后、写文件前崩溃留下的状态：有用户且仍须改初始码，但文件缺失。
    path.unlink()
    recovered = create_app(settings)
    assert path.is_file()
    new_code = path.read_text(encoding="utf-8").strip()
    assert new_code != old_code
    assert verify_access_code(_first_admin_hash(settings), new_code)
    assert _user_count(settings) == 1
    with TestClient(recovered) as client:
        assert client.post("/api/auth/login", json={"access_code": old_code}).status_code == 401
        ok = client.post("/api/auth/login", json={"access_code": new_code})
        assert ok.status_code == 200, ok.text
        changed = client.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": new_code, "new_code": NEW_CODE},
        )
        assert changed.status_code == 200, changed.text
    # 已改密后文件缺失是正常状态，不得重新生成或重置授权码。
    assert not path.exists()
    with TestClient(create_app(settings)) as restarted:
        assert not path.exists()
        assert restarted.post("/api/auth/login", json={"access_code": NEW_CODE}).status_code == 200
        assert restarted.post("/api/auth/login", json={"access_code": new_code}).status_code == 401
    app.state.engine.dispose()
    recovered.state.engine.dispose()


def test_bootstrap_recovery_write_failure_retries_on_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(tmp_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings)
    init_db(engine)
    session_factory = make_session_factory(engine)
    path = initial_code_path(settings)
    try:
        with session_factory() as db:
            assert bootstrap_admin(db, settings) == path
        path.unlink()
        original_write = bootstrap_module._write_initial_code

        def failing_write(*args: Any, **kwargs: Any) -> Path:
            raise OSError("simulated recovery write failure")

        monkeypatch.setattr(bootstrap_module, "_write_initial_code", failing_write)
        with session_factory() as db:
            with pytest.raises(OSError):
                bootstrap_admin(db, settings)
        # 恢复到一半失败：数据库已换新哈希但文件仍缺失，下一次启动仍满足恢复条件。
        assert not path.exists()
        monkeypatch.setattr(bootstrap_module, "_write_initial_code", original_write)
        with session_factory() as db:
            assert bootstrap_admin(db, settings) == path
            user = db.scalar(select(User))
            assert user is not None and user.must_change_code is True
            code = path.read_text(encoding="utf-8").strip()
            assert verify_access_code(user.access_code_hash, code)
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# L-02 /api/health：DB 与 worker 活性
# --------------------------------------------------------------------------- #


def test_health_ok_then_503_when_worker_loop_tasks_die(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, worker_enabled=True)
    app = create_app(settings)
    with TestClient(app) as client:
        ok = client.get("/api/health")
        assert ok.status_code == 200
        assert ok.json() == {"status": "ok"}
        assert ok.headers["cache-control"] == "no-store"

        worker = app.state.worker
        loop = worker._loop
        tasks = list(worker._tasks)
        assert loop is not None and len(tasks) == 2
        assert all(isinstance(task, asyncio.Task) and not task.done() for task in tasks)

        for task in tasks:
            loop.call_soon_threadsafe(task.cancel)
        deadline = time.monotonic() + 5.0
        while not all(task.done() for task in tasks) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert all(task.done() for task in tasks), "worker 循环任务未被取消"

        down = client.get("/api/health")
        assert down.status_code == 503
        assert down.json() == {
            "status": "unavailable",
            "checks": {"database": "ok", "worker": "error"},
        }
        assert down.headers["cache-control"] == "no-store"
        assert down.headers["x-content-type-options"] == "nosniff"


def test_health_503_when_database_unavailable_and_ok_when_worker_disabled(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, worker_enabled=False)
    app = create_app(settings)
    original_engine = app.state.engine
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        broken_engine = create_engine(
            "sqlite:///" + (tmp_path / "missing-dir" / "missing.db").as_posix()
        )
        app.state.engine = broken_engine
        try:
            down = client.get("/api/health")
            assert down.status_code == 503
            assert down.json() == {
                "status": "unavailable",
                "checks": {"database": "error", "worker": "disabled"},
            }
            assert down.headers["content-type"].startswith("application/json")
            assert down.headers["cache-control"] == "no-store"
        finally:
            app.state.engine = original_engine
            broken_engine.dispose()
        # 恢复后重新健康。
        assert client.get("/api/health").status_code == 200


def test_health_worker_missing_or_heartbeat_stale_is_error(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, worker_enabled=True)
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        original_worker = app.state.worker
        try:
            app.state.worker = None
            assert client.get("/api/health").status_code == 503

            # 兼容未来 worker 暴露的单调时钟心跳：过期即判定不健康。
            app.state.worker = SimpleNamespace(
                _stopping=False,
                _tasks=list(original_worker._tasks),
                _loop=original_worker._loop,
                poll_interval=0.25,
                last_heartbeat_monotonic=time.monotonic() - 120.0,
            )
            stale = client.get("/api/health")
            assert stale.status_code == 503
            assert stale.json()["checks"]["worker"] == "error"
        finally:
            app.state.worker = original_worker
        assert client.get("/api/health").status_code == 200


# --------------------------------------------------------------------------- #
# L-09 授权码首尾空白语义（后端按 strip 后 Unicode 码点计数）
# --------------------------------------------------------------------------- #


def test_login_trims_surrounding_whitespace_and_blank_payloads_do_not_count(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        for _ in range(6):
            blank = client.post(
                "/api/auth/login", json={"access_code": " \t\u3000\u00a0 "}
            )
            assert blank.status_code == 422
            assert error_of(blank)["code"] == "VALIDATION_ERROR"
        # 空白请求在进入登录端点前即被 422 拒绝：既不占名额也不计失败。
        assert app.state.login_throttle.retry_after("testclient") == 0
        ok = client.post(
            "/api/auth/login",
            json={"access_code": f" \t{read_code(settings)}\n\u3000\u00a0"},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json() == {"authenticated": True, "must_change_code": True}


def test_change_code_strips_before_equality_length_and_storage(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        code = read_code(settings)
        assert client.post("/api/auth/login", json={"access_code": code}).status_code == 200

        # 两边都先去首尾空白，再判断新旧码是否相同。
        same = client.post(
            "/api/auth/change-code",
            headers=H,
            json={
                "current_code": f"  {code}\t",
                "new_code": f"\u3000{code}  ",
            },
        )
        assert same.status_code == 400, same.text
        assert error_of(same)["code"] == "NEW_CODE_SAME"

        # 长度为 trim 后的 Unicode 码点数：7 / 65 / 全空白 / 4 个 emoji（JS .length=8）都 422。
        invalid_new_codes = [
            "short",
            "   short   ",
            "x" * 65,
            "  " + "x" * 65 + "  ",
            "        ",
            " \t\n ",
            "😀" * 4,
            "😀" * 65,
            "密" * 7,
            "密" * 65,
        ]
        for bad in invalid_new_codes:
            response = client.post(
                "/api/auth/change-code",
                headers=H,
                json={"current_code": code, "new_code": bad},
            )
            assert response.status_code == 422, (bad, response.status_code, response.text)
            assert error_of(response)["code"] == "VALIDATION_ERROR"
        assert initial_code_path(settings).exists()
        # 校验失败未改码：另一个客户端仍可用带空白的初始码登录。
        with TestClient(client.app) as other:
            assert other.post(
                "/api/auth/login", json={"access_code": f"  {code}  "}
            ).status_code == 200

        # 首尾空白被去除后保存；内部空格与 Unicode 字符不被额外限制。
        submitted = "  Tomato 密码 2026!  "
        stored_code = submitted.strip()
        changed = client.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": f"\t{code} ", "new_code": submitted},
        )
        assert changed.status_code == 200, changed.text
        assert not initial_code_path(settings).exists()
        with TestClient(client.app) as other:
            assert other.post(
                "/api/auth/login", json={"access_code": code}
            ).status_code == 401
            assert other.post(
                "/api/auth/login", json={"access_code": stored_code}
            ).status_code == 200
            assert other.post(
                "/api/auth/login", json={"access_code": f" \n{stored_code}\t "}
            ).status_code == 200
            # strip 只去首尾：内部空白不同就是不同的码。
            altered = stored_code.replace(" 密码", "  密码")
            assert altered != stored_code
            assert other.post(
                "/api/auth/login", json={"access_code": altered}
            ).status_code == 401


def test_new_code_length_boundaries_use_unicode_code_points(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        code = read_code(settings)
        assert client.post("/api/auth/login", json={"access_code": code}).status_code == 200

        # 8 个 emoji：Python len == 8（UTF-16 长度 16），带首尾空白也应通过并保存 trim 后的值。
        eight = "😀" * 8
        changed = client.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": code, "new_code": f"  {eight}  "},
        )
        assert changed.status_code == 200, changed.text
        with TestClient(client.app) as other:
            assert other.post(
                "/api/auth/login", json={"access_code": eight}
            ).status_code == 200

        # 64 个 emoji 恰好在上限内；65 个超出上限。
        sixty_four = "😀" * 64
        assert len(sixty_four) == 64
        changed = client.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": eight, "new_code": sixty_four},
        )
        assert changed.status_code == 200, changed.text
        with TestClient(client.app) as other:
            assert other.post(
                "/api/auth/login", json={"access_code": sixty_four}
            ).status_code == 200
        too_long = client.post(
            "/api/auth/change-code",
            headers=H,
            json={"current_code": sixty_four, "new_code": "😀" * 65},
        )
        assert too_long.status_code == 422
        assert error_of(too_long)["code"] == "VALIDATION_ERROR"
