from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import Settings
from ..constants import ROLE_ORDER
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
from ..security import SecretBox
from ..serializers import model_dict, routes_payload
from ..services.llm import LLMService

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
    "enabled",
)


def _model_or_404(db: Session, model_id: int) -> LLMModel:
    row = db.get(LLMModel, model_id)
    if row is None:
        raise ApiError(404, "MODEL_NOT_FOUND", "模型不存在或已被删除。")
    return row


@router.get("/models")
def list_models(db: Session = Depends(get_db)) -> list[dict]:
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
        enabled=payload.enabled,
    )
    plain_key = normalized.get("api_key_plain")
    if payload.provider != "mock" and plain_key:
        box = SecretBox(settings.master_key_path)
        row.api_key_encrypted = box.encrypt(plain_key)
        row.key_hint = key_hint(plain_key)
    else:
        row.api_key_encrypted = None
        row.key_hint = ""
    db.add(row)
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
    except ValueError as exc:
        raise ApiError(400, "INVALID_MODEL_CONFIG", str(exc)) from exc
    plain_key = normalized.get("api_key_plain")
    if provider != "mock":
        keep_existing = bool(row.api_key_encrypted) and not provider_changed
        if not plain_key and not keep_existing:
            raise ApiError(400, "MODEL_KEY_REQUIRED", "切换为真实模型时必须填写 API Key。")
    row.provider = normalized["provider"]
    row.base_url = normalized["base_url"]
    row.model_name = normalized["model_name"]
    if provider == "mock":
        row.api_key_encrypted = None
        row.key_hint = ""
    elif plain_key:
        box = SecretBox(settings.master_key_path)
        row.api_key_encrypted = box.encrypt(plain_key)
        row.key_hint = key_hint(plain_key)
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
    referenced = {model_id for ids in provided.values() for model_id in ids}
    models = (
        {row.id: row for row in db.scalars(select(LLMModel).where(LLMModel.id.in_(referenced))).all()}
        if referenced
        else {}
    )
    for ids in provided.values():
        for model_id in ids:
            model = models.get(model_id)
            if model is None:
                raise ApiError(400, "MODEL_NOT_FOUND", f"模型 {model_id} 不存在。")
            if not model.enabled:
                raise ApiError(400, "MODEL_DISABLED", f"模型「{model.name}」已停用，不能加入路由。")
    for role, ids in provided.items():
        db.execute(delete(RoleRoute).where(RoleRoute.role == role))
        seen: set[int] = set()
        priority = 1
        for model_id in ids:
            if model_id in seen:
                continue
            seen.add(model_id)
            db.add(RoleRoute(role=role, model_id=model_id, priority=priority))
            priority += 1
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
