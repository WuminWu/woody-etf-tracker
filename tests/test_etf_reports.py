# -*- coding: utf-8 -*-
"""etf_reports.py：個別 ETF 日報／週報（全部用合成快照，不讀真實 snapshots）。

用法（專案根目錄）：python -m pytest tests/test_etf_reports.py
"""
import json
import os
import sys
from datetime import date

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import etf_reports as er   # noqa: E402
import weekly_digest as wd   # noqa: E402


def hold(code, shares, prev, price=100.0, w=5.0, yw=5.0):
    ds = shares - prev
    return {"code": code, "name": f"名{code}", "shares": shares, "prevShares": prev, "price": price,
            "todayWeight": w, "yestWeight": yw, "diffShares": ds, "diffAmount": ds * price, "rank": 1}


def block(day, holdings, cap=100.0, units=1_000_000):
    return {"meta": {"dataDate": day, "totalMarketCap": cap, "totalShares": units}, "holdings": holdings}


@pytest.fixture
def snaps(monkeypatch):
    """12/17、12/18 兩天：A 把 3189 賣光、買進 2454、加碼 2330；B 當天仍持有 3189（收 411）。"""
    monkeypatch.setattr(er, "_PX", {})
    data = {
        "2026-12-17": {
            "A": block("2026-12-17", [hold("2330", 1_000_000, 1_000_000, 2000), hold("3189", 4_000_000, 4_000_000, 446.5)]),
            "B": block("2026-12-17", [hold("3189", 1_000_000, 1_000_000, 446.5)]),
        },
        "2026-12-18": {
            "A": block("2026-12-18", [hold("2330", 1_100_000, 1_000_000, 2000), hold("2454", 500_000, 0, 1500),
                                      hold("TX", 5, 5, 0)]),
            "B": block("2026-12-18", [hold("3189", 1_000_000, 1_000_000, 411)]),
        },
    }
    for ds, s in data.items():
        monkeypatch.setitem(wd._SNAP_CACHE, ds, s)
    return list(data)


def test_daily_diff_counts_removed_and_reprices(snaps):
    out = er.daily_texts("A", "測試A", snaps)
    t = out["2026-12-18"]
    assert "🔴 加碼 1　🟢 減碼 0　🟣 新增 1　🟠 出清 1" in t
    assert "比較基準：12/17" in t
    # 出清的 3189 用同一天 B 持有時的收盤 411 算：4000 張 × 411 = 16.44 億（不是前一天 446.5 的 17.86 億）
    assert "3189 名3189　-16.44億（-4,000張）" in t
    assert "TX" not in t.split("前十大")[0]            # 期貨不列進加減碼


def test_first_snapshot_is_first_day(snaps):
    out = er.daily_texts("A", "測試A", snaps)
    # 12/17 沒有前一份，且自帶的前日股數都等於股數；不當成買超，也沒有加減碼區塊
    t17 = out["2026-12-17"]
    assert "加碼" not in t17.split("🏆")[0] or "沒有持股異動" in t17
    assert "比較基準" not in t17


def test_brand_new_etf_day1_is_first_disclosure(monkeypatch):
    monkeypatch.setattr(er, "_PX", {})
    monkeypatch.setitem(wd._SNAP_CACHE, "2026-12-14",
                        {"N": block("2026-12-14", [hold(str(2300 + i), 1000, 0) for i in range(6)])})
    t = er.daily_texts("N", "新ETF", ["2026-12-14"])["2026-12-14"]
    assert "首次揭露持股" in t and "買超" not in t


def test_gap_guard_does_not_report_removed_after_long_gap(monkeypatch):
    monkeypatch.setattr(er, "_PX", {})
    monkeypatch.setitem(wd._SNAP_CACHE, "2026-12-01",
                        {"C": block("2026-12-01", [hold("1101", 1000, 1000), hold("2330", 1000, 1000)])})
    monkeypatch.setitem(wd._SNAP_CACHE, "2026-12-18",
                        {"C": block("2026-12-18", [hold("2330", 1000, 1000)])})
    t = er.daily_texts("C", "C", ["2026-12-01", "2026-12-18"])["2026-12-18"]
    assert "出清" in t and "🟠 出清 0" in t            # 隔了十幾個交易日，不把 1101 當成今天賣掉
    assert "比較基準" not in t


def test_weekly_only_complete_weeks_and_keyed_by_last_snapshot(monkeypatch):
    monkeypatch.setattr(er, "_PX", {})
    days = ["2026-12-07", "2026-12-11", "2026-12-14", "2026-12-18", "2026-12-21"]
    for i, ds in enumerate(days):
        monkeypatch.setitem(wd._SNAP_CACHE, ds, {"A": block(ds, [hold("2330", 1000 * (i + 1), 1000 * i, 2000)])})
    buckets = wd.dates_by_week(days)
    # 12/22（二）：W52（只有 12/21）還沒結束；W51 已結束
    out = er.weekly_texts("A", "A", buckets, date(2026, 12, 22))
    assert list(out) == ["2026-12-18"]                 # W50 無上週基準、W52 未結束
    t = out["2026-12-18"]
    assert "本週：12/14～12/18" in t and "上週最後揭露日 12/11" in t
    # 12/19（六）：W51 剛結束就能出（週最後交易日的快照已在）
    upto_1218 = wd.dates_by_week(days[:4])             # 那時還沒有 12/21 的快照
    assert list(er.weekly_texts("A", "A", upto_1218, date(2026, 12, 19))) == ["2026-12-18"]


def test_write_all_is_idempotent_and_prunes(tmp_path, monkeypatch):
    monkeypatch.setattr(er, "OUT_DIR", str(tmp_path / "etf_reports"))
    monkeypatch.setattr(er, "INDEX_FILE", str(tmp_path / "etf_reports" / "index.json"))
    rep = {"A": {"code": "A", "name": "甲", "group": "tw", "daily": {"2026-12-18": "x"}, "weekly": {}}}
    assert er.write_all(rep) == 2                       # A.json + index.json
    assert er.write_all(rep) == 0                       # 內容沒變，不改寫
    idx = json.load(open(tmp_path / "etf_reports" / "index.json", encoding="utf-8"))
    assert idx["etfs"]["A"] == {"name": "甲", "group": "tw", "daily": 1, "weekly": 0, "last": "2026-12-18"}
    (tmp_path / "etf_reports" / "ZZZ.json").write_text("{}", encoding="utf-8")   # 下架 ETF 的舊檔
    assert er.write_all(rep) == 1
    assert not (tmp_path / "etf_reports" / "ZZZ.json").exists()
