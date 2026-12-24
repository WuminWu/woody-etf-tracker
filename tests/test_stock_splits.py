# -*- coding: utf-8 -*-
"""stock_splits.py：分割前後的股數／股價換算，不能把分割算成加碼（合成資料，不連網）。"""
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import export_history as eh
import stock_splits as ss
import sync_corp_actions as sync
import trust_flow as tf
import update_cost_basis as ucb
import weekly_digest as wd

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


def test_rebase_snaps_rounding_dust():
    ss.SPLITS["Y"] = [(D2, 2.9828)]                    # 公告四捨五入到小數 4 位
    try:
        assert ss.rebase("Y", 2_176_000, D1, D2) == 6_490_572
        assert ss.rebase("Y", 2_176_000, D1, D2, now=6_490_561) == 6_490_561     # 差 11 股＝沒交易
        assert ss.rebase("Y", 2_176_000, D1, D2, now=6_480_561) == 6_490_572     # 差 10 張＝真的賣
    finally:
        del ss.SPLITS["Y"]


def test_rebase_holdings_only_touches_split_codes():
    prev = [{"code": "X", "shares": 1000}, {"code": "Y", "shares": 500}]
    out = ss.rebase_holdings(prev, D1, D2, [{"code": "X", "shares": 3000}])
    assert [h["shares"] for h in out] == [3000, 500] and prev[0]["shares"] == 1000      # 不改原物件
    assert ss.rebase_holdings(prev, D0, D1, []) == prev
    assert ss.rebase_holdings(prev, None, D2, []) is prev


def test_cost_basis_rescales_on_split():
    cb = {"_lastProcessed": {"E": D1}, "E": {"X": {"avgCost": 300.0, "shares": 1000, "since": D0}}}
    today = [{"code": "X", "shares": 4000, "prevShares": 3000, "diffShares": 1000, "price": 120}]
    ucb.apply_day(cb, "E", today, {}, D2)
    assert cb["E"]["X"] == {"avgCost": 105.0, "shares": 4000, "since": D0}      # (100×3000 + 120×1000)/4000


def test_export_diff_is_rebased_and_idempotent():
    local = {D1: {"X": 1000}, D2: {"X": 3000}}
    assert eh.split_adjusted_diff("X", D2, 3000, local) == (3000, 0)    # 不看試算表原本寫多少
    assert eh.split_adjusted_diff("X", D1, 1000, local) is None
    assert eh.split_adjusted_diff("Z", D2, 3000, local) is None


def test_week_diff_across_split(monkeypatch):
    snaps = {D1: {"E": {"meta": {}, "holdings": [{"code": "X", "name": "甲", "shares": 1000, "price": 300},
                                                  {"code": "Y", "name": "乙", "shares": 1, "price": 1}]}},
             D2: {"E": {"meta": {}, "holdings": [{"code": "X", "name": "甲", "shares": 3000, "price": 100}]}}}
    monkeypatch.setattr(wd, "read_snap", lambda d: snaps[d])
    x = next(h for h in wd.build_week_diff("E", D2, D1)["holdings"] if h["code"] == "X")
    assert (x["prevShares"], x["diffShares"]) == (3000, 0)
    snaps[D2]["E"]["holdings"] = []                     # 分割後出清：張數用新基準、金額不變
    x = next(h for h in wd.build_week_diff("E", D2, D1)["holdings"] if h["code"] == "X")
    assert (x["diffShares"], x["price"], x["diffAmount"]) == (-3000, 100, -300000)


def test_sync_parsing_and_merge(monkeypatch):
    assert sync.roc_date("115年06月22日") == sync.roc_date("115/06/22") == sync.roc_date("1150622") == "2026-06-22"
    html = "<tr><th>變更股票面額換股率:</th><td>4.00000000</td></tr><tr><th>每壹仟股換發新股票:</th><td>565.31945&nbsp股</td>"
    assert sync.detail_value(html, "換股率") == 4
    assert sync.detail_value(html, "每壹仟股換發新股票") == 565.31945
    monkeypatch.setattr(sync, "_get_json", lambda url: {"stat": "OK", "data": [
        ["115/09/07", "6949", "沛爾", "1,490.00", "74.50"]]})
    assert sync.twse_par(date(2026, 9, 1), date(2026, 9, 8)) == [("6949", "2026-09-07", 20.0)]
    actions = {}
    found = [("A", D1, 1.1), ("A", D1, 1.1), ("A", "2026-12-31", 2), ("B", D1, 1.0)]
    assert sync.merge(actions, found, D2) == [("A", D1, 1.1)]           # 重複、未來、倍數 1 都不算
    assert actions == {"A": {D1: 1.1}}


def test_overseas_split_reflected_a_day_late(monkeypatch):
    """海外有的投信晚一天才換股數：公告日當天不能硬換，隔天才換。"""
    monkeypatch.setitem(ss.SPLITS, "Z JP", [(D1, 3)])
    assert ss.rebase("Z JP", 100, D0, D1, now=100) == 100          # 公告日還是舊股數
    assert ss.rebase("Z JP", 100, D1, D2, now=300) == 300          # 隔天才反映
    assert ss.rebase("Z JP", 100, D0, D1, now=300) == 300          # 當天就反映
    assert ss.rebase("Z JP", 100, D0, D1, now=270) == 300          # 反映且有賣
    assert ss.rebase("Z JP", 300, D1, D2, now=600) == 300          # 反映完之後加碼一倍＝真的買
    assert eh.split_adjusted_diff("Z JP", D2, 300, {D1: {"Z JP": 100}}) == (300, 0)
    assert eh.split_adjusted_diff("Z JP", D1, 100, {D0: {"Z JP": 100}}) is None
