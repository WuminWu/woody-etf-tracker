# -*- coding: utf-8 -*-
"""disposal.py：兩個市場的解析、離出關幾天、抓不到時保留上一份（不連網）。

用法（專案根目錄）：python -m pytest tests/test_disposal.py
"""
import json
import os
import sys
import time
from datetime import date

import numpy as np
import pytest
import requests

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import disposal as dp   # noqa: E402

TWSE = ["編號", "公布日期", "證券代號", "證券名稱", "累計", "處置條件", "處置起迄時間", "處置措施", "處置內容", "備註"]
TPEX = ["編號", "公布日期", "證券代號", "證券名稱", "累計", "處置起訖時間", "處置原因", "處置措施", "處置內容", "收盤價", "本益比", " "]


def test_parse_both_markets():
    rows = [["1", "115/12/23", "2383", "台光電", "1", "連續三次", "115/12/24～115/12/31", "第一次處置", "…", ""],
            ["2", "115/12/23", "036269", "長榮凱基45購04", "1", "連續三次", "115/12/24～115/12/31", "第一次處置", "…", ""]]
    assert dp.parse(TWSE, rows) == [["2383", "2026-12-23", "2026-12-24", "2026-12-31"]]              # 權證不要
    rows = [["1", "115/12/24", "", "      ", "", "", "", "", "本日無處置資料", "", "", ""],
            ["2", "115/12/23", "3259", "鑫創(../x.html?code=3259)", "2", "115/12/24~115/12/31", "連續3個營業日", "再次處置", "…", "11.05", "N/A", ""]]
    assert dp.parse(TPEX, rows) == [["3259", "2026-12-23", "2026-12-24", "2026-12-31"]]
    assert dp.parse([], []) == []


def test_days_left_counts_down_to_the_last_day():
    days = ["2026-12-22", "2026-12-23", "2026-12-24"]                      # 12/25 休市，之後 12/28～12/31
    rows = [["3259", "2026-12-23", "2026-12-24", "2026-12-31"], ["2383", "2026-12-11", "2026-12-14", "2026-12-23"]]
    t = dp.left(days, ["2383", "3259", "1101"], rows)
    assert np.isnan(t.loc["2026-12-22", "3259"])                           # 還沒公布，不能先知道
    assert t["3259"].tolist()[1:] == [5, 4]                                # 公布當晚：還有 24、28、29、30、31 五天；過了 24 日剩四天
    assert t.loc["2026-12-22", "2383"] == 1 and t["2383"].iloc[1:].isna().all()       # 最後一天收盤後就不算了
    assert t["1101"].isna().all()
    assert dp.ending("2026-12-23", rows) == {"3259": "2026-12-31"}         # 2383 當天收盤就結束了
    assert dp.ending("2026-12-22", rows) == {"2383": "2026-12-23"}


def test_later_announcement_overrides():
    """處置中又被加重處置：以後公布的迄日為準，而且公布以前仍照舊的算。"""
    days = ["2026-12-21", "2026-12-22", "2026-12-23"]
    rows = [["3259", "2026-12-22", "2026-12-23", "2026-12-30"], ["3259", "2026-12-18", "2026-12-21", "2026-12-24"]]
    assert dp.left(days, ["3259"], rows)["3259"].tolist() == [3, 5, 4]
    assert dp.ending("2026-12-21", rows) == {"3259": "2026-12-24"} and dp.ending("2026-12-22", rows) == {"3259": "2026-12-30"}


def test_refresh_keeps_last_copy_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "price_cache" / "disposal.json"
    monkeypatch.setattr(dp, "CACHE", str(path))
    monkeypatch.setattr(dp.time, "sleep", lambda s: None)
    old, new = ["1111", "2026-10-01", "2026-10-02", "2026-10-08"], ["3259", "2026-12-23", "2026-12-24", "2026-12-31"]
    asked = []
    monkeypatch.setattr(dp, "_fetch", lambda a, b: asked.append((a, b)) or [new] * 2)
    path.parent.mkdir()
    path.write_text(json.dumps({"checked": "2026-12-22", "rows": [old, ["9999", "2026-12-01", "2026-12-02", "2026-12-08"]]}))
    assert dp.refresh(date(2026, 12, 24)) == [old, new]                    # 舊的留著、重查範圍內官網已拿掉的不留、重複的只留一筆
    assert asked == [(date(2026, 11, 12), date(2026, 12, 24))]
    assert dp.refresh(date(2026, 12, 24)) == [old, new] and len(asked) == 1          # 剛查過
    os.utime(path, (time.time() - 86400,) * 2)
    for error in (requests.ConnectionError("x"), ValueError("日期不符")):
        def broken(a, b, e=error):
            raise e
        monkeypatch.setattr(dp, "_fetch", broken)
        assert dp.refresh(date(2026, 12, 24)) == [old, new]


def test_first_run_covers_the_whole_history(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "CACHE", str(tmp_path / "d.json"))
    monkeypatch.setattr(dp.time, "sleep", lambda s: None)
    asked = []
    monkeypatch.setattr(dp, "_fetch", lambda a, b: asked.append((a.isoformat(), b.isoformat())) or [])
    dp.refresh(date(2026, 12, 24))
    assert asked[0][0] == dp.FIRST and asked[-1][1] == "2026-12-24"
    assert all(x[1] < y[0] for x, y in zip(asked, asked[1:]))              # 一季一季接著查，沒有重疊


@pytest.mark.parametrize("market", ["twse", "tpex"])
def test_wrong_range_is_rejected(monkeypatch, market):
    """櫃買日期超出範圍時會默默回別的日子，不能當成「沒有處置」。"""
    monkeypatch.setattr(dp, "_get", lambda url: {"stat": "OK", "data": []} if "twse" in url
                        else {"stat": "ok", "date": "20261224~20261224" if market == "tpex" else "20261201~20261224", "tables": [{}]})
    if market == "tpex":
        with pytest.raises(ValueError):
            dp._fetch(date(2026, 12, 1), date(2026, 12, 24))
    else:
        assert dp._fetch(date(2026, 12, 1), date(2026, 12, 24)) == []
