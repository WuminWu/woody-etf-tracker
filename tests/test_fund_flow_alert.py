# -*- coding: utf-8 -*-
"""fund_flow_alert 的偵測／去重規則（合成 meta，不讀正式資料）。

    python -m pytest tests/test_fund_flow_alert.py -q
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fund_flow_alert as ffa  # noqa: E402


def meta(date="2026-12-09", premium=-0.3, ts=1_000_000, pt=1_000_000, nav=20.0, price=19.9, mcap=None):
    return {"dataDate": date, "premium": premium, "totalShares": ts, "prevTotalShares": pt,
            "nav": nav, "etfPrice": price,
            "totalMarketCap": mcap if mcap is not None else round(ts * 1000 * nav / 1e8, 2)}


def kinds(events):
    return {(e["etf"], e["kind"]) for e in events}


def test_discount_threshold():
    ev = ffa.detect([("A", "a", meta(premium=-2.0)), ("B", "b", meta(premium=-1.99)), ("C", "c", meta(premium=0.5))])
    assert kinds(ev) == {("A", "discount")}


def test_outflow_needs_both_pct_and_amount():
    # 1,000,000 張 × 1000 × 20 元 = 200 億；減 3%＝30 萬張＝60 億 → 觸發
    big = meta(ts=970_000)
    # 小 ETF：規模 2 億，減 10% 只流出 0.2 億 → 金額不夠，不觸發
    small = meta(ts=9_000, pt=10_000)
    # 大 ETF 只減 1% → 比例不夠
    mild = meta(ts=990_000)
    ev = ffa.detect([("A", "a", big), ("B", "b", small), ("C", "c", mild)])
    assert kinds(ev) == {("A", "outflow")}
    e = ev[0]
    assert abs(e["pct"] + 3.0) < 1e-9 and abs(e["flow_yi"] + 6.0) < 1e-6


def test_inflow_and_new_etf_ignored():
    ev = ffa.detect([("A", "a", meta(ts=1_200_000)),            # 申購
                     ("B", "b", meta(ts=500_000, pt=0))])       # 前一日沒資料（剛上市）
    assert ev == []


def test_stale_etf_skipped():
    ev = ffa.detect([("A", "a", meta(date="2026-12-09", premium=-3)),
                     ("B", "b", meta(date="2026-11-20", premium=-3, ts=900_000))])
    assert kinds(ev) == {("A", "discount")}


def test_discount_dedupe_and_escalate():
    e = ffa.detect([("A", "a", meta(premium=-2.3))])[0]
    state = {}
    assert [(x["etf"], esc) for x, esc in ffa.filter_new([e], state)] == [("A", False)]
    ffa.mark_sent(state, [(e, False)])
    # 隔天仍折價、沒擴大 → 不重發
    e2 = ffa.detect([("A", "a", meta(date="2026-12-10", premium=-2.6))])[0]
    assert ffa.filter_new([e2], state) == []
    # 再擴大 1 個百分點 → 以「折價擴大」再發
    e3 = ffa.detect([("A", "a", meta(date="2026-12-11", premium=-3.4))])[0]
    assert [(x["etf"], esc) for x, esc in ffa.filter_new([e3], state)] == [("A", True)]
    # 超過 SUPPRESS_DAYS 仍折價 → 再提醒一次
    e4 = ffa.detect([("A", "a", meta(date="2026-12-20", premium=-2.1))])[0]
    assert [(x["etf"], esc) for x, esc in ffa.filter_new([e4], state)] == [("A", False)]


def test_outflow_once_per_data_day():
    e = ffa.detect([("A", "a", meta(ts=950_000))])[0]
    state = {}
    ffa.mark_sent(state, [(e, False)])
    assert ffa.filter_new([e], state) == []                    # 同一天不重發
    e2 = ffa.detect([("A", "a", meta(date="2026-12-10", ts=950_000))])[0]
    assert len(ffa.filter_new([e2], state)) == 1               # 隔天又大量贖回 → 再發


def test_render():
    evs = ffa.detect([("A", "甲基金", meta(premium=-2.5)), ("B", "乙基金", meta(ts=950_000))])
    msg = ffa.render([(e, False) for e in evs])
    assert "折價過大" in msg and "A 甲基金" in msg and "-2.50%" in msg
    assert "單日大量贖回" in msg and "B 乙基金" in msg and "-5.0%" in msg
    assert ffa.render([]) is None
