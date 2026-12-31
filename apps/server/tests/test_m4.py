"""M4 集成与单元测试：自选与最近浏览、偏好降级、B 分支/退出对照时间线、样本外与成本敏感性（F33–F35）。"""
from __future__ import annotations

from decimal import Decimal

from fastapi.testclient import TestClient

from trading.db import get_sessionmaker
from trading.models import Instrument, Watchlist
from trading.sample_data import sample_csv_text
from trading.services import backtest as backtest_service
from trading.services import watchlists as watchlist_service


def setup_admin(client: TestClient):
    r = client.post("/api/v1/admin/bootstrap", json={"username": "admin", "password": "admin-pass-123"})
    assert r.status_code == 200, r.text
    r = client.post("/api/v1/session", json={"username": "admin", "password": "admin-pass-123"})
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


def run_jobs(max_jobs=20):
    db = get_sessionmaker()()
    try:
        backtest_service.run_pending_jobs(db, max_jobs=max_jobs)
    finally:
        db.close()


# ---------------- F33 ----------------


def test_watchlist_isolation_and_delisted(client):
    headers = setup_admin(client)
    # 确保标的已种子
    client.get("/api/v1/markets/cn/instruments")
    client.get("/api/v1/markets/crypto/instruments")
    cn = client.post("/api/v1/markets/cn/watchlists", json={"name": "核心自选", "items": [{"instrument_id": "600519", "group": "白酒", "sort": 2}, {"instrument_id": "000001", "group": "银行", "sort": 1}]}, headers=headers)
    assert cn.status_code == 200, cn.text
    wl = cn.json()
    assert wl["count"] == 2 and wl["groups"] == ["白酒", "银行"]
    assert all(i["instrument_id"].startswith("ins_") for i in wl["items"])
    # 同一用户另一市场独立
    crypto = client.post("/api/v1/markets/crypto/watchlists", json={"name": "核心自选", "items": ["BTCUSDT"]}, headers=headers)
    assert crypto.status_code == 200
    assert crypto.json()["items"][0]["symbol"] == "BTCUSDT"
    # A 股自选不出现在现货：跨市场引用被拒绝
    bad = client.post("/api/v1/markets/crypto/watchlists", json={"name": "串数据", "items": ["600519"]}, headers=headers)
    assert bad.status_code == 422 and bad.json()["code"] == "INSTRUMENT_NOT_FOUND"
    # 清空一侧不影响另一侧
    r = client.put(f"/api/v1/markets/cn/watchlists/{wl['id']}", json={"items": []}, headers=headers)
    assert r.status_code == 200 and r.json()["count"] == 0
    crypto_list = client.get("/api/v1/markets/crypto/watchlists").json()["items"]
    assert crypto_list[0]["count"] == 1
    # 同名冲突
    dup = client.post("/api/v1/markets/cn/watchlists", json={"name": "核心自选", "items": []}, headers=headers)
    assert dup.status_code == 409
    # 乐观锁
    current = client.get(f"/api/v1/markets/cn/watchlists/{wl['id']}").json()
    stale = client.put(f"/api/v1/markets/cn/watchlists/{wl['id']}", json={"items": ["600519"], "version": current["version"] - 1}, headers=headers)
    assert stale.status_code == 409
    ok = client.put(f"/api/v1/markets/cn/watchlists/{wl['id']}", json={"items": ["600519"], "version": current["version"]}, headers=headers)
    assert ok.status_code == 200 and ok.json()["version"] == current["version"] + 1
    # 下架标的可追溯但不能成为新交易候选
    db = get_sessionmaker()()
    inst = db.query(Instrument).filter(Instrument.market == "cn", Instrument.symbol == "600519").one()
    inst.status = "DELISTED"
    db.commit()
    db.close()
    view = client.get(f"/api/v1/markets/cn/watchlists/{wl['id']}").json()["items"][0]
    assert view["status"] == "DELISTED" and view["tradable"] is False and "不能成为新交易候选" in view["status_note"]
    # 新加入下架标的仍可追溯（不拒绝），但不可交易
    add = client.put(f"/api/v1/markets/cn/watchlists/{wl['id']}", json={"items": ["600519", "000001"]}, headers=headers)
    assert add.status_code == 200
    items = {i["symbol"]: i for i in add.json()["items"]}
    assert items["600519"]["tradable"] is False and items["000001"]["tradable"] is True
    # 用户隔离：另一用户看不到
    from trading.models import User
    from trading.security import hash_password

    db = get_sessionmaker()()
    db.add(User(id="usr_other", username="other", display_name="other", password_hash=hash_password("pass-12345"), role="observer", markets=["cn"], account_ids=[]))
    db.commit()
    db.close()
    r = client.post("/api/v1/session", json={"username": "other", "password": "pass-12345"})
    other_headers = {"X-CSRF-Token": r.json()["csrf_token"]}
    assert client.get("/api/v1/markets/cn/watchlists").json()["items"] == []
    assert client.get(f"/api/v1/markets/cn/watchlists/{wl['id']}", headers=other_headers).status_code == 404


def test_recent_views_and_preferences_degrade(client):
    headers = setup_admin(client)
    # 记录最近浏览
    r = client.post("/api/v1/markets/cn/recent-views", json={"instrument_id": "600519"}, headers=headers)
    assert r.status_code == 200
    r = client.post("/api/v1/markets/cn/recent-views", json={"instrument_id": "000001"}, headers=headers)
    assert r.status_code == 200
    views = client.get("/api/v1/markets/cn/recent-views").json()["items"]
    assert [v["symbol"] for v in views] == ["000001", "600519"]
    # 跨市场拒绝
    assert client.post("/api/v1/markets/crypto/recent-views", json={"instrument_id": "600519"}, headers=headers).status_code == 422
    # 清空一侧不影响另一侧
    client.post("/api/v1/markets/crypto/recent-views", json={"instrument_id": "BTCUSDT"}, headers=headers)
    client.delete("/api/v1/markets/cn/recent-views", headers=headers)
    assert client.get("/api/v1/markets/cn/recent-views").json()["items"] == []
    assert len(client.get("/api/v1/markets/crypto/recent-views").json()["items"]) == 1
    # 偏好：列设置与过期字段降级
    r = client.put(
        "/api/v1/markets/cn/preferences",
        json={"payload": {"schema_version": 1, "columns": {"signals": ["time", "legacy_column", "reason"], "positions": ["not_a_column"]}, "watchlist_sort": "bad", "filters": "oops"}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == 1
    cols = body["payload"]["columns"]
    assert cols["signals"] == ["time", "reason"]
    assert cols["positions"] == ["instrument", "owner", "quantity", "cost", "stop", "protection", "status", "actions"]
    assert body["payload"]["watchlist_sort"] == "manual"
    assert body["payload"]["filters"] == {}
    assert any("legacy_column" in d for d in body["degraded"])
    assert any("positions" in d for d in body["degraded"])
    # 旧结构版本降级
    r = client.put("/api/v1/markets/cn/preferences", json={"payload": {"schema_version": 0, "columns": {"signals": ["time"]}}}, headers=headers)
    assert r.json()["payload"]["schema_version"] == 1
    assert r.json()["payload"]["columns"]["backtests"]
    # 市场隔离
    other = client.get("/api/v1/markets/crypto/preferences").json()
    assert other["version"] == 0 and other["payload"]["columns"]["signals"]


# ---------------- F34 ----------------


def test_b_branch_experiment_constraints(client):
    headers = setup_admin(client)
    ds = upload_and_publish(client, headers)
    base = {
        "dataset_id": ds["id"],
        "instrument_id": ds["instruments"][0],
        "timeframes": {"slow": "1d", "fast": "60m"},
        "initial_cash": {"amount": "100000"},
    }
    # 正式组合不允许实验配置
    bad = client.post("/api/v1/markets/cn/backtests/validate", json={**base, "strategies": ["A", "B"], "b_branch": "B1"}, headers=headers)
    assert bad.status_code == 422 and bad.json()["code"] == "EXPERIMENT_CONFIG_NOT_ALLOWED"
    # 单独 B 可以切换分支与退出方式（互斥，单次只启用一个）
    for branch in ("B0", "B1", "B2", "B3"):
        for mode in ("fixed", "trail"):
            r = client.post("/api/v1/markets/cn/backtests/validate", json={**base, "strategies": ["B"], "b_branch": branch, "b_mode": mode}, headers=headers)
            assert r.status_code == 200, r.text
            norm = r.json()["normalized"]
            assert norm["b_branch"] == branch and norm["b_mode"] == mode
    # 非法组合拒绝
    assert client.post("/api/v1/markets/cn/backtests/validate", json={**base, "strategies": ["B"], "b_branch": "B9"}, headers=headers).status_code == 422
    assert client.post("/api/v1/markets/cn/backtests/validate", json={**base, "strategies": ["B"], "b_mode": "other"}, headers=headers).status_code == 422


def test_b_timeline_swing_confirmation_and_stop_move(client):
    headers = setup_admin(client)
    ds = upload_and_publish(client, headers)
    run = client.post(
        "/api/v1/markets/cn/backtests",
        json={
            "dataset_id": ds["id"],
            "instrument_id": ds["instruments"][0],
            "strategies": ["B"],
            "timeframes": {"slow": "1d", "fast": "60m"},
            "initial_cash": {"amount": "100000"},
            "b_branch": "B0",
            "b_mode": "trail",
        },
        headers=headers,
    ).json()
    run_jobs()
    detail = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}").json()
    assert detail["status"] == "SUCCEEDED"
    report = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}/report").json()
    assert report["b_branch"] == "B0" and report["b_mode"] == "trail"
    timeline = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}/timeline").json()["items"]
    kinds = {e["kind"] for e in timeline}
    assert "b_signal" in kinds
    # 信号事件包含摆动中心、确认时间与保护信息
    sig = next(e for e in timeline if e["kind"] == "b_signal")
    assert sig["payload"]["branch"] == "B0" and sig["payload"]["mode"] == "trail"
    assert sig["payload"]["confirmed_at"] and "swing_center" in sig["payload"]
    assert sig["payload"]["experiment_only"] is False
    # 跟踪止损移动事件：只收紧、次根生效
    moves = [e for e in timeline if e["kind"] == "stop_moved"]
    for m in moves:
        assert m["payload"]["tightened_only"] is True
        assert m["payload"]["effective_from_bar"] == m["payload"]["effective_at"] and m["payload"]["effective_at"] is not None
    # 若存在保护生效事件，必须晚于或等于入场
    for e in timeline:
        if e["kind"] == "protection_active":
            assert e["payload"]["effective_at"] == e["occurred_at"]


def test_b_trail_no_lookahead_unit():
    """移损基于已确认摆动点（中心右侧两根），未来两根不能回填为当时已知。"""
    from functools import partial

    from trading.strategies.engine import replay as _replay

    replay = partial(_replay, strategy="B")
    base = [(80, 81, 79, 80)] * 150 + [(110, 112, 108, 110)] * 49
    b1 = base + [(111, 129, 109, 123), (114, 118, 111, 115), (115, 121, 113, 119)]
    rise = b1 + [
        (120, 131, 119, 130),
        (130, 135, 127, 132),
        (132, 136, 126, 133),
        (133, 134, 124, 132),
        (132, 136, 128, 134),
        (134, 137, 130, 135),
    ]
    opts = dict(branch="B1", mode="trail")
    # 截至倒数第二根：右侧两根尚未完成，止损保持初始值
    before = replay(rise[:-1], **opts)
    assert before["position"]["stop"] == 110
    # 右侧两根完成后才确认摆动中心并收紧
    after = replay(rise, **opts)
    assert after["position"]["stop"] == 123
    # 收紧后的止损在次根才生效（次根开盘触发按新止损）
    out = replay(rise + [(133, 134, 121, 122)], **opts)["closed"][0]
    assert out["reason"] == "STOP" and out["X"] == 123


# ---------------- F35 ----------------


def test_windows_and_cost_scenarios(client):
    headers = setup_admin(client)
    ds = upload_and_publish(client, headers)
    payload = {
        "dataset_id": ds["id"],
        "instrument_id": ds["instruments"][0],
        "timeframes": {"slow": "1d", "fast": "60m"},
        "initial_cash": {"amount": "100000"},
        "seed": 42,
        "windows": [
            {"name": "research", "role": "research", "start_at": "2024-01-01T00:00:00Z", "end_exclusive": "2024-08-01T00:00:00Z"},
            {"name": "oos", "role": "oos", "start_at": "2024-08-01T00:00:00Z", "end_exclusive": "2024-10-01T00:00:00Z"},
        ],
        "cost_scenarios": [
            {"name": "base", "fee_rate": "0.0003", "min_fee": "5", "slippage": "0.01"},
            {"name": "high_cost", "fee_rate": "0.001", "min_fee": "5", "slippage": "0.03"},
        ],
    }
    r = client.post("/api/v1/markets/cn/backtest-groups", json=payload, headers=headers)
    assert r.status_code == 200, r.text
    group = r.json()
    # 2 窗口 × 2 成本 × 3 变体 = 12 个独立运行
    assert len(group["run_ids"]) == 12
    assert group["manifest"]["request_fingerprint"]
    assert len(group["windows"]) == 2 and len(group["cost_scenarios"]) == 2
    run_jobs(max_jobs=30)
    comparison = client.get(f"/api/v1/markets/cn/backtest-groups/{group['id']}/comparison").json()
    assert comparison["status"] == "COMPLETED"
    rows = comparison["rows"]
    assert len(rows) == 12
    # 每个变体记录成本假设与窗口
    assert {row["cost_scenario"] for row in rows} == {"base", "high_cost"}
    assert {row["window"] for row in rows} == {"research", "oos"}
    assert all(row["cost_assumptions"]["fee_rate"] in ("0.0003", "0.001") for row in rows)
    # 不同窗口/成本情景标注为不可比
    assert comparison["non_comparable"]
    assert all(item["not_comparable_with"] for item in comparison["non_comparable"])
    # 样本外独立评价，不计入研究期
    summary = {w["name"]: w for w in comparison["window_summary"]}
    assert summary["oos"]["counted_in_other_windows"] is False
    assert summary["research"]["counted_in_other_windows"] is False
    assert summary["research"]["sample_bars"] > 0
    # 不可盈利情景完整列出（含无交易或零收益）
    assert "unprofitable" in comparison
    for row in rows:
        if row["profitable"] is not True:
            assert any(u["variant"] == row["variant"] and u["run_id"] == row["run_id"] for u in comparison["unprofitable"])
    # 同组实验可复现：同一请求指纹一致
    r2 = client.post("/api/v1/markets/cn/backtest-groups", json=payload, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["manifest"]["request_fingerprint"] == group["manifest"]["request_fingerprint"]
    # 成本越高净收益不高于基础情景（同变体同窗口，费用与滑点单调）
    by_key = {(row["variant"], row["window"], row["cost_scenario"]): row for row in rows}
    for (variant, window, scenario), row in by_key.items():
        if scenario == "base":
            high = by_key.get((variant, window, "high_cost"))
            if high and row["total_net"] is not None and high["total_net"] is not None:
                assert Decimal(high["total_net"]) <= Decimal(row["total_net"])
    # 窗口重叠被拒绝
    overlap = {**payload, "windows": [
        {"name": "a", "start_at": "2024-01-01T00:00:00Z", "end_exclusive": "2024-06-01T00:00:00Z"},
        {"name": "b", "start_at": "2024-05-01T00:00:00Z", "end_exclusive": "2024-09-01T00:00:00Z"},
    ]}
    r = client.post("/api/v1/markets/cn/backtest-groups", json=overlap, headers=headers)
    assert r.status_code == 422 and r.json()["code"] == "WINDOW_OVERLAP"
    # 非法成本情景拒绝
    bad = {**payload, "cost_scenarios": [{"name": "neg", "fee_rate": "-0.1"}]}
    r = client.post("/api/v1/markets/cn/backtest-groups", json=bad, headers=headers)
    assert r.status_code == 422 and r.json()["code"] == "INVALID_COST_ASSUMPTIONS"
    # 列出对照实验
    listed = client.get("/api/v1/markets/cn/backtest-groups").json()["items"]
    assert any(g["id"] == group["id"] for g in listed)


def test_window_end_exclusive_no_trades_outside(client):
    headers = setup_admin(client)
    ds = upload_and_publish(client, headers)
    # 选择接近数据尾部的窗口，确保窗口外无交易计入
    run = client.post(
        "/api/v1/markets/cn/backtests",
        json={
            "dataset_id": ds["id"],
            "instrument_id": ds["instruments"][0],
            "strategies": ["A"],
            "timeframes": {"slow": "1d", "fast": "60m"},
            "initial_cash": {"amount": "100000"},
            "start_at": "2024-02-01T00:00:00Z",
            "end_exclusive": "2024-06-01T00:00:00Z",
        },
        headers=headers,
    ).json()
    run_jobs()
    report = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}/report").json()
    assert report["window"]["end_exclusive"] == "2024-06-01T00:00:00+00:00"
    for trade in report["trades"]:
        assert trade["entry_at"] < "2024-06-01"
        assert trade["exit_at"] < "2024-06-01"
    decisions = client.get(f"/api/v1/markets/cn/decisions?run_id={run['run_id']}&limit=500").json()["items"]
    assert all(d["close_at"] < "2024-06-01" for d in decisions)


def test_preference_normalize_unit():
    payload, degraded = watchlist_service.normalize_preferences({"columns": {"signals": ["time", "x"]}, "recent_limit": 999})
    assert payload["columns"]["signals"] == ["time"]
    assert payload["recent_limit"] == 10
    assert any("signals" in d for d in degraded)
    assert any("recent_limit" in d for d in degraded)
    payload2, degraded2 = watchlist_service.normalize_preferences(None)
    assert degraded2 == []
    assert payload2["schema_version"] == 1
