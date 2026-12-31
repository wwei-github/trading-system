"""M3 集成与单元测试：行情连接、模拟账户与限额、部署、委托成交、持仓保护、对账、概览、处置、告警、审计（F23–F32）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from trading.db import get_sessionmaker
from trading.models import Account, Deployment, FeedConnection, Order, Position, Reconciliation, ServiceHeartbeat, User
from trading.sample_data import sample_csv_text
from trading.security import hash_password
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


def create_account(client: TestClient, headers, market="cn", name="模拟账户", initial_cash="1000000", limits=None):
    body = {"name": name, "initial_cash": initial_cash}
    if limits:
        body["limits"] = limits
    r = client.post(f"/api/v1/markets/{market}/paper-accounts", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def upload_and_publish(client: TestClient, headers, market="cn", symbol="600519", timeframe="1d", count=260):
    csv_text = sample_csv_text(market, symbol, timeframe, count)
    job = client.post(
        f"/api/v1/markets/{market}/imports",
        headers=headers,
        files={"file": (f"{symbol}-{timeframe}.csv", csv_text.encode(), "utf-8")},
        data={"timeframe": timeframe, "timezone": "UTC", "source": "sample"},
    ).json()
    r = client.post(f"/api/v1/markets/{market}/imports/{job['id']}/publish", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------- unit tests ----------------


def test_feed_state_machine_unit():
    from trading.db import session_scope

    with session_scope() as db:
        feed = paper_service.ensure_sample_feed(db, "cn")
        assert feed.status == "CONNECTED" and not feed.paused_new_positions
        paper_service.simulate_feed_event(db, market="cn", action="disconnect", payload={})
        assert feed.status == "DISCONNECTED" and feed.paused_new_positions
        alerts = [a for a in db.execute(select(__import__("trading.models", fromlist=["Alert"]).Alert)).scalars()]
        assert len(alerts) == 1 and alerts[0].alert_type == "FEED_DISCONNECTED"
        # 正常恢复不自动补发
        paper_service.simulate_feed_event(db, market="cn", action="reconnect", payload={})
        assert feed.status == "CONNECTED" and not feed.paused_new_positions
        # 维护不产生断流告警
        paper_service.simulate_feed_event(db, market="cn", action="maintenance", payload={})
        assert feed.status == "MAINTENANCE" and feed.paused_new_positions
        assert len([a for a in db.execute(select(__import__("trading.models", fromlist=["Alert"]).Alert)).scalars() if a.status == "ACTIVE"]) == 0
        # 缺口 + 修复
        paper_service.simulate_feed_event(db, market="cn", action="gap", payload={})
        assert feed.missing_ranges and feed.paused_new_positions
        task = paper_service.request_repair(db, feed=feed, payload={}, user=None)
        assert task["status"] == "COMPLETED" and feed.missing_ranges == [] and feed.status == "CONNECTED"


def test_limits_validation_unit():
    from trading.db import session_scope

    with session_scope() as db:
        user = User(id="usr_x", username="x", password_hash="x", role="admin", markets=["cn"], account_ids=[])
        db.add(user)
        db.flush()
        acc = paper_service.create_paper_account(db, market="cn", payload={"name": "A", "initial_cash": "1000"}, user=user)
        assert acc.limits["max_account_risk"] == "10000"
        # 缺限额
        try:
            paper_service.create_paper_account(db, market="cn", payload={"name": "B", "initial_cash": "1000", "limits": {"max_account_risk": ""}}, user=user)
            raise AssertionError("should fail")
        except Exception as e:
            assert getattr(e, "code", "") == "MISSING_LIMIT"
        # 负数
        try:
            paper_service.update_limits(db, account=acc, payload={"limits": {"max_single_risk": "-1"}, "reauthenticate": True}, user=user)
            raise AssertionError("should fail")
        except Exception as e:
            assert getattr(e, "code", "") == "NEGATIVE_LIMIT"
        # 单笔 > 账户
        try:
            paper_service.update_limits(db, account=acc, payload={"limits": {"max_single_risk": "999999"}, "reauthenticate": True}, user=user)
            raise AssertionError("should fail")
        except Exception as e:
            assert getattr(e, "code", "") == "INVALID_LIMIT"
        # 旧版本 409
        try:
            paper_service.update_limits(db, account=acc, payload={"limits": {"max_single_risk": "500"}, "version": 99, "reauthenticate": True}, user=user)
            raise AssertionError("should fail")
        except Exception as e:
            assert getattr(e, "code", "") == "VERSION_CONFLICT"


# ---------------- integration tests ----------------


def test_paper_account_and_limits(client):
    headers = setup_admin(client)
    acc = create_account(client, headers, name="A股模拟", initial_cash="1000000")
    assert acc["currency"] == "CNY" and acc["limits_version"] == 1
    # 重复创建只入账一次
    again = create_account(client, headers, name="A股模拟", initial_cash="1000000")
    assert again["id"] == acc["id"]
    ledger = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/ledger").json()
    assert ledger["cash"] == "1000000.00000000" or Decimal(ledger["cash"]) == Decimal("1000000")
    assert sum(1 for e in ledger["items"] if e["detail"].get("reason") == "INITIAL_DEPOSIT") == 1
    # 获取限额
    limits = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/limits").json()
    assert limits["version"] == 1 and "max_account_risk" in limits["limits"]
    # 未重新认证拒绝
    r = client.put(f"/api/v1/markets/cn/accounts/{acc['id']}/limits", json={"limits": {"max_single_risk": "500"}, "reauthenticate": False}, headers=headers)
    assert r.status_code == 403 and r.json()["code"] == "REAUTH_REQUIRED"
    # 正常修改
    r = client.put(f"/api/v1/markets/cn/accounts/{acc['id']}/limits", json={"limits": {"max_single_risk": "500"}, "version": 1, "reauthenticate": True, "reason": "降低风险"}, headers=headers)
    assert r.status_code == 200 and r.json()["version"] == 2
    # 旧版本 409
    r = client.put(f"/api/v1/markets/cn/accounts/{acc['id']}/limits", json={"limits": {"max_single_risk": "400"}, "version": 1, "reauthenticate": True}, headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "VERSION_CONFLICT"
    # 审计记录
    audits = client.get("/api/v1/markets/cn/audit-events?action=account.limits_updated").json()["items"]
    assert len(audits) == 1 and audits[0]["before"]["max_single_risk"] == "1000" and audits[0]["after"]["max_single_risk"] == "500"
    # 未知限额字段格式非法
    r = client.put(f"/api/v1/markets/cn/accounts/{acc['id']}/limits", json={"limits": {"slippage": "abc"}, "version": 2, "reauthenticate": True}, headers=headers)
    assert r.status_code == 422
    # 两个市场分别建立
    acc_c = create_account(client, headers, market="crypto", name="现货模拟", initial_cash="50000")
    assert acc_c["currency"] == "USDT"


def test_feeds_api_and_repair(client):
    headers = setup_admin(client)
    feeds = client.get("/api/v1/markets/cn/feeds").json()["items"]
    assert len(feeds) == 1
    feed = feeds[0]
    assert feed["status"] == "CONNECTED"
    # 断线
    r = client.post(f"/api/v1/markets/cn/feeds/{feed['id']}/simulate", json={"action": "disconnect"}, headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "DISCONNECTED" and r.json()["paused_new_positions"] is True
    alerts = client.get("/api/v1/markets/cn/alerts?status=ACTIVE").json()
    assert alerts["unread"] == 1 and alerts["items"][0]["alert_type"] == "FEED_DISCONNECTED"
    # 修复
    r = client.post(f"/api/v1/markets/cn/feeds/{feed['id']}/repairs", json={}, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["feed"]["status"] == "CONNECTED" and body["feed"]["paused_new_positions"] is False
    assert body["task"]["status"] == "COMPLETED"
    # 告警因恢复证据关闭
    alerts = client.get("/api/v1/markets/cn/alerts").json()
    assert alerts["items"][0]["status"] == "RESOLVED"
    # 事件 feed.changed
    events = client.get("/api/v1/markets/cn/events?once=true&after=0", headers={"X-Environment": "PAPER"}).json()["items"]
    assert any(e["type"] == "feed.changed" for e in events)
    assert any(e["type"] == "risk.alert" for e in events)
    # 跨市场不可见
    assert client.get("/api/v1/markets/crypto/feeds").json()["items"][0]["market"] == "crypto"


def test_deployment_prechecks_and_conflict(client):
    headers = setup_admin(client)
    acc = create_account(client, headers)
    # 无数据集时预检不通过，部署默认暂停
    r = client.post("/api/v1/markets/cn/deployments", json={"account_id": acc["id"], "instruments": ["600519"]}, headers=headers)
    assert r.status_code == 200, r.text
    dep = r.json()
    assert dep["status"] == "PAUSED" and dep["checks"]["passed"] is False and dep["checks"]["data_coverage"] is False
    # 检查未通过不能启动
    r = client.post(f"/api/v1/markets/cn/deployments/{dep['id']}/start", headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "PRECHECK_FAILED"
    # 同一账户同一标的唯一
    r = client.post("/api/v1/markets/cn/deployments", json={"account_id": acc["id"], "instruments": ["600519"]}, headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "DEPLOYMENT_CONFLICT"
    # 上传数据后新部署通过预检并可启动
    upload_and_publish(client, headers)
    upload_and_publish(client, headers, symbol="000001")
    dep2 = client.post("/api/v1/markets/cn/deployments", json={"account_id": acc["id"], "instruments": ["000001"]}, headers=headers).json()
    assert dep2["status"] == "PAUSED"
    # 同一账户不同标的但受已有部署影响？dep1 占 600519, dep2 占 000001 不冲突
    r = client.post(f"/api/v1/markets/cn/deployments/{dep2['id']}/start", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "RUNNING"
    # 回滚只影响新计划：旧部署 STOPPED，新部署 PAUSED
    r = client.post(f"/api/v1/markets/cn/deployments/{dep2['id']}/rollback", headers=headers)
    assert r.status_code == 200
    new_dep = r.json()
    assert new_dep["status"] == "PAUSED" and new_dep["rollback_of"] == dep2["id"]
    old = client.get("/api/v1/markets/cn/deployments").json()["items"]
    assert next(d for d in old if d["id"] == dep2["id"])["status"] == "STOPPED"
    # 标的解析为永久 ID
    assert all(i.startswith("ins_") for i in dep["instruments"])


def test_order_execution_partial_dedup_and_unknown(client):
    headers = setup_admin(client)
    acc = create_account(client, headers, market="crypto", name="现货", initial_cash="100000")
    # 部分成交：100 个中的 40% = 40 个
    r = client.post(
        "/api/v1/markets/crypto/orders",
        json={"account_id": acc["id"], "instrument": "SOLUSDT", "side": "BUY", "quantity": "100", "price": "100.00", "stop_price": "90.00", "target_price": "120.00", "fill_ratio": 0.4},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["status"] == "PARTIAL" and Decimal(order["filled_quantity"]) == 40
    fills = client.get(f"/api/v1/markets/crypto/orders/{order['id']}/fills").json()["items"]
    assert len(fills) == 1 and Decimal(fills[0]["quantity"]) == 40
    # 持仓与保护：仅保护已成交 40 个
    positions = client.get(f"/api/v1/markets/crypto/accounts/{acc['id']}/positions").json()["items"]
    assert len(positions) == 1
    pos = positions[0]
    assert Decimal(pos["quantity"]) == Decimal("39.96")  # 现货费用从基础资产扣：40 - 40*0.001 = 39.96
    assert Decimal(pos["protection_quantity"]) == Decimal("39.96")
    assert pos["protection_status"] == "ACTIVE" and Decimal(pos["stop_price"]) == Decimal("90")
    assert pos["exit_blocked"] is False and Decimal(pos["available_quantity"]) == Decimal("39.96")
    prot = client.get(f"/api/v1/markets/crypto/positions/{pos['id']}/protection").json()
    assert Decimal(prot["protection_quantity"]) == Decimal("39.96") and Decimal(prot["stop_price"]) == Decimal("90")
    # 重复回报不增加仓位：再次对同一订单执行相同成交
    db = get_sessionmaker()()
    o = db.get(Order, order["id"])
    paper_service.execute_order(db, order=o, fill_ratio=0.4, venue_fill_id=fills[0]["venue_fill_id"])
    db.commit()
    db.close()
    positions2 = client.get(f"/api/v1/markets/crypto/accounts/{acc['id']}/positions").json()["items"]
    assert Decimal(positions2[0]["quantity"]) == Decimal("39.96")
    # 部分成交后仅撤剩余数量
    r = client.post(f"/api/v1/markets/crypto/orders/{order['id']}/cancel", headers=headers)
    assert r.status_code == 200
    cancelled = r.json()
    assert cancelled["status"] == "CANCELLED" and Decimal(cancelled["detail"]["cancelled_remaining"]) == 60
    # UNKNOWN 订单不能自动撤单，先对账
    r = client.post(
        "/api/v1/markets/crypto/orders",
        json={"account_id": acc["id"], "instrument": "BTCUSDT", "side": "BUY", "quantity": "0.1", "price": "40000.00", "stop_price": "38000.00", "fill_ratio": 0.0001},
        headers=headers,
    )
    order2 = r.json()
    assert order2["status"] == "WORKING"
    r = client.post(f"/api/v1/markets/crypto/orders/{order2['id']}/unknown", json={}, headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "UNKNOWN"
    r = client.post(f"/api/v1/markets/crypto/orders/{order2['id']}/cancel", headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "ORDER_UNKNOWN"
    # 对账后 UNKNOWN 订单按成交记录核对（无成交 → CANCELLED）
    rec = client.post(f"/api/v1/markets/crypto/accounts/{acc['id']}/reconciliations", json={"trigger": "timeout"}, headers=headers).json()
    assert rec["status"] == "MATCHED"
    assert client.get(f"/api/v1/markets/crypto/orders/{order2['id']}").json()["status"] == "CANCELLED"


def test_t_plus_one_stop_blocked_and_retry(client):
    headers = setup_admin(client)
    acc = create_account(client, headers)
    r = client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "instrument": "000001", "side": "BUY", "quantity": "100", "price": "10.00", "stop_price": "9.00"},
        headers=headers,
    )
    assert r.status_code == 200
    pos = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/positions").json()["items"][0]
    # 当日止损触发：不可卖，保留仓位 EXIT_BLOCKED
    r = client.post(f"/api/v1/markets/cn/positions/{pos['id']}/exit", json={"price": "9.00", "reason": "STOP"}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["result"]["status"] == "EXIT_BLOCKED"
    assert body["position"]["exit_blocked"] is True and body["position"]["quantity"] == "100.00000000"
    # 重复请求不重复卖出
    r2 = client.post(f"/api/v1/markets/cn/positions/{pos['id']}/exit", json={"price": "9.00", "reason": "STOP"}, headers=headers)
    assert r2.json()["result"]["status"] == "EXIT_BLOCKED"
    orders = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/orders").json()["items"]
    assert len([o for o in orders if o["side"] == "SELL"]) == 0
    # 告警合并
    alerts = client.get("/api/v1/markets/cn/alerts?status=ACTIVE").json()["items"]
    exit_alerts = [a for a in alerts if a["alert_type"] == "EXIT_BLOCKED"]
    assert len(exit_alerts) == 1 and exit_alerts[0]["count"] == 2
    # 模拟次日窗口：解除冻结后重试
    db = get_sessionmaker()()
    p = db.get(Position, pos["id"])
    p.exit_blocked_since = datetime.now(TZ) - timedelta(hours=25)
    db.commit()
    account = db.get(Account, acc["id"])
    count = paper_service.retry_blocked_exits(db, account=account)
    db.commit()
    db.close()
    assert count == 1
    after = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/positions").json()["items"]
    assert after == []
    orders = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/orders").json()["items"]
    assert len([o for o in orders if o["side"] == "SELL" and o["status"] == "FILLED"]) == 1
    # 账本含买入/卖出
    ledger = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/ledger").json()
    assert any(e["entry_type"] == "CASH" and e["detail"].get("side") == "SELL" for e in ledger["items"])


def test_crypto_base_fee_and_no_t_plus_one(client):
    headers = setup_admin(client)
    acc = create_account(client, headers, market="crypto", name="现货", initial_cash="100000")
    r = client.post(
        "/api/v1/markets/crypto/orders",
        json={"account_id": acc["id"], "instrument": "BTCUSDT", "side": "BUY", "quantity": "0.1", "price": "40000", "stop_price": "38000"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["status"] == "FILLED"
    pos = client.get(f"/api/v1/markets/crypto/accounts/{acc['id']}/positions").json()["items"][0]
    # 现货买入费用从基础资产扣：0.1 - 0.1*0.001 = 0.0999
    assert Decimal(pos["quantity"]) == Decimal("0.0999")
    assert Decimal(pos["available_quantity"]) == Decimal("0.0999")
    assert pos["exit_blocked"] is False
    # 可立即卖出
    r = client.post(f"/api/v1/markets/crypto/positions/{pos['id']}/exit", json={"price": "41000", "reason": "TARGET"}, headers=headers)
    assert r.status_code == 200 and r.json()["result"]["status"] == "FILLED"
    assert client.get(f"/api/v1/markets/crypto/accounts/{acc['id']}/positions").json()["items"] == []


def test_pause_resume_and_reconciliation_freeze(client):
    headers = setup_admin(client)
    acc = create_account(client, headers)
    # 暂停阻止新开仓
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/pause", json={"reason": "人工暂停"}, headers=headers)
    assert r.status_code == 200 and r.json()["paused"] is True
    r = client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "instrument": "000001", "side": "BUY", "quantity": "100", "price": "10.00"},
        headers=headers,
    )
    assert r.json()["status"] == "REJECTED" and r.json()["reason"] == "ACCOUNT_PAUSED"
    # 恢复
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/resume", headers=headers)
    assert r.status_code == 200 and r.json()["paused"] is False
    # 对账差异冻结新仓
    r = client.post(
        f"/api/v1/markets/cn/accounts/{acc['id']}/reconciliations",
        json={"trigger": "manual", "external": {"cash": "999999", "positions": [], "orders": []}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["status"] == "DIFF" and rec["resolved"] is False and rec["differences"]
    assert rec["differences"][0]["exception_id"].startswith("exc_")
    # 差异未解决：新仓被拒
    r = client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "instrument": "000001", "side": "BUY", "quantity": "100", "price": "10.00"},
        headers=headers,
    )
    assert r.json()["status"] == "REJECTED" and r.json()["reason"] == "RECONCILIATION_REQUIRED"
    # 恢复也受阻
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/pause", json={}, headers=headers)
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/resume", headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "RESUME_BLOCKED"
    # 解决差异
    r = client.post(f"/api/v1/markets/cn/reconciliations/{rec['id']}/resolve", json={"note": "人工确认差异"}, headers=headers)
    assert r.status_code == 200 and r.json()["resolved"] is True
    # 告警因解决关闭
    alerts = client.get("/api/v1/markets/cn/alerts").json()["items"]
    rec_alerts = [a for a in alerts if a["alert_type"] == "RECONCILIATION_DIFF"]
    assert rec_alerts[0]["status"] == "RESOLVED"
    # 重新恢复
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/resume", headers=headers)
    assert r.status_code == 200 and r.json()["paused"] is False
    # 现在可以开仓
    r = client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "instrument": "000001", "side": "BUY", "quantity": "100", "price": "10.00"},
        headers=headers,
    )
    assert r.json()["status"] == "FILLED"


def test_alerts_merge_ack_and_resolve(client):
    headers = setup_admin(client)
    feeds = client.get("/api/v1/markets/cn/feeds").json()["items"]
    feed_id = feeds[0]["id"]
    # 同一故障反复上报合并为一条
    for _ in range(3):
        client.post(f"/api/v1/markets/cn/feeds/{feed_id}/simulate", json={"action": "disconnect"}, headers=headers)
    alerts = client.get("/api/v1/markets/cn/alerts?status=ACTIVE").json()
    assert alerts["unread"] == 1 and alerts["items"][0]["count"] == 3
    alert_id = alerts["items"][0]["id"]
    # ack 不解除
    r = client.post(f"/api/v1/markets/cn/alerts/{alert_id}/ack", headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "ACKED"
    assert client.get("/api/v1/markets/cn/alerts?status=ACTIVE").json()["items"] == []
    # 恢复证据才关闭
    client.post(f"/api/v1/markets/cn/feeds/{feed_id}/simulate", json={"action": "reconnect"}, headers=headers)
    alerts2 = client.get("/api/v1/markets/cn/alerts").json()["items"]
    assert alerts2[0]["status"] == "RESOLVED" and alerts2[0]["resolved_at"] is not None
    timeline = alerts2[0]["timeline"]
    assert any(t["event"] == "acked" for t in timeline) and any(t["event"] == "resolved" for t in timeline)


def test_overview_research_and_paper(client):
    headers = setup_admin(client)
    # 研究模式：无账户返回数据集与实验概况
    r = client.get("/api/v1/markets/cn/overview")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "RESEARCH" and body["account"] is None and body["status"] == "EMPTY"
    assert body["sections"]["positions"]["available"] is False
    # 模拟模式
    acc = create_account(client, headers)
    body = client.get("/api/v1/markets/cn/overview").json()
    assert body["mode"] == "PAPER" and body["account"]["id"] == acc["id"]
    assert body["sections"]["positions"]["count"] == 0
    assert body["sections"]["reconciliation"]["status"] == "NEVER"
    assert body["as_of"] and body["freshness"]["feed_status"] == "CONNECTED"
    # 首页数量与下钻一致
    client.post(
        "/api/v1/markets/cn/orders",
        json={"account_id": acc["id"], "instrument": "000001", "side": "BUY", "quantity": "100", "price": "10.00", "stop_price": "9.00"},
        headers=headers,
    )
    body = client.get("/api/v1/markets/cn/overview").json()
    positions = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/positions").json()["items"]
    assert body["sections"]["positions"]["count"] == len(positions) == 1
    # 市场隔离：crypto 首页看不到 cn 的账户
    crypto = client.get("/api/v1/markets/crypto/overview").json()
    assert crypto["account"] is None


def test_audit_and_operations_status(client):
    headers = setup_admin(client)
    acc = create_account(client, headers)
    client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/pause", json={"reason": "演练"}, headers=headers)
    # 审计可追溯操作人、版本与结果
    events = client.get("/api/v1/markets/cn/audit-events?action=account.paused").json()["items"]
    assert len(events) == 1
    ev = events[0]
    assert ev["actor_name"] == "admin" and ev["reason"] == "演练"
    assert ev["before"]["version"] == 1 and ev["after"]["version"] == 2
    assert ev["request_id"]
    # 按请求 ID 查询
    by_req = client.get(f"/api/v1/markets/cn/audit-events?request_id={ev['request_id']}").json()["items"]
    assert any(e["id"] == ev["id"] for e in by_req)
    # 日志脱敏
    db = get_sessionmaker()()
    from trading.events import audit

    audit(db, actor_id="x", actor_name="admin", action="test.secret", resource_type="user", resource_id="u1", market="cn", after={"password": "abc", "token": "xyz", "note": "ok"})
    db.commit()
    db.close()
    masked = client.get("/api/v1/markets/cn/audit-events?action=test.secret").json()["items"][0]
    assert masked["after"] == {"password": "***", "token": "***", "note": "ok"}
    # 运行状态：心跳与积压
    db = get_sessionmaker()()
    paper_service.record_heartbeat(db, service="worker", backlog=2, detail={"note": "ok"})
    db.commit()
    db.close()
    status = client.get("/api/v1/markets/cn/operations/status").json()
    assert status["market"] == "cn"
    assert any(h["service"] == "worker" and h["backlog"] == 2 for h in status["heartbeats"])
    assert "jobs" in status and "backup" in status


def test_permissions_for_m3(client):
    headers = setup_admin(client)
    acc = create_account(client, headers)
    make_user("op", "operator", ["cn"], [acc["id"]])
    make_user("viewer", "observer", ["cn"], [acc["id"]])
    # 观察员只能看
    op_headers = login_as(client, "op")
    r = client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/positions")
    assert r.status_code == 200
    assert client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/pause", json={}, headers=op_headers).status_code == 200
    # 观察员不能暂停
    viewer_headers = login_as(client, "viewer")
    r = client.post(f"/api/v1/markets/cn/accounts/{acc['id']}/resume", headers=viewer_headers)
    assert r.status_code == 403
    # 未授权账户不可见
    make_user("other", "operator", ["cn"], [])
    other_headers = login_as(client, "other")
    assert client.get(f"/api/v1/markets/cn/accounts/{acc['id']}/positions", headers=other_headers).status_code == 403


def test_late_fill_after_partial_cancel_and_order_filters(client):
    headers = setup_admin(client)
    acc = create_account(client, headers, market="crypto", name="现货", initial_cash="100000")
    r = client.post(
        "/api/v1/markets/crypto/orders",
        json={"account_id": acc["id"], "instrument": "SOLUSDT", "side": "BUY", "quantity": "100", "price": "100.00", "stop_price": "90.00", "fill_ratio": 0.4},
        headers=headers,
    )
    order = r.json()
    # 撤掉剩余 60
    client.post(f"/api/v1/markets/crypto/orders/{order['id']}/cancel", headers=headers)
    # 撤单后迟到的另一笔成交（剩余 60 的 20% = 12）仍入账，且不把状态改回 PARTIAL
    db = get_sessionmaker()()
    o = db.get(Order, order["id"])
    paper_service.execute_order(db, order=o, fill_ratio=0.2, venue_fill_id="late-fill-1")
    db.commit()
    db.close()
    got = client.get(f"/api/v1/markets/crypto/orders/{order['id']}").json()
    assert got["status"] == "CANCELLED" and Decimal(got["filled_quantity"]) == 52
    assert Decimal(got["detail"]["late_fill_recorded"]) == 12
    fills = client.get(f"/api/v1/markets/crypto/orders/{order['id']}/fills").json()["items"]
    assert len(fills) == 2
    # 迟到回报再次重复不重复入账
    db = get_sessionmaker()()
    o = db.get(Order, order["id"])
    paper_service.execute_order(db, order=o, fill_ratio=0.2, venue_fill_id="late-fill-1")
    db.commit()
    db.close()
    got = client.get(f"/api/v1/markets/crypto/orders/{order['id']}").json()
    assert Decimal(got["filled_quantity"]) == 52
    # 检索：按状态与标的
    listed = client.get(f"/api/v1/markets/crypto/accounts/{acc['id']}/orders?status=CANCELLED&instrument_id={got['instrument_id']}").json()["items"]
    assert len(listed) == 1 and listed[0]["id"] == order["id"]
    # 资金不足拒绝
    r = client.post(
        "/api/v1/markets/crypto/orders",
        json={"account_id": acc["id"], "instrument": "BTCUSDT", "side": "BUY", "quantity": "10", "price": "40000.00", "stop_price": "38000.00"},
        headers=headers,
    )
    assert r.json()["status"] == "REJECTED" and r.json()["reason"] == "INSUFFICIENT_CASH"
    # 审计时间过滤
    from datetime import datetime, timedelta, timezone as tz

    from urllib.parse import quote

    future = quote((datetime.now(tz.utc) + timedelta(days=1)).isoformat())
    assert client.get(f"/api/v1/markets/crypto/audit-events?since={future}").json()["items"] == []
    assert client.get(f"/api/v1/markets/crypto/audit-events?until={future}").json()["items"]
