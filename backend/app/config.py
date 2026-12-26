from __future__ import annotations

import ipaddress
import os
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_trusted_proxies(
    raw: str | Iterable[str] | None,
) -> tuple[IPNetwork, ...]:
    """把逗号分隔的 IP/CIDR 配置解析为网段；非法条目抛出 ValueError（启动时快速失败）。"""
    if raw is None:
        return ()
    if isinstance(raw, str):
        items = [part for part in raw.split(",")]
    else:
        items = [part for entry in raw for part in str(entry).split(",")]
    networks: list[IPNetwork] = []
    for item in items:
        text = item.strip()
        if not text:
            continue
        try:
            networks.append(ipaddress.ip_network(text, strict=False))
        except ValueError as exc:
            raise ValueError(f"ATW_TRUSTED_PROXIES 含无效的 IP/CIDR：{text!r}") from exc
    return tuple(networks)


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
    # 可信反向代理的 IP/CIDR，逗号分隔或逐项给出；默认为空表示只信任 TCP 对端地址，
    # 忽略客户端可伪造的 X-Forwarded-For。放在末尾并带默认值，兼容手工构造的 Settings。
    trusted_proxies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        raw = self.trusted_proxies
        if not isinstance(raw, tuple) or any(not isinstance(item, str) for item in raw):
            normalized = tuple(str(net) for net in parse_trusted_proxies(raw))
            object.__setattr__(self, "trusted_proxies", normalized)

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
                "https://cdn.jsdelivr.net/gh/pymcn6/AutoTomatoWriter@main/rules/fanqie.json",
            ),
            # 默认关闭自动拉取规则（M-05）：规则源可变且未验签，只有显式配置正数小时数才开启。
            rule_refresh_hours=float(os.getenv("ATW_RULE_REFRESH_HOURS", "0")),
            worker_enabled=_as_bool(os.getenv("ATW_WORKER_ENABLED"), True),
            # 默认要求 HTTPS 才发送会话 Cookie（H-02）；本地纯 HTTP 开发需显式设 false。
            cookie_secure=_as_bool(os.getenv("ATW_COOKIE_SECURE"), True),
            session_days=int(os.getenv("ATW_SESSION_DAYS", "7")),
            session_cookie_name=os.getenv("ATW_SESSION_COOKIE", "atw_session"),
            max_request_bytes=int(os.getenv("ATW_MAX_REQUEST_BYTES", "1048576")),
            trusted_proxies=tuple(
                str(net)
                for net in parse_trusted_proxies(os.getenv("ATW_TRUSTED_PROXIES", ""))
            ),
        )


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
