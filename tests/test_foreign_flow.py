# -*- coding: utf-8 -*-
"""foreign_flow.py：β、下跌歸因判讀、全市場比較、官方日期驗證（合成資料，不連網）。"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import foreign_flow as ff


def test_records_and_beta():
    rows, idx, c, m = {}, {}, 100.0, 1000.0
    for i in range(30):
        d = f"2026-01-{i + 1:02d}"
        step = 0.01 if i % 3 else -0.02
        if i:
            c, m = c * (1 + 2 * step), m * (1 + step)
        rows[d] = {"close": c, "foreign": -1000, "trust": 2000, "dealer": 0}
        idx[d] = m
    recs = ff.records(rows, idx)
    assert recs[0]["ret"] is None and recs[1]["f"] == -1 and recs[1]["t"] == 2
    b, n = ff.beta(recs)
    assert n == 29 and round(b, 6) == 2
    assert ff.beta(recs[:5]) == (1.0, 4)          # 樣本太少不硬算


def seg(stock, expected, f, t, de=0):
    return dict(stock=stock, market=expected, expected=expected, excess=stock - expected, f=f, t=t, de=de)


def test_verdict():
    assert ff.verdict(seg(0.05, 0.01, -100, 0)) == "上漲／持平"
    assert ff.verdict(seg(-0.20, -0.18, -1000, -100)).startswith("大盤為主")
    assert ff.verdict(seg(-0.20, -0.02, -1000, -100)).endswith("外資主賣")
    assert ff.verdict(seg(-0.20, -0.02, 4000, -6000, -1800)).endswith("投信主賣")
    assert ff.verdict(seg(-0.20, -0.10, -900, -600)).endswith("外資、投信同賣")
    assert ff.verdict(seg(-0.20, -0.10, 100, 5)).endswith("三大法人都沒賣超")
    assert ff.verdict(seg(-0.20, -0.10, 5000, -100)).endswith("投信主賣（但三大法人合計買超）")


def test_market_compare():
    fields = ["code", "name", "mkt", "close", "foreign", "trust", "dealer"]
    doc = {
        "stocks": {"fields": fields, "rows": [["1", "甲", 0, 10, -500, 0, 0], ["2", "乙", 0, 100, -100, 0, 0],
                                              ["3", "丙", 1, 100, -999, 0, 0], ["4", "丁", 0, 0, -999, 0, 0]]},
        "summary": {"twse": {"foreign": {"net": -20000}}},
    }
    c = ff.market_compare([("2026-01-02", doc), ("2026-01-05", doc)], 0, "1", "2026-01-05", "2026-01-05")
    assert (c["mine"], c["total"], c["rank"], c["n"]) == (-5000, -20000, 2, 2)
    assert c["top"][0][:2] == ("2", "乙")


def test_wrong_date_is_not_used(monkeypatch):
    """官方回傳的日期對不上 → 視為沒資料，不拿別天頂替。"""
    monkeypatch.setattr(ff, "_get_json", lambda url: {"stat": "OK", "date": "20260102",
                                                      "data": [["1111", "x"] + ["1"] * 13]})
    assert ff.fetch_sbl(0, date(2026, 1, 5)) == {}
    assert ff.fetch_sbl(0, date(2026, 1, 2)) == {"1111": 1}
    assert ff.parse_index([["115/12/23", "1", "2", "3", "37,271.13", "-1"]]) == {"2026-12-23": 37271.13}
