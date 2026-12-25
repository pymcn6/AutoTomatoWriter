from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api", tags=["健康检查"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
