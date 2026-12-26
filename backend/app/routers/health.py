from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from ..models import User

router = APIRouter(prefix="/api", tags=["健康检查"])
logger = logging.getLogger("autotomato.health")

# 探测不能长时间占住线程/连接：SQLite 被排他锁住时 1.5 秒内失败并返回 503，
# 远小于 Docker healthcheck 的 3 秒超时；探测完成后恢复连接原有 busy_timeout。
_DB_PROBE_BUSY_TIMEOUT_MS = 1500


def _database_ok(request: Request) -> bool:
    """轻量数据库活性检查：真实读取 users 表（不是不触碰文件的 SELECT 1）。"""
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        return False
    try:
        with engine.connect() as conn:
            if conn.dialect.name == "sqlite":
                original = conn.exec_driver_sql("PRAGMA busy_timeout").scalar()
                conn.exec_driver_sql(f"PRAGMA busy_timeout={int(_DB_PROBE_BUSY_TIMEOUT_MS)}")
                try:
                    conn.execute(select(User.id).limit(1)).first()
                finally:
                    try:
                        restore = int(original) if original is not None else 30000
                        conn.exec_driver_sql(f"PRAGMA busy_timeout={restore}")
                    except Exception:  # noqa: BLE001 - 连接可能已经失效，交给连接池废弃
                        pass
            else:
                conn.execute(select(User.id).limit(1)).first()
        return True
    except Exception as exc:  # noqa: BLE001 - 健康检查必须把任何 DB 异常转为 503
        logger.warning("健康检查：数据库探测失败：%s", exc)
        return False


def _worker_state(request: Request) -> str:
    """返回 worker 状态：``ok`` / ``disabled`` / ``error``。

    不修改 worker.py，只做兼容性探测：启用 worker 时要求两个后台循环任务仍然存活、
    事件循环仍在运行且未进入停止流程。当前 worker 没有心跳时间戳，因此“循环卡死在
    某一步但任务尚未结束”的情况无法可靠发现；若未来 worker 暴露单调时钟心跳字段
    ``last_heartbeat_monotonic``（float 秒），这里会额外校验其新鲜度。
    """
    if not bool(getattr(request.app.state, "worker_enabled", False)):
        return "disabled"
    worker = getattr(request.app.state, "worker", None)
    if worker is None:
        return "error"
    try:
        interval = float(getattr(worker, "poll_interval", 0.25))
    except (TypeError, ValueError):
        interval = 0.25
    beat = getattr(worker, "last_heartbeat_monotonic", None)
    if isinstance(beat, (int, float)) and not isinstance(beat, bool):
        age = time.monotonic() - float(beat)
        if age < 0 or age > max(30.0, interval * 20):
            return "error"
    try:
        stopping = bool(getattr(worker, "_stopping", False))
        tasks = getattr(worker, "_tasks", None)
        loop = getattr(worker, "_loop", None)
    except Exception:  # noqa: BLE001
        return "error"
    if stopping or not tasks:
        return "error"
    for task in tasks:
        if not isinstance(task, asyncio.Task) or task.done() or task.cancelled():
            return "error"
    if loop is None or loop.is_closed() or not loop.is_running():
        return "error"
    return "ok"


@router.get("/health")
def health(request: Request) -> JSONResponse:
    database_ok = _database_ok(request)
    worker_state = _worker_state(request)
    if database_ok and worker_state != "error":
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})
    return JSONResponse(
        {
            "status": "unavailable",
            "checks": {
                "database": "ok" if database_ok else "error",
                "worker": worker_state,
            },
        },
        status_code=503,
        headers={"Cache-Control": "no-store"},
    )
