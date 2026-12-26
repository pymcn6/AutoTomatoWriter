from __future__ import annotations

import ipaddress
from collections.abc import Generator
from dataclasses import dataclass
from typing import Iterable

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import IPNetwork, Settings, parse_trusted_proxies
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


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def _parse_ip(value: str | None) -> IPAddress | None:
    if not value:
        return None
    try:
        parsed = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    # 双栈监听时 IPv4 客户端可能表现为 ::ffff:a.b.c.d，统一按 IPv4 匹配可信网段。
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return parsed.ipv4_mapped
    return parsed


def _is_trusted(address: IPAddress, networks: tuple[IPNetwork, ...]) -> bool:
    return any(address in network for network in networks)


def resolve_client_ip(
    peer: str | None,
    forwarded_for: str | Iterable[str] | None = None,
    trusted_proxies: str | Iterable[str] | None = (),
) -> str:
    """从 TCP 对端地址与 X-Forwarded-For 推导客户端地址（纯函数，便于单元测试）。

    - `peer` 是 `request.client.host`，即真正与本服务建立连接的地址，不可由请求头伪造。
    - 仅当 `peer` 命中 `trusted_proxies`（IP/CIDR 列表）时才查看 X-Forwarded-For；默认
      空列表，直连部署忽略全部转发头，防止攻击者自填 X-Forwarded-For 换限流键。
    - 可信代理会把自己看到的地址追加到 X-Forwarded-For 右侧，因此从右向左扫描，返回
      第一个不在可信网段内的地址；其左侧内容可能由客户端伪造，一律忽略。若整条链
      都是可信地址，则返回最左地址。
    - 转发链缺失、含空项/非法地址或格式异常时回退为 `peer`（失败关闭），不把任意
      客户端可控字符串当作限流键。无法取得对端地址时返回 ``"unknown"``。
    """
    peer_ip = _parse_ip(peer)
    peer_text = str(peer_ip) if peer_ip is not None else (peer.strip() if peer and peer.strip() else "unknown")
    try:
        networks = parse_trusted_proxies(trusted_proxies)
    except ValueError:
        # 配置损坏时绝不放宽信任范围，退回直连语义。
        return peer_text
    if peer_ip is None or not networks or not _is_trusted(peer_ip, networks):
        return peer_text
    if forwarded_for is None:
        values: list[str] = []
    elif isinstance(forwarded_for, str):
        values = [forwarded_for]
    else:
        values = [str(value) for value in forwarded_for]
    tokens = [token.strip() for value in values for token in value.split(",")]
    if not tokens or all(not token for token in tokens):
        return peer_text
    last_ip: IPAddress | None = None
    for token in reversed(tokens):
        if not token:
            return peer_text
        address = _parse_ip(token)
        if address is None:
            return peer_text
        last_ip = address
        if not _is_trusted(address, networks):
            return str(address)
    # 整条链都可信：最左项是链上最早的地址（此前的转发头为空或也由可信代理写入）。
    return str(last_ip) if last_ip is not None else peer_text


def client_ip(request: Request) -> str:
    """返回登录限流与审计使用的客户端 IP。

    默认只信任 TCP 对端地址（``request.client.host``），完全忽略可伪造的
    ``X-Forwarded-For``。仅当对端地址属于 ``Settings.trusted_proxies``
    （环境变量 ``ATW_TRUSTED_PROXIES``，逗号分隔 IP/CIDR）时才解析
    ``X-Forwarded-For``，并从右向左取第一个不可信地址；详见 :func:`resolve_client_ip`。
    同一请求的多条 X-Forwarded-For 头按出现顺序合并处理。
    """
    peer = request.client.host if request.client is not None else None
    app = request.scope.get("app") if isinstance(request.scope, dict) else None
    settings = getattr(getattr(app, "state", None), "settings", None)
    trusted = getattr(settings, "trusted_proxies", ()) if settings is not None else ()
    forwarded = request.headers.getlist("x-forwarded-for")
    return resolve_client_ip(peer, forwarded, trusted)
