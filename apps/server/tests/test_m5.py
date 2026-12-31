"""M5 集成与单元测试：真实通道准入、只读核账、环境隔离与受控实盘执行（F36–F37）。"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from trading.adapters import live as live_adapters
from trading.config import get_settings
from trading.db import get_sessionmaker
from trading.models import Account, AuditLog, Deployment, LiveConnection, Order, Position, User
from trading.sample_data import sample_csv_text
from trading.security import hash_password
from trading.services import live as live_service
from trading.services import paper as paper_service

TZ = timezone.utc


def setup_admin(client: TestClient):
    r = client.post("/api/v1/admin/bootstrap", json={"username": "admin", "password": "admin-pass-123"})
    assert r.status_code == 200, r.text
    r = client.post("/api/v1/session", json={"username": "admin", "password": "admin-pass-123"})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def make_user(username, role, markets=None, account_ids=None, password="pass-12345"):
    db = get_sessionmaker()()
    user = User(
        id=f"usr_{username}",
        username=username,
        display_name=username,
        password_hash=hash_password(password),
        role=role,
        markets=markets or ["cn", "crypto"],
        account_ids=account_ids or [],
    )
    db.add(user)
    db.commit()
    db.close()


def login_as(client: TestClient, username, password="pass-12345"):
    r = client.post("/api/v1/session", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def upload_and_publish(client: TestClient, headers, market="cn", symbol="600519", timeframe="1d", count=260):
    csv_text = sample_csv_text(market, symbol, timeframe, count)
    job = client.post(
        f"/api/v1/markets/{market}/imports",
        headers=headers,
        files={"file": (f"{symbol}-{timeframe}.csv", csv_text.encode("utf-8"), "text/csv")},
        data={"timeframe": timeframe, "timezone": "UTC", "source": "sample"},
    ).json()
    r = client.post(f"/api/v1/markets/{market}/imports/{job['id']}/publish", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def write_credential(root, *, market, account_id, scope="read_only", environment="live", secret="super-secret-value", extra=None, mode=0o600):
    d = root / environment / market
    d.mkdir(parents=True, exist_ok=True)
    data = {
        "ref": f"{environment}/{market}/{account_id}",
        "scope": scope,
        "api_key_id": "key-123",
        "api_secret": secret,
        "account_ref": f"venue-{account_id}",
        "withdrawal_enabled": False,
        "capabilities": ["balances", "open_orders", "fills"] + (["submit_order", "cancel_order", "order_query"] if scope == "trade" else []),
    }
    if extra:
        data.update(extra)
    path = d / f"{account_id}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(path, mode)
    return path


def enable_live(monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "live_enabled", True)
    monkeypatch.setattr(settings, "live_credential_dir", tmp_path)
    return settings


def create_live_account(client, headers, market="cn", name="实盘一号", initial_cash="1000000", reauthenticate=True):
    body = {"name": name, "initial_cash": initial_cash, "reauthenticate": reauthenticate}
    return client.post(f"/api/v1/markets/{market}/live-accounts", json=body, headers={**headers, "X-Environment": "LIVE"})


def register_connection(client, headers, account_id, market="cn", venue="SSE", product="EQUITY", **overrides):
    now = datetime.now(TZ)
    body = {
        "account_id": account_id,
        "venue": venue,
        "product": product,
        "name": "受控通道",
        "approved": True,
        "approved_market": market,
        "approved_product": product,
        "approved_account": "venue-" + account_id,
        "authorized_from": (now - timedelta(days=1)).isoformat(),
        "authorized_until": (now + timedelta(days=30)).isoformat(),
        "data_authorized": True,
        "data_authorized_until": (now + timedelta(days=30)).isoformat(),
        "compliance": {"program_trading_reported": True, "report_ref": "RPT-001"} if market == "cn" else {"jurisdiction": "SG", "jurisdiction_allowed": True},
        "credential_ref": f"live/{market}/{account_id}",
        "capabilities": ["balances", "open_orders", "fills", "submit_order", "cancel_order", "order_query"],
        "reauthenticate": True,
    }
    body.update(overrides)
    r = client.post(f"/api/v1/markets/{market}/connections", json=body, headers={**headers, "X-Environment": "LIVE"})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------- F36 ----------------


def test_default_closed_no_credentials_or_order_capability(client):
    headers = setup_admin(client)
    r = client.get("/api/v1/markets/cn/connections")
    assert r.status_code == 200
    body = r.json()
    assert body["live_enabled"] is False and body["default_closed"] is True
    assert body["items"] == []
    # 默认关闭时不能创建实盘账户或登记通道
    r = create_live_account(client, headers)
    assert r.status_code == 403 and r.json()["code"] == "LIVE_DISABLED"
    r = client.post(
        "/api/v1/markets/cn/connections",
        json={"account_id": "acc_x", "venue": "SSE", "product": "EQUITY", "reauthenticate": True},
        headers={**headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 403 and r.json()["code"] == "LIVE_DISABLED"
    # 默认部署不含真实凭据字段
    db = get_sessionmaker()()
    try:
        assert db.query(LiveConnection).count() == 0
    finally:
        db.close()
    # 模拟环境不能通过请求参数启用实盘
    r = client.post(
        "/api/v1/markets/cn/paper-accounts",
        json={"name": "想变实盘", "initial_cash": "1000", "environment": "LIVE"},
        headers={**headers, "X-Environment": "PAPER"},
    )
    assert r.status_code == 409 and r.json()["code"] == "ENVIRONMENT_ISOLATION"


def test_live_admission_conditions_and_readonly_verification(client, monkeypatch, tmp_path):
    headers = setup_admin(client)
    enable_live(monkeypatch, tmp_path)
    # 仅管理员可创建实盘账户，且需二次认证
    make_user("op1", "operator", ["cn"])
    op_headers = login_as(client, "op1")
    assert create_live_account(client, op_headers).status_code == 403
    admin_headers = login_as(client, "admin", "admin-pass-123")
    r = create_live_account(client, admin_headers, reauthenticate=False)
    assert r.status_code == 403 and r.json()["code"] == "REAUTH_REQUIRED"
    acc = create_live_account(client, admin_headers)
    assert acc.status_code == 200, acc.text
    acc = acc.json()
    assert acc["environment"] == "LIVE" and acc["kind"] == "LIVE"
    # 模拟环境看不到实盘账户，实盘环境也看不到模拟账户
    assert client.get("/api/v1/markets/cn/accounts", headers={**admin_headers, "X-Environment": "PAPER"}).json() == []
    live_accounts = client.get("/api/v1/markets/cn/accounts", headers={**admin_headers, "X-Environment": "LIVE"}).json()
    assert [a["id"] for a in live_accounts] == [acc["id"]]
    # 模拟账户不能通过 X-Account-Id 跨环境访问
    r = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/limits", headers={**admin_headers, "X-Environment": "PAPER"})
    assert r.status_code == 409 and r.json()["code"] == "ENVIRONMENT_ISOLATION"
    r = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/limits", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200

    # 登记通道：先不批准，核验应拒绝并保持关闭
    conn = register_connection(client, admin_headers, acc["id"], approved=False, approved_account=None, compliance={}, data_authorized=False, data_authorized_until=None)
    assert conn["status"] == "CLOSED" and conn["credential"]["scope"] is None
    assert conn["data_authorized"] is False
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 409 and r.json()["code"] == "LIVE_ADMISSION_REJECTED"
    reasons = {x["code"] for x in r.json()["details"]["reasons"]}
    assert {"NOT_APPROVED", "PROGRAM_TRADING_REPORT_REQUIRED", "DATA_NOT_AUTHORIZED", "CREDENTIAL_UNAVAILABLE"} <= reasons
    listed = client.get("/api/v1/markets/cn/connections", headers=admin_headers).json()["items"][0]
    assert listed["status"] == "CLOSED" and listed["connected"] is False

    # 条件齐备但凭据文件权限过宽 → 拒绝
    path = write_credential(tmp_path, market="cn", account_id=acc["id"], mode=0o644)
    conn = register_connection(client, admin_headers, acc["id"])
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 409
    assert any(x["code"] == "CREDENTIAL_PERMISSIONS_TOO_OPEN" for x in r.json()["details"]["reasons"])

    # 启用提现权限的凭据 → 拒绝
    write_credential(tmp_path, market="cn", account_id=acc["id"], extra={"withdrawal_enabled": True})
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 409
    assert any(x["code"] == "WITHDRAWAL_ENABLED" for x in r.json()["details"]["reasons"])

    # 授权过期 → 拒绝
    write_credential(tmp_path, market="cn", account_id=acc["id"])
    conn = register_connection(client, admin_headers, acc["id"], authorized_until=(datetime.now(TZ) - timedelta(hours=1)).isoformat())
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 409 and any(x["code"] == "AUTHORIZATION_EXPIRED" for x in r.json()["details"]["reasons"])

    # 只读凭据：核验通过，只读核账记录余额/挂单/成交，响应与审计不泄露密钥
    live_adapters.seed_controlled_venue(environment="LIVE", market="cn", account_id=acc["id"], cash="1000000", positions={})
    conn = register_connection(client, admin_headers, acc["id"])
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200, r.text
    verified = r.json()
    assert verified["status"] == "READ_ONLY_VERIFIED" and verified["credential"]["scope"] == "read_only"
    assert verified["credential"]["fingerprint"] and "super-secret-value" not in json.dumps(verified)
    evidence = verified["verification"]["evidence"]
    assert evidence["balances"]["cash"] == "1000000"
    assert "open_orders_count" in evidence and "fills_count" in evidence
    assert evidence["can_submit"] is False and evidence["read_only_adapter"] is True
    # 只读核账结果可查询
    recs = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/reconciliations", headers={**admin_headers, "X-Environment": "LIVE"}).json()["items"]
    assert recs and recs[0]["trigger"] == "live_readonly"
    assert recs[0]["venue_snapshot"]["balances"]["cash"] == "1000000"
    # 审计不泄露密钥
    audit_items = client.get("/api/v1/markets/cn/audit-events?action=live_connection.verified").json()["items"]
    assert audit_items and "super-secret-value" not in json.dumps(audit_items)
    # 只读连接无法送单（适配器层与服务层）
    handle = live_adapters.load_credential(environment="LIVE", market="cn", account_id=acc["id"], credential_ref=conn["connection_ref"], credential_dir=tmp_path)
    ro = live_adapters.ReadOnlyVenueAdapter(credential=handle, transport=live_adapters.ControlledVenueTransport(environment="LIVE", market="cn", account_id=acc["id"]))
    with pytest.raises(Exception) as exc:
        ro.submit_order({"client_order_id": "x", "side": "BUY", "quantity": "1", "price": "1"})
    assert getattr(exc.value, "code", "") == "READ_ONLY_CONNECTION"
    # 只读连接不能启用实盘部署
    dep = client.post(
        "/api/v1/markets/cn/deployments",
        json={"account_id": acc["id"], "instruments": ["600519"], "reauthenticate": True, "confirmed_limits_version": 1},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert dep.status_code == 409 and dep.json()["code"] == "LIVE_ADMISSION_REJECTED"
    assert any(x["code"] == "READ_ONLY_CONNECTION" for x in dep.json()["details"]["reasons"])
    # 操作员不能核验
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**op_headers, "X-Environment": "LIVE"})
    assert r.status_code == 403


def test_crypto_jurisdiction_and_acceptance_gate(client, monkeypatch, tmp_path):
    headers = setup_admin(client)
    enable_live(monkeypatch, tmp_path)
    admin_headers = login_as(client, "admin", "admin-pass-123")
    acc = create_live_account(client, admin_headers, market="crypto", name="现货实盘").json()
    # 中国境内部署禁止接入虚拟币通道
    write_credential(tmp_path, market="crypto", account_id=acc["id"], scope="read_only")
    conn = register_connection(
        client,
        admin_headers,
        acc["id"],
        market="crypto",
        venue="BINANCE",
        product="SPOT",
        compliance={"jurisdiction": "CN", "jurisdiction_allowed": False},
    )
    r = client.post(f"/api/v1/markets/crypto/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 409 and any(x["code"] == "JURISDICTION_FORBIDDEN" for x in r.json()["details"]["reasons"])

    # 交易凭据：验收通过后启用
    write_credential(tmp_path, market="crypto", account_id=acc["id"], scope="trade")
    conn = register_connection(client, admin_headers, acc["id"], market="crypto", venue="BINANCE", product="SPOT")
    r = client.post(f"/api/v1/markets/crypto/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "TRADE_VERIFIED" and body["credential"]["scope"] == "trade"
    assert body["acceptance"]["passed"] is True and body["acceptance"]["status"] == "PASSED"
    scenarios = {run["scenario"]: run for run in body["acceptance"]["runs"]}
    assert set(scenarios) == {"timeout", "restart", "cancel_race"}
    assert all(run["passed"] for run in scenarios.values())
    assert scenarios["timeout"]["evidence"]["no_resubmit"] is True
    assert scenarios["restart"]["evidence"]["submitted_count"] == 0
    assert scenarios["cancel_race"]["evidence"]["filled"] == "10"

    # 验收任一失败 → 阻止启用并保持关闭
    def failing_runner(_factory):
        return {
            "passed": False,
            "status": "FAILED",
            "runs": [{"scenario": "cancel_race", "passed": False, "failure": "CANCEL_RACE_FAILED"}],
            "failures": ["CANCEL_RACE_FAILED"],
        }

    conn2 = register_connection(client, admin_headers, acc["id"], market="crypto", venue="BINANCE", product="SPOT", name="验收失败通道")
    db = get_sessionmaker()()
    try:
        db_conn = db.get(LiveConnection, conn2["id"])
        with pytest.raises(Exception) as exc:
            live_service.verify_connection(db, conn=db_conn, user=db.query(User).filter(User.username == "admin").one(), acceptance_runner=failing_runner)
        assert getattr(exc.value, "code", "") == "LIVE_ADMISSION_REJECTED"
        db.flush()
        assert db_conn.status == "CLOSED"
        assert any(x["code"] == "ACCEPTANCE_FAILED" for x in db_conn.rejection_reasons)
    finally:
        db.rollback()
        db.close()


# ---------------- F37 ----------------


def paper_acc_id(headers):
    return "acc_paper_probe"


def _prepare_live_deployment(client, headers, monkeypatch, tmp_path, market="cn"):
    enable_live(monkeypatch, tmp_path)
    admin_headers = login_as(client, "admin", "admin-pass-123")
    acc = create_live_account(client, admin_headers, market=market, initial_cash="1000000").json()
    write_credential(tmp_path, market=market, account_id=acc["id"], scope="trade")
    live_adapters.seed_controlled_venue(environment="LIVE", market=market, account_id=acc["id"], cash="1000000", positions={})
    conn = register_connection(client, admin_headers, acc["id"], market=market, venue="SSE" if market == "cn" else "BINANCE", product="EQUITY" if market == "cn" else "SPOT")
    r = client.post(f"/api/v1/markets/{market}/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200, r.text
    return admin_headers, acc, conn


def test_live_deployment_confirmation_single_writer_and_order_isolation(client, monkeypatch, tmp_path):
    headers = setup_admin(client)
    enable_live(monkeypatch, tmp_path)
    admin_headers = login_as(client, "admin", "admin-pass-123")
    ds1 = upload_and_publish(client, admin_headers, market="cn", symbol="600519")
    ds2 = upload_and_publish(client, admin_headers, market="cn", symbol="000001")
    acc = create_live_account(client, admin_headers, initial_cash="1000000").json()
    write_credential(tmp_path, market="cn", account_id=acc["id"], scope="trade")
    live_adapters.seed_controlled_venue(environment="LIVE", market="cn", account_id=acc["id"], cash="1000000", positions={})
    conn = register_connection(client, admin_headers, acc["id"])
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "TRADE_VERIFIED"

    # 模拟环境不能创建实盘部署，也不能操作实盘账户
    r = client.post(
        "/api/v1/markets/cn/deployments",
        json={"account_id": acc["id"], "instruments": ["600519"], "reauthenticate": True, "confirmed_limits_version": 1},
        headers={**admin_headers, "X-Environment": "PAPER"},
    )
    assert r.status_code == 409 and r.json()["code"] == "ENVIRONMENT_ISOLATION"
    # 模拟环境不能通过请求参数 environment=LIVE 启用实盘
    r = client.post(
        "/api/v1/markets/cn/deployments",
        json={"account_id": paper_acc_id(admin_headers), "instruments": ["600519"], "environment": "LIVE", "reauthenticate": True, "confirmed_limits_version": 1},
        headers={**admin_headers, "X-Environment": "PAPER"},
    )
    assert r.status_code == 409 and r.json()["code"] == "ENVIRONMENT_ISOLATION"
    # 实盘部署需二次认证与确认限额版本
    r = client.post(
        "/api/v1/markets/cn/deployments",
        json={"account_id": acc["id"], "instruments": ["600519"]},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 403 and r.json()["code"] == "REAUTH_REQUIRED"
    r = client.post(
        "/api/v1/markets/cn/deployments",
        json={"account_id": acc["id"], "instruments": ["600519"], "reauthenticate": True, "confirmed_limits_version": 99},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 409 and r.json()["code"] == "CONFIRMATION_MISMATCH"

    dep = client.post(
        "/api/v1/markets/cn/deployments",
        json={"account_id": acc["id"], "instruments": ["600519"], "reauthenticate": True, "confirmed_limits_version": 1},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert dep.status_code == 200, dep.text
    dep = dep.json()
    assert dep["environment"] == "LIVE" and dep["status"] == "PAUSED" and dep["limits_version"] == 1
    assert dep["approval"]["reauthenticated"] is True
    assert dep["approval"]["strategy_versions"] == dep["strategy_versions"]
    # 启动仍需确认；启动后持有单写者租约
    r = client.post(f"/api/v1/markets/cn/deployments/{dep['id']}/start", json={}, headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 403 and r.json()["code"] == "REAUTH_REQUIRED"
    r = client.post(
        f"/api/v1/markets/cn/deployments/{dep['id']}/start",
        json={"reauthenticate": True, "confirmed_limits_version": 1, "confirmed_strategy_versions": dep["strategy_versions"]},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "RUNNING"
    status = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/live-status", headers={**admin_headers, "X-Environment": "LIVE"}).json()
    assert status["connection"]["writer_deployment_id"] == dep["id"]
    assert status["admission"]["allowed"] is True

    # 单写者：同一连接第二个部署不能获得租约
    dep2 = client.post(
        "/api/v1/markets/cn/deployments",
        json={"account_id": acc["id"], "instruments": ["000001"], "reauthenticate": True, "confirmed_limits_version": 1},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert dep2.status_code == 200, dep2.text
    r = client.post(
        f"/api/v1/markets/cn/deployments/{dep2.json()['id']}/start",
        json={"reauthenticate": True, "confirmed_limits_version": 1},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 409 and r.json()["code"] == "SINGLE_WRITER_CONFLICT"

    # 模拟订单不得跨环境转发：模拟执行器拒绝 LIVE 委托，实盘执行器拒绝 PAPER 委托
    paper_acc = client.post("/api/v1/markets/cn/paper-accounts", json={"name": "模拟一号", "initial_cash": "1000000"}, headers={**admin_headers, "X-Environment": "PAPER"}).json()
    r = client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "instrument": "600519", "side": "BUY", "quantity": "100", "price": "100"},
        headers={**admin_headers, "X-Environment": "PAPER"},
    )
    assert r.status_code == 409 and r.json()["code"] == "ENVIRONMENT_ISOLATION"
    db = get_sessionmaker()()
    try:
        live_order = Order(id="ord_fake_live", market="cn", account_id=acc["id"], instrument_id=ds1["instruments"][0], side="BUY", quantity=Decimal("1"), price=Decimal("10"), client_order_id="x-live", environment="LIVE")
        db.add(live_order)
        db.flush()
        with pytest.raises(Exception) as exc:
            paper_service.execute_order(db, order=live_order)
        assert getattr(exc.value, "code", "") == "ENVIRONMENT_ISOLATION"
        with pytest.raises(Exception) as exc2:
            paper_service.cancel_order(db, order=live_order, user=None)
        assert getattr(exc2.value, "code", "") == "ENVIRONMENT_ISOLATION"
        db.rollback()
    finally:
        db.close()

    # 实盘下单：通过受控执行适配器，入账与持仓归属 LIVE
    r = client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "deployment_id": dep["id"], "instrument": "600519", "side": "BUY", "quantity": "100", "price": "100", "stop_price": "90"},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["environment"] == "LIVE" and order["status"] == "FILLED" and order["connection_id"] == conn["id"]
    fills = client.get(f"/api/v1/markets/cn/orders/{order['id']}/fills", headers={**admin_headers, "X-Environment": "LIVE"}).json()["items"]
    assert len(fills) == 1 and fills[0]["environment"] == "LIVE"
    positions = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/positions", headers={**admin_headers, "X-Environment": "LIVE"}).json()["items"]
    assert len(positions) == 1 and positions[0]["environment"] == "LIVE" and Decimal(positions[0]["quantity"]) == Decimal("100")
    assert positions[0]["protection_status"] == "ACTIVE" and positions[0]["protection_source"] == "VENUE"
    # 模拟账户看不到实盘委托
    assert client.get(f"/api/v1/markets/cn/accounts/{paper_acc['id']}/orders", headers={**admin_headers, "X-Environment": "PAPER"}).json()["items"] == []

    # 失联阻断：心跳超时后阻断新仓，预检失败
    db = get_sessionmaker()()
    try:
        c = db.get(LiveConnection, conn["id"])
        c.last_heartbeat_at = datetime.now(TZ) - timedelta(hours=1)
        db.commit()
    finally:
        db.close()
    r = client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "deployment_id": dep["id"], "instrument": "600519", "side": "BUY", "quantity": "100", "price": "100"},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 409 and r.json()["code"] == "LIVE_ADMISSION_REJECTED"
    assert any(x["code"] == "CONNECTION_LOST" for x in r.json()["details"]["reasons"])
    # 模拟次日 T+1 解锁后，只减风险退出不受失联阻断（SELL 不检查心跳）
    db = get_sessionmaker()()
    try:
        p = db.get(Position, positions[0]["id"])
        p.available_quantity = p.quantity
        p.frozen_quantity = Decimal(0)
        db.commit()
    finally:
        db.close()
    r = client.post(
        f"/api/v1/markets/cn/positions/{positions[0]['id']}/exit",
        json={"reason": "MANUAL", "price": "95"},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["result"]["status"] == "FILLED"

    # 心跳恢复后暂停/恢复：实盘恢复需二次认证
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/heartbeat", json={"connected": True}, headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200 and r.json()["connected"] is True
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/pause", json={"reason": "人工暂停"}, headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200 and r.json()["paused"] is True
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/resume", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 403 and r.json()["code"] == "REAUTH_REQUIRED"
    r = client.post(
        f"/api/v1/markets/cn/accounts/{acc['id']}/resume",
        json={"reauthenticate": True, "confirmed_limits_version": 1},
        headers={**admin_headers, "X-Environment": "LIVE"},
    )
    assert r.status_code == 200 and r.json()["paused"] is False
    # 停止部署释放写者租约
    r = client.post(f"/api/v1/markets/cn/deployments/{dep['id']}/rollback", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200 and r.json()["status"] == "STOPPED"
    status = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/live-status", headers={**admin_headers, "X-Environment": "LIVE"}).json()
    assert status["connection"]["writer_deployment_id"] is None


def test_readonly_credential_cannot_execute_and_operator_permissions(client, monkeypatch, tmp_path):
    headers = setup_admin(client)
    enable_live(monkeypatch, tmp_path)
    admin_headers = login_as(client, "admin", "admin-pass-123")
    acc = create_live_account(client, admin_headers, initial_cash="1000000").json()
    write_credential(tmp_path, market="cn", account_id=acc["id"], scope="read_only")
    live_adapters.seed_controlled_venue(environment="LIVE", market="cn", account_id=acc["id"], cash="1000000", positions={})
    conn = register_connection(client, admin_headers, acc["id"])
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**admin_headers, "X-Environment": "LIVE"})
    assert r.status_code == 200 and r.json()["status"] == "READ_ONLY_VERIFIED"
    db = get_sessionmaker()()
    try:
        account = db.get(Account, acc["id"])
        user = db.query(User).filter(User.username == "admin").one()
        with pytest.raises(Exception) as exc:
            live_service._execution_adapter(db, account)
        assert getattr(exc.value, "code", "") == "LIVE_ADMISSION_REJECTED"
        assert any(x["code"] == "TRADE_NOT_VERIFIED" for x in exc.value.details["reasons"])
        # 只读凭据直接构造执行适配器被拒绝
        handle = live_adapters.load_credential(environment="LIVE", market="cn", account_id=acc["id"], credential_ref=conn["connection_ref"], credential_dir=tmp_path)
        with pytest.raises(Exception) as exc2:
            live_adapters.ControlledExecutionAdapter(credential=handle, transport=live_adapters.ControlledVenueTransport(environment="LIVE", market="cn", account_id=acc["id"]))
        assert getattr(exc2.value, "code", "") == "READ_ONLY_CONNECTION"
        # 直接调用实盘执行也会因准入拒绝
        inst = db.query(__import__("trading.models", fromlist=["Instrument"]).Instrument).filter_by(market="cn").first()
        with pytest.raises(Exception) as exc3:
            live_service.execute_live_order(db, account=account, deployment=None, instrument=inst, strategy="A", side="BUY", quantity=Decimal("1"), price=Decimal("10"), user=user)
        assert getattr(exc3.value, "code", "") == "LIVE_ADMISSION_REJECTED"
        db.rollback()
    finally:
        db.close()
    # 操作员可查看连接引用但不能登记/核验
    make_user("op1", "operator", ["cn"], [acc["id"]])
    op_headers = login_as(client, "op1")
    assert client.get("/api/v1/markets/cn/connections", headers=op_headers).status_code == 200
    r = client.post(f"/api/v1/markets/cn/connections/{conn['id']}/verify", headers={**op_headers, "X-Environment": "LIVE"})
    assert r.status_code == 403


def test_acceptance_scenarios_unit():
    result = live_adapters.run_acceptance_scenarios(lambda: live_adapters.AcceptanceVenue())
    assert result["passed"] is True and result["status"] == "PASSED"
    assert [r["scenario"] for r in result["runs"]] == ["timeout", "restart", "cancel_race"]
    # 注入故障的场所导致对应场景失败
    def faulty_factory():
        venue = live_adapters.AcceptanceVenue()
        venue.fault = "timeout_resubmit"
        return venue

    # 默认场景使用独立 venue 实例；验证故障注入会失败（通过自定义子类模拟）
    class FailingVenue(live_adapters.AcceptanceVenue):
        def query(self, client_order_id: str):
            if client_order_id == "acc-restart-1":
                return {"status": "WORKING"}
            return super().query(client_order_id)

    failed = live_adapters.run_acceptance_scenarios(lambda: FailingVenue())
    assert failed["passed"] is False and "RESTART_RECOVERY_FAILED" in failed["failures"]
