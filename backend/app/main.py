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
from starlette.exceptions import HTTPException as StarletteHTTPException

from .bootstrap import bootstrap_admin
from .config import Settings, get_settings
from .db import init_db, make_engine, make_session_factory
from .errors import ApiError
from .routers import auth, books, fanqie, health, models, publications, rules
from .rules import RuleService, rule_refresh_loop
from .security import LoginThrottle
from .services.fanqie import FanqieAccountService, FanqieService
from .services.fanqie_login import FanqieLoginService
from .services.llm import LLMService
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    init_db(app.state.engine)
    with app.state.session_factory() as db:
        bootstrap_admin(db, settings)
        app.state.rule_service.bootstrap(db)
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
    fanqie_login = FanqieLoginService(settings, fanqie_account)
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
        version="1.0.0",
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
    app.state.fanqie_login = fanqie_login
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

    @app.middleware("http")
    async def security_and_limits(request: Request, call_next):
        max_bytes = int(settings.max_request_bytes or 0)
        if max_bytes > 0:
            raw_length = request.headers.get("content-length")
            if raw_length:
                try:
                    declared = int(raw_length)
                except ValueError:
                    declared = 0
                if declared > max_bytes:
                    return _error_response(
                        413, "REQUEST_TOO_LARGE", "请求体过大，请缩减提交内容后重试。"
                    )
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if request.url.path.startswith("/api"):
            headers.setdefault("Cache-Control", "no-store")
        else:
            headers.setdefault("Content-Security-Policy", _CSP)
        return response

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
