from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    repo_root: Path
    data_dir: Path
    database_url: str
    node_binary: str
    upstream_root: Path
    frontend_dist: Path
    bundled_rules_path: Path
    rule_feed_url: str
    rule_refresh_hours: float
    worker_enabled: bool
    cookie_secure: bool
    session_days: int
    session_cookie_name: str
    max_request_bytes: int

    @property
    def master_key_path(self) -> Path:
        return self.data_dir / "master.key"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "autotomato.db"

    @property
    def workspaces_root(self) -> Path:
        return self.data_dir / "workspaces"

    @classmethod
    def from_env(cls) -> "Settings":
        repo_root = Path(__file__).resolve().parents[2]
        data_dir = Path(os.getenv("ATW_DATA_DIR", str(repo_root / ".data"))).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        database_url = os.getenv("ATW_DATABASE_URL") or (
            "sqlite:///" + (data_dir / "autotomato.db").as_posix()
        )
        node_binary = (
            os.getenv("ATW_NODE_BINARY")
            or shutil.which("node")
            or "node"
        )
        upstream_root = Path(
            os.getenv("ATW_UPSTREAM_ROOT", str(repo_root / "backend" / "upstream"))
        ).resolve()
        frontend_dist = Path(
            os.getenv("ATW_FRONTEND_DIST", str(repo_root / "frontend" / "dist"))
        ).resolve()
        bundled_rules = Path(
            os.getenv("ATW_BUNDLED_RULES_PATH", str(repo_root / "rules" / "fanqie.json"))
        ).resolve()
        return cls(
            repo_root=repo_root,
            data_dir=data_dir,
            database_url=database_url,
            node_binary=node_binary,
            upstream_root=upstream_root,
            frontend_dist=frontend_dist,
            bundled_rules_path=bundled_rules,
            rule_feed_url=os.getenv(
                "ATW_RULE_FEED_URL",
                "https://raw.githubusercontent.com/pymcn6/AutoTomatoWriter/main/rules/fanqie.json",
            ),
            rule_refresh_hours=float(os.getenv("ATW_RULE_REFRESH_HOURS", "24")),
            worker_enabled=_as_bool(os.getenv("ATW_WORKER_ENABLED"), True),
            cookie_secure=_as_bool(os.getenv("ATW_COOKIE_SECURE"), False),
            session_days=int(os.getenv("ATW_SESSION_DAYS", "7")),
            session_cookie_name=os.getenv("ATW_SESSION_COOKIE", "atw_session"),
            max_request_bytes=int(os.getenv("ATW_MAX_REQUEST_BYTES", "1048576")),
        )


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()


def reset_settings_cache() -> None:
    get_settings.cache_clear()

