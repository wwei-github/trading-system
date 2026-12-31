"""健康检查与 OpenAPI。"""
from __future__ import annotations

from fastapi import APIRouter

from ...config import get_settings
from ...db import check_database

router = APIRouter(tags=["system"])


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok", "service": get_settings().service_name}


@router.get("/health/ready")
def ready() -> dict[str, str]:
    if not check_database():
        from fastapi import HTTPException

        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready", "service": get_settings().service_name}
