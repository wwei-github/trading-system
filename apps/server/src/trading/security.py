"""密码哈希、会话与权限。使用标准库 PBKDF2，不引入额外依赖。"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from .config import get_settings

ROLE_ORDER = ["observer", "researcher", "operator", "admin"]

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "observer": {"view"},
    "researcher": {"view", "import_data", "run_backtest", "manage_strategy", "export"},
    "operator": {"view", "ack_alert", "pause_resume", "cancel_order", "request_exit", "reconcile"},
    "admin": {
        "view",
        "import_data",
        "run_backtest",
        "manage_strategy",
        "export",
        "ack_alert",
        "pause_resume",
        "cancel_order",
        "request_exit",
        "reconcile",
        "manage_account",
        "manage_deployment",
        "manage_user",
        "manage_limits",
        "manage_live",
    },
}


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    iterations = 260_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations_s, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iterations_s)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), iterations)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception:
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(24)


def session_expiry() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=get_settings().session_ttl_seconds)


def permissions_for(role: str) -> set[str]:
    return set(ROLE_PERMISSIONS.get(role, set()))


def has_permission(role: str, permission: str) -> bool:
    return permission in permissions_for(role)


def role_rank(role: str) -> int:
    try:
        return ROLE_ORDER.index(role)
    except ValueError:
        return -1
