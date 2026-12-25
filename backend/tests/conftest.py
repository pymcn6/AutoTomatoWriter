from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import Base
from app.models import RuleVersion  # noqa: F401  (registers every table)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        repo_root=PROJECT_ROOT,
        data_dir=tmp_path,
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        node_binary="node",
        upstream_root=PROJECT_ROOT / "backend" / "upstream",
        frontend_dist=PROJECT_ROOT / "frontend" / "dist",
        bundled_rules_path=PROJECT_ROOT / "rules" / "fanqie.json",
        rule_feed_url="https://example.invalid/rules/fanqie.json",
        rule_refresh_hours=24.0,
        worker_enabled=False,
        cookie_secure=False,
        session_days=7,
        session_cookie_name="atw_session",
        max_request_bytes=1_048_576,
    )


@pytest.fixture
def db_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    local = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = local()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
