from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import THINKING_INHERIT, THINKING_PHASE
from ..errors import ServiceError
from ..models import LLMModel, RoleRoute
from ..security import SecretBox
from .model_security import BoundModelKeyBox, ModelKeyError, validate_model_base_url
from .mock_llm import mock_content


MIN_REQUEST_TIMEOUT_SECONDS = 5.0


@dataclass
class LLMResult:
    text: str
    model_id: int
    model_name: str
    provider: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str | None = None
    reasoning_tokens: int = 0


@dataclass(frozen=True)
class RoutedModel:
    """角色路由中的一次候选调用：模型以及解析后的思考挡位。"""

    model: LLMModel
    thinking_effort: str


def resolve_models_for_role(session: Session, role: str) -> list[LLMModel]:
    stmt = (
        select(LLMModel)
        .join(RoleRoute, RoleRoute.model_id == LLMModel.id)
        .where(RoleRoute.role == role, LLMModel.enabled.is_(True))
        .order_by(RoleRoute.priority.asc(), LLMModel.id.asc())
    )
    return list(session.scalars(stmt).unique().all())


def resolve_route_candidates(session: Session, role: str) -> list[RoutedModel]:
    """按优先级返回角色的全部候选；同一模型的不同挡位各自保留。"""
    stmt = (
        select(LLMModel, RoleRoute.thinking_effort)
        .join(RoleRoute, RoleRoute.model_id == LLMModel.id)
        .where(RoleRoute.role == role, LLMModel.enabled.is_(True))
        .order_by(RoleRoute.priority.asc(), RoleRoute.id.asc())
    )
    candidates: list[RoutedModel] = []
    for model, override in session.execute(stmt).all():
        if override and override != THINKING_INHERIT:
            effective = override
        else:
            effective = model.thinking_effort or THINKING_PHASE
        candidates.append(RoutedModel(model=model, thinking_effort=effective))
    return candidates


def resolve_model_for_role(session: Session, role: str) -> LLMModel:
    models = resolve_models_for_role(session, role)
    if not models:
        raise ServiceError(
            "MODEL_NOT_CONFIGURED",
            f"角色「{role}」尚未分配可用模型，请先在「模型路由」中配置。",
        )
    return models[0]


def chat_completions_url(base_url: str) -> str:
    value = (base_url or "").strip().rstrip("/")
    if not value:
        raise ServiceError("MODEL_BASE_URL", "模型 Base URL 不能为空。")
    try:
        validate_model_base_url(value)
    except ValueError as exc:
        raise ServiceError("MODEL_BASE_URL", str(exc)) from exc
    parsed = urlsplit(value)
    if value.endswith("/chat/completions"):
        url = value
    elif parsed.path in {"", "/"}:
        url = value + "/v1/chat/completions"
    else:
        url = value + "/chat/completions"
    try:
        validate_model_base_url(url)
    except ValueError as exc:
        raise ServiceError("MODEL_BASE_URL", str(exc)) from exc
    return url


def is_xiaomi_endpoint(model: LLMModel) -> bool:
    """识别小米 MiMo，包括升级前以 custom 保存的 Token Plan 配置。"""
    if (model.provider or "").lower() == "xiaomi":
        return True
    try:
        host = (urlsplit(model.base_url or "").hostname or "").lower()
    except ValueError:
        return False
    return host == "xiaomimimo.com" or host.endswith(".xiaomimimo.com")


def _response_text(payload: dict[str, Any]) -> tuple[str, str | None]:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ServiceError("LLM_EMPTY_RESPONSE", "模型返回中没有 choices。", retryable=True)
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        pieces: list[str] = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                pieces.append(block["text"])
            elif isinstance(block, str):
                pieces.append(block)
        text = "\n".join(pieces)
    else:
        text = ""
    text = text.strip()
    if not text:
        raise ServiceError(
            "LLM_EMPTY_RESPONSE",
            "模型返回了空内容；请确认该模型支持 Chat Completions，或稍后重试。",
            retryable=True,
        )
    return text, first.get("finish_reason")


def _error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:350]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str):
                return message[:350]
        for key in ("message", "detail"):
            if isinstance(payload.get(key), str):
                return payload[key][:350]
    return response.text.strip()[:350]


class LLMService:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        tries: int = 3,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.sleep = sleep
        self.tries = tries
        self.secret_box = SecretBox(settings.master_key_path)
        self.model_key_box = BoundModelKeyBox(settings.master_key_path)

    async def complete_for_role(
        self,
        session: Session,
        role: str,
        messages: list[dict[str, str]],
        *,
        mock_kind: str,
        mock_context: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> LLMResult:
        candidates = resolve_route_candidates(session, role)
        if not candidates:
            raise ServiceError(
                "MODEL_NOT_CONFIGURED",
                f"角色「{role}」尚未分配可用模型，请先在「模型路由」中配置。",
            )
        candidate = candidates[0]
        return await self.complete_with_model(
            candidate.model,
            messages,
            mock_kind=mock_kind,
            mock_context=mock_context,
            max_tokens=max_tokens,
            thinking_effort=candidate.thinking_effort,
        )

    async def complete_with_model(
        self,
        model: LLMModel,
        messages: list[dict[str, str]],
        *,
        mock_kind: str = "test",
        mock_context: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        json_mode: bool = True,
        thinking: bool | None = None,
        reasoning_effort: str | None = None,
        thinking_effort: str | None = None,
    ) -> LLMResult:
        """调用指定模型，并把路由或模型配置的思考挡位转换为请求参数。

        低层调用方仍可显式传 thinking / reasoning_effort；未传时使用模型默认挡位。
        小米 MiMo 只使用文档中的 thinking 开关和 max_completion_tokens：按阶段
        自动时正文等非推理阶段关闭思考，显式非 off 挡位均开启思考。其他模型的
        phase 保持原有分阶段策略，不支持可选字段的网关由 _post_with_compat 降级。
        """
        if model.provider == "mock":
            return LLMResult(
                text=mock_content(mock_kind, mock_context),
                model_id=model.id,
                model_name=model.model_name,
                provider=model.provider,
            )
        if thinking is None and reasoning_effort is None and thinking_effort is None:
            thinking_effort = getattr(model, "thinking_effort", THINKING_PHASE)
        explicit_gear = (
            thinking_effort
            if thinking_effort not in (None, THINKING_PHASE, THINKING_INHERIT)
            else None
        )
        # 显式挡位优先于阶段策略；phase / inherit 本身不附加任何新字段。
        if explicit_gear == "off":
            thinking = False
            reasoning_effort = None
        elif explicit_gear in {"low", "medium", "high", "max"}:
            thinking = True
            reasoning_effort = explicit_gear
        # M-04：先校验地址策略并构造实际请求 URL，再解密 API Key；
        # 任何不安全地址都不会触发旧密钥解密或外发。
        url = chat_completions_url(model.base_url or "")
        try:
            api_key = self.model_key_box.decrypt(
                model.api_key_encrypted,
                model_id=model.id,
                provider=model.provider,
                base_url=model.base_url or "",
            )
        except ModelKeyError as exc:
            raise ServiceError(
                "LLM_KEY_INVALID",
                f"模型「{model.name}」的 API Key 无法解密：{exc}",
            ) from exc
        if not api_key:
            raise ServiceError(
                "LLM_KEY_MISSING",
                f"模型「{model.name}」缺少 API Key，请在模型设置中补充。",
            )
        xiaomi = is_xiaomi_endpoint(model)
        payload: dict[str, Any] = {
            "model": model.model_name,
            "messages": messages,
            "temperature": model.temperature,
        }
        if xiaomi:
            # MiMo 仅支持 thinking.type 开关，不识别 OpenAI 的多档 reasoning_effort；
            # 不发送被网关忽略的档位、max_tokens 别名或 json_object 响应格式。
            payload["max_completion_tokens"] = max_tokens or model.max_output_tokens
            payload["thinking"] = {
                "type": "enabled" if (thinking is True or reasoning_effort) else "disabled"
            }
        else:
            payload["max_tokens"] = max_tokens or model.max_output_tokens
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            if explicit_gear:
                # 显式挡位：DeepSeek/自定义网关用 thinking 开关，其余 OpenAI 兼容接口用
                # reasoning_effort；custom 同时携带两种形式，网关拒绝其一时由兼容回退处理。
                if model.provider in {"deepseek", "custom"}:
                    payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
                if reasoning_effort:
                    payload["reasoning_effort"] = reasoning_effort
                elif thinking is False and model.provider != "deepseek":
                    payload["reasoning_effort"] = "none"
            elif model.provider == "deepseek":
                # “按阶段自动”沿用旧行为：这些可选字段只发给 DeepSeek 官方接口。
                if thinking is not None:
                    payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
                if reasoning_effort:
                    payload["reasoning_effort"] = reasoning_effort
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        timeout = max(MIN_REQUEST_TIMEOUT_SECONDS, float(model.timeout_seconds))
        last_error: ServiceError | None = None
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            for attempt in range(self.tries):
                try:
                    # httpx 的 read timeout 会在收到任意字节后重置；服务端缓慢滴流时
                    # 单次调用仍可能远超配置。这里额外给整个请求（含 400 兼容重试）设硬上限。
                    response = await asyncio.wait_for(
                        self._post_with_compat(client, url, headers, payload),
                        timeout=timeout,
                    )
                except (asyncio.TimeoutError, httpx.TimeoutException):
                    last_error = ServiceError(
                        "LLM_TIMEOUT",
                        f"模型「{model.name}」响应超时（{int(timeout)} 秒）。",
                        retryable=True,
                    )
                except httpx.RequestError:
                    last_error = ServiceError(
                        "LLM_NETWORK",
                        f"无法连接模型「{model.name}」，请检查 Base URL 或网络。",
                        retryable=True,
                    )
                else:
                    code = response.status_code
                    if code == 200:
                        try:
                            data = response.json()
                        except ValueError as exc:
                            raise ServiceError(
                                "LLM_BAD_RESPONSE", "模型接口返回了非 JSON 响应。"
                            ) from exc
                        if not isinstance(data, dict):
                            raise ServiceError("LLM_BAD_RESPONSE", "模型接口响应格式异常。")
                        text, finish_reason = _response_text(data)
                        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                        details = (
                            usage.get("completion_tokens_details")
                            if isinstance(usage.get("completion_tokens_details"), dict)
                            else {}
                        )
                        return LLMResult(
                            text=text,
                            model_id=model.id,
                            model_name=model.model_name,
                            provider=model.provider,
                            prompt_tokens=int(usage.get("prompt_tokens") or 0),
                            completion_tokens=int(usage.get("completion_tokens") or 0),
                            finish_reason=finish_reason,
                            reasoning_tokens=int(details.get("reasoning_tokens") or 0),
                        )
                    detail = _error_message(response)
                    if code in {401, 403}:
                        raise ServiceError(
                            "LLM_AUTH",
                            f"模型「{model.name}」鉴权失败（HTTP {code}），请检查 API Key：{detail}",
                        )
                    if code == 429:
                        last_error = ServiceError(
                            "LLM_RATE_LIMIT",
                            f"模型「{model.name}」请求受限（HTTP 429）。",
                            retryable=True,
                        )
                    elif code >= 500:
                        last_error = ServiceError(
                            "LLM_UPSTREAM",
                            f"模型「{model.name}」上游暂时不可用（HTTP {code}）。",
                            retryable=True,
                        )
                    elif code in {400, 404, 422}:
                        raise ServiceError(
                            "LLM_REQUEST_INVALID",
                            f"模型「{model.name}」拒绝了请求（HTTP {code}）：{detail}",
                        )
                    else:
                        raise ServiceError(
                            "LLM_HTTP_ERROR",
                            f"模型「{model.name}」返回 HTTP {code}：{detail}",
                        )
                if attempt < self.tries - 1:
                    await self.sleep(min(4.0, 0.8 * (2**attempt)))
        assert last_error is not None
        raise last_error

    async def _post_with_compat(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> httpx.Response:
        """Some OpenAI-compatible gateways lack newer optional request fields.

        400 的详情可能一边指出不支持的字段，一边列出推荐使用的替代字段，因此不能
        仅凭两个字段名都出现就把它们一起删除。对思考字段逐项尝试：先尝试只去掉
        一个并保留另一个，全部单字段方案仍被拒绝时才尝试两者都去掉。
        """

        gear_fields = ("thinking", "reasoning_effort")
        pending = [dict(payload)]
        attempted = {tuple(key for key in gear_fields if key in payload)}
        last_response: httpx.Response | None = None
        while pending:
            candidate = pending.pop(0)
            while True:
                response = await client.post(url, headers=headers, json=candidate)
                if response.status_code != 400:
                    return response
                detail = _error_message(response).lower()
                changed = False
                if (
                    "response_format" in detail or "json_object" in detail
                ) and "response_format" in candidate:
                    candidate.pop("response_format", None)
                    changed = True
                if (
                    "max_tokens" in candidate
                    and "max_tokens" in detail
                    and ("max_completion_tokens" in detail or "unsupported" in detail)
                ):
                    candidate["max_completion_tokens"] = candidate.pop("max_tokens", None)
                    if candidate["max_completion_tokens"] is None:
                        candidate.pop("max_completion_tokens", None)
                    changed = True
                if not changed:
                    break
            last_response = response
            for key in gear_fields:
                if key not in candidate or key not in detail:
                    continue
                without = dict(candidate)
                without.pop(key)
                signature = tuple(item for item in gear_fields if item in without)
                if signature not in attempted:
                    attempted.add(signature)
                    pending.append(without)
        assert last_response is not None
        return last_response
