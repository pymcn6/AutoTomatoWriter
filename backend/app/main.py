from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .bootstrap import bootstrap_admin
from .config import Settings, get_settings
from .db import init_db, make_engine, make_session_factory
from .errors import ApiError
from .routers import auth, books, fanqie, health, models, publications, rules
from .rules import RuleService, rule_refresh_loop
from .security import LoginThrottle
from .services.fanqie import FanqieAccountService, FanqieService
from .services.llm import LLMService
from .services.model_security import migrate_legacy_model_keys
from .services.workspaces import WorkspaceService
from .worker import JobWorker

logger = logging.getLogger("autotomato")

_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: blob:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_HTTP_ERRORS: dict[int, tuple[str, str]] = {
    400: ("BAD_REQUEST", "请求格式不正确。"),
    401: ("UNAUTHORIZED", "请先登录。"),
    403: ("FORBIDDEN", "没有权限执行此操作。"),
    404: ("NOT_FOUND", "接口不存在。"),
    405: ("METHOD_NOT_ALLOWED", "请求方法不被支持。"),
    409: ("CONFLICT", "当前状态不允许执行此操作。"),
    413: ("REQUEST_TOO_LARGE", "请求体过大，请缩减提交内容后重试。"),
    415: ("UNSUPPORTED_MEDIA_TYPE", "不支持的请求内容类型。"),
    429: ("TOO_MANY_REQUESTS", "请求过于频繁，请稍后重试。"),
}


def _error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    extra: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "extra": extra or {}}},
        headers=headers,
    )


_VALIDATION_TEXT: dict[str, str] = {
    "missing": "为必填项",
    "string_type": "必须是字符串",
    "int_parsing": "必须是整数",
    "int_type": "必须是整数",
    "float_parsing": "必须是数字",
    "bool_parsing": "必须是布尔值",
    "bool_type": "必须是布尔值",
    "list_type": "必须是数组",
    "dict_type": "必须是对象",
    "model_attributes_type": "必须是对象",
    "string_too_short": "长度不能少于 {min_length} 个字符",
    "string_too_long": "长度不能超过 {max_length} 个字符",
    "too_short": "至少需要 {min_length} 项",
    "too_long": "最多允许 {max_length} 项",
    "greater_than": "必须大于 {gt}",
    "greater_than_equal": "不能小于 {ge}",
    "less_than": "必须小于 {lt}",
    "less_than_equal": "不能大于 {le}",
    "literal_error": "取值不在允许范围内",
    "enum": "取值不在允许范围内",
    "int_from_float": "必须是整数",
}


def _validation_message(errors: list[dict[str, Any]]) -> str:
    if not errors:
        return "请求参数校验失败。"
    first = errors[0]
    raw_loc = list(first.get("loc") or ())
    if raw_loc and raw_loc[0] in ("body", "query", "path", "header", "cookie"):
        raw_loc = raw_loc[1:]
    field = ".".join(str(part) for part in raw_loc) or "请求体"
    etype = str(first.get("type") or "")
    msg = str(first.get("msg") or "参数不合法")
    ctx = first.get("ctx") or {}
    if etype == "json_invalid":
        return "请求体不是合法的 JSON。"
    if etype == "value_error":
        detail = msg.removeprefix("Value error, ").strip()
        # 领域校验消息本身就是中文提示，直接返回。
        if any("\u4e00" <= ch <= "\u9fff" for ch in detail):
            return detail if detail.endswith(("。", "！", "？")) else detail + "。"
        return f"请求参数校验失败：{field} {detail}。"
    template = _VALIDATION_TEXT.get(etype)
    if template is not None:
        values = {key: str(value) for key, value in ctx.items() if not isinstance(value, (list, dict))}
        try:
            detail = template.format(**values)
        except (KeyError, IndexError):
            detail = template.split("{")[0].rstrip(" ，") or msg
        return f"请求参数校验失败：{field}{detail}。"
    return f"请求参数校验失败：{field} {msg}。"


_SECURITY_HEADER_DEFAULTS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
)


def _with_security_headers(message: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
    """在下游响应头基础上按 setdefault 语义补齐安全头，保留下游显式设置的值。"""
    headers = list(message.get("headers") or [])
    existing = {name.lower() for name, _ in headers}
    defaults = list(_SECURITY_HEADER_DEFAULTS)
    if str(scope.get("path") or "").startswith("/api"):
        defaults.append((b"cache-control", b"no-store"))
    else:
        defaults.append((b"content-security-policy", _CSP.encode("latin-1")))
    for name, value in defaults:
        if name not in existing:
            headers.append((name, value))
    updated = dict(message)
    updated["headers"] = headers
    return updated


class HttpSecurityMiddleware:
    """纯 ASGI 安全中间件：在读取层限制请求体，并为所有响应补齐安全头。

    M-01：请求体上限不能只信 Content-Length。进入路由/JSON 解析之前，直接按 ASGI
    ``receive`` 消息累计实际字节（chunked、无 Content-Length 同样生效）；超过上限立即
    返回 413 并带 ``Connection: close``，不再调用 ``receive()``，因此不会把超限请求体
    完整读入，也不会进入认证与 Pydantic 解析。未超限时把已读字节重放给下游，普通 JSON
    请求行为不变。先声明 Content-Length 且已超限的请求甚至不会触发一次 receive。
    """

    def __init__(self, app: Any, *, max_bytes: int = 0) -> None:
        self.app = app
        self.max_bytes = max(0, int(max_bytes or 0))

    async def _send_error(
        self,
        scope: dict[str, Any],
        send: Callable[[dict[str, Any]], Any],
        status: int,
        code: str,
        message: str,
        *,
        close: bool = False,
    ) -> None:
        headers = {"Connection": "close"} if close else None
        response = _error_response(status, code, message, headers=headers)
        start = {
            "type": "http.response.start",
            "status": response.status_code,
            "headers": list(response.raw_headers),
        }
        try:
            await send(_with_security_headers(start, scope))
            await send({"type": "http.response.body", "body": response.body, "more_body": False})
        except Exception:  # noqa: BLE001 - 客户端已断开时忽略发送失败
            pass

    async def _send_too_large(
        self, scope: dict[str, Any], send: Callable[[dict[str, Any]], Any]
    ) -> None:
        await self._send_error(
            scope,
            send,
            413,
            "REQUEST_TOO_LARGE",
            "请求体过大，请缩减提交内容后重试。",
            close=True,
        )

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                message = _with_security_headers(message, scope)
            await send(message)

        max_bytes = self.max_bytes
        if max_bytes <= 0:
            await self.app(scope, receive, send_with_headers)
            return

        headers = Headers(scope=scope)
        for raw_length in headers.getlist("content-length"):
            try:
                declared = int(raw_length)
            except (TypeError, ValueError):
                declared = None
            if declared is not None and declared > max_bytes:
                await self._send_too_large(scope, send)
                return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            message_type = message.get("type")
            if message_type == "http.disconnect":
                await self._send_error(
                    scope, send, 400, "BAD_REQUEST", "请求体读取中断。", close=True
                )
                return
            if message_type != "http.request":
                continue
            body = message.get("body", b"") or b""
            if body:
                total += len(body)
                if total > max_bytes:
                    # 丢弃当前块并立即返回；不读取剩余请求体。
                    await self._send_too_large(scope, send)
                    return
                chunks.append(body)
            if not message.get("more_body", False):
                break

        replay_body = b"".join(chunks)
        replayed = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": replay_body, "more_body": False}
            # 请求体已交付完毕；后续 disconnect 语义继续由原始 receive 提供。
            return await receive()

        await self.app(scope, replay_receive, send_with_headers)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    init_db(app.state.engine)
    with app.state.session_factory() as db:
        bootstrap_admin(db, settings)
        app.state.rule_service.bootstrap(db)
        app.state.fanqie_account.purge_legacy_qr_state(db)
        migrate_legacy_model_keys(db, settings)
    tasks: list[asyncio.Task[Any]] = []
    if app.state.worker_enabled:
        app.state.worker.recover()
        await app.state.worker.start()
        try:
            hours = float(settings.rule_refresh_hours or 0)
        except (TypeError, ValueError):
            hours = 0.0
        if hours > 0:
            tasks.append(
                asyncio.create_task(
                    rule_refresh_loop(app.state.rule_service, app.state.session_factory, hours),
                    name="autotomato-rules",
                )
            )
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if app.state.worker_enabled:
            await app.state.worker.stop()


def create_app(
    settings: Settings | None = None,
    *,
    llm_service: LLMService | None = None,
    fanqie_factory: Callable[..., Any] | None = None,
    word_count_service: Any | None = None,
    worker_enabled: bool | None = None,
    worker_poll_interval: float = 0.25,
    max_word_count_retries: int = 3,
) -> FastAPI:
    settings = settings or get_settings()
    Path(settings.data_dir).mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings)
    session_factory = make_session_factory(engine)
    rule_service = RuleService(settings)
    fanqie_account = FanqieAccountService(settings)
    workspace_service = WorkspaceService(settings)
    llm = llm_service or LLMService(settings)
    if word_count_service is not None:
        # 测试可注入离线字数校验器；成稿校验与写作循环共用同一个实现。
        workspace_service.wordcount = word_count_service
    factory = fanqie_factory or (
        lambda rules, credentials: FanqieService(settings, rules, credentials)
    )
    enabled = settings.worker_enabled if worker_enabled is None else bool(worker_enabled)

    app = FastAPI(
        title="AutoTomatoWriter",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.rule_service = rule_service
    app.state.fanqie_account = fanqie_account
    app.state.workspace_service = workspace_service
    app.state.llm_service = llm
    app.state.fanqie_factory = factory
    app.state.worker_enabled = enabled
    app.state.worker = JobWorker(
        settings,
        session_factory,
        llm,
        workspace_service,
        rule_service,
        fanqie_account,
        fanqie_factory=factory,
        word_count_service=word_count_service,
        poll_interval=worker_poll_interval,
        max_word_count_retries=max_word_count_retries,
    )
    app.state.login_throttle = LoginThrottle()

    # 立即初始化数据库与初始数据；即使调用方没有进入 lifespan，接口也可用。
    init_db(engine)
    with session_factory() as db:
        bootstrap_admin(db, settings)
        rule_service.bootstrap(db)
        fanqie_account.purge_legacy_qr_state(db)
        migrate_legacy_model_keys(db, settings)

    @app.exception_handler(ApiError)
    async def handle_api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _error_response(
            exc.status_code, exc.code, exc.message, extra=exc.extra, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = list(exc.errors())
        sanitized: list[dict[str, Any]] = []
        for item in errors[:30]:
            sanitized.append(
                {
                    "loc": [str(part) for part in (item.get("loc") or ())],
                    "msg": str(item.get("msg") or ""),
                    "type": str(item.get("type") or ""),
                }
            )
        return _error_response(
            422,
            "VALIDATION_ERROR",
            _validation_message(errors),
            extra={"errors": sanitized},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        status = int(exc.status_code)
        code, message = _HTTP_ERRORS.get(status, ("HTTP_ERROR", "请求处理失败。"))
        if status == 404 and not request.url.path.startswith("/api"):
            message = "资源不存在。"
        elif status == 404:
            message = "接口不存在。"
        return _error_response(
            status,
            code,
            message,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("接口发生未预期异常", exc_info=exc)
        return _error_response(500, "INTERNAL_ERROR", "服务器内部错误，请稍后重试。")

    # M-01：用纯 ASGI 中间件在 receive 层按实际字节限体，替换原先只检查 Content-Length
    # 的 BaseHTTPMiddleware 实现；安全响应头在同一中间件中补齐。
    app.add_middleware(
        HttpSecurityMiddleware,
        max_bytes=int(settings.max_request_bytes or 0),
    )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(books.router)
    app.include_router(publications.router)
    app.include_router(models.router)
    app.include_router(fanqie.router)
    app.include_router(rules.router)

    @app.api_route(
        "/api/{full_path:path}",
        methods=["POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    async def api_not_found(full_path: str) -> JSONResponse:
        return _error_response(404, "NOT_FOUND", "接口不存在。")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str) -> Any:
        if full_path == "api" or full_path.startswith("api/"):
            return _error_response(404, "NOT_FOUND", "接口不存在。")
        dist = settings.frontend_dist.resolve()
        index = dist / "index.html"
        if full_path:
            candidate = (dist / full_path).resolve()
            try:
                candidate.relative_to(dist)
            except ValueError:
                candidate = None
            if candidate is not None and candidate.is_file():
                cache = (
                    "public, max-age=31536000, immutable"
                    if full_path.startswith("assets/")
                    else "no-cache"
                )
                return FileResponse(candidate, headers={"Cache-Control": cache})
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return _error_response(
            503,
            "FRONTEND_NOT_BUILT",
            "前端页面尚未构建，请先构建前端，或直接访问 /api 接口。",
        )

    return app


def __getattr__(name: str) -> Any:
    """延迟创建默认应用，避免仅导入模块（如测试收集）时初始化数据目录。"""
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=os.getenv("ATW_HOST", "127.0.0.1"),
        port=int(os.getenv("ATW_PORT", "8000")),
    )
