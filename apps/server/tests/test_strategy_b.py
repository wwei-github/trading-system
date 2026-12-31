"""系统 B 验收用例（03 号文档第 5 节）。"""
from functools import partial

from trading.strategies.b import trend
from trading.strategies.engine import replay as _replay

replay = partial(_replay, strategy="B")

base = [(80, 81, 79, 80)] * 150 + [(110, 112, 108, 110)] * 49


def test_b0_touch_and_confirm():
    assert trend(base) == 0
    b0 = base.copy()
    b0[-10] = (110, 130, 108, 110)
    b0[-1] = (110, 113, 109, 112)
    touch, confirm = (111, 113, 107, 109), (110, 116, 108, 115)
    q0 = replay(b0 + [touch, confirm])["pending"]
    assert (q0["initial"], q0["target"]) == (106, 130)
    assert replay(b0 + [touch, confirm, (115, 130, 109, 128)])["closed"][0]["X"] == 130
    flat = (110, 112, 108, 110)
    assert replay(b0 + [touch] + [flat] * 4 + [confirm])["pending"] is not None
    assert replay(b0 + [touch] + [flat] * 5 + [confirm])["pending"] is None


def test_b1_breakout_retest():
    b1 = base + [(111, 129, 109, 123), (114, 118, 111, 115), (115, 121, 113, 119)]
    q1 = replay(b1, branch="B1")["pending"]
    assert (q1["initial"], q1["target"]) == (110, 129)
    assert replay(b1 + [(129, 131, 121, 127)], branch="B1")["rejected"]
    assert not replay(b1[:200] + [(113, 117, 110, 112)], branch="B1")["context"]
    fixed = replay(b1 + [(120, 130, 119, 125)], branch="B1")["closed"][0]
    assert fixed["reason"] == "TARGET" and fixed["net_R"] == 0.9


def test_b2_2b_and_mirror():
    b2 = base.copy()
    b2[-12] = (110, 130, 108, 110)
    b2[-5] = (110, 112, 104, 110)
    b2 += [(108, 112, 102, 108), (109, 115, 105, 114)]
    q2 = replay(b2, branch="B2")["pending"]
    assert (q2["initial"], q2["target"]) == (101, 130)
    assert replay(b2[:-1] + [(109, 115, 101, 114)], branch="B2")["pending"] is None
    mirror = [(300 - o, 300 - l, 300 - h, 300 - c) for o, h, l, c in b2]
    qs = replay(mirror, branch="B2")["pending"]
    assert (qs["d"], qs["initial"], qs["target"]) == (-1, 199, 170)
    sold = replay(mirror + [(185, 190, 168, 170)], branch="B2")["closed"][0]
    assert sold["net_R"] == 15 / 14


def test_b3_123_and_exits():
    b3 = base.copy()
    b3[-14] = (110, 140, 108, 110)
    b3[-9] = (110, 120, 108, 110)
    b3[-5] = (110, 112, 100, 110)
    b3 += [
        (111, 124, 109, 123),
        (123, 126, 114, 123),
        (120, 123, 112, 118),
        (118, 120, 110, 116),
        (116, 121, 113, 119),
        (119, 128, 115, 127),
    ]
    assert replay(b3[:-1], branch="B3")["pending"] is None
    q3 = replay(b3, branch="B3")["pending"]
    assert (q3["r"], q3["signal_at"], q3["N"], q3["initial"]) == (202, 204, 126, 109)
    early = b3[:-2] + [(116, 128, 113, 127), (127, 130, 115, 129)]
    assert replay(early, branch="B3")["pending"] is None

    push = b3 + [
        (128, 144, 123, 141),
        (141, 145, 137, 143),
        (143, 146, 136, 144),
        (144, 145, 132, 139),
        (139, 145, 135, 142),
        (142, 147, 137, 144),
        (144, 145, 130, 131),
    ]
    first = replay(push, branch="B3")["closed"][0]
    trail = replay(push, branch="B3", mode="trail")["closed"][0]
    assert first["entry"] == trail["entry"] == 205
    assert (first["reason"], first["X"], first["out"]) == ("TARGET", 140, 205)
    assert (trail["reason"], trail["S0"], trail["X"], trail["out"]) == ("STOP", 109, 131, 211)
    inverse = [(300 - o, 300 - l, 300 - h, 300 - c) for o, h, l, c in push]
    short = replay(inverse, branch="B3", mode="trail")["closed"][0]
    assert (short["d"], short["E"], short["X"]) == (-1, 172, 169)
    assert short["net_R"] == trail["net_R"]


def test_b1_trailing_stop():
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
    assert replay(rise[:-1], **opts)["position"]["stop"] == 110
    assert replay(rise, **opts)["position"]["stop"] == 123
    out = replay(rise + [(133, 134, 121, 122)], **opts)["closed"][0]
    assert (out["S0"], out["X"], out["net_R"]) == (110, 123, 0.3)
