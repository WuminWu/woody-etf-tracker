# -*- coding: utf-8 -*-
"""stock_splits.py：分割前後的股數／股價換算，不能把分割算成加碼（合成資料，不連網）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stock_splits as ss
import trust_flow as tf

D0, D1, D2 = "2026-03-02", "2026-03-03", "2026-03-04"       # D2 起股數×3


@pytest.fixture(autouse=True)
def fake_split(monkeypatch):
    monkeypatch.setitem(ss.SPLITS, "X", [(D2, 3)])


def row(close, trust=0):
    return {"close": close, "foreign": 0, "trust": trust, "dealer": 0}


def test_factor_and_rows():
    assert (ss.factor("X", D1), ss.factor("X", D2), ss.factor("Y", D1)) == (3, 1, 1)
    raw = {D0: row(300, 1000), D1: row(300), D2: row(101)}
    adj = ss.adjust_rows("X", raw)
    assert (adj[D0]["close"], adj[D0]["trust"], adj[D2]["close"]) == (100, 3000, 101)
    assert ss.unexplained(adj) == []
    assert ss.unexplained(raw) == [(D2, 300.0, 101.0)]      # 沒還原就會被抓出來


def test_split_is_not_a_buy_and_cost_is_rescaled():
    def snap(n, px):
        return {"E": {"meta": {}, "holdings": [{"code": "X", "shares": n, "prevShares": n, "price": px}]}}

    snaps = [(D0, snap(1000, 300)), (D1, snap(1000, 300)), (D2, snap(3000, 100))]
    daily, state = tf.active_history("X", snaps, {D0: 100, D1: 100, D2: 100})
    assert daily == {}
    assert state["E"]["meta"][D2][2:] == (3000, 100)


def test_split_is_not_a_passive_trade():
    def day(n):
        return {"etfs": {"E": {"holdings": [{"code": "X", "shares": n}]}}}

    daily, _, holders, _ = tf.passive_history("X", {D1: day(1000), D2: day(3000)}, {D2: D1}, ())
    assert daily == {} and holders == {"E": 3000}
