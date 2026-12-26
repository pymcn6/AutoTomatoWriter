from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..bootstrap import initial_code_path
from ..config import Settings
from ..deps import (
    Principal,
    client_ip,
    get_app_settings,
    get_db,
    get_optional_principal,
    get_principal,
)
from ..errors import ApiError
from ..models import User, UserSession, utcnow
from ..schemas import ChangeCodeRequest, LoginRequest
from ..security import (
    hash_access_code,
    needs_rehash,
    new_session_token,
    sha256_hex,
    verify_access_code,
)

router = APIRouter(prefix="/api/auth", tags=["认证"])

NO_STORE = {"Cache-Control": "no-store"}


def _status(user: User | None) -> dict[str, bool]:
    return {
        "authenticated": user is not None,
        "must_change_code": bool(user.must_change_code) if user is not None else False,
    }


def _check_cookie_csrf(request: Request, principal: Principal) -> None:
    if principal.is_cookie and request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
        if request.headers.get("x-requested-with") != "AutoTomatoWriter":
            raise ApiError(403, "CSRF_REJECTED", "请求来源校验失败，请刷新页面后重试。")


@router.get("/status")
def auth_status(
    request: Request,
    principal: Principal | None = Depends(get_optional_principal),
    db: Session = Depends(get_db),
) -> JSONResponse:
    user = db.get(User, principal.user_id) if principal is not None else None
    return JSONResponse(_status(user), headers=NO_STORE)


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> JSONResponse:
    throttle = request.app.state.login_throttle
    key = client_ip(request)
    # 在昂贵的 Argon2 校验之前原子预留名额：并发到达的同一来源请求共享同一失败预算，
    # 不会全部先通过 retry_after 检查再各自执行一次哈希校验。
    attempt = throttle.reserve(key)
    if attempt is None:
        retry_after = throttle.retry_after(key)
        if retry_after <= 0:
            # 未锁定但并发名额已满：说明同一来源的验证正在进行，快速失败以限制 CPU/内存峰值。
            retry_after = 1
            message = "登录验证正在进行，请稍后重试。"
        else:
            message = f"登录尝试过于频繁，请在 {retry_after} 秒后重试。"
        raise ApiError(
            429,
            "LOGIN_THROTTLED",
            message,
            extra={"retry_after": retry_after},
            headers={"Retry-After": str(retry_after)},
        )
    try:
        user = db.scalar(select(User).order_by(User.id.asc()).limit(1))
        if user is None or not verify_access_code(user.access_code_hash, payload.access_code):
            throttle.record_failure(attempt)
            raise ApiError(401, "INVALID_ACCESS_CODE", "授权码不正确，请重新输入。")
    except ApiError:
        raise
    except BaseException:
        # 校验过程意外失败（非密码不匹配）：只释放本次预留，不计入失败也不影响既有计数。
        throttle.release(attempt)
        raise
    try:
        if needs_rehash(user.access_code_hash):
            user.access_code_hash = hash_access_code(payload.access_code)
        now = utcnow()
        # 顺手清理已过期会话，避免会话表无限增长。
        db.execute(delete(UserSession).where(UserSession.expires_at <= now))
        raw_token = new_session_token()
        session = UserSession(
            user_id=user.id,
            token_hash=sha256_hex(raw_token),
            expires_at=now + timedelta(days=settings.session_days),
            user_agent=(request.headers.get("user-agent") or "")[:300] or None,
        )
        db.add(session)
        db.commit()
    except BaseException:
        try:
            db.rollback()
        finally:
            throttle.release(attempt)
        raise
    # 票据级结算：只清除本次成功登录开始之前已经记录的失败，不会抹掉并发失败计数。
    throttle.record_success(attempt)
    response = JSONResponse(_status(user), headers=NO_STORE)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        max_age=settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    return response


@router.post("/change-code")
def change_code(
    payload: ChangeCodeRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    _check_cookie_csrf(request, principal)
    user = db.get(User, principal.user_id)
    if user is None:
        raise ApiError(401, "UNAUTHORIZED", "登录已失效，请重新登录。")
    if not verify_access_code(user.access_code_hash, payload.current_code):
        raise ApiError(400, "INVALID_CURRENT_CODE", "当前授权码不正确。")
    if payload.new_code == payload.current_code:
        raise ApiError(400, "NEW_CODE_SAME", "新授权码不能与当前授权码相同。")
    if len(payload.new_code) < 8 or len(payload.new_code) > 64:
        raise ApiError(400, "INVALID_NEW_CODE", "新授权码长度必须为 8 到 64 位。")
    user.access_code_hash = hash_access_code(payload.new_code)
    user.must_change_code = False
    user.updated_at = utcnow()
    stmt = delete(UserSession).where(UserSession.user_id == user.id)
    if principal.is_cookie and principal.session_id is not None:
        stmt = stmt.where(UserSession.id != principal.session_id)
    db.execute(stmt)
    db.commit()
    try:
        initial_code_path(settings).unlink(missing_ok=True)
    except OSError:
        # 文件清理失败不影响改密结果，下次改密会再次尝试。
        pass
    return {"ok": True}


@router.post("/logout")
def logout(
    request: Request,
    principal: Principal = Depends(get_principal),
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> JSONResponse:
    _check_cookie_csrf(request, principal)
    if principal.is_cookie and principal.session_id is not None:
        session = db.get(UserSession, principal.session_id)
        if session is not None:
            db.delete(session)
            db.commit()
    response = JSONResponse({"ok": True}, headers=NO_STORE)
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return response
