from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import ROLE_ORDER, THINKING_INHERIT
from ..deps import get_app_settings, get_db, require_ready_principal
from ..errors import ApiError, ServiceError
from ..models import LLMModel, RoleRoute, utcnow
from ..schemas import (
    ModelCreate,
    ModelTestRequest,
    ModelUpdate,
    RoutesPut,
    key_hint,
    normalize_model_input,
)
from ..serializers import model_dict, routes_payload
from ..services.llm import LLMService
from ..services.model_security import (
    BoundModelKeyBox,
    migrate_legacy_model_keys,
    same_model_destination,
    upgrade_model_key_row,
    validate_model_base_url,
)

logger = logging.getLogger("autotomato.models")

router = APIRouter(
    prefix="/api",
    tags=["模型与路由"],
    dependencies=[Depends(require_ready_principal)],
)

_EDITABLE_SCALARS = (
    "name",
    "context_window",
    "max_output_tokens",
    "temperature",
    "timeout_seconds",
    "thinking_effort",
    "enabled",
)


def _model_or_404(db: Session, model_id: int) -> LLMModel:
    row = db.get(LLMModel, model_id)
    if row is None:
        raise ApiError(404, "MODEL_NOT_FOUND", "模型不存在或已被删除。")
    return row


@router.get("/models")
def list_models(
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> list[dict]:
    # M-04：旧版 Fernet 密文在读取时幂等升级为绑定到模型行/目的地的新密文。
    try:
        migrate_legacy_model_keys(db, settings)
    except (RuntimeError, OSError) as exc:
        # 主密钥暂时不可用不应让模型列表不可读；运行时仍会在解密前拒绝不安全地址。
        db.rollback()
        logger.warning("模型 API Key 密文迁移失败：%s", exc.__class__.__name__)
    rows = db.scalars(select(LLMModel).order_by(LLMModel.id.asc())).all()
    return [model_dict(db, row) for row in rows]


@router.post("/models", status_code=201)
def create_model(
    payload: ModelCreate,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> JSONResponse:
    try:
        normalized = normalize_model_input(
            payload.provider, payload.base_url, payload.model_name, payload.api_key
        )
        if normalized["provider"] != "mock":
            validate_model_base_url(normalized["base_url"])
    except ValueError as exc:
        raise ApiError(400, "INVALID_MODEL_CONFIG", str(exc)) from exc
    row = LLMModel(
        name=payload.name,
        provider=normalized["provider"],
        base_url=normalized["base_url"],
        model_name=normalized["model_name"],
        context_window=payload.context_window,
        max_output_tokens=payload.max_output_tokens,
        temperature=payload.temperature,
        timeout_seconds=payload.timeout_seconds,
        thinking_effort=payload.thinking_effort,
        enabled=payload.enabled,
    )
    plain_key = normalized.get("api_key_plain")
    db.add(row)
    if normalized["provider"] == "mock":
        row.api_key_encrypted = None
        row.key_hint = ""
    else:
        if not plain_key:
            raise ApiError(400, "MODEL_KEY_REQUIRED", "真实模型必须填写 API Key。")
        # 先 flush 取得模型行 ID，再把它作为 AAD 的一部分绑定密文。
        db.flush()
        box = BoundModelKeyBox(settings.master_key_path)
        row.api_key_encrypted = box.encrypt(
            plain_key,
            model_id=row.id,
            provider=row.provider,
            base_url=row.base_url,
        )
        row.key_hint = key_hint(plain_key)
    db.commit()
    db.refresh(row)
    return JSONResponse(model_dict(db, row), status_code=201)


@router.patch("/models/{model_id}")
def update_model(
    model_id: int,
    payload: ModelUpdate,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> dict:
    row = _model_or_404(db, model_id)
    fields = payload.model_dump(exclude_unset=True)
    provider = fields.get("provider") or row.provider
    provider_changed = provider != row.provider
    base_input = fields.get("base_url")
    if base_input is None:
        base_input = "" if provider_changed else row.base_url
    name_input = fields.get("model_name")
    if name_input is None:
        name_input = "" if provider_changed else row.model_name
    key_input = fields.get("api_key") or None
    if provider == "mock":
        key_input = None
    try:
        normalized = normalize_model_input(provider, base_input, name_input, key_input)
        if normalized["provider"] != "mock":
            validate_model_base_url(normalized["base_url"])
    except ValueError as exc:
        raise ApiError(400, "INVALID_MODEL_CONFIG", str(exc)) from exc
    new_provider = normalized["provider"]
    plain_key = normalized.get("api_key_plain")
    if new_provider != "mock":
        destination_changed = not same_model_destination(
            row.provider, row.base_url, new_provider, normalized["base_url"]
        )
        keep_existing = bool(row.api_key_encrypted) and not destination_changed
        if not plain_key and not keep_existing:
            raise ApiError(
                400,
                "MODEL_KEY_REQUIRED",
                "修改模型服务商或 Base URL 后必须重新填写 API Key；"
                "旧密钥不会发送到新地址，请重新填写 API Key。",
            )
    row.provider = normalized["provider"]
    row.base_url = normalized["base_url"]
    row.model_name = normalized["model_name"]
    if new_provider == "mock":
        row.api_key_encrypted = None
        row.key_hint = ""
    elif plain_key:
        box = BoundModelKeyBox(settings.master_key_path)
        row.api_key_encrypted = box.encrypt(
            plain_key,
            model_id=row.id,
            provider=row.provider,
            base_url=row.base_url,
        )
        row.key_hint = key_hint(plain_key)
    else:
        # 目的地未变：保留旧密钥；若仍是旧版 Fernet 密文则顺带升级为绑定密文。
        upgrade_model_key_row(row, settings)
    for name in _EDITABLE_SCALARS:
        if name in fields and fields[name] is not None:
            setattr(row, name, fields[name])
    row.updated_at = utcnow()
    db.commit()
    db.refresh(row)
    return model_dict(db, row)


@router.delete("/models/{model_id}")
def delete_model(model_id: int, db: Session = Depends(get_db)) -> dict[str, bool]:
    row = _model_or_404(db, model_id)
    db.execute(delete(RoleRoute).where(RoleRoute.model_id == row.id))
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.get("/routes")
def get_routes(db: Session = Depends(get_db)) -> dict:
    return routes_payload(db)


@router.put("/routes")
def put_routes(payload: RoutesPut, db: Session = Depends(get_db)) -> dict:
    provided = payload.routes or {}
    for role in provided:
        if role not in ROLE_ORDER:
            raise ApiError(400, "INVALID_ROLE", f"未知的模型角色：{role}。")
    # 同一模型可以用不同思考挡位多次进入同一个角色；完全相同（模型 + 挡位）
    # 的重复条目保留首次出现的位置，与旧版对重复模型 ID 的去重语义一致。
    normalized: dict[str, list[tuple[int, str]]] = {}
    referenced: set[int] = set()
    for role, items in provided.items():
        choices: list[tuple[int, str]] = []
        seen: set[tuple[int, str]] = set()
        for item in items:
            if isinstance(item, int):
                model_id, effort = item, THINKING_INHERIT
            else:
                model_id, effort = item.model_id, item.thinking_effort
            key = (model_id, effort)
            if key in seen:
                continue
            seen.add(key)
            choices.append(key)
            referenced.add(model_id)
        normalized[role] = choices
    models = (
        {row.id: row for row in db.scalars(select(LLMModel).where(LLMModel.id.in_(referenced))).all()}
        if referenced
        else {}
    )
    for choices in normalized.values():
        for model_id, _effort in choices:
            model = models.get(model_id)
            if model is None:
                raise ApiError(400, "MODEL_NOT_FOUND", f"模型 {model_id} 不存在。")
            if not model.enabled:
                raise ApiError(400, "MODEL_DISABLED", f"模型「{model.name}」已停用，不能加入路由。")
    for role, choices in normalized.items():
        db.execute(delete(RoleRoute).where(RoleRoute.role == role))
        for priority, (model_id, effort) in enumerate(choices, start=1):
            db.add(
                RoleRoute(
                    role=role,
                    model_id=model_id,
                    priority=priority,
                    thinking_effort=effort,
                )
            )
    db.commit()
    return routes_payload(db)


@router.post("/models/{model_id}/test")
async def test_model(
    model_id: int,
    request: Request,
    payload: ModelTestRequest | None = Body(default=None),
) -> dict:
    session_factory = request.app.state.session_factory
    with session_factory() as db:
        try:
            migrate_legacy_model_keys(db, request.app.state.settings)
        except (RuntimeError, OSError) as exc:
            db.rollback()
            logger.warning("模型 API Key 密文迁移失败：%s", exc.__class__.__name__)
        row = db.get(LLMModel, model_id)
        if row is None:
            raise ApiError(404, "MODEL_NOT_FOUND", "模型不存在或已被删除。")
        # 只读快照，调用模型期间不占用数据库连接。
        db.expunge(row)
    prompt = (payload.prompt or "").strip() if payload is not None else ""
    messages = [
        {"role": "system", "content": "你是一个连通性测试助手，请用简体中文简短回复。"},
        {"role": "user", "content": prompt or "请回复“连接成功”四个字，不要添加其他内容。"},
    ]
    llm_service: LLMService = request.app.state.llm_service
    started = time.perf_counter()
    try:
        result = await llm_service.complete_with_model(
            row,
            messages,
            mock_kind="test",
            max_tokens=min(256, row.max_output_tokens),
            json_mode=False,
        )
    except ServiceError as exc:
        raise ApiError(502, "MODEL_TEST_FAILED", f"模型测试失败：{exc.message}"[:1000]) from exc
    except Exception as exc:  # noqa: BLE001 - 统一转换为可读的测试失败
        logger.warning("模型 %s 测试异常: %s", model_id, exc.__class__.__name__)
        raise ApiError(
            502,
            "MODEL_TEST_FAILED",
            "模型测试失败：无法连接模型服务或返回内容异常，请检查接口地址、模型名称与密钥。",
        ) from exc
    latency_ms = int((time.perf_counter() - started) * 1000)
    text = (result.text or "").strip()
    if not text:
        raise ApiError(502, "MODEL_TEST_FAILED", "模型测试失败：模型返回了空内容。")
    return {
        "ok": True,
        "text": text[:2000],
        "latency_ms": latency_ms,
        "model_name": result.model_name or row.model_name or row.name,
    }
