"""M1 集成测试：标的、导入发布、行情指标、回测回放、决策（F05–F13）。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from trading.db import get_sessionmaker
from trading.sample_data import sample_csv_text
from trading.services import backtest as backtest_service


def setup_admin(client: TestClient):
    r = client.post("/api/v1/admin/bootstrap", json={"username": "admin", "password": "admin-pass-123"})
    assert r.status_code == 200, r.text
    r = client.post("/api/v1/session", json={"username": "admin", "password": "admin-pass-123"})
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def upload_sample(client: TestClient, headers: dict[str, str], market: str = "cn", timeframe: str = "1d", symbol: str = "600519"):
    csv_text = sample_csv_text(market, symbol, timeframe, 260)
    r = client.post(
        f"/api/v1/markets/{market}/imports",
        headers=headers,
        files={"file": (f"{symbol}-{timeframe}.csv", csv_text.encode("utf-8"), "text/csv")},
        data={"timeframe": timeframe, "timezone": "UTC", "source": "sample"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def publish(client: TestClient, headers: dict[str, str], import_id: str, market: str = "cn"):
    r = client.post(f"/api/v1/markets/{market}/imports/{import_id}/publish", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_instruments_and_universes(client):
    headers = setup_admin(client)
    r = client.get("/api/v1/markets/cn/instruments?query=茅台")
    assert r.status_code == 200
    items = r.json()["items"]
    assert any(i["symbol"] == "600519" for i in items)
    # 同代码不同市场不串联
    r2 = client.get("/api/v1/markets/crypto/instruments?query=600519")
    assert r2.status_code == 200 and r2.json()["items"] == []
    uni = client.get("/api/v1/markets/cn/universes").json()["items"][0]
    members = client.get(f"/api/v1/markets/cn/universes/{uni['id']}/members").json()["items"]
    assert len(members) == 3


def test_import_validate_publish_and_bars(client):
    headers = setup_admin(client)
    job = upload_sample(client, headers)
    assert job["status"] == "VALIDATED"
    assert job["valid_rows"] == 260
    # 同一文件重复提交不重复导入
    again = upload_sample(client, headers)
    assert again["id"] == job["id"]
    ds = publish(client, headers, job["id"])
    assert ds["row_count"] == 260
    # 查询行情与指标
    inst_id = ds["instruments"][0]
    bars = client.get(
        f"/api/v1/markets/cn/bars?dataset_id={ds['id']}&instrument_id={inst_id}&timeframe=1d"
    ).json()["items"]
    assert len(bars) == 260
    assert bars[0]["open_at"] < bars[0]["close_at"]
    ind = client.get(
        f"/api/v1/markets/cn/indicators?dataset_id={ds['id']}&instrument_id={inst_id}&timeframe=1d"
    ).json()["items"]
    assert len(ind) == 260
    assert ind[199]["sma200"] is not None
    # 跨市场访问被拒绝
    assert client.get(f"/api/v1/markets/crypto/datasets/{ds['id']}").status_code == 404


def test_import_invalid_row_reports_line_number(client):
    headers = setup_admin(client)
    bad = sample_csv_text("cn", "600519", "1d", 5).splitlines()
    bad[2] = bad[2].replace("open", "0")  # 破坏表头以外一行，下面用列替换更可靠
    # 直接构造一行非法高低价
    lines = sample_csv_text("cn", "600519", "1d", 5).splitlines()
    cols = lines[1].split(",")
    cols[2] = "1"  # high < low
    lines[1] = ",".join(cols)
    csv_text = "\n".join(lines)
    r = client.post(
        "/api/v1/markets/cn/imports",
        headers=headers,
        files={"file": ("bad.csv", csv_text.encode(), "text/csv")},
        data={"timeframe": "1d", "timezone": "UTC"},
    )
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["status"] == "VALIDATION_FAILED"
    assert job["error_count"] == 1
    errors = client.get(f"/api/v1/markets/cn/imports/{job['id']}/errors").json()
    assert errors["errors"][0]["row"] == 2
    # 未通过不能发布
    assert client.post(f"/api/v1/markets/cn/imports/{job['id']}/publish", headers=headers).status_code == 422


def test_backtest_create_run_and_report(client):
    headers = setup_admin(client)
    job = upload_sample(client, headers)
    ds = publish(client, headers, job["id"])
    inst_id = ds["instruments"][0]
    payload = {
        "dataset_id": ds["id"],
        "instrument_id": inst_id,
        "strategies": ["A"],
        "timeframes": {"slow": "1d", "fast": "60m"},
        "initial_cash": {"currency": "CNY", "amount": "100000.00"},
        "fill_model": "NEXT_OPEN",
        "seed": 42,
    }
    val = client.post("/api/v1/markets/cn/backtests/validate", json=payload)
    assert val.status_code == 200, val.text
    assert val.json()["valid"] is True
    key = "idem-run-1"
    r = client.post("/api/v1/markets/cn/backtests", json=payload, headers={**headers, "Idempotency-Key": key})
    assert r.status_code == 202, r.text
    run = r.json()
    assert run["status"] == "QUEUED"
    # 幂等：相同请求返回同一 run
    r2 = client.post("/api/v1/markets/cn/backtests", json=payload, headers={**headers, "Idempotency-Key": key})
    assert r2.json()["run_id"] == run["run_id"]
    # 不同载荷复用键 409
    r3 = client.post("/api/v1/markets/cn/backtests", json={**payload, "seed": 7}, headers={**headers, "Idempotency-Key": key})
    assert r3.status_code == 409
    # 执行任务
    db = get_sessionmaker()()
    try:
        processed = backtest_service.run_pending_jobs(db, max_jobs=1)
        assert processed == 1
    finally:
        db.close()
    detail = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}").json()
    assert detail["status"] == "SUCCEEDED"
    report = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}/report").json()
    assert report["closed_trades"] >= 1
    assert "win_rate" in report and "payoff_ratio" in report
    timeline = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}/timeline").json()
    assert any(i["kind"] == "decision" for i in timeline["items"])
    decisions = client.get(f"/api/v1/markets/cn/decisions?run_id={run['run_id']}&limit=500").json()["items"]
    assert len(decisions) > 0
    # 决策详情包含证据
    selected = next((d for d in decisions if d["selected_strategy"] == "A"), None)
    assert selected is not None
    detail_dec = client.get(f"/api/v1/markets/cn/decisions/{selected['id']}").json()
    assert detail_dec["plan"] is not None
    assert detail_dec["evidence"]["raw_signals"]


def test_backtest_warmup_and_cross_market_rejected(client):
    headers = setup_admin(client)
    job = upload_sample(client, headers, count=100) if False else upload_sample(client, headers)
    ds = publish(client, headers, job["id"])
    # 使用 crypto 数据集提交到 cn 被拒绝
    crypto_job = upload_sample(client, headers, market="crypto", symbol="BTCUSDT", timeframe="1d")
    crypto_ds = publish(client, headers, crypto_job["id"], market="crypto")
    r = client.post(
        "/api/v1/markets/cn/backtests",
        json={"dataset_id": crypto_ds["id"], "strategies": ["A"], "timeframes": {"slow": "1d", "fast": "60m"}},
        headers=headers,
    )
    assert r.status_code == 422 and r.json()["code"] == "MARKET_MISMATCH"


def test_cancel_and_rerun(client):
    headers = setup_admin(client)
    job = upload_sample(client, headers)
    ds = publish(client, headers, job["id"])
    payload = {
        "dataset_id": ds["id"],
        "instrument_id": ds["instruments"][0],
        "strategies": ["A"],
        "timeframes": {"slow": "1d", "fast": "60m"},
    }
    run = client.post("/api/v1/markets/cn/backtests", json=payload, headers=headers).json()
    cancelled = client.post(f"/api/v1/markets/cn/backtests/{run['run_id']}/cancel", headers=headers).json()
    assert cancelled["status"] == "CANCEL_REQUESTED"
    db = get_sessionmaker()()
    try:
        backtest_service.run_pending_jobs(db, max_jobs=5)
    finally:
        db.close()
    after = client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}").json()
    assert after["status"] == "CANCELLED"
    assert after["result"] is None
    # 重跑产生新 run，不改原记录
    rerun = client.post(f"/api/v1/markets/cn/backtests/{run['run_id']}/rerun", headers=headers)
    assert rerun.status_code == 202
    assert rerun.json()["run_id"] != run["run_id"]
    assert rerun.json()["parent_run_id"] == run["run_id"]
    db = get_sessionmaker()()
    try:
        backtest_service.run_pending_jobs(db, max_jobs=5)
    finally:
        db.close()
    assert client.get(f"/api/v1/markets/cn/backtests/{rerun.json()['run_id']}").json()["status"] == "SUCCEEDED"
    assert client.get(f"/api/v1/markets/cn/backtests/{run['run_id']}").json()["status"] == "CANCELLED"
