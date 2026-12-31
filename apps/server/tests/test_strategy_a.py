"""系统 A 验收用例（02 号文档第 4 节）。"""
import pytest

from trading.strategies.engine import replay

base = [(100, 101, 99, 100)] * 139
up = base + [(100, 102, 99, 102)]


def test_a_warmup_and_breakout():
    assert replay(up[:-1])["pending"] is None
    assert replay(base + [(100, 103, 99, 101)])["pending"] is None
    assert replay(up)["pending"]["distance"] == 5
    assert replay(up + [(103, 105, 98, 101)])["closed"][0]["X"] == 98
    cost = replay(up + [(103, 105, 98, 101)], slip=1, fee=0.001)["closed"][0]
    assert (cost["E"], cost["S0"], cost["X"]) == (104, 99, 98)
    assert abs(cost["net_R"] - (-1.2404)) < 1e-10
    down = base + [(100, 101, 98, 98)]
    assert replay(down + [(97, 102, 95, 96)])["closed"][0]["X"] == 102


def test_a_compression_filter():
    wide = base[:-1] + [(100, 110, 99, 110), (110, 111, 109, 111)]
    assert replay(wide)["pending"] is None
    assert replay(wide, compressed=False)["pending"]["d"] == 1


def test_a_channel_exit_and_gap():
    run = up + [(103, 115, 102, 112)] * 20
    assert replay(run + [(110, 111, 101, 102)])["position"].get("exit") is None
    run += [(110, 111, 100, 101)]
    assert replay(run)["position"]["exit"] == "CHANNEL"
    assert replay(run + [(104, 107, 90, 105)])["closed"][0]["X"] == 104
    assert replay(run + [(96, 100, 95, 99)])["closed"][0]["reason"] == "STOP_OPEN"


def test_a_rejects_invalid_bar():
    with pytest.raises(ValueError):
        replay([(100, 99, 101, 100)] * 3)
