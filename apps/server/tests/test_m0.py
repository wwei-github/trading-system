"""M0 集成测试：健康检查、登录授权、市场隔离、SSE。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from trading.db import get_sessionmaker
from trading.models import Account, User
from trading.models import new_id
from trading.security import hash_password


def bootstrap(client: TestClient, username="admin", password="admin-pass-123", markets=None):
    r = client.post(
        "/api/v1/admin/bootstrap",
        json={"username": username, "password": password, "markets": markets or ["cn", "crypto"]},
    )
    assert r.status_code == 200, r.text
    return r.json()


def login(client: TestClient, username="admin", password="admin-pass-123"):
    r = client.post("/api/v1/session", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def make_user(username, role, markets, account_ids=None, password="pass-12345"):
    db = get_sessionmaker()()
    user = User(
        id=new_id("usr"),
        username=username,
        display_name=username,
        password_hash=hash_password(password),
        role=role,
        markets=markets,
        account_ids=account_ids or [],
    )
    db.add(user)
    db.commit()
    uid = user.id
    db.close()
    return uid


def make_account(market, account_id, name="paper"):
    db = get_sessionmaker()()
    db.add(Account(id=account_id, market=market, name=name, kind="PAPER", environment="PAPER", currency="CNY" if market == "cn" else "USDT"))
    db.commit()
    db.close()


def test_health_live_and_ready(client):
    assert client.get("/health/live").status_code == 200
    r = client.get("/health/ready")
    assert r.status_code == 200
    assert r.json()["status"] == "ready"


def test_ready_fails_when_database_down(monkeypatch):
    from trading.api.routers import health

    monkeypatch.setattr(health, "check_database", lambda: False)
    with TestClient(health.app if hasattr(health, "app") else __import__("trading.main", fromlist=["app"]).app) as c:
        assert c.get("/health/live").status_code == 200
        assert c.get("/health/ready").status_code == 503


def test_openapi_export(client):
    r = client.get("/openapi.json")
    assert r.status_code == 200
    assert "/health/live" in r.json()["paths"]


def test_login_logout_and_csrf(client):
    bootstrap(client)
    assert client.get("/api/v1/session").status_code == 401
    session = login(client)
    assert session["user"]["role"] == "admin"
    assert client.get("/api/v1/session").status_code == 200
    # 无 CSRF 退出失败
    assert client.delete("/api/v1/session").status_code == 403
    r = client.delete("/api/v1/session", headers={"X-CSRF-Token": session["csrf_token"]})
    assert r.status_code == 200
    assert client.get("/api/v1/session").status_code == 401


def test_observer_cannot_publish_and_market_isolation(client):
    bootstrap(client)
    make_user("viewer", "observer", ["cn"], ["acc_cn"])
    make_account("cn", "acc_cn")
    make_account("crypto", "acc_crypto")
    login(client, "viewer", "pass-12345")
    # 只能看到 cn 市场
    assert client.get("/api/v1/markets/cn/accounts").status_code == 200
    r = client.get("/api/v1/markets/crypto/accounts")
    assert r.status_code == 403
    # 观察员写偏好可以保存个人视图，但受 CSRF 保护
    csrf = client.get("/api/v1/session").json()["csrf_token"]
    assert client.put("/api/v1/markets/cn/preferences", json={"payload": {"x": 1}}).status_code == 403
    r = client.put("/api/v1/markets/cn/preferences", json={"payload": {"x": 1}}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200


def test_preferences_roundtrip(client):
    bootstrap(client)
    session = login(client)
    h = {"X-CSRF-Token": session["csrf_token"]}
    r = client.put("/api/v1/markets/cn/preferences", json={"payload": {"filter": "A"}}, headers=h)
    assert r.status_code == 200 and r.json()["version"] == 1
    r = client.put("/api/v1/markets/cn/preferences", json={"payload": {"filter": "B"}}, headers=h)
    assert r.json()["version"] == 2
    assert client.get("/api/v1/markets/cn/preferences").json()["payload"]["filter"] == "B"


def test_snapshot_and_events(client):
    bootstrap(client)
    make_account("cn", "acc_cn")
    session = login(client)
    snap = client.get("/api/v1/markets/cn/snapshot").json()
    assert snap["market"] == "cn" and snap["cursor"] == "0"
    r = client.get("/api/v1/markets/cn/events?once=true&after=0")
    assert r.status_code == 200 and r.json()["items"] == []


def test_account_forbidden_header(client):
    bootstrap(client)
    login(client)
    r = client.get("/api/v1/markets/cn/snapshot", headers={"X-Account-Id": "acc_other"})
    assert r.status_code == 403
