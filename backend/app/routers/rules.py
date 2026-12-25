from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..deps import get_db, require_ready_principal
from ..serializers import utc_text

router = APIRouter(
    prefix="/api",
    tags=["规则"],
    dependencies=[Depends(require_ready_principal)],
)


def _meta(request: Request, db: Session) -> dict[str, Any]:
    meta = request.app.state.rule_service.meta(db)
    meta["installed_at"] = utc_text(meta.get("installed_at"))
    meta["last_checked_at"] = utc_text(meta.get("last_checked_at"))
    return meta


@router.get("/rules")
def get_rules(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    return _meta(request, db)


@router.get("/rules/content")
def get_rules_content(
    request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    service = request.app.state.rule_service
    version, rules = service.current(db)
    data = _meta(request, db)
    try:
        data["rules"] = json.loads(version.raw_text)
    except (TypeError, json.JSONDecodeError):
        data["rules"] = rules.model_dump(mode="json")
    return data


@router.post("/rules/refresh")
async def refresh_rules(request: Request) -> dict[str, Any]:
    service = request.app.state.rule_service
    session_factory = request.app.state.session_factory
    with session_factory() as db:
        result = await service.refresh(db)
    result = dict(result)
    result["checked_at"] = utc_text(result.get("checked_at"))
    return result
