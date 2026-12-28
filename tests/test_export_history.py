# -*- coding: utf-8 -*-
"""export_history.reconcile_with_local：用本機持股檔校正加減碼紀錄（不連網）。

用法（專案根目錄）：python -m pytest tests/test_export_history.py -q
"""
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
import export_history as eh   # noqa: E402


def row(d, etf, code, shares, price, diff=0, w=1.0):
    # A 日期 B ETF C 代號 D 名稱 E 股數 F 今日% G 昨日% H 股價 I 加減碼股數 J 金額
    return [d, etf, code, code, str(shares), str(w), str(w), str(price), str(diff), str(diff * price)]


def local(tmp, etf, d, holdings):
    with open(os.path.join(tmp, f"{etf}_holdings_{d}.json"), "w", encoding="utf-8") as f:
        json.dump([{"code": c, "name": c, "shares": s, "weight": 1.0} for c, s in holdings.items()], f)


def run(tmp_path, rows, closes=None):
    """照 main() 的做法先收試算表裡有加減碼的列，再校正；回傳 [(etf, code, 日期, 股數, 金額)]。"""
    eh._load_local.__defaults__[0].clear()      # 模組層快取：每個測試各自的暫存目錄
    closes = closes or {}
    history = {}
    for r in rows:
        if int(r[8]):
            history.setdefault(r[1], {}).setdefault(r[2], []).append([r[0], int(r[8]), float(r[9])])
    eh.reconcile_with_local(history, rows, holdings_dir=str(tmp_path),
                            close_on=lambda d, c: closes.get((d, c)))
    return sorted((e, c, *rec) for e, v in history.items() for c, recs in v.items() for rec in recs)


def test_liquidation_uses_official_close(tmp_path):
    local(tmp_path, "X", "2026-12-14", {"2330": 1000, "1303": 5000})
    local(tmp_path, "X", "2026-12-15", {"2330": 1000})
    rows = [row("2026-12-14", "X", "2330", 1000, 1000), row("2026-12-14", "X", "1303", 5000, 40),
            row("2026-12-15", "X", "2330", 1000, 1010)]
    ev = run(tmp_path, rows, {("2026-12-15", "1303"): 41.0})
    assert ev == [("X", "1303", "2026-12-15", -5000, -205000.0)]


def test_tiny_position_still_held_is_not_liquidation(tmp_path):
    """權重四捨五入成 0.00% 的零星部位：試算表沒列，但本機持股檔還有 → 不是清倉，只記真的股數變動。"""
    local(tmp_path, "X", "2026-12-14", {"2330": 1000, "2880": 100000})
    local(tmp_path, "X", "2026-12-15", {"2330": 1000, "2880": 1000})     # 砍到剩 1 張
    local(tmp_path, "X", "2026-12-16", {"2330": 1000, "2880": 1000})     # 不動
    rows = [row("2026-12-14", "X", "2330", 1000, 1000), row("2026-12-14", "X", "2880", 100000, 30),
            row("2026-12-15", "X", "2330", 1000, 1000), row("2026-12-16", "X", "2330", 1000, 1000)]
    ev = run(tmp_path, rows, {("2026-12-15", "2880"): 30.0})
    assert ev == [("X", "2880", "2026-12-15", -99000, -2970000.0)]


def test_overseas_price_from_other_etf_same_day(tmp_path):
    local(tmp_path, "X", "2026-12-14", {"NVDA US": 100})
    local(tmp_path, "X", "2026-12-15", {})
    rows = [row("2026-12-14", "X", "NVDA US", 100, 5000),
            row("2026-12-15", "X", "AAPL US", 10, 8000),                 # X 當天還有別的列
            row("2026-12-15", "Y", "NVDA US", 300, 5200)]                # Y 同日同股價
    ev = run(tmp_path, rows)
    assert ev == [("X", "NVDA US", "2026-12-15", -100, -520000.0)]


def test_overseas_falls_back_to_earlier_price(tmp_path):
    local(tmp_path, "X", "2026-12-14", {"INTC US": 100, "AAPL US": 10})
    local(tmp_path, "X", "2026-12-15", {"AAPL US": 10})
    rows = [row("2026-12-14", "X", "INTC US", 100, 1200), row("2026-12-14", "X", "AAPL US", 10, 8000),
            row("2026-12-15", "X", "AAPL US", 10, 8000)]
    assert run(tmp_path, rows) == [("X", "INTC US", "2026-12-15", -100, -120000.0)]


def test_day_missing_from_sheet_is_added(tmp_path):
    """整天沒寫進試算表：照持股檔補上。"""
    local(tmp_path, "X", "2026-12-14", {"2330": 1000, "1303": 5000})
    local(tmp_path, "X", "2026-12-15", {"2330": 3000, "1303": 5000})
    rows = [row("2026-12-14", "X", "2330", 1000, 1000)]
    assert run(tmp_path, rows, {("2026-12-15", "2330"): 1010.0}) == [("X", "2330", "2026-12-15", 2000, 2020000.0)]


def test_duplicate_record_is_removed(tmp_path):
    """同一筆變動兩天各記一次（持股第二天沒動）。"""
    local(tmp_path, "X", "2026-12-11", {"6147": 7000})
    local(tmp_path, "X", "2026-12-14", {"6147": 5000})
    local(tmp_path, "X", "2026-12-15", {"6147": 5000})
    rows = [row("2026-12-14", "X", "6147", 5000, 100, diff=-2000), row("2026-12-15", "X", "6147", 5000, 101, diff=-2000)]
    assert run(tmp_path, rows) == [("X", "6147", "2026-12-14", -2000, -200000.0)]


def test_record_one_day_late_is_moved(tmp_path):
    local(tmp_path, "X", "2026-12-11", {"2330": 1000})
    local(tmp_path, "X", "2026-12-14", {"2330": 3000})
    local(tmp_path, "X", "2026-12-15", {"2330": 3000})
    rows = [row("2026-12-15", "X", "2330", 3000, 1010, diff=2000)]
    assert run(tmp_path, rows, {("2026-12-14", "2330"): 1000.0}) == [("X", "2330", "2026-12-14", 2000, 2000000.0)]


def test_futures_ignored(tmp_path):
    local(tmp_path, "X", "2026-12-14", {"2330": 1000, "TX": 20})
    local(tmp_path, "X", "2026-12-15", {"2330": 1000})
    rows = [row("2026-12-14", "X", "2330", 1000, 1000), row("2026-12-14", "X", "TX", 20, 0),
            row("2026-12-15", "X", "2330", 1000, 1000)]
    assert run(tmp_path, rows) == []
