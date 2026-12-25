from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .errors import ApiError
from .models import ApiToken, User, UserSession, utcnow
from .security import sha256_hex

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass
class Principal:
    user_id: int
    auth_kind: str
    session_id: int | None = None
    token_id: int | None = None

    @property
    def is_cookie(self) -> bool:
        return self.auth_kind == "cookie"


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request) -> Generator[Session, None, None]:
    """每个请求使用应用专属引擎的短会话。"""
    db: Session = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()


def _resolve_principal(request: Request, db: Session, settings: Settings) -> Principal | None:
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
        if not raw.startswith("atw_"):
            return None
        token = db.scalar(select(ApiToken).where(ApiToken.token_hash == sha256_hex(raw)))
        if token is None or token.revoked_at is not None:
            return None
        token.last_used_at = utcnow()
        db.commit()
        return Principal(user_id=token.user_id, auth_kind="token", token_id=token.id)

    raw = request.cookies.get(settings.session_cookie_name)
    if not raw:
        return None
    session = db.scalar(
        select(UserSession).where(UserSession.token_hash == sha256_hex(raw))
    )
    if session is None or session.expires_at <= utcnow():
        return None
    return Principal(user_id=session.user_id, auth_kind="cookie", session_id=session.id)


def get_optional_principal(request: Request) -> Principal | None:
    """认证查询使用独立短会话，返回前即释放，不在路由等待期间占用事务。"""
    settings: Settings = request.app.state.settings
    with request.app.state.session_factory() as db:
        return _resolve_principal(request, db, settings)


def get_principal(
    principal: Principal | None = Depends(get_optional_principal),
) -> Principal:
    if principal is None:
        raise ApiError(401, "UNAUTHORIZED", "请先登录。")
    return principal


def require_ready_principal(
    request: Request,
    principal: Principal = Depends(get_principal),
) -> Principal:
    if principal.is_cookie and request.method.upper() not in SAFE_METHODS:
        if request.headers.get("x-requested-with") != "AutoTomatoWriter":
            raise ApiError(403, "CSRF_REJECTED", "请求来源校验失败，请刷新页面后重试。")
    with request.app.state.session_factory() as db:
        user = db.get(User, principal.user_id)
        if user is None:
            raise ApiError(401, "UNAUTHORIZED", "登录已失效。")
        must_change = bool(user.must_change_code)
    if must_change:
        raise ApiError(403, "PASSWORD_CHANGE_REQUIRED", "请先修改初始授权码。")
    return principal


def client_ip(request: Request) -> str:
    # 默认由本机直接对外提供服务，不信任可伪造的转发头。
    if request.client is not None and request.client.host:
        return request.client.host
    return "unknown"
