"""uvicorn 入口：uvicorn trading.entrypoints.api:app"""
from ..main import app

__all__ = ["app"]
