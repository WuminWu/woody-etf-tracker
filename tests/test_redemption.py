# -*- coding: utf-8 -*-
"""redemption.py：「賣超是不是贖回造成的」（合成資料，不連網、不讀真實 snapshots）。

用法（專案根目錄）：python -m pytest tests/test_redemption.py
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import redemption as rd   # noqa: E402
import daily_digest as dd   # noqa: E402

DAYS = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]


def hold(code, shares, price=100.0):
    return {"code": code, "name": f"名{code}", "shares": shares, "price": price}


def snaps(units, holdings):
    """units、holdings 逐日對應 DAYS。"""
    return {d: {"A": {"meta": {"totalShares": u}, "holdings": h}}
            for d, u, h in zip(DAYS, units, holdings)}


def test_redeem_amount_only_counts_net_redemption():
    # 100 → 90 萬張、期末規模 90 億（淨值 10 元）＝ 贖回 10 億
    assert rd.redeem_amount(1_000_000, 900_000, 90) == 10e8
    assert rd.redeem_amount(900_000, 1_000_000, 100) == 0      # 申購
    assert rd.redeem_amount(None, 900_000, 90) == 0            # 缺資料


def test_share_and_verdict():
    assert rd.share(100, 0, 4) == 0.04 and rd.verdict(0.04) == "經理人主動"
    assert rd.verdict(rd.share(100, 0, 50)) == "部分可能是贖回"
    assert rd.share(100, 0, 500) == 1.0 and rd.verdict(1.0) == "可能是贖回"
    # 邊賣邊買：只有淨抽出的錢能付贖回款
    assert rd.share(100, 90, 500) == 0.1
    assert rd.share(100, 130, 500) == 0.0


def test_recent_sums_five_days_and_counts_removed_stock_and_buys():
    full = [hold("2330", 1000), hold("3189", 500)]
    days = snaps([1_000_000] * 5, [
        full,
        [hold("2330", 900), hold("3189", 500)],   # 賣 100×100
        [hold("2330", 900)],                      # 3189 出清（快照裡消失）500×100
        [hold("2330", 950)],                      # 買 50×100
        [hold("2330", 950)],
    ])
    sell, buy, redeem = rd.recent("A", "2026-12-21", 7000, 300, 990_000, 99, DAYS, days.__getitem__)
    assert sell == 100 * 100 + 500 * 100 + 7000
    assert buy == 50 * 100 + 300
    assert redeem == rd.redeem_amount(1_000_000, 990_000, 99)   # 基準是 5 份快照中最舊那份


def test_recent_needs_enough_history():
    days = snaps([1_000_000] * 5, [[hold("2330", 1000)]] * 5)
    assert rd.recent("A", "2026-12-21", 1, 0, 1_000_000, 100, DAYS[1:], days.__getitem__) is None
    assert rd.recent("A", "2027-02-01", 1, 0, 1_000_000, 100, DAYS, days.__getitem__) is None   # 基準太舊


def _live(shares, prev, units, prev_units):
    return {"A": {"meta": {"dataDate": "2026-12-21", "totalShares": units, "prevTotalShares": prev_units,
                           "totalMarketCap": 100},
                  "holdings": [{"code": "2330", "name": "台積電", "shares": shares, "prevShares": prev,
                                "price": 1000, "diffShares": shares - prev,
                                "diffAmount": (shares - prev) * 1000, "todayWeight": 5, "yestWeight": 6}]}}


def test_digest_shows_split_only_when_asked(monkeypatch):
    monkeypatch.setattr(rd, "recent", lambda *a, **k: None)
    monkeypatch.setattr(dd, "_recent_snapshot_dirs", lambda *a, **k: [])
    etf = _live(1_000_000, 2_000_000, 1_000_000, 1_000_000)   # 賣 10 億、單位沒變
    msg, _ = dd.render_digest("2026-12-21", etf, ["A"], None, check_redemption=True)
    assert "贖回最多解釋賣超的 0%（0.0億），至少 10.0億是經理人主動" in msg
    assert "- A 今日賣 10.0億（贖回 0%）→ 經理人主動" in msg
    assert "贖回" not in dd.render_digest("2026-12-21", etf, ["A"], None)[0]
