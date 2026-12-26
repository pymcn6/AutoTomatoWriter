"""M-04 回归测试：模型地址策略、改目的地强制重填 Key、绑定密文与旧密文迁移。

全部使用临时目录、临时数据库与 httpx.MockTransport，不访问真实网络或生产数据。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.bootstrap import initial_code_path
from app.config import Settings
from app.errors import ServiceError
from app.main import create_app
from app.models import LLMModel
from app.security import SecretBox
from app.services.llm import LLMService
from app.services.model_security import (
    MODEL_KEY_TOKEN_PREFIX,
    BoundModelKeyBox,
    ModelKeyError,
    ModelURLPolicyError,
    canonical_model_base_url,
    migrate_legacy_model_keys,
    same_model_destination,
    upgrade_model_key_row,
    validate_model_base_url,
)

H = {"X-Requested-With": "AutoTomatoWriter"}
NEW_CODE = "Tomato-Model-Security-2026!"
MESSAGES = [{"role": "user", "content": "请只回复：连接正常"}]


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


def _error(response: httpx.Response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}, body
    error = body["error"]
    assert set(error) == {"code", "message", "extra"}, error
    assert isinstance(error["message"], str) and error["message"]
    return error


def _post_model(client: TestClient, **overrides: Any):
    payload: dict[str, Any] = {
        "name": "测试模型",
        "provider": "custom",
        "base_url": "https://api.example.com/v1",
        "model_name": "model-a",
        "api_key": "sk-api-secret-123456",
    }
    payload.update(overrides)
    return client.post("/api/models", headers=H, json=payload)


def _row(client: TestClient, model_id: int) -> LLMModel:
    with client.app.state.session_factory() as db:
        row = db.get(LLMModel, model_id)
        assert row is not None
        db.expunge(row)
    return row


def _assert_bound_key(
    settings: Settings,
    token: str | None,
    plaintext: str,
    *,
    model_id: int,
    provider: str,
    base_url: str,
) -> None:
    assert token and token.startswith(MODEL_KEY_TOKEN_PREFIX)
    assert plaintext not in token
    box = BoundModelKeyBox(settings.master_key_path)
    assert (
        box.decrypt(token, model_id=model_id, provider=provider, base_url=base_url)
        == plaintext
    )


def _model_row(**overrides: Any) -> LLMModel:
    values: dict[str, Any] = {
        "name": "模型行",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model_name": "deepseek-chat",
        "api_key_encrypted": None,
        "key_hint": "",
        "context_window": 32768,
        "max_output_tokens": 4096,
        "temperature": 0.8,
        "timeout_seconds": 120,
        "enabled": True,
    }
    values.update(overrides)
    return LLMModel(**values)


def _runtime_model(
    settings: Settings,
    *,
    token: str | None = None,
    model_id: int = 7,
    provider: str = "custom",
    base_url: str = "https://api.example.com/v1",
    legacy_key: str = "sk-runtime-legacy-123456",
) -> LLMModel:
    if token is None:
        token = SecretBox(settings.master_key_path).encrypt(legacy_key)
    return _model_row(
        id=model_id,
        name="运行时模型",
        provider=provider,
        base_url=base_url,
        model_name="runtime-model",
        api_key_encrypted=token,
        max_output_tokens=256,
        timeout_seconds=30,
    )


def _recording_transport(calls: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "连接正常"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    return httpx.MockTransport(handler)


def test_deepseek_planning_options_and_reasoning_usage_are_recorded(settings: Settings) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{\"ok\": true}"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 20,
                    "completion_tokens_details": {"reasoning_tokens": 7},
                },
            },
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _runtime_model(
        settings,
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
    )
    result = asyncio.run(
        service.complete_with_model(
            model,
            MESSAGES,
            thinking=False,
            reasoning_effort="low",
        )
    )
    payload = json.loads(requests[0].content)
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["reasoning_effort"] == "low"
    assert result.finish_reason == "stop"
    assert result.reasoning_tokens == 7


def test_deepseek_planning_option_compatibility_falls_back_when_gateway_rejects_it(
    settings: Settings,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: thinking"}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "{\"ok\": true}"}, "finish_reason": "stop"}]},
        )

    service = LLMService(settings, transport=httpx.MockTransport(handler), tries=1)
    model = _runtime_model(
        settings,
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
    )
    result = asyncio.run(service.complete_with_model(model, MESSAGES, thinking=False))
    assert result.text == '{"ok": true}'
    assert len(requests) == 2
    assert "thinking" in json.loads(requests[0].content)
    assert "thinking" not in json.loads(requests[1].content)


# --------------------------------------------------------------------------- #
# 纯 URL 策略
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1",
        "https://api.example.com:8443/v1/chat",
        "https://localhost/v1",
        "https://127.0.0.1/v1",
        "https://[::1]:8443/v1",
        "http://localhost:11434/v1",
        "http://LOCALHOST:11434/v1",
        "http://localhost.:11434/v1",
        "http://127.0.0.1:11434/v1",
        "http://127.1.2.3:8080/v1",
        "http://[::1]:11434/v1",
        "http://[0:0:0:0:0:0:0:1]:11434/v1",
        "http://[::ffff:127.0.0.1]:11434/v1",
        "http://[::ffff:7f00:1]:11434/v1",
    ],
)
def test_url_policy_accepts_https_and_loopback_http(url: str) -> None:
    assert validate_model_base_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "http://api.openai.com/v1",
        "http://192.168.1.10:11434/v1",
        "http://10.0.0.8:8000/v1",
        "http://0.0.0.0:11434/v1",
        "http://[::]:11434/v1",
        "http://[::ffff:192.168.1.10]:11434/v1",
        "http://localhost@evil.example/v1",
        "http://user:pass@localhost:11434/v1",
        "http://localhost:80@evil.example/v1",
        "http://@localhost/v1",
        "https://user:pass@api.example.com/v1",
        "https://api.example.com@evil.example/v1",
        "http://127.0.0.1.evil.example/v1",
        "http://localhost.evil.example/v1",
        "http://evil-localhost.example/v1",
        "http://localhostevil.example/v1",
        "http://127.0.0.1%2eevil.example/v1",
        "http://127.0.0.1%40evil.example/v1",
        "http://localhost\\@evil.example/v1",
        "http://evil.example\\@localhost/v1",
        "http://localhost:abc/v1",
        "http://localhost:99999/v1",
        "http://localhost:0/v1",
        "http://localhost:/v1",
        "https://api.example.com:-1/v1",
        "http://[::1]:bad/v1",
        "http://[::1]:/v1",
        "http://localhost:80:80/v1",
        "http://[::1/v1",
        "http://[::1%25lo]:11434/v1",
        "http:///v1",
        "http://",
        "https://",
        "http://:8080/v1",
        "http:localhost/v1",
        "//localhost/v1",
        "localhost:11434/v1",
        "ftp://localhost/v1",
        "file:///etc/passwd",
        "ws://localhost/v1",
        "wss://localhost/v1",
        "gopher://localhost/v1",
        "mock://local",
        "javascript:alert(1)",
        "data:text/plain,hello",
        "http://2130706433/v1",
        "http://0x7f000001/v1",
        "http://0177.0.0.1/v1",
        "http://127.1/v1",
        "https://api.example.com/v1\nX-Injected: 1",
        "https://api.example.com /v1",
        "https://api.example.com:443:443/v1",
    ],
)
def test_url_policy_rejects_unsafe_and_malformed_urls(url: str) -> None:
    with pytest.raises(ModelURLPolicyError):
        validate_model_base_url(url)


def test_url_policy_lan_http_error_suggests_https_or_local_tunnel() -> None:
    with pytest.raises(ModelURLPolicyError) as exc_info:
        validate_model_base_url("http://192.168.1.50:11434/v1")
    message = str(exc_info.value)
    assert "https://" in message
    assert "隧道" in message
    assert "127.0.0.1" in message
    # 不存在绕过开关；错误信息也不回显完整输入。
    assert "192.168.1.50" not in message


def test_canonical_destination_equality_and_differences() -> None:
    assert canonical_model_base_url("https://API.Example.com:443/v1/") == "https://api.example.com/v1"
    assert canonical_model_base_url("http://LOCALHOST:80/v1/") == "http://localhost/v1"
    assert canonical_model_base_url("http://[0:0:0:0:0:0:0:1]:80/v1/") == "http://[::1]/v1"
    assert canonical_model_base_url("https://api.example.com/") == "https://api.example.com"
    assert same_model_destination(
        "DeepSeek", "https://API.DeepSeek.com:443/v1/", "deepseek", "https://api.deepseek.com/v1"
    )
    assert not same_model_destination(
        "deepseek", "https://api.deepseek.com/v1", "openai", "https://api.deepseek.com/v1"
    )
    assert not same_model_destination(
        "custom", "https://api.example.com/v1", "custom", "https://api.example.com/v2"
    )
    assert not same_model_destination(
        "custom", "https://api.example.com/v1", "custom", "https://api.example.com:8443/v1"
    )
    assert not same_model_destination(
        "custom", "https://api.example.com/v1", "custom", "https://api.example.com/v1?x=1"
    )
    assert not same_model_destination(
        "custom", "https://api.example.com/v1", "custom", "https://api.example.com.evil.test/v1"
    )
    # 任一旧地址不合规都不能被当作“同一目的地”保留 Key。
    assert not same_model_destination(
        "custom", "http://api.example.com/v1", "custom", "https://api.example.com/v1"
    )
    assert not same_model_destination(
        "custom", "https://user:pass@api.example.com/v1", "custom", "https://api.example.com/v1"
    )


# --------------------------------------------------------------------------- #
# 绑定盒：版本前缀、AAD 与旧 Fernet 兼容
# --------------------------------------------------------------------------- #


def test_bound_token_roundtrip_prefix_and_random_nonce(tmp_path: Path) -> None:
    box = BoundModelKeyBox(tmp_path / "master.key")
    context = {"model_id": 1, "provider": "deepseek", "base_url": "https://api.deepseek.com/v1"}
    first = box.encrypt("sk-bound-secret-123456", **context)
    second = box.encrypt("sk-bound-secret-123456", **context)
    assert first and second and first != second
    assert first.startswith(MODEL_KEY_TOKEN_PREFIX)
    assert "sk-bound-secret-123456" not in first
    assert box.is_bound_token(first) and not box.is_bound_token("gAAAA-old")
    assert box.decrypt(first, **context) == "sk-bound-secret-123456"
    assert box.decrypt(second, **context) == "sk-bound-secret-123456"
    # 规范化等价的目的地（大小写、默认端口、结尾斜杠）仍可解密；新写入本身会存规范化形式。
    assert (
        box.decrypt(
            first,
            model_id=1,
            provider="DEEPSEEK",
            base_url="https://API.DeepSeek.com:443/v1/",
        )
        == "sk-bound-secret-123456"
    )
    assert box.encrypt(None, **context) is None
    assert box.encrypt("", **context) is None


def test_bound_token_rejects_wrong_row_provider_or_url(tmp_path: Path) -> None:
    box = BoundModelKeyBox(tmp_path / "master.key")
    token = box.encrypt(
        "sk-bound-secret-123456",
        model_id=1,
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
    )
    assert token
    wrong_contexts = [
        {"model_id": 2, "provider": "deepseek", "base_url": "https://api.deepseek.com/v1"},
        {"model_id": 1, "provider": "openai", "base_url": "https://api.deepseek.com/v1"},
        {"model_id": 1, "provider": "deepseek", "base_url": "https://evil.example/v1"},
        {"model_id": 1, "provider": "deepseek", "base_url": "https://api.deepseek.com/v2"},
        {"model_id": 1, "provider": "deepseek", "base_url": "https://api.deepseek.com:8443/v1"},
        {"model_id": 1, "provider": "deepseek", "base_url": "https://api.deepseek.com/v1?x=1"},
    ]
    for context in wrong_contexts:
        with pytest.raises(ModelKeyError):
            box.decrypt(token, **context)
    # 把 A 行密文原样移植到 B 行（即使 B 行其余内容一样）也不能解密。
    other_row_token = box.encrypt(
        "sk-b-secret", model_id=2, provider="deepseek", base_url="https://api.deepseek.com/v1"
    )
    with pytest.raises(ModelKeyError):
        box.decrypt(other_row_token, model_id=1, provider="deepseek", base_url="https://api.deepseek.com/v1")
    with pytest.raises(ModelKeyError):
        box.decrypt(token, model_id=3, provider="deepseek", base_url="https://api.deepseek.com/v1")


def test_bound_token_tamper_separation_and_legacy_compatibility(tmp_path: Path) -> None:
    key_path = tmp_path / "master.key"
    box = BoundModelKeyBox(key_path)
    context = {"model_id": 4, "provider": "custom", "base_url": "https://api.example.com/v1"}
    token = box.encrypt("sk-token-secret-123456", **context)
    assert token
    # 新密文不是 Fernet 密文：直接 SecretBox.decrypt 必须失败，不能悄悄降级。
    with pytest.raises(RuntimeError):
        SecretBox(key_path).decrypt(token)
    body = token[len(MODEL_KEY_TOKEN_PREFIX) :]
    flipped = ("A" if body[len(body) // 2] != "A" else "B")
    tampered = MODEL_KEY_TOKEN_PREFIX + body[: len(body) // 2] + flipped + body[len(body) // 2 + 1 :]
    with pytest.raises(ModelKeyError):
        box.decrypt(tampered, **context)
    for broken in (MODEL_KEY_TOKEN_PREFIX, MODEL_KEY_TOKEN_PREFIX + "!!!", MODEL_KEY_TOKEN_PREFIX + body[:-2]):
        with pytest.raises(ModelKeyError):
            box.decrypt(broken, **context)
    # 拿掉绑定前缀也不能把新密文当旧格式解。
    with pytest.raises(ModelKeyError):
        box.decrypt(body, **context)
    # 旧版 Fernet 仍可兼容读取，但仅在 allow_legacy=True 时。
    legacy = SecretBox(key_path).encrypt("sk-legacy-secret-123456")
    assert legacy and legacy.startswith("gAAAA")
    assert box.decrypt(legacy, **context) == "sk-legacy-secret-123456"
    with pytest.raises(ModelKeyError):
        box.decrypt(legacy, allow_legacy=False, **context)
    # 不同 master.key 无法解密绑定密文。
    other_box = BoundModelKeyBox(tmp_path / "other-master.key")
    with pytest.raises(ModelKeyError):
        other_box.decrypt(token, **context)


# --------------------------------------------------------------------------- #
# 旧密文迁移
# --------------------------------------------------------------------------- #


def test_migration_upgrades_legacy_tokens_idempotently(
    db_session, settings: Settings
) -> None:
    legacy_box = SecretBox(settings.master_key_path)
    secret_a = "sk-legacy-deepseek-111111"
    secret_b = "sk-legacy-openai-222222"
    row_a = _model_row(
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key_encrypted=legacy_box.encrypt(secret_a),
    )
    # 老数据可能保留结尾斜杠；绑定 AAD 使用规范化目的地，不破坏这类旧行。
    row_b = _model_row(
        provider="openai",
        base_url="https://api.openai.com/v1/",
        model_name="gpt-4o-mini",
        api_key_encrypted=legacy_box.encrypt(secret_b),
    )
    row_mock = _model_row(provider="mock", base_url="mock://local", model_name="mock-writer")
    row_no_key = _model_row(provider="custom", base_url="https://api.example.com/v1")
    db_session.add_all([row_a, row_b, row_mock, row_no_key])
    db_session.commit()
    id_a, id_b = row_a.id, row_b.id
    old_a, old_b = row_a.api_key_encrypted, row_b.api_key_encrypted

    report = migrate_legacy_model_keys(db_session, settings)
    assert report.migrated == 2
    assert report.failed == ()
    db_session.expire_all()
    migrated_a = db_session.get(LLMModel, id_a)
    migrated_b = db_session.get(LLMModel, id_b)
    assert migrated_a and migrated_b
    assert migrated_a.api_key_encrypted and migrated_a.api_key_encrypted.startswith(MODEL_KEY_TOKEN_PREFIX)
    assert migrated_b.api_key_encrypted and migrated_b.api_key_encrypted.startswith(MODEL_KEY_TOKEN_PREFIX)
    assert migrated_a.api_key_encrypted != old_a and migrated_b.api_key_encrypted != old_b
    box = BoundModelKeyBox(settings.master_key_path)
    assert (
        box.decrypt(
            migrated_a.api_key_encrypted,
            model_id=id_a,
            provider="deepseek",
            base_url="https://api.deepseek.com/v1",
        )
        == secret_a
    )
    assert (
        box.decrypt(
            migrated_b.api_key_encrypted,
            model_id=id_b,
            provider="openai",
            base_url="https://api.openai.com/v1/",
        )
        == secret_b
    )
    tokens_after_first = (migrated_a.api_key_encrypted, migrated_b.api_key_encrypted)

    second = migrate_legacy_model_keys(db_session, settings)
    assert second.migrated == 0
    assert second.already_bound == 2
    assert second.failed == ()
    db_session.expire_all()
    assert db_session.get(LLMModel, id_a).api_key_encrypted == tokens_after_first[0]
    assert db_session.get(LLMModel, id_b).api_key_encrypted == tokens_after_first[1]


def test_upgrade_single_row_is_idempotent(db_session, settings: Settings) -> None:
    legacy = SecretBox(settings.master_key_path).encrypt("sk-legacy-row-333333")
    row = _model_row(provider="custom", base_url="https://api.example.com/v1", api_key_encrypted=legacy)
    db_session.add(row)
    db_session.commit()
    assert upgrade_model_key_row(row, settings) is True
    db_session.commit()
    token = row.api_key_encrypted
    assert token and token.startswith(MODEL_KEY_TOKEN_PREFIX)
    box = BoundModelKeyBox(settings.master_key_path)
    assert (
        box.decrypt(token, model_id=row.id, provider="custom", base_url="https://api.example.com/v1")
        == "sk-legacy-row-333333"
    )
    db_session.refresh(row)
    assert upgrade_model_key_row(row, settings) is False
    db_session.commit()
    assert row.api_key_encrypted == token


def test_migration_preserves_bad_rows_and_does_not_launder_bound_tokens(
    db_session, settings: Settings
) -> None:
    legacy = SecretBox(settings.master_key_path)
    broken = _model_row(
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key_encrypted="not-a-valid-fernet-token",
    )
    insecure = _model_row(
        provider="custom",
        base_url="http://192.168.1.50:11434/v1",
        api_key_encrypted=legacy.encrypt("sk-ins-lan-444444"),
    )
    db_session.add_all([broken, insecure])
    db_session.commit()
    broken_id, insecure_id = broken.id, insecure.id
    broken_token, insecure_token = broken.api_key_encrypted, insecure.api_key_encrypted

    report = migrate_legacy_model_keys(db_session, settings)
    assert report.migrated == 0
    assert set(report.failed) == {broken_id, insecure_id}
    db_session.expire_all()
    assert db_session.get(LLMModel, broken_id).api_key_encrypted == broken_token
    assert db_session.get(LLMModel, insecure_id).api_key_encrypted == insecure_token

    # 把已绑定到 A 行的密文复制给 B 行：迁移不得重新加密或“洗白”成 B 行可用。
    box = BoundModelKeyBox(settings.master_key_path)
    row_a = _model_row(provider="deepseek", base_url="https://api.deepseek.com/v1")
    db_session.add(row_a)
    db_session.flush()
    id_a = row_a.id
    token_a = box.encrypt(
        "sk-row-a-secret", model_id=id_a, provider="deepseek", base_url="https://api.deepseek.com/v1"
    )
    row_a.api_key_encrypted = token_a
    row_b = _model_row(
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key_encrypted=token_a,
    )
    db_session.add(row_b)
    db_session.commit()
    id_b = row_b.id
    report2 = migrate_legacy_model_keys(db_session, settings)
    assert report2.migrated == 0
    assert report2.already_bound == 2
    db_session.expire_all()
    assert db_session.get(LLMModel, id_a).api_key_encrypted == token_a
    assert db_session.get(LLMModel, id_b).api_key_encrypted == token_a
    with pytest.raises(ModelKeyError):
        box.decrypt(token_a, model_id=id_b, provider="deepseek", base_url="https://api.deepseek.com/v1")


# --------------------------------------------------------------------------- #
# API：创建 / PATCH 与懒迁移
# --------------------------------------------------------------------------- #


def test_create_model_rejects_unsafe_urls_and_binds_safe_targets(
    client: TestClient, settings: Settings
) -> None:
    _login(client, settings)
    for index, bad_url in enumerate(
        [
            "http://api.example.com/v1",
            "http://192.168.1.20:8000/v1",
            "http://localhost@evil.example/v1",
            "http://127.0.0.1.evil.example/v1",
            "http://localhost:bad/v1",
            "ftp://localhost/v1",
            "https://user:pass@api.example.com/v1",
        ]
    ):
        response = _post_model(client, name=f"坏地址-{index}", base_url=bad_url)
        assert response.status_code == 400, (bad_url, response.text)
        assert _error(response)["code"] == "INVALID_MODEL_CONFIG"
    assert client.get("/api/models").json() == []

    safe_cases = [
        ("本地 IPv4", "custom", "http://127.0.0.1:11434/v1", "llama3", "sk-loopback-v4-secret"),
        ("本地 IPv6", "custom", "http://[::1]:11434/v1", "llama3", "sk-loopback-v6-secret"),
        ("HTTPS 云端", "custom", "https://api.example.com/v1", "model-a", "sk-https-secret"),
    ]
    for name, provider, base_url, model_name, secret in safe_cases:
        response = _post_model(
            client, name=name, provider=provider, base_url=base_url, model_name=model_name, api_key=secret
        )
        assert response.status_code == 201, response.text
        assert secret not in response.text
        body = response.json()
        assert body["base_url"] == base_url
        row = _row(client, body["id"])
        _assert_bound_key(
            settings, row.api_key_encrypted, secret,
            model_id=body["id"], provider=provider, base_url=base_url,
        )
        with pytest.raises(RuntimeError):
            SecretBox(settings.master_key_path).decrypt(row.api_key_encrypted)

    mock_response = _post_model(
        client,
        name="模拟不受地址策略影响",
        provider="mock",
        base_url="http://192.168.1.99/ignored",
        model_name="",
        api_key=None,
    )
    assert mock_response.status_code == 201, mock_response.text
    mock_body = mock_response.json()
    assert mock_body["provider"] == "mock" and mock_body["base_url"] == "mock://local"
    assert mock_body["has_key"] is False and mock_body["key_hint"] == ""
    assert _row(client, mock_body["id"]).api_key_encrypted is None


def test_patch_requires_new_key_when_destination_changes(
    client: TestClient, settings: Settings
) -> None:
    _login(client, settings)
    secret_1 = "sk-api-secret-123456"
    created = _post_model(
        client, name="DeepSeek 主力", provider="deepseek",
        base_url="https://api.deepseek.com/v1", model_name="deepseek-chat", api_key=secret_1,
    )
    assert created.status_code == 201, created.text
    model_id = created.json()["id"]
    row = _row(client, model_id)
    token_1 = row.api_key_encrypted
    assert token_1
    box = BoundModelKeyBox(settings.master_key_path)

    # 未提供 base_url/provider：仅改名、改模型名、改参数可以保留旧 Key。
    renamed = client.patch(
        f"/api/models/{model_id}",
        headers=H,
        json={"name": "DeepSeek 备用", "model_name": "deepseek-reasoner", "temperature": 1.1, "api_key": ""},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["has_key"] is True and renamed.json()["key_hint"] == created.json()["key_hint"]
    assert _row(client, model_id).api_key_encrypted == token_1
    assert box.decrypt(token_1, model_id=model_id, provider="deepseek", base_url="https://api.deepseek.com/v1") == secret_1

    # 显式传相同的 provider 且不传 base_url：仍按当前 provider 保留自定义/当前地址，不应误判为切换。
    same_provider = client.patch(
        f"/api/models/{model_id}", headers=H, json={"provider": "deepseek", "temperature": 0.6}
    )
    assert same_provider.status_code == 200, same_provider.text
    assert same_provider.json()["base_url"] == "https://api.deepseek.com/v1"
    assert _row(client, model_id).api_key_encrypted == token_1

    # 传入规范化后同一目的地（大写主机、默认端口、结尾斜杠）：允许保留 Key，绑定仍可解。
    same_destination = client.patch(
        f"/api/models/{model_id}", headers=H, json={"base_url": "https://API.DeepSeek.com:443/v1/"}
    )
    assert same_destination.status_code == 200, same_destination.text
    assert same_destination.json()["base_url"] == "https://API.DeepSeek.com:443/v1"
    assert _row(client, model_id).api_key_encrypted == token_1
    current_base = same_destination.json()["base_url"]
    assert box.decrypt(token_1, model_id=model_id, provider="deepseek", base_url=current_base) == secret_1

    # 修改 base_url 但保留旧 Key / 传空 Key：400 MODEL_KEY_REQUIRED，且原行不被修改。
    for payload in (
        {"base_url": "https://api.deepseek.com/v2"},
        {"base_url": "https://api.deepseek.com/v2", "api_key": ""},
        {"base_url": "https://api.deepseek.com/v2", "api_key": "   "},
    ):
        rejected = client.patch(f"/api/models/{model_id}", headers=H, json=payload)
        assert rejected.status_code == 400, rejected.text
        error = _error(rejected)
        assert error["code"] == "MODEL_KEY_REQUIRED"
        assert "重新填写" in error["message"] and "API Key" in error["message"]
        row = _row(client, model_id)
        assert row.base_url == current_base and row.api_key_encrypted == token_1
        assert box.decrypt(token_1, model_id=model_id, provider="deepseek", base_url=current_base) == secret_1

    # 改 provider 不填 base_url（回退到该 provider 预设）也必须重填。
    switch_attempt = client.patch(
        f"/api/models/{model_id}", headers=H, json={"provider": "openai", "model_name": "gpt-4o-mini"}
    )
    assert switch_attempt.status_code == 400 and _error(switch_attempt)["code"] == "MODEL_KEY_REQUIRED"
    # provider 改了，即使 base_url 填回旧值也不等于同一目的地。
    switch_same_url = client.patch(
        f"/api/models/{model_id}",
        headers=H,
        json={"provider": "openai", "model_name": "gpt-4o-mini", "base_url": current_base},
    )
    assert switch_same_url.status_code == 400 and _error(switch_same_url)["code"] == "MODEL_KEY_REQUIRED"
    row = _row(client, model_id)
    assert row.provider == "deepseek" and row.base_url == current_base and row.api_key_encrypted == token_1

    # 改 base_url 且重填 Key：新密文绑定新目的地，旧密文与新上下文互相不可解。
    secret_2 = "sk-new-destination-654321"
    moved = client.patch(
        f"/api/models/{model_id}",
        headers=H,
        json={"base_url": "https://api.deepseek.com/v2", "api_key": secret_2},
    )
    assert moved.status_code == 200, moved.text
    assert secret_2 not in moved.text and moved.json()["base_url"] == "https://api.deepseek.com/v2"
    row = _row(client, model_id)
    token_2 = row.api_key_encrypted
    assert token_2 and token_2 != token_1 and token_2.startswith(MODEL_KEY_TOKEN_PREFIX)
    assert box.decrypt(token_2, model_id=model_id, provider="deepseek", base_url="https://api.deepseek.com/v2") == secret_2
    with pytest.raises(ModelKeyError):
        box.decrypt(token_1, model_id=model_id, provider="deepseek", base_url="https://api.deepseek.com/v2")
    with pytest.raises(ModelKeyError):
        box.decrypt(token_2, model_id=model_id, provider="deepseek", base_url=current_base)

    # 改 provider 且重填 Key：重新绑定 provider；同一 base_url 不再能用旧 Key 解。
    secret_3 = "sk-openai-rotated-777777"
    switched = client.patch(
        f"/api/models/{model_id}",
        headers=H,
        json={
            "provider": "openai",
            "model_name": "gpt-4o-mini",
            "base_url": "https://api.deepseek.com/v2",
            "api_key": secret_3,
        },
    )
    assert switched.status_code == 200, switched.text
    row = _row(client, model_id)
    token_3 = row.api_key_encrypted
    assert row.provider == "openai" and token_3 and token_3 != token_2
    assert box.decrypt(token_3, model_id=model_id, provider="openai", base_url="https://api.deepseek.com/v2") == secret_3
    with pytest.raises(ModelKeyError):
        box.decrypt(token_3, model_id=model_id, provider="deepseek", base_url="https://api.deepseek.com/v2")

    # 已是该 provider 时只改参数/再次显式传同 provider，不重置当前自定义地址、不要求重填。
    retained = client.patch(
        f"/api/models/{model_id}", headers=H, json={"provider": "openai", "temperature": 0.4}
    )
    assert retained.status_code == 200, retained.text
    assert retained.json()["base_url"] == "https://api.deepseek.com/v2"
    assert _row(client, model_id).api_key_encrypted == token_3

    # 改成非本机明文 HTTP：即使同时重填 Key 也直接拒绝，原行不被修改。
    for bad_payload in (
        {"base_url": "http://192.168.1.30:11434/v1"},
        {"base_url": "http://192.168.1.30:11434/v1", "api_key": "sk-evil-new-key-000000"},
        {"base_url": "http://localhost@evil.example/v1", "api_key": "sk-evil-new-key-000000"},
    ):
        bad = client.patch(f"/api/models/{model_id}", headers=H, json=bad_payload)
        assert bad.status_code == 400, bad.text
        assert _error(bad)["code"] == "INVALID_MODEL_CONFIG"
        row = _row(client, model_id)
        assert row.provider == "openai" and row.base_url == "https://api.deepseek.com/v2"
        assert row.api_key_encrypted == token_3


def test_patch_to_mock_and_back_to_real_requires_key(
    client: TestClient, settings: Settings
) -> None:
    _login(client, settings)
    created = _post_model(client, name="切模拟", provider="deepseek", model_name="deepseek-chat")
    assert created.status_code == 201, created.text
    model_id = created.json()["id"]
    token = _row(client, model_id).api_key_encrypted
    assert token

    to_mock = client.patch(f"/api/models/{model_id}", headers=H, json={"provider": "mock"})
    assert to_mock.status_code == 200, to_mock.text
    body = to_mock.json()
    assert body["provider"] == "mock" and body["base_url"] == "mock://local"
    assert body["has_key"] is False and body["key_hint"] == ""
    assert _row(client, model_id).api_key_encrypted is None

    back_without_key = client.patch(
        f"/api/models/{model_id}", headers=H, json={"provider": "deepseek", "model_name": "deepseek-chat"}
    )
    assert back_without_key.status_code == 400
    assert _error(back_without_key)["code"] == "MODEL_KEY_REQUIRED"
    row = _row(client, model_id)
    assert row.provider == "mock" and row.api_key_encrypted is None

    secret = "sk-back-to-real-888888"
    back = client.patch(
        f"/api/models/{model_id}",
        headers=H,
        json={"provider": "deepseek", "model_name": "deepseek-chat", "api_key": secret},
    )
    assert back.status_code == 200, back.text
    row = _row(client, model_id)
    assert row.provider == "deepseek" and row.base_url == "https://api.deepseek.com/v1"
    _assert_bound_key(
        settings, row.api_key_encrypted, secret,
        model_id=model_id, provider="deepseek", base_url="https://api.deepseek.com/v1",
    )


def test_list_models_lazily_migrates_legacy_fernet_token(
    client: TestClient, settings: Settings
) -> None:
    _login(client, settings)
    secret = "sk-legacy-list-secret-999999"
    created = _post_model(
        client, name="待迁移模型", provider="openai",
        base_url="https://api.openai.com/v1", model_name="gpt-4o-mini", api_key=secret,
    )
    assert created.status_code == 201, created.text
    model_id = created.json()["id"]
    legacy_token = SecretBox(settings.master_key_path).encrypt(secret)
    assert legacy_token and legacy_token.startswith("gAAAA")
    with client.app.state.session_factory() as db:
        row = db.get(LLMModel, model_id)
        row.api_key_encrypted = legacy_token
        db.commit()

    listing = client.get("/api/models")
    assert listing.status_code == 200 and secret not in listing.text
    row = _row(client, model_id)
    migrated_token = row.api_key_encrypted
    assert migrated_token and migrated_token != legacy_token
    assert migrated_token.startswith(MODEL_KEY_TOKEN_PREFIX)
    _assert_bound_key(
        settings, migrated_token, secret,
        model_id=model_id, provider="openai", base_url="https://api.openai.com/v1",
    )
    # 再次读取完全幂等，不会改变密文。
    assert client.get("/api/models").status_code == 200
    assert _row(client, model_id).api_key_encrypted == migrated_token


# --------------------------------------------------------------------------- #
# 运行时（LLMService）：解密前校验、绑定校验与请求路径
# --------------------------------------------------------------------------- #


def test_runtime_rejects_unsafe_url_before_decrypt_or_request(settings: Settings) -> None:
    calls: list[str] = []
    requests: list[httpx.Request] = []
    service = LLMService(settings, transport=_recording_transport(requests), tries=1)
    model = _runtime_model(settings, base_url="https://api.example.com/v1")

    def forbidden_decrypt(*args: Any, **kwargs: Any) -> None:
        calls.append("decrypt")
        raise AssertionError("地址校验失败时绝不能先解密 API Key")

    service.model_key_box.decrypt = forbidden_decrypt  # type: ignore[method-assign]
    service.secret_box.decrypt = forbidden_decrypt  # type: ignore[method-assign]
    for unsafe_url in (
        "http://api.example.com/v1",
        "http://192.168.1.50:11434/v1",
        "http://localhost@evil.example/v1",
        "http://127.0.0.1.evil.example/v1",
        "http://localhost:99999/v1",
        "ftp://localhost/v1",
    ):
        model.base_url = unsafe_url
        with pytest.raises(ServiceError) as exc_info:
            asyncio.run(service.complete_with_model(model, MESSAGES))
        assert exc_info.value.code == "MODEL_BASE_URL", unsafe_url
        assert exc_info.value.message
    assert calls == []
    assert requests == []


def test_runtime_sends_bound_key_to_safe_loopback_target(settings: Settings) -> None:
    box = BoundModelKeyBox(settings.master_key_path)
    base_url = "http://127.0.0.1:11434/v1"
    secret = "sk-loopback-runtime-secret-123"
    token = box.encrypt(secret, model_id=5, provider="custom", base_url=base_url)
    model = _runtime_model(settings, token=token, model_id=5, provider="custom", base_url=base_url)
    requests: list[httpx.Request] = []
    service = LLMService(settings, transport=_recording_transport(requests), tries=1)

    result = asyncio.run(service.complete_with_model(model, MESSAGES, json_mode=False))
    assert result.text == "连接正常"
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == base_url + "/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {secret}"


def test_runtime_rejects_bound_token_after_row_provider_or_url_change(settings: Settings) -> None:
    box = BoundModelKeyBox(settings.master_key_path)
    token = box.encrypt(
        "sk-bound-runtime-secret", model_id=11, provider="deepseek", base_url="https://api.deepseek.com/v1"
    )
    model = _runtime_model(
        settings, token=token, model_id=11, provider="deepseek", base_url="https://api.deepseek.com/v1"
    )
    requests: list[httpx.Request] = []
    service = LLMService(settings, transport=_recording_transport(requests), tries=1)

    # 即使 DB 写者把 https 地址换成攻击者地址、改 provider 或把密文搬到别的行，也解不开、不会发请求。
    for mutate in (
        lambda m: setattr(m, "base_url", "https://evil.example/v1"),
        lambda m: setattr(m, "provider", "openai"),
        lambda m: setattr(m, "id", 12),
    ):
        model.base_url = "https://api.deepseek.com/v1"
        model.provider = "deepseek"
        model.id = 11
        mutate(model)
        with pytest.raises(ServiceError) as exc_info:
            asyncio.run(service.complete_with_model(model, MESSAGES))
        assert exc_info.value.code == "LLM_KEY_INVALID"
        assert "重新填写" in exc_info.value.message
    assert requests == []


def test_legacy_fernet_runtime_compatibility_then_binding_after_migration(
    db_session, settings: Settings
) -> None:
    secret = "sk-legacy-runtime-555555"
    legacy = SecretBox(settings.master_key_path).encrypt(secret)
    row = _model_row(
        provider="custom",
        base_url="https://api.example.com/v1",
        model_name="legacy-model",
        api_key_encrypted=legacy,
        max_output_tokens=256,
        timeout_seconds=30,
        id=21,
    )
    db_session.add(row)
    db_session.commit()
    requests: list[httpx.Request] = []
    service = LLMService(settings, transport=_recording_transport(requests), tries=1)
    # 未迁移的旧生产数据仍可读取使用（HTTPS 且已先通过地址校验）。
    result = asyncio.run(service.complete_with_model(row, MESSAGES))
    assert result.text == "连接正常" and len(requests) == 1

    report = migrate_legacy_model_keys(db_session, settings)
    assert report.migrated == 1
    db_session.expire_all()
    migrated_row = db_session.get(LLMModel, 21)
    assert migrated_row and migrated_row.api_key_encrypted
    assert migrated_row.api_key_encrypted.startswith(MODEL_KEY_TOKEN_PREFIX)
    requests.clear()
    # 迁移后同一行仍可正常使用。
    result = asyncio.run(service.complete_with_model(migrated_row, MESSAGES))
    assert result.text == "连接正常" and len(requests) == 1
    # 迁移后再被 DB 写者改 https 目的地，绑定校验阻止旧 Key 外送。
    requests.clear()
    migrated_row.base_url = "https://evil.example/v1"
    with pytest.raises(ServiceError) as exc_info:
        asyncio.run(service.complete_with_model(migrated_row, MESSAGES))
    assert exc_info.value.code == "LLM_KEY_INVALID"
    assert requests == []


def test_model_test_endpoint_rejects_unsafe_row_before_decrypt(
    client: TestClient, settings: Settings
) -> None:
    _login(client, settings)
    secret = "sk-test-endpoint-secret-101010"
    created = _post_model(client, name="测试端点防外送", api_key=secret)
    assert created.status_code == 201, created.text
    model_id = created.json()["id"]
    with client.app.state.session_factory() as db:
        row = db.get(LLMModel, model_id)
        row.base_url = "http://192.168.1.88:8080/v1"
        db.commit()
    service: LLMService = client.app.state.llm_service
    requests: list[httpx.Request] = []
    original_transport = service.transport
    original_decrypt = service.model_key_box.decrypt
    decrypt_calls: list[int] = []

    def spy_decrypt(*args: Any, **kwargs: Any):
        decrypt_calls.append(1)
        return original_decrypt(*args, **kwargs)

    service.transport = _recording_transport(requests)
    service.model_key_box.decrypt = spy_decrypt  # type: ignore[method-assign]
    try:
        response = client.post(f"/api/models/{model_id}/test", headers=H, json={})
    finally:
        service.transport = original_transport
        service.model_key_box.decrypt = original_decrypt  # type: ignore[method-assign]
    assert response.status_code == 502, response.text
    error = _error(response)
    assert error["code"] == "MODEL_TEST_FAILED"
    assert "https://" in error["message"] and "隧道" in error["message"]
    assert requests == []
    assert decrypt_calls == []
    assert secret not in response.text
