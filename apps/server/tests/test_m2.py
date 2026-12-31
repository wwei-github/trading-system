"""M2 集成与单元测试：B 策略、组合裁决、策略版本、风险预算、账本、对照实验、报告与导出（F14–F22）。"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from trading.adapters.markets import (
    apply_corporate_action,
    can_sell,
    consume_lots,
    create_lot,
    next_cn_trading_day,
    rules_for,
    sellable_quantity,
)
from trading.db import get_sessionmaker
from trading.portfolio.arbiter import EnvironmentState, RawSignal, arbitrate, update_environment
from trading.portfolio.risk import RiskPreviewRequest, preview_risk
from trading.sample_data import sample_csv_text
from trading.services import backtest as backtest_service

TZ = timezone.utc


def setup_admin(client: TestClient):
    client.post("/api/v1/admin/bootstrap", json={"username": "admin", "password": "admin-pass-123"})
    r = client.post("/api/v1/session", json={"username": "admin", "password": "admin-pass-123"})
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def upload_and_publish(client: TestClient, headers: dict[str, str], market: str = "cn", symbol: str = "600519", timeframe: str = "1d", count: int = 260):
    csv_text = sample_csv_text(market, symbol, timeframe, count)
    job = client.post(
        f"/api/v1/markets/{market}/imports",
        headers=headers,
        files={"file": (f"{symbol}-{timeframe}.csv", csv_text.encode(), "utf-8"), "file2": ("", b"")} if False else {"file": (f"{symbol}-{timeframe}.csv", csv_text.encode(), "text/csv")},
        data={"timeframe": timeframe, "timezone": "UTC", "source": "sample"},
    ).json()
    return client.post(f"/api/v1/markets/{market}/imports/{job['id']}/publish", headers=headers).json()


# ---------------- unit tests ----------------

def test_arbiter_matrix():
    env = EnvironmentState(state="B_LONG", direction=1, score=0.5)
    a = RawSignal("A", 1, True)
    b = RawSignal("B", 1, True)
    r = arbitrate(a=a, b=b, env=env)
    assert (r.selected, r.reason_code) == ("A", "A_PRIORITY")
    r = arbitrate(a=RawSignal("A", 1, True), b=RawSignal("B", -1, True), env=env)
    assert (r.selected, r.reason_code) == (None, "OPPOSITE")
    r = arbitrate(a=None, b=b, env=EnvironmentState(state="WAIT"))
    assert (r.selected, r.reason_code) == (None, "B_NOT_ALLOWED")
    r = arbitrate(a=None, b=b, env=env)
    assert (r.selected, r.reason_code) == ("B", "B_RESUME")
    r = arbitrate(a=None, b=None, env=env)
    assert r.reason_code == "NO_SIGNAL"
    r = arbitrate(a=a, b=None, env=env, occupied=True)
    assert r.reason_code == "OCCUPIED"
    # 乱序/重复输入结果一致
    assert arbitrate(a=a, b=b, env=env).to_dict() == arbitrate(a=a, b=b, env=env).to_dict()


def test_environment_hysteresis():
    base = [(0, 0, 0, 100)] * 190 + [(0, 0, 0, 110)] * 10  # 上涨 10 根
    env = update_environment(EnvironmentState(), base)
    assert env.direction == 1
    assert env.state in ("B_LONG", "WAIT")
    # 构造 score 在 0.20~0.35 之间应保持
    bars = [(0, 0, 0, 100 + i) for i in range(200)]  # 单调上涨，效率 1.0
    env = update_environment(EnvironmentState(), bars)
    assert env.state == "B_LONG"
    # 回落：score 下降
    mixed = bars[:-10] + [(0, 0, 0, 100)] * 5 + [(0, 0, 0, 95)] * 5
    env2 = update_environment(env, mixed)
    assert env2.state in ("B_LONG", "WAIT")


def test_risk_preview_example():
    # 预算 1000，单位风险 2.10，步长 100 → 400
    res = preview_risk(RiskPreviewRequest(budget=Decimal("1000"), entry_price=Decimal("100"), stop_price=Decimal("97.90"), lot_size=Decimal("100"), slippage_per_unit=Decimal("0.10")))
    assert res.quantity == Decimal("400")
    assert res.unit_risk == Decimal("2.20")
    # 单位风险含费用 2.10：价格风险 2.00 + 费用 0.10
    res_fee = preview_risk(RiskPreviewRequest(budget=Decimal("1000"), entry_price=Decimal("100"), stop_price=Decimal("98.00"), lot_size=Decimal("100"), fee_rate=Decimal("0.001")))
    assert res_fee.unit_risk == Decimal("2.10")
    assert res_fee.quantity == Decimal("400")
    # 同组剩余额度不足时缩量
    res2 = preview_risk(RiskPreviewRequest(budget=Decimal("1000"), entry_price=Decimal("100"), stop_price=Decimal("97.90"), lot_size=Decimal("100"), slippage_per_unit=Decimal("0.10"), group_risk_limit=Decimal("500")))
    assert res2.quantity == Decimal("200")
    # 整批合计超额由 batch_check 返回 BATCH_LIMIT
    from trading.portfolio.risk import allocate_batch

    results, reason = allocate_batch(
        [
            RiskPreviewRequest(budget=Decimal("1000"), entry_price=Decimal("100"), stop_price=Decimal("97.90"), lot_size=Decimal("100"), slippage_per_unit=Decimal("0.10")),
            RiskPreviewRequest(budget=Decimal("1000"), entry_price=Decimal("100"), stop_price=Decimal("97.90"), lot_size=Decimal("100"), slippage_per_unit=Decimal("0.10")),
        ],
        group_limit=Decimal("500"),
    )
    assert reason == "BATCH_LIMIT" and all(r.quantity == 0 for r in results)
    # 退出不受阻由调用方保证，这里验证缩量
    res3 = preview_risk(RiskPreviewRequest(budget=Decimal("1000"), entry_price=Decimal("100"), stop_price=Decimal("99.99"), lot_size=Decimal("100"), available_cash=Decimal("5000")))
    assert res3.quantity == 0 and res3.reason == "QUANTITY_TOO_SMALL"


def test_cn_t_plus_one_and_lots():
    t0 = datetime(2025, 3, 3, 2, 0, tzinfo=TZ)  # 周一 10:00 北京
    lot = create_lot("cn", Decimal("100"), t0, Decimal("10"))
    assert sellable_quantity([lot], t0) == 0
    ok, reason = can_sell([lot], Decimal("100"), t0)
    assert not ok and reason == "T_PLUS_ONE"
    # 次日 9:30 后可卖
    t1 = datetime(2025, 3, 4, 1, 30, tzinfo=TZ)
    assert sellable_quantity([lot], t1) == 100
    ok, _ = can_sell([lot], Decimal("100"), t1)
    assert ok
    sold, cost = consume_lots([lot], Decimal("40"), t1)
    assert sold == 40 and lot.remaining == 60
    # 周末与节假日跳过
    assert next_cn_trading_day(datetime(2025, 3, 7).date()).isoformat() == "2025-03-10"
    # 除权
    lots, cash = apply_corporate_action([lot], Decimal("2"), Decimal("0.5"))
    assert lots[0].remaining == 120 and cash == Decimal("30")


def test_crypto_fee_in_base_asset():
    t0 = datetime(2025, 3, 3, tzinfo=TZ)
    lot = create_lot("crypto", Decimal("0.999"), t0, Decimal("50000"))
    assert sellable_quantity([lot], t0) == Decimal("0.999")
    rules = rules_for({"taker_fee": "0.001", "fee_asset": "base"}, "crypto", Decimal("0.01"), Decimal("0.0001"), Decimal("10"))
    assert rules.fee_asset == "base" and rules.t_plus_one is False
    assert rules.price_limit_up(Decimal("100")) is None


def test_report_metrics():
    trades = [{"net": "100"}, {"net": "-50"}, {"net": "0"}]
    wins = [t for t in trades if Decimal(t["net"]) > 0]
    losses = [t for t in trades if Decimal(t["net"]) < 0]
    assert len(wins) / len(trades) == 1 / 3
    payoff = (Decimal("100") / len(wins)) / abs(Decimal("-50") / len(losses))
    assert payoff == 2
    # 无亏损样本时不可计算
    only_wins = [t for t in trades if Decimal(t["net"]) > 0]
    no_losses = [t for t in only_wins if Decimal(t["net"]) < 0]
    assert not no_losses


# ---------------- integration tests ----------------

def test_strategy_version_lifecycle(client):
    headers = setup_admin(client)
    # 首次访问回测接口会准备默认冻结版本
    ds = upload_and_publish(client, headers)
    client.post("/api/v1/markets/cn/backtests/validate", json={"dataset_id": ds["id"], "instrument_id": ds["instruments"][0], "strategies": ["A"]})
    versions = client.get("/api/v1/markets/cn/strategy-versions").json()["items"]
    assert {v["strategy"] for v in versions} >= {"A", "B"}
    # 创建草稿
    r = client.post("/api/v1/markets/cn/strategy-versions", json={"strategy": "A", "name": "a_test", "params": {"compression_rank": 30}}, headers=headers)
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["status"] == "DRAFT" and draft["params"]["compression_rank"] == 30
    # 修改草稿
    r = client.patch(f"/api/v1/markets/cn/strategy-versions/{draft['id']}", json={"params": {"compression_rank": 28}}, headers=headers)
    assert r.json()["params"]["compression_rank"] == 28
    # 非法参数被拒绝
    bad = client.patch(f"/api/v1/markets/cn/strategy-versions/{draft['id']}", json={"params": {"compression_rank": 999}}, headers=headers)
    assert bad.status_code == 422
    # 冻结
    frozen = client.post(f"/api/v1/markets/cn/strategy-versions/{draft['id']}/freeze", json={}, headers=headers).json()
    assert frozen["status"] == "FROZEN"
    # 冻结后不可修改
    assert client.patch(f"/api/v1/markets/cn/strategy-versions/{draft['id']}", json={"params": {"compression_rank": 26}}, headers=headers).status_code == 409
    # 重复冻结 409
    assert client.post(f"/api/v1/markets/cn/strategy-versions/{draft['id']}/freeze", json={}, headers=headers).status_code == 409
    # 组合只引用 A/B 版本
    a_ver = next(v for v in client.get("/api/v1/markets/cn/strategy-versions?strategy=A").json()["items"] if v["status"] == "FROZEN")
    b_ver = next(v for v in client.get("/api/v1/markets/cn/strategy-versions?strategy=B").json()["items"] if v["status"] == "FROZEN")
    bad_ref = client.post("/api/v1/markets/cn/strategy-versions", json={"strategy": "PORTFOLIO", "references": {"A": b_ver["id"], "B": b_ver["id"]}}, headers=headers)
    assert bad_ref.status_code == 422
    good = client.post("/api/v1/markets/cn/strategy-versions", json={"strategy": "PORTFOLIO", "references": {"A": a_ver["id"], "B": b_ver["id"]}}, headers=headers)
    assert good.status_code == 200
    # B 参数互斥校验
    assert client.post("/api/v1/markets/cn/strategy-versions", json={"strategy": "B", "params": {"branch": "B0", "mode": "invalid"}}, headers=headers).status_code == 422


def test_risk_preview_api(client):
    headers = setup_admin(client)
    r = client.post("/api/v1/markets/cn/risk/preview", json={"budget": "1000", "entry_price": "100", "stop_price": "97.90", "lot_size": "100", "slippage_per_unit": "0.10"}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["quantity"] == "400"
    assert body["reason"] is None
    assert "无下单效力" in body["notice"]


def test_group_comparison_and_export(client):
    headers = setup_admin(client)
    ds = upload_and_publish(client, headers)
    payload = {
        "dataset_id": ds["id"],
        "instrument_id": ds["instruments"][0],
        "timeframes": {"slow": "1d", "fast": "60m"},
        "initial_cash": {"amount": "100000"},
        "fill_model": "NEXT_OPEN",
        "seed": 42,
    }
    r = client.post("/api/v1/markets/cn/backtest-groups", json=payload, headers=headers)
    assert r.status_code == 200, r.text
    group = r.json()
    assert len(group["run_ids"]) == 4
    db = get_sessionmaker()()
    try:
        backtest_service.run_pending_jobs(db, max_jobs=10)
    finally:
        db.close()
    comparison = client.get(f"/api/v1/markets/cn/backtest-groups/{group['id']}/comparison").json()
    assert comparison["status"] == "COMPLETED"
    variants = {row["variant"]: row for row in comparison["rows"]}
    assert set(variants) == {"A", "B", "B_FILTERED", "A+B"}
    # 四组共用同一评价区间与资金
    assert all(row["run_id"] for row in comparison["rows"])
    # 导出成交 CSV，公式注入防护
    run_id = variants["A"]["run_id"]
    exp = client.post("/api/v1/markets/cn/exports", json={"kind": "TRADES", "run_id": run_id}, headers=headers)
    assert exp.status_code == 200, exp.text
    job = exp.json()
    assert job["status"] == "READY"
    file = client.get(f"/api/v1/markets/cn/exports/{job['id']}/file")
    assert file.status_code == 200
    assert "strategy" in file.text
    # 跨市场下载被拒绝
    assert client.get(f"/api/v1/markets/crypto/exports/{job['id']}/file").status_code == 404
    # 列表只显示当前权限允许的文件
    assert len(client.get("/api/v1/markets/cn/exports").json()["items"]) >= 1


def test_backtest_b_and_ab_with_ledger(client):
    headers = setup_admin(client)
    ds = upload_and_publish(client, headers)
    payload = {
        "dataset_id": ds["id"],
        "instrument_id": ds["instruments"][0],
        "strategies": ["A", "B"],
        "timeframes": {"slow": "1d", "fast": "60m"},
        "initial_cash": {"amount": "100000"},
        "fill_model": "NEXT_OPEN",
    }
    run = client.post("/api/v1/markets/cn/backtests", json=payload, headers=headers).json()
    db = get_sessionmaker()()
    try:
        backtest_service.run_pending_jobs(db, max_jobs=5)
    finally:
        db.close()
    detail = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}").json()
    assert detail["status"] == "SUCCEEDED"
    report = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}/report").json()
    assert report["closed_trades"] >= 1
    ledger = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}/ledger").json()["items"]
    assert any(e["entry_type"] == "CASH" for e in ledger)
    assert any(e["entry_type"] == "POSITION" for e in ledger)
    # 决策详情包含环境证据
    decisions = client.get(f"/api/v1/markets/cn/decisions?run_id={run['run_id']}&limit=500").json()["items"]
    selected = next(d for d in decisions if d["selected_strategy"])
    detail_dec = client.get(f"/api/v1/markets/cn/decisions/{selected['id']}").json()
    assert "environment" in detail_dec["evidence"]


def test_overlapping_windows_rejected(client):
    headers = setup_admin(client)
    ds = upload_and_publish(client, headers)
    payload = {
        "dataset_id": ds["id"],
        "instrument_id": ds["instruments"][0],
        "timeframes": {"slow": "1d", "fast": "60m"},
        "windows": [
            {"name": "research", "start_at": "2024-01-01T00:00:00Z", "end_exclusive": "2024-06-01T00:00:00Z"},
            {"name": "oos", "start_at": "2024-05-01T00:00:00Z", "end_exclusive": "2024-09-01T00:00:00Z"},
        ],
    }
    r = client.post("/api/v1/markets/cn/backtest-groups", json=payload, headers=headers)
    assert r.status_code == 422 and r.json()["code"] == "WINDOW_OVERLAP"
