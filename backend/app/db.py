from __future__ import annotations

import logging
from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, event, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings

logger = logging.getLogger(__name__)

_ACTIVE_JOB_SQL = "('queued', 'running', 'waiting_approval', 'paused')"

_ROLE_ROUTES_REBUILD_SQL: tuple[str, ...] = (
    "ALTER TABLE role_routes RENAME TO role_routes_legacy",
    """
    CREATE TABLE role_routes (
        id INTEGER NOT NULL PRIMARY KEY,
        role VARCHAR(30) NOT NULL,
        model_id INTEGER NOT NULL,
        priority INTEGER NOT NULL,
        thinking_effort VARCHAR(16) DEFAULT 'inherit' NOT NULL,
        FOREIGN KEY(model_id) REFERENCES llm_models (id) ON DELETE CASCADE,
        CONSTRAINT uq_role_model_thinking
            UNIQUE (role, model_id, thinking_effort)
    )
    """,
    "INSERT INTO role_routes (id, role, model_id, priority, thinking_effort) "
    "SELECT id, role, model_id, priority, 'inherit' FROM role_routes_legacy",
    "DROP TABLE role_routes_legacy",
    "CREATE INDEX ix_role_routes_role ON role_routes (role)",
)


class Base(DeclarativeBase):
    pass


def make_engine(settings) -> Engine:
    url = settings.database_url
    connect_args = {}
    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def begin_write(db: Session) -> None:
    """在 SQLite 上取得写锁后再读取受保护状态，避免检查与写入之间被领取/删除抢占。"""
    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        if db.in_transaction():
            db.rollback()
        return
    if db.in_transaction():
        db.rollback()
    db.execute(text("BEGIN IMMEDIATE"))


engine = make_engine(get_settings())
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(bind: Engine | None = None) -> None:
    from . import models  # noqa: F401

    target = bind or engine
    Base.metadata.create_all(bind=target)
    if target.dialect.name != "sqlite":
        return
    _ensure_security_columns(target)
    _ensure_thinking_effort_columns(target)
    _backfill_plan_hashes(target)
    _install_active_job_guard(target)


def _ensure_security_columns(bind: Engine) -> None:
    """为已有 SQLite 数据库补充可空的安全字段；重复执行无副作用。"""
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    columns = {
        "books": ({"plan_input_hash"},),
        "jobs": ({"plan_input_hash"},),
    }
    for table, (required,) in columns.items():
        if table not in tables:
            continue
        existing = {column["name"] for column in inspector.get_columns(table)}
        for name in sorted(required - existing):
            try:
                with bind.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} VARCHAR(64)"))
                logger.info("数据库迁移：已为 %s 增加 %s", table, name)
            except DBAPIError as exc:
                # 多进程同时启动时另一个进程可能已完成同一迁移。
                if "duplicate column name" not in str(exc).lower():
                    raise


def _ensure_thinking_effort_columns(bind: Engine) -> None:
    """给旧库补充可配置的思考挡位，并把角色路由升级为可重复引用同一模型。

    旧表有 UNIQUE(role, model_id)，SQLite 无法直接删除该约束，因此重建
    role_routes，将原条目无损迁移为 inherit（跟随模型默认挡位）。SQLite 的
    DDL 默认会隐式提交，这里使用 DBAPI 的显式 BEGIN IMMEDIATE 事务，确保
    重命名、复制和建索引全部成功才提交；中途失败会完整回滚，重启后可重试。
    """
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    if "llm_models" in tables:
        columns = {column["name"] for column in inspector.get_columns("llm_models")}
        if "thinking_effort" not in columns:
            try:
                with bind.begin() as conn:
                    conn.execute(
                        text(
                            "ALTER TABLE llm_models ADD COLUMN "
                            "thinking_effort VARCHAR(16) NOT NULL DEFAULT 'phase'"
                        )
                    )
            except DBAPIError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
            logger.info("数据库迁移：已为 llm_models 增加 thinking_effort")
    if "role_routes" not in tables:
        return
    columns = {column["name"] for column in inspector.get_columns("role_routes")}
    if "thinking_effort" in columns:
        return
    raw = bind.raw_connection()
    try:
        dbapi = raw.driver_connection
        previous_isolation = dbapi.isolation_level
        dbapi.isolation_level = None
        cursor = dbapi.cursor()
        migrated = False
        try:
            cursor.execute("BEGIN IMMEDIATE")
            # 拿锁后重新检查，避免两个进程依据同一份旧结构重复重建。
            cursor.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'role_routes'"
            )
            if cursor.fetchone() is not None:
                cursor.execute("PRAGMA table_info(role_routes)")
                current = {row[1] for row in cursor.fetchall()}
                if "thinking_effort" not in current:
                    for statement in _ROLE_ROUTES_REBUILD_SQL:
                        cursor.execute(statement)
                    migrated = True
            if migrated:
                cursor.execute("COMMIT")
            else:
                cursor.execute("ROLLBACK")
        except BaseException:
            if dbapi.in_transaction:
                dbapi.rollback()
            raise
        finally:
            cursor.close()
            dbapi.isolation_level = previous_isolation
    finally:
        raw.close()
    if migrated:
        logger.info("数据库迁移：角色路由已支持同一模型选择多个思考挡位")


def _backfill_plan_hashes(bind: Engine) -> None:
    """升级旧库时，把结构完整的既有规划锚定到当前输入摘要，之后所有修改都会使其失效。"""
    from . import models

    with Session(bind) as db:
        changed = False
        books = db.scalars(
            select(models.Book).where(
                models.Book.plan_input_hash.is_(None),
                models.Book.outline_json.is_not(None),
            )
        ).all()
        for book in books:
            numbers = models.planned_chapter_numbers(book)
            if numbers == list(range(1, int(book.total_chapters or 0) + 1)):
                book.plan_input_hash = models.plan_input_digest(book)
                changed = True
        if changed:
            db.flush()
        jobs = db.scalars(
            select(models.Job).where(
                models.Job.plan_approved.is_(True),
                models.Job.plan_input_hash.is_(None),
            )
        ).all()
        for job in jobs:
            book = db.get(models.Book, job.book_id)
            if (
                book is not None
                and book.plan_approved
                and book.plan_input_hash
                and models.plan_is_current(book)
            ):
                job.plan_input_hash = book.plan_input_hash
                changed = True
        if changed:
            db.commit()


def _install_active_job_guard(bind: Engine) -> None:
    """安装每书至多一个活动任务的唯一索引；发现历史重复时保留一个并取消其余。"""
    from . import models

    with bind.connect() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                text(
                    "SELECT book_id, id, status FROM jobs "
                    f"WHERE status IN {_ACTIVE_JOB_SQL} "
                    "ORDER BY book_id ASC, CASE status "
                    "WHEN 'running' THEN 0 WHEN 'paused' THEN 1 "
                    "WHEN 'waiting_approval' THEN 2 ELSE 3 END, id ASC"
                )
            ).mappings().all()
            seen: set[int] = set()
            kept: dict[int, int] = {}
            duplicates: list[tuple[int, int, str]] = []
            for row in rows:
                book_id = int(row["book_id"])
                if book_id not in seen:
                    seen.add(book_id)
                    kept[book_id] = int(row["id"])
                else:
                    duplicates.append((int(row["id"]), book_id, str(row["status"])))
            now = models.utcnow()
            for job_id, book_id, _old_status in duplicates:
                message = (
                    f"数据库升级发现同一作品存在多个活动任务；保留任务 #{kept[book_id]}，"
                    f"本重复任务 #{job_id} 已取消。请核对后按需重新创建任务。"
                )
                conn.execute(
                    text(
                        "UPDATE jobs SET status='cancelled', cancel_requested=1, "
                        "pause_requested=0, current_stage='重复活动任务已清理', "
                        "error_code='DUPLICATE_ACTIVE_JOB', error_message=:message, "
                        "finished_at=:now, updated_at=:now WHERE id=:id"
                    ),
                    {"message": message, "now": now, "id": job_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO job_events "
                        "(job_id, chapter_number, level, step, message, created_at) "
                        "VALUES (:job_id, NULL, 'warning', 'system', :message, :now)"
                    ),
                    {"job_id": job_id, "message": message, "now": now},
                )
                conn.execute(
                    text(
                        "UPDATE publications SET status='cancelled', "
                        "error_code='DUPLICATE_ACTIVE_JOB', error_message=:message, "
                        "finished_at=:now, updated_at=:now "
                        "WHERE job_id=:job_id AND status='queued'"
                    ),
                    {"job_id": job_id, "message": message, "now": now},
                )
            if duplicates:
                logger.warning(
                    "数据库升级：清理了 %s 个重复活动任务（涉及 %s 本书）",
                    len(duplicates),
                    len({book_id for _, book_id, _ in duplicates}),
                )
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_active_book "
                f"ON jobs (book_id) WHERE status IN {_ACTIVE_JOB_SQL}"
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
