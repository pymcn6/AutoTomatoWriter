from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from ..deps import get_db, require_ready_principal
from ..errors import ApiError, ServiceError
from ..schemas import FanqieCredentialsIn
from ..serializers import utc_text
from ..services.fanqie import (
    FanqieAccountService,
    FanqieCredentials,
    FanqieService,
    normalize_cookie,
    normalize_csrf_token,
)

router = APIRouter(
    prefix="/api/fanqie",
    tags=["番茄账号"],
    dependencies=[Depends(require_ready_principal)],
)


def _map_error(exc: ServiceError) -> ApiError:
    if exc.code == "FANQIE_NOT_CONFIGURED":
        return ApiError(409, "FANQIE_NOT_CONFIGURED", exc.message)
    if exc.code == "FANQIE_AUTH":
        return ApiError(401, exc.code, exc.message)
    if exc.code == "FANQIE_RATE_LIMITED":
        return ApiError(429, exc.code, exc.message)
    if exc.code in ("FANQIE_GENDER_INVALID", "FANQIE_CREDENTIAL_INVALID"):
        return ApiError(400, exc.code, exc.message)
    return ApiError(502, exc.code, exc.message)


def _status_payload(account: FanqieAccountService, db: Session) -> dict[str, Any]:
    status = account.status(db)
    return {
        "configured": bool(status.get("configured")),
        "updated_at": utc_text(status.get("updated_at")),
        "last_checked_at": utc_text(status.get("last_checked_at")),
        "last_check_status": status.get("last_check_status") or "never",
        "last_check_message": status.get("last_check_message") or "",
    }


def _runtime_service(request: Request, db: Session) -> FanqieService:
    """用已保存的凭据与当前规则构造番茄服务；调用方负责关闭会话。"""
    account: FanqieAccountService = request.app.state.fanqie_account
    credentials = account.load(db)
    if credentials is None:
        raise ApiError(
            409,
            "FANQIE_NOT_CONFIGURED",
            "尚未填写并验证番茄账号 Cookie，请先在“番茄账号”页面保存 Cookie。",
        )
    rule_service = request.app.state.rule_service
    _, rules = rule_service.current(db)
    return request.app.state.fanqie_factory(rules, credentials)


def _load_service(request: Request) -> FanqieService:
    with request.app.state.session_factory() as db:
        return _runtime_service(request, db)


def _gender_code(gender: str) -> str:
    value = (gender or "").strip().lower()
    if value in ("male", "1"):
        return "1"
    if value in ("female", "0"):
        return "0"
    raise ApiError(400, "FANQIE_GENDER_INVALID", "频道参数不正确，请使用 male 或 female。")


def _named(items: Any) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    if not isinstance(items, list):
        return result
    for item in items:
        if isinstance(item, dict):
            result.append(
                {"id": str(item.get("id", "")), "name": str(item.get("name", ""))}
            )
    return result


def _label_options(items: Any) -> list[dict[str, Any]]:
    """Return catalog labels with their group limit metadata for safe UI selection."""

    result: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {
            "id": str(item.get("id", "")),
            "name": str(item.get("name", "")),
        }
        for key in ("group_id", "group_name"):
            if item.get(key) not in (None, ""):
                entry[key] = str(item[key])[:120]
        if "max_count" in item:
            try:
                entry["max_count"] = max(0, int(item["max_count"]))
            except (TypeError, ValueError):
                pass
        if "required" in item:
            entry["required"] = bool(item["required"])
        result.append(entry)
    return result


@router.get("/status")
def fanqie_status(
    request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    return _status_payload(request.app.state.fanqie_account, db)


@router.post("/credentials")
async def save_fanqie_credentials(
    payload: FanqieCredentialsIn,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Obtain the write token as needed, validate the Cookie and store both only on success.

    A manually supplied write token is syntax-checked only; it is not exercised
    against Fanqie before saving because no rule-safe non-destructive check exists.
    The Cookie itself must always pass a real probe first.
    """

    account: FanqieAccountService = request.app.state.fanqie_account
    try:
        cookie = normalize_cookie(payload.cookie)
        csrf_token = (
            normalize_csrf_token(payload.csrf_token)
            if payload.csrf_token and payload.csrf_token.strip()
            else None
        )
        _, rules = request.app.state.rule_service.current(db)
        factory = request.app.state.fanqie_factory
        if csrf_token is None:
            draft = factory(
                rules, FanqieCredentials(cookie=cookie, csrf_token="csrf-pending")
            )
            csrf_token = await draft.fetch_csrf_token()
        fanqie = factory(rules, FanqieCredentials(cookie=cookie, csrf_token=csrf_token))
        info = await fanqie.probe()
        count = 0
        if isinstance(info, dict):
            try:
                count = int(info.get("book_count", 0))
            except (TypeError, ValueError):
                count = 0
        # 凭据与首次探测结果必须同一事务提交，避免出现“接口报错但新凭据已生效”。
        account.save(db, cookie=cookie, csrf_token=csrf_token, commit=False)
        account.record_probe(db, status="ok", message=f"连接成功，已读取到 {count} 本作品。")
    except ServiceError as exc:
        db.rollback()
        raise _map_error(exc) from exc
    return _status_payload(account, db)


@router.delete("/credentials")
def clear_fanqie_credentials(
    request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    account: FanqieAccountService = request.app.state.fanqie_account
    account.clear(db)
    return _status_payload(account, db)


@router.post("/probe")
async def probe_fanqie(request: Request) -> dict[str, Any]:
    account: FanqieAccountService = request.app.state.fanqie_account
    session_factory = request.app.state.session_factory
    with session_factory() as db:
        credentials = account.load(db)
        if credentials is None:
            return _status_payload(account, db)
        _, rules = request.app.state.rule_service.current(db)
        fanqie = request.app.state.fanqie_factory(rules, credentials)
    status: str
    message: str
    try:
        info = await fanqie.probe()
    except ServiceError as exc:
        if exc.code == "FANQIE_AUTH":
            status, message = "auth_error", exc.message
        elif exc.code == "FANQIE_RATE_LIMITED":
            status, message = "rate_limited", exc.message
        else:
            status, message = "error", exc.message
    except Exception:  # noqa: BLE001 - 探测失败不能变成 500
        status, message = "error", "检测番茄连接时发生未预期错误，请稍后重试。"
    else:
        count = 0
        if isinstance(info, dict):
            try:
                count = int(info.get("book_count", 0))
            except (TypeError, ValueError):
                count = 0
        status = "ok"
        message = f"连接成功，已读取到 {count} 本作品。"
        # 再尽量读取分类与标签，进一步确认凭据可访问常用接口；失败不影响登录校验结果。
        for gender in ("1", "0"):
            try:
                await fanqie.list_categories(gender)
            except Exception:  # noqa: BLE001
                continue
            try:
                await fanqie.list_labels(gender)
            except Exception:  # noqa: BLE001
                continue
    with session_factory() as db:
        account.record_probe(db, status=status, message=message)
        return _status_payload(account, db)


@router.get("/categories")
async def fanqie_categories(
    request: Request, gender: str = Query(default="male")
) -> list[dict[str, str]]:
    code = _gender_code(gender)
    fanqie = _load_service(request)
    try:
        return _named(await fanqie.list_categories(code))
    except ServiceError as exc:
        raise _map_error(exc) from exc


@router.get("/labels")
async def fanqie_labels(
    request: Request, gender: str = Query(default="male")
) -> list[dict[str, Any]]:
    code = _gender_code(gender)
    fanqie = _load_service(request)
    try:
        return _label_options(await fanqie.list_labels(code))
    except ServiceError as exc:
        raise _map_error(exc) from exc


@router.get("/books")
async def fanqie_books(
    request: Request,
    fallback: bool = Query(default=False),
) -> list[dict[str, str]]:
    fanqie = _load_service(request)
    try:
        return _named(await fanqie.list_books(fallback=fallback))
    except ServiceError as exc:
        raise _map_error(exc) from exc
