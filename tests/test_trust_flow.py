# -*- coding: utf-8 -*-
"""trust_flow.py：平均成本／停損判讀，以及被動 ETF 實物申購的排除（合成資料，不連網）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import trust_flow as tf


def snap(shares, price=0, prev=0):
    hs = [{"code": "1111", "shares": 1}, {"code": "2222", "shares": 1}]
    if shares:
        hs.append({"code": "9999", "shares": shares, "price": price, "prevShares": prev})
    return {"00AAA": {"meta": {"totalShares": 100}, "holdings": hs}}


def test_average_cost_and_stop_loss():
    snaps = [("2026-01-02", snap(1000, 100)), ("2026-01-05", snap(2000, 200, 1000)), ("2026-01-06", snap(0))]
    daily, state = tf.active_history("9999", snaps, {"2026-01-06": 75})
    assert daily["2026-01-06"]["00AAA"] == -2000
    s = tf.summarize(state["00AAA"], "2026-01-06", "2026-01-06")
    assert (s["start"], s["end"], s["sold"]) == (2000, 0, 2000)
    assert (s["sell_px"], s["sell_cost"]) == (75, 150)
    assert s["tags"] == ["清倉", "停損?"]


def test_passive_skips_in_kind_scaling():
    def doc(mult, units):
        hs = [{"code": str(i), "shares": round(1_000_000 * mult)} for i in range(10)]
        return {"etfs": {"0050": {"units": units, "holdings": hs}}}

    files = {"2026-01-02": doc(1, 1000), "2026-01-05": doc(1.01, 1010)}
    prev = {"2026-01-05": "2026-01-02"}
    daily, covered, _, skipped = tf.passive_history("3", files, prev, ("0050",))
    assert daily == {} and skipped == [("2026-01-05", "0050", 10000)]
    assert covered["2026-01-05"] == {"0050"}
    daily, *_ = tf.passive_history("3", files, prev, ())
    assert daily["2026-01-05"]["0050"] == 10000

    # 同一天清單等比例放大，但某一檔被剔除 → 那一檔仍要算成市場賣出
    files["2026-01-02"]["etfs"]["0050"]["holdings"].append({"code": "DEL", "shares": 500})
    daily, _, _, skipped = tf.passive_history("DEL", files, prev, ("0050",))
    assert daily["2026-01-05"]["0050"] == -500 and skipped == []
