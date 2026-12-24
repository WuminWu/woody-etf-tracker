# -*- coding: utf-8 -*-
"""scale_history.py（網頁「基金規模」走勢圖資料）的合併規則與集保頁解析；不連網。

用法（專案根目錄）：python -m pytest tests/test_scale_history.py
"""
import glob
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import scale_history as sh   # noqa: E402


def test_tdcc_uses_latest_close_and_is_marked_estimated():
    rows = sh.merge_prices({}, {"2026-02-11": 20.0, "2026-02-26": 21.0, "2026-02-27": None})
    # 2/13 封關後集保仍有資料、當天沒有收盤價 → 用 2/11 的
    sh.merge_tdcc(rows, {"2026-02-13": 3_000_000})
    assert rows["2026-02-13"] == [None, 3_000_000, 600.0, sh.ESTIMATED]
    assert "2026-02-27" not in rows


def test_tdcc_before_listing_is_ignored():
    rows = sh.merge_prices({}, {"2026-04-14": 10.0})
    assert sh.merge_tdcc(rows, {"2026-04-10": 500_000}) == {"2026-04-14": [10.0, None, None, None]}


def test_official_replaces_estimates_on_and_near_the_day():
    rows = sh.merge_prices({}, {"2026-04-10": 23.0, "2026-04-17": 25.0, "2026-04-24": 26.0})
    sh.merge_tdcc(rows, {"2026-04-10": 100, "2026-04-17": 200, "2026-04-24": 300})
    sh.merge_official(rows, {"2026-04-20": (210, 0.05, False), "2026-04-24": (310, 0.08, False)})
    assert rows["2026-04-10"][3] == sh.ESTIMATED          # 附近沒有投信數字 → 保留
    assert rows["2026-04-17"] == [25.0, None, None, None]  # 3 天內有投信數字 → 只留股價
    assert rows["2026-04-24"] == [26.0, 310, 0.08, sh.OFFICIAL]
    # 再跑一次集保也不能蓋掉投信數字
    sh.merge_tdcc(rows, {"2026-04-24": 300})
    assert rows["2026-04-24"][1] == 310


def test_drop_bad():
    days = [f"2026-06-{d:02d}" for d in (8, 9, 10, 11, 12, 15, 16, 17, 18, 22, 23, 24, 25, 26)]
    rows = sh.merge_prices({}, {d: 18.0 for d in days})
    ok = lambda units: (units, round(units * 1.8e-4, 2), False)
    off = {d: ok(180_000) for d in days}
    off["2026-06-11"] = (500, 32.4, False)      # 單位數抓成申購基數，規模是對的
    off["2026-06-16"] = ok(500)                 # 規模也跟著錯
    off["2026-06-18"] = ok(110_000)             # 單日少 39% 又回來
    off["2026-06-21"] = ok(180_000)             # 週日
    off["2026-06-26"] = ok(320_000)             # 最新一天大量申購：不能誤刪
    assert set(off) - set(sh.drop_bad(off, rows)) == {"2026-06-11", "2026-06-16", "2026-06-18", "2026-06-21"}


def test_drop_bad_keeps_real_step_up():
    days = [f"2026-11-{d:02d}" for d in (17, 18, 19, 20, 23, 24, 25, 26, 27)]
    rows = sh.merge_prices({}, {d: 12.0 for d in days})
    off = {d: (4_340_000 if d < "2026-11-24" else 5_890_000, 0, False) for d in days}
    off = {d: (u, u * 1.2e-4, e) for d, (u, _, e) in off.items()}
    assert sh.drop_bad(off, rows) == off


def test_official_without_scale_is_skipped_and_estimated_flag_kept():
    rows = sh.merge_official({}, {"2026-04-22": (0, 0, False), "2026-04-28": (100, 1.5, True)})
    assert rows == {"2026-04-28": [None, 100, 1.5, sh.ESTIMATED]}


def test_tdcc_needed_only_asks_where_official_is_missing():
    assert sh.tdcc_needed(["20260424", "20260417", "20260410"], {"2026-04-21": 1}) == ["2026-04-17", "2026-04-10"]


def test_parse_tdcc():
    row = "<tr><td>16</td><td>合　計</td><td>1,034,696</td><td>12,094,209,000</td><td>100.00</td></tr>"
    assert sh.parse_tdcc(row) == 12_094_209
    assert sh.parse_tdcc("<td>查無此資料</td>") is None
    assert sh.parse_tdcc("<h1>系統維護中</h1>") is False


def test_dump_roundtrip_and_unchanged_file_not_rewritten(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "OUT_DIR", str(tmp_path))
    rows = {"2026-12-23": [18.65, 12091209, 2270.41, 0], "2026-12-22": [20.05, None, None, None]}
    assert sh.save("00981A", rows) is True
    assert sh.load_rows("00981A") == rows
    assert sh.save("00981A", sh.load_rows("00981A")) is False
    assert sh.load_rows("00000A") == {}


def test_committed_files_are_valid():
    files = glob.glob(os.path.join(ROOT, "scale_history", "*.json"))
    assert files
    for path in files:
        data = json.load(open(path, encoding="utf-8"), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
        days = [r[0] for r in data["rows"]]
        assert days == sorted(set(days)), path
        for d, price, units, cap, src in data["rows"]:
            assert price is None or price > 0, (path, d)
            assert (units is None) == (cap is None) == (src is None), (path, d)
