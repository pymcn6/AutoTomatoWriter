"""思考挡位配置、路由兼容、请求透传与旧库迁移的回归测试。

不访问网络或真实模型；使用临时数据库、应用测试客户端与 httpx.MockTransport。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.db as db_module
import app.services.llm as llm_module
from app.bootstrap import initial_code_path
from app.config import Settings
from app.db import Base, init_db
from app.errors import ServiceError
from app.main import create_app
from app.models import LLMModel, RoleRoute
from app.security import SecretBox
from app.services.llm import LLMResult, LLMService, resolve_route_candidates
from app.worker import JobWorker

H = {"X-Requested-With": "AutoTomatoWriter"}
NEW_CODE = "Tomato-Thinking-Effort-2026!"
MESSAGES = [{"role": "user", "content": "只回复 ok"}]


def _login(client: TestClient, settings: Settings) -> None:
    code = initial_code_path(settings).read_text(encoding="utf-8").strip()
    response = client.post("/api/auth/login", json={"access_code": code})
    assert response.status_code == 200, response.text
    changed = client.post(
        "/api/auth/change-code",
        headers=H,
        json={"current_code": code, "new_code": NEW_CODE},
    )
    assert changed.status_code == 200, changed.text


@pytest.fixture()
def client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def _create_model(client: TestClient, name: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": name,
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model_name": "deepseek-chat",
        "api_key": "sk-test-thinking-effort-123456",
    }
    payload.update(overrides)
    response = client.post("/api/models", headers=H, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _model_row(settings: Settings, model_id: int, provider: str, thinking_effort: str) -> LLMModel:
    token = SecretBox(settings.master_key_path).encrypt("sk-thinking-effort-123456")
    base_url = {
        "deepseek": "https://api.deepseek.com/v1",
        "openai": "https://api.openai.com/v1",
        "openrouter": "https://openrouter.ai/api/v1",
        "siliconflow": "https://api.siliconflow.cn/v1",
        "xiaomi": "https://token-plan-cn.xiaomimimo.com/v1",
        "custom": "https://api.example.com/v1",
    }[provider]
    return LLMModel(
        id=model_id,
        name=f"{provider}-{thinking_effort}",
        provider=provider,
        base_url=base_url,
        model_name="thinking-test-model",
        api_key_encrypted=token,
        key_hint="",
        context_window=32768,
        max_output_tokens=256,
        temperature=0.7,
        timeout_seconds=30,
        thinking_effort=thinking_effort,
        enabled=True,
    )


def test_model_and_route_thinking_effort_api_contract(client: TestClient, settings: Settings) -> None:
    _login(client, settings)
    automatic = _create_model(client, "自动挡模型")
    explicit = _create_model(client, "高思考模型", thinking_effort="high")
    assert automatic["thinking_effort"] == "phase"
    assert explicit["thinking_effort"] == "high"

    updated = client.patch(
        f"/api/models/{automatic['id']}",
        headers=H,
        json={"thinking_effort": "max"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["thinking_effort"] == "max"
    invalid_model = client.patch(
        f"/api/models/{automatic['id']}",
        headers=H,
        json={"thinking_effort": "ultra"},
    )
    assert invalid_model.status_code == 422

    a, b = automatic["id"], explicit["id"]
    saved = client.put(
        "/api/routes",
        headers=H,
        json={
            "routes": {
                "planner": [
                    {"model_id": a, "thinking_effort": "inherit"},
                    {"model_id": a, "thinking_effort": "high"},
                    {"model_id": a, "thinking_effort": "low"},
                    {"model_id": a, "thinking_effort": "high"},
                    {"model_id": b, "thinking_effort": "off"},
                    {"model_id": a, "thinking_effort": "inherit"},
                ],
                # 旧客户端格式继续生效：模型条目继承模型默认挡位。
                "writer": [b, b, a],
            }
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["route_entries"]["planner"] == [
        {"model_id": a, "thinking_effort": "inherit"},
        {"model_id": a, "thinking_effort": "high"},
        {"model_id": a, "thinking_effort": "low"},
        {"model_id": b, "thinking_effort": "off"},
    ]
    # 旧字段保留，按模型去重；完整挡位以 route_entries 为准。
    assert body["routes"]["planner"] == [a, b]
    assert body["route_entries"]["writer"] == [
        {"model_id": b, "thinking_effort": "inherit"},
        {"model_id": a, "thinking_effort": "inherit"},
    ]
    assert body["routes"]["writer"] == [b, a]
    assert client.get("/api/routes").json() == body

    models = {row["id"]: row for row in client.get("/api/models").json()}
    assert models[a]["roles"] == ["planner", "writer"]
    assert models[b]["roles"] == ["planner", "writer"]

    with client.app.state.session_factory() as db:
        candidates = resolve_route_candidates(db, "planner")
        assert [(item.model.id, item.thinking_effort) for item in candidates] == [
            (a, "max"),  # inherit 跟随更新后的模型默认值
            (a, "high"),
            (a, "low"),
            (b, "off"),
        ]
        writer_candidates = resolve_route_candidates(db, "writer")
        assert [(item.model.id, item.thinking_effort) for item in writer_candidates] == [
            (b, "high"),
            (a, "max"),
        ]

    invalid_route = client.put(
        "/api/routes",
        headers=H,
        json={"routes": {"planner": [{"model_id": a, "thinking_effort": "phase"}]}},
    )
    assert invalid_route.status_code == 422
    # 无效提交不会清掉已保存的路由。
    assert client.get("/api/routes").json() == body

    deleted = client.delete(f"/api/models/{a}", headers=H)
    assert deleted.status_code == 200, deleted.text
    after_delete = client.get("/api/routes").json()
    assert after_delete["route_entries"]["planner"] == [
        {"model_id": b, "thinking_effort": "off"}
    ]
    assert after_delete["route_entries"]["writer"] == [
        {"model_id": b, "thinking_effort": "inherit"}
    ]
    assert after_delete["routes"]["planner"] == [b]
    assert after_delete["routes"]["writer"] == [b]


def _recording_service(settings: Settings, calls: list[httpx.Request]) -> LLMService:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )

    return LLMService(settings, transport=httpx.MockTransport(handler), tries=1)


@pytest.mark.parametrize(
    ("provider", "default_effort", "call_effort", "expected"),
    [
        ("deepseek", "high", None, {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
        ("deepseek", "high", "off", {"thinking": {"type": "disabled"}}),
        ("deepseek", "phase", None, {}),
        (
            "deepseek",
            "phase",
            "low",
            {"thinking": {"type": "enabled"}, "reasoning_effort": "low"},
        ),
        ("openai", "medium", None, {"reasoning_effort": "medium"}),
        ("openai", "off", None, {"reasoning_effort": "none"}),
        ("custom", "max", None, {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}),
        (
            "custom",
            "off",
            None,
            {"thinking": {"type": "disabled"}, "reasoning_effort": "none"},
        ),
    ],
)
def test_complete_with_model_sends_configured_thinking_effort(
    settings: Settings,
    provider: str,
    default_effort: str,
    call_effort: str | None,
    expected: dict[str, Any],
) -> None:
    calls: list[httpx.Request] = []
    service = _recording_service(settings, calls)
    model = _model_row(settings, 7, provider, default_effort)

    async def run() -> LLMResult:
        return await service.complete_with_model(
            model,
            MESSAGES,
            max_tokens=64,
            thinking_effort=call_effort,
        )

    result = asyncio.run(run())
    assert result.text == "ok"
    assert len(calls) == 1
    payload = json.loads(calls[0].content)
    for key in ("thinking", "reasoning_effort"):
        if key in expected:
            assert payload[key] == expected[key]
        else:
            assert key not in payload


@pytest.mark.parametrize(
    ("default_effort", "rejected_field", "message", "expected_last"),
    [
        (
            "max",
            "thinking",
            "Unrecognized request argument: 'thinking'. Supported arguments include reasoning_effort.",
            {"reasoning_effort": "max"},
        ),
        (
            "max",
            "reasoning_effort",
            "Unsupported reasoning_effort value: max. Use thinking instead.",
            {"thinking": {"type": "enabled"}},
        ),
        (
            "off",
            "thinking",
            "Unrecognized request argument: 'thinking'. Supported arguments include reasoning_effort.",
            {"reasoning_effort": "none"},
        ),
        (
            "off",
            "reasoning_effort",
            "Unsupported reasoning_effort value: none. Use thinking instead.",
            {"thinking": {"type": "disabled"}},
        ),
    ],
)
def test_explicit_effort_gateway_fallback_keeps_supported_field(
    settings: Settings,
    default_effort: str,
    rejected_field: str,
    message: str,
    expected_last: dict[str, Any],
) -> None:
    """网关指出一个字段不兼容时，回退不能顺手删掉它推荐的另一个字段。"""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        payload = json.loads(request.content)
        if rejected_field in payload:
            return httpx.Response(400, json={"error": {"message": message}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 11, "custom", default_effort)
    result = asyncio.run(service.complete_with_model(model, MESSAGES, max_tokens=64))
    assert result.text == "ok"
    first = json.loads(calls[0].content)
    assert "thinking" in first and "reasoning_effort" in first
    final = json.loads(calls[-1].content)
    for key in ("thinking", "reasoning_effort"):
        if key in expected_last:
            assert final[key] == expected_last[key]
        else:
            assert key not in final


def test_explicit_effort_gateway_fallback_removes_both_only_after_single_attempts_fail(
    settings: Settings,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        payload = json.loads(request.content)
        if "thinking" in payload:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Unsupported parameter: thinking. Use reasoning_effort."
                    }
                },
            )
        if "reasoning_effort" in payload:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Unsupported parameter: reasoning_effort. Use thinking."
                    }
                },
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 12, "custom", "high")
    result = asyncio.run(service.complete_with_model(model, MESSAGES, max_tokens=64))
    assert result.text == "ok"
    payloads = [json.loads(request.content) for request in calls]
    # 先分别只去掉一个字段并保留另一个，两次都被拒绝后才完全不发送思考参数。
    assert any(
        "thinking" in body and "reasoning_effort" not in body for body in payloads
    )
    assert any(
        "reasoning_effort" in body and "thinking" not in body for body in payloads
    )
    assert "thinking" not in payloads[-1]
    assert "reasoning_effort" not in payloads[-1]


def test_gateway_rejecting_token_field_does_not_retry_forever_or_drop_output_limit(
    settings: Settings,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            400,
            json={
                "error": {
                    "message": (
                        "Unsupported parameter: max_tokens. "
                        "Use max_completion_tokens instead."
                    )
                }
            },
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 13, "custom", "high")

    async def run() -> LLMResult:
        return await service.complete_with_model(model, MESSAGES, max_tokens=64)

    with pytest.raises(ServiceError) as exc_info:
        asyncio.run(asyncio.wait_for(run(), timeout=2))
    assert exc_info.value.code == "LLM_REQUEST_INVALID"
    payloads = [json.loads(request.content) for request in calls]
    assert len(payloads) == 2
    assert payloads[0]["max_tokens"] == 64
    assert payloads[1]["max_completion_tokens"] == 64
    assert "max_tokens" not in payloads[1]
    # 不再继续发请求，更不会第三次发送一个完全不设输出上限的请求。
    assert all(
        "max_tokens" in body or "max_completion_tokens" in body for body in payloads
    )


@pytest.mark.parametrize("provider", ["openai", "openrouter", "siliconflow", "custom"])
@pytest.mark.parametrize(
    ("phase_thinking", "phase_effort"),
    [(None, "low"), (False, None)],
)
def test_phase_strategy_does_not_change_other_provider_payloads(
    settings: Settings,
    provider: str,
    phase_thinking: bool | None,
    phase_effort: str | None,
) -> None:
    """默认的 phase 必须保持旧版仅对 DeepSeek 附加参数的行为。"""
    calls: list[httpx.Request] = []
    service = _recording_service(settings, calls)
    model = _model_row(settings, 9, provider, "phase")

    asyncio.run(
        service.complete_with_model(
            model,
            MESSAGES,
            max_tokens=64,
            thinking=phase_thinking,
            reasoning_effort=phase_effort,
            thinking_effort="phase",
        )
    )

    payload = json.loads(calls[0].content)
    assert "thinking" not in payload
    assert "reasoning_effort" not in payload


def test_xiaomi_provider_can_be_created_through_model_api(
    client: TestClient, settings: Settings
) -> None:
    _login(client, settings)
    created = _create_model(
        client,
        "小米 MiMo",
        provider="xiaomi",
        base_url="https://token-plan-cn.xiaomimimo.com/v1",
        model_name="mimo-v2.6-flash",
    )
    assert created["provider"] == "xiaomi"
    assert created["base_url"] == "https://token-plan-cn.xiaomimimo.com/v1"
    assert created["thinking_effort"] == "phase"


@pytest.mark.parametrize(
    ("provider", "base_url", "gear", "phase_thinking", "phase_effort", "expected_type"),
    [
        ("xiaomi", None, "phase", None, None, "disabled"),
        ("xiaomi", None, "phase", True, "low", "enabled"),
        ("xiaomi", None, "phase", False, None, "disabled"),
        ("xiaomi", None, "low", None, None, "enabled"),
        ("xiaomi", None, "max", None, None, "enabled"),
        ("xiaomi", None, "off", None, None, "disabled"),
        # 升级前的 custom 行不改 provider（否则 AAD 密钥失效），仍按域名适配。
        (
            "custom",
            "https://token-plan-cn.xiaomimimo.com/v1",
            "phase",
            True,
            "low",
            "enabled",
        ),
        ("custom", "https://token-plan-cn.xiaomimimo.com/v1", "off", None, None, "disabled"),
    ],
)
def test_xiaomi_payload_uses_documented_thinking_switch_only(
    settings: Settings,
    provider: str,
    base_url: str | None,
    gear: str,
    phase_thinking: bool | None,
    phase_effort: str | None,
    expected_type: str,
) -> None:
    calls: list[httpx.Request] = []
    service = _recording_service(settings, calls)
    model = _model_row(settings, 17, provider, gear)
    if base_url:
        model.base_url = base_url

    result = asyncio.run(
        service.complete_with_model(
            model,
            MESSAGES,
            max_tokens=64,
            thinking=phase_thinking,
            reasoning_effort=phase_effort,
        )
    )

    assert result.text == "ok"
    assert len(calls) == 1
    payload = json.loads(calls[0].content)
    assert payload["thinking"] == {"type": expected_type}
    assert payload["max_completion_tokens"] == 64
    for unsupported in ("reasoning_effort", "max_tokens", "response_format"):
        assert unsupported not in payload


class _TrickleByteStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> Any:
        for _ in range(100):
            await asyncio.sleep(0.01)
            yield b" "

    async def aclose(self) -> None:
        return None


def test_slow_trickle_response_is_aborted_at_total_request_timeout(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每个分片都未超过 read timeout，也不能让整个请求越过配置的墙钟上限。"""
    calls: list[httpx.Request] = []
    monkeypatch.setattr(llm_module, "MIN_REQUEST_TIMEOUT_SECONDS", 0.05)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=_TrickleByteStream(),
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 18, "xiaomi", "phase")
    model.timeout_seconds = 0.05
    started = time.monotonic()
    with pytest.raises(ServiceError) as caught:
        asyncio.run(asyncio.wait_for(service.complete_with_model(model, MESSAGES), timeout=2))
    elapsed = time.monotonic() - started

    assert caught.value.code == "LLM_TIMEOUT"
    assert len(calls) == 1
    assert elapsed < 0.5


class _ChunkedSSEStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], delay: float = 0.0) -> None:
        self.chunks = chunks
        self.delay = delay

    async def __aiter__(self) -> Any:
        for chunk in self.chunks:
            yield chunk
            if self.delay:
                await asyncio.sleep(self.delay)

    async def aclose(self) -> None:
        return None


def _sse_bytes(*events: dict[str, Any]) -> list[bytes]:
    chunks = [
        ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
        for event in events
    ]
    chunks.append(b"data: [DONE]\n\n")
    return chunks


def test_xiaomi_stream_aggregates_deltas_usage_and_ignores_reasoning(
    settings: Settings,
) -> None:
    calls: list[httpx.Request] = []
    stream = _ChunkedSSEStream(
        _sse_bytes(
            {
                "choices": [
                    {
                        "delta": {"content": "  你", "reasoning_content": "不要当成正文"},
                        "finish_reason": None,
                    }
                ]
            },
            {"choices": [{"delta": {"content": "好。"}, "finish_reason": "stop"}]},
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 9,
                    "completion_tokens_details": {"reasoning_tokens": 2},
                },
            },
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            stream=stream,
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 19, "xiaomi", "phase")
    result = asyncio.run(service.complete_with_model(model, MESSAGES, max_tokens=64))

    assert result.text == "你好。"
    assert result.finish_reason == "stop"
    assert result.prompt_tokens == 20
    assert result.completion_tokens == 9
    assert result.reasoning_tokens == 2
    assert len(calls) == 1
    payload = json.loads(calls[0].content)
    assert payload["stream"] is True
    assert payload["thinking"] == {"type": "disabled"}
    for unsupported in ("reasoning_effort", "max_tokens", "response_format"):
        assert unsupported not in payload


def test_xiaomi_stream_survives_longer_than_timeout_while_chunks_keep_arriving(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归生产长章节：单个流式请求总时长超过超时值，但增量从未中断。"""

    monkeypatch.setattr(llm_module, "MIN_REQUEST_TIMEOUT_SECONDS", 0.1)
    calls: list[httpx.Request] = []
    chunks = _sse_bytes(
        {"choices": [{"delta": {"content": "完整"}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": "初稿"}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": "。"}, "finish_reason": "stop"}]},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ChunkedSSEStream(chunks, delay=0.05),
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 20, "xiaomi", "phase")
    model.timeout_seconds = 0.1
    started = time.monotonic()
    result = asyncio.run(
        service.complete_with_model(model, MESSAGES, max_tokens=64)
    )
    elapsed = time.monotonic() - started

    assert result.text == "完整初稿。"
    assert len(calls) == 1
    assert elapsed > 0.1


def test_xiaomi_stream_read_timeout_maps_to_timeout_without_retrying_all_attempts(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_module, "MIN_REQUEST_TIMEOUT_SECONDS", 0.05)
    calls: list[httpx.Request] = []
    chunks = [
        (
            "data: "
            + json.dumps(
                {"choices": [{"delta": {"content": "生成到一半"}, "finish_reason": None}]},
                ensure_ascii=False,
            )
            + "\n\n"
        ).encode("utf-8")
    ]

    class _StallingSSEStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield chunks[0]
            # 真实连接中由 httpx 的空闲 read timeout 产生；传输层异常会被
            # LLMService 归类为 LLM_TIMEOUT。这里模拟同一错误边界。
            raise httpx.ReadTimeout("simulated stream read timeout")

        async def aclose(self) -> None:
            return None

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_StallingSSEStream(),
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 21, "xiaomi", "phase")
    model.timeout_seconds = 0.05
    started = time.monotonic()
    with pytest.raises(ServiceError) as caught:
        asyncio.run(
            asyncio.wait_for(
                service.complete_with_model(model, MESSAGES, max_tokens=64), timeout=2
            )
        )
    elapsed = time.monotonic() - started

    assert caught.value.code == "LLM_TIMEOUT"
    assert len(calls) == 1
    assert elapsed < 0.5


def test_xiaomi_stream_total_ceiling_bounds_endless_keepalive(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_module, "MIN_REQUEST_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(llm_module, "STREAM_TOTAL_TIMEOUT_SECONDS", 0.12)
    calls: list[httpx.Request] = []

    class _KeepaliveSSEStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            for _ in range(100):
                yield b": keep-alive\n\n"
                await asyncio.sleep(0.02)

        async def aclose(self) -> None:
            return None

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_KeepaliveSSEStream(),
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _model_row(settings, 23, "xiaomi", "phase")
    model.timeout_seconds = 0.05
    started = time.monotonic()
    with pytest.raises(ServiceError) as caught:
        asyncio.run(service.complete_with_model(model, MESSAGES, max_tokens=64))
    elapsed = time.monotonic() - started

    assert caught.value.code == "LLM_TIMEOUT"
    assert len(calls) == 1
    assert elapsed < 0.6


def test_xiaomi_stream_status_errors_keep_existing_classification(
    settings: Settings,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=3)
    model = _model_row(settings, 22, "xiaomi", "phase")
    with pytest.raises(ServiceError) as caught:
        asyncio.run(service.complete_with_model(model, MESSAGES, max_tokens=64))

    assert caught.value.code == "LLM_AUTH"
    assert len(calls) == 1


class _RecordingLLM:
    """记录工作器传给 LLMService 的参数，并按预设失败以验证候选顺序。"""

    def __init__(self, fail_before: int) -> None:
        self.fail_before = fail_before
        self.calls: list[dict[str, Any]] = []

    async def complete_with_model(
        self, model: LLMModel, messages: Any, **kwargs: Any
    ) -> LLMResult:
        self.calls.append({"name": model.name, **kwargs})
        if len(self.calls) <= self.fail_before:
            raise ServiceError("UPSTREAM_ERROR", "测试候选用尽")
        return LLMResult(
            text="ok",
            model_id=model.id,
            model_name=model.model_name,
            provider=model.provider,
        )


def test_worker_tries_route_gears_and_overrides_phase_strategy_only_when_explicit(
    client: TestClient, settings: Settings
) -> None:
    _login(client, settings)
    automatic = _create_model(client, "自动挡")
    high = _create_model(client, "高挡", thinking_effort="high")
    low = _create_model(client, "低挡", thinking_effort="low")
    response = client.put(
        "/api/routes",
        headers=H,
        json={
            "routes": {
                "planner": [
                    {"model_id": automatic["id"], "thinking_effort": "inherit"},
                    {"model_id": high["id"], "thinking_effort": "high"},
                    {"model_id": low["id"], "thinking_effort": "inherit"},
                    {"model_id": high["id"], "thinking_effort": "off"},
                ]
            }
        },
    )
    assert response.status_code == 200, response.text

    recorder = _RecordingLLM(fail_before=3)
    worker = object.__new__(JobWorker)
    worker.llm = recorder
    worker.session_factory = client.app.state.session_factory

    result = asyncio.run(
        worker._llm(  # type: ignore[arg-type]
            "planner",
            MESSAGES,
            mock_kind="test",
            reasoning_effort="low",
        )
    )
    assert result.text == "ok"
    assert [(call["name"], call["thinking_effort"]) for call in recorder.calls] == [
        ("自动挡", "phase"),
        ("高挡", "high"),
        ("低挡", "low"),
        ("高挡", "off"),
    ]
    # phase 保留内置的分阶段低思考；明确挡位时不再叠加内置值。
    assert recorder.calls[0]["reasoning_effort"] == "low"
    assert recorder.calls[0]["thinking"] is None
    for call in recorder.calls[1:]:
        assert call["reasoning_effort"] is None
        assert call["thinking"] is None


def test_migrate_legacy_thinking_effort_columns_and_route_unique_constraint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "legacy-thinking.db"
    engine = create_engine("sqlite:///" + db_path.as_posix())
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        first = LLMModel(
            name="旧模型甲",
            provider="mock",
            base_url="https://ignored.example",
            model_name="",
            key_hint="",
            context_window=32768,
            max_output_tokens=4096,
            temperature=0.7,
            timeout_seconds=120,
            enabled=True,
        )
        second = LLMModel(
            name="旧模型乙",
            provider="mock",
            base_url="https://ignored.example",
            model_name="",
            key_hint="",
            context_window=32768,
            max_output_tokens=4096,
            temperature=0.7,
            timeout_seconds=120,
            enabled=True,
        )
        db.add_all([first, second])
        db.commit()
        first_id, second_id = first.id, second.id

    # 还原上一版本的 llm_models 和 role_routes 表结构，并写入旧路由。
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE role_routes")
        conn.exec_driver_sql(
            """
            CREATE TABLE role_routes (
                id INTEGER NOT NULL PRIMARY KEY,
                role VARCHAR(30) NOT NULL,
                model_id INTEGER NOT NULL,
                priority INTEGER NOT NULL,
                FOREIGN KEY(model_id) REFERENCES llm_models (id) ON DELETE CASCADE,
                CONSTRAINT uq_role_model UNIQUE (role, model_id)
            )
            """
        )
        conn.exec_driver_sql("CREATE INDEX ix_role_routes_role ON role_routes (role)")
        conn.exec_driver_sql(
            "INSERT INTO role_routes (role, model_id, priority) VALUES "
            "('planner', :first, 1), ('planner', :second, 2)",
            {"first": first_id, "second": second_id},
        )
        conn.exec_driver_sql("ALTER TABLE llm_models DROP COLUMN thinking_effort")

    legacy_inspector = inspect(engine)
    assert "thinking_effort" not in {
        column["name"] for column in legacy_inspector.get_columns("llm_models")
    }
    assert "thinking_effort" not in {
        column["name"] for column in legacy_inspector.get_columns("role_routes")
    }

    # 模拟重建进行到 RENAME 后进程失败：显式 SQLite 事务应完整回滚，旧路由仍可读，
    # 且下一次启动无需人工清理 role_routes_legacy 就能自动重试成功。
    original_rebuild_sql = db_module._ROLE_ROUTES_REBUILD_SQL
    monkeypatch.setattr(
        db_module,
        "_ROLE_ROUTES_REBUILD_SQL",
        (original_rebuild_sql[0], "SELECT * FROM table_that_does_not_exist"),
    )
    with pytest.raises(sqlite3.OperationalError):
        init_db(engine)
    interrupted_inspector = inspect(engine)
    assert "role_routes_legacy" not in interrupted_inspector.get_table_names()
    assert "thinking_effort" not in {
        column["name"] for column in interrupted_inspector.get_columns("role_routes")
    }
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT role, model_id, priority FROM role_routes ORDER BY priority")
        ).all() == [
            ("planner", first_id, 1),
            ("planner", second_id, 2),
        ]

    monkeypatch.setattr(db_module, "_ROLE_ROUTES_REBUILD_SQL", original_rebuild_sql)
    init_db(engine)
    init_db(engine)  # 幂等：重复启动不丢路由也不重建表。
    migrated_inspector = inspect(engine)
    assert "thinking_effort" in {
        column["name"] for column in migrated_inspector.get_columns("llm_models")
    }
    route_columns = {
        column["name"] for column in migrated_inspector.get_columns("role_routes")
    }
    assert "thinking_effort" in route_columns
    assert "role_routes_legacy" not in migrated_inspector.get_table_names()

    init_db(engine)
    with Session(engine) as db:
        rows = db.execute(
            text(
                "SELECT role, model_id, priority, thinking_effort "
                "FROM role_routes ORDER BY priority"
            )
        ).all()
        assert rows == [
            ("planner", first_id, 1, "inherit"),
            ("planner", second_id, 2, "inherit"),
        ]
        models = db.query(LLMModel).order_by(LLMModel.id).all()
        assert [model.thinking_effort for model in models] == ["phase", "phase"]
        candidates = resolve_route_candidates(db, "planner")
        assert [(item.model.id, item.thinking_effort) for item in candidates] == [
            (first_id, "phase"),
            (second_id, "phase"),
        ]

        # 新约束允许同一模型在同一角色使用不同挡位，但拒绝完全相同的重复条目。
        db.add(RoleRoute(role="planner", model_id=first_id, priority=3, thinking_effort="high"))
        db.commit()
        db.add(RoleRoute(role="planner", model_id=first_id, priority=4, thinking_effort="high"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    engine.dispose()
