from __future__ import annotations

import hashlib
import json

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models import RuleVersion
from app.rules import RouteRule, RuleService, load_rules_text


def _bundled_payload(settings) -> dict:
    return json.loads(settings.bundled_rules_path.read_text(encoding="utf-8"))


def test_bundled_rules_use_current_read_only_catalog_endpoints(settings) -> None:
    rules = load_rules_text(settings.bundled_rules_path.read_text(encoding="utf-8"))

    assert rules.revision == 4
    assert rules.routes["categories"].path == "/app/book/category_list/v0/"
    assert rules.routes["labels"].path == "/app/book/label_list/v0/"
    assert rules.routes["label_config"].path == "/app/node/config/list"
    assert rules.routes["label_config"].query == {"config_key": "serial_book_label_setting"}
    assert rules.routes["create_book"].path == "/api/author/book/create/v0/"


def test_rule_paths_only_add_current_catalog_exceptions(settings) -> None:
    for path in (
        "/api/author/book/book_list/v0",
        "/app/book/category_list/v0/",
        "/app/book/label_list/v0/",
        "/app/node/config/list",
    ):
        assert RouteRule(path=path).path == path

    for path in (
        "/app/book/other/v0/",
        "/app/node/config/other",
        "/app/book/label_list/v0/../../api/author/secret",
        "//evil.example/api/author/book/book_list/v0",
        "/api/author/../secret",
    ):
        with pytest.raises(ValidationError):
            RouteRule(path=path)


def test_bootstrap_installs_newer_bundled_rules_over_existing_active_version(
    settings,
) -> None:
    engine = create_engine(settings.database_url)
    from app.db import Base

    Base.metadata.create_all(bind=engine)
    payload = _bundled_payload(settings)
    old_payload = {**payload, "revision": 3}
    old_payload["routes"] = {**payload["routes"]}
    # revision 3 在引入分组限额前没有这个路由；真实升级不能先严格要求旧包。
    old_payload["routes"].pop("label_config")
    old_payload["routes"]["labels"] = {
        **payload["routes"]["labels"],
        "path": "/api/author/book/group_category_list/v0/",
    }
    old_raw = json.dumps(old_payload, ensure_ascii=False)
    with Session(engine) as db:
        db.add(
            RuleVersion(
                revision=3,
                raw_text=old_raw,
                content_sha256=hashlib.sha256(old_raw.encode("utf-8")).hexdigest(),
                source="bundled",
                is_active=True,
            )
        )
        db.commit()

        service = RuleService(settings)
        installed = service.bootstrap(db)
        assert installed.revision == 4
        assert installed.is_active is True
        assert installed.source == "bundled"
        assert json.loads(installed.raw_text)["routes"]["labels"]["path"] == "/app/book/label_list/v0/"

        rows = list(db.scalars(select(RuleVersion).order_by(RuleVersion.revision)))
        assert [(row.revision, row.is_active) for row in rows] == [(3, False), (4, True)]

        # Re-running with the current bundle and calling current() must be idempotent.
        again = service.bootstrap(db)
        assert again.id == installed.id
        version, active = service.current(db)
        assert version.revision == 4
        assert active.routes["labels"].path == "/app/book/label_list/v0/"
        assert len(list(db.scalars(select(RuleVersion)))) == 2
    engine.dispose()
