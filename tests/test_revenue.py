# -*- coding: utf-8 -*-
"""revenue.py：什麼時候換月、解析、特徵算法、快取不會被抓壞的檔案蓋掉（不連網）。

用法（專案根目錄）：python -m pytest tests/test_revenue.py
"""
import json
import os
import sys
import time
from datetime import date

import numpy as np
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import revenue as rv   # noqa: E402


def test_new_month_counts_only_after_the_deadline():
    """公布期限（次月 10 日，遇休市順延）的下一個交易日才換月，公司提早公布也不提早用。"""
    assert rv.shift("202601", -1) == "202512" and rv.shift("202511", 3) == "202602"
    assert rv.usable_from("202611") == "2026-12-11"             # 12/10 週四 → 12/11
    assert rv.usable_from("202609") == "2026-10-13"             # 10/10 週六 → 期限順延到 10/12
    for ym in ("202608", "202609", "202611"):
        day = rv.usable_from(ym)
        assert rv.month_for(day) == ym
    assert rv.month_for("2026-12-10") == "202610" and rv.month_for("2026-12-31") == "202611"
    assert rv.month_for("2026-01-05") == "202511"               # 跨年：12 月營收 1 月中才能用


def test_parse_reads_this_year_and_last_year():
    html = """<table><tr><th>公司代號</th></tr>
      <tr align=right><td align=center>2330</td><td align=left>台積電</td><td nowrap> 1,200 </td><td>1,100</td><td>1,000</td>
        <td>9.09</td><td>20.00</td><td>5,000</td><td>4,000</td><td>25.00</td><td>-</td></tr>
      <tr align=right><td align=center>1234</td><td align=left>新公司</td><td>50</td><td>0</td><td>&nbsp;</td>
        <td></td><td></td><td>50</td><td>0</td><td></td><td>-</td></tr>
      <tr><th>合計</th><td>1,250</td><td>1,100</td><td>1,000</td></tr></table>"""
    assert rv.parse(html) == {"2330": [1200, 1000], "1234": [50, None]}


def test_features_by_hand():
    last = np.full((13, 2), 100.0)
    rev = np.full((13, 2), 110.0)                               # 平常每月年增 10%
    rev[10:, 0] = 150                                           # 第一檔最近 3 個月年增 50%
    rev[3, 1] = 200                                             # 第二檔有一個月暴衝
    f = {k: v.tolist() for k, v in rv.features(rev, last, 12).items()}
    assert f["rev1"] == pytest.approx([50, 10]) and f["rev3"] == pytest.approx([50, 10])
    assert f["rev6"] == pytest.approx([30, 10])
    assert f["revAcc"][0] == pytest.approx(50 - 20)             # 近 12 月年增＝(9×10＋3×50)/12＝20
    past = [10] * 10 + [50] * 2                                 # 起伏只看前 12 個月，不含最新一個月
    assert f["revCalm"][0] == pytest.approx(np.std(past)) and f["revCalm"][1] == pytest.approx(np.std([10] * 11 + [100]))


def test_new_listing_without_history_never_matches():
    last, rev = np.full((13, 1), np.nan), np.full((13, 1), 100.0)
    last[8:] = 50                                               # 只有 4 個月有去年同期可比
    f = rv.features(rev, last, 12)
    assert f["rev3"][0] == pytest.approx(100) and np.isnan(f["revCalm"][0]) and np.isnan(f["revAcc"][0])


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(rv, "CACHE", str(tmp_path))
    monkeypatch.setattr(rv, "MIN_ROWS", 3)
    return tmp_path


def fill(folder, ym, k=1.1, codes=("1101", "2330", "9999")):
    (folder / f"{ym}.json").write_text(json.dumps({c: [round(1000 * k), 1000] for c in codes}))


def test_tables_skip_days_whose_reports_are_missing(cache):
    for k in range(14):
        fill(cache, rv.shift("202611", -k), 1.5 if k == 0 else 1.1)
    t = rv.tables(["2026-12-10", "2026-12-11", "2026-12-24"], ["2330", "8888"])
    assert t["rev1"]["2330"].round(6).tolist() == [10, 50, 50]  # 12/11 起才換成 11 月
    assert t["rev1"]["8888"].isna().all()
    d = json.loads((cache / "202611.json").read_text())
    (cache / "202611.json").write_text(json.dumps({**d, "1101": [0, 1000], "9999": [1000, 0]}))
    t = rv.tables(["2026-12-24"], ["1101", "9999"])["rev1"].iloc[0]
    assert t["1101"] == -100 and np.isnan(t["9999"])            # 當月營收 0 是衰退 100%，不是沒資料；去年是 0 才算不出來
    (cache / "202603.json").unlink()                            # 中間缺一個月：算不出 12 個月的數值，寧可整天不列
    assert rv.tables(["2026-12-24"], ["2330"]) == {}


def test_refresh_keeps_old_file_when_download_looks_broken(cache, monkeypatch):
    for k in range(rv.KEEP):
        fill(cache, rv.shift("202611", -k), codes=[str(1000 + i) for i in range(20)])
    path = cache / "202611.json"
    old = time.time() - 86400
    os.utime(path, (old, old))
    asked = []

    def fetch(answer):
        def f(ym, end):
            asked.append(ym)
            return answer
        return f

    before = path.read_text()
    for bad in (None, {}, {"1101": [1, 1]}):                    # 連不上、還沒公布、只抓到一部分
        monkeypatch.setattr(rv, "_fetch", fetch(bad))
        rv.refresh(date(2026, 12, 8))
        assert path.read_text() == before
    assert set(asked) == {"202611"}                             # 舊月份不重抓
    good = {str(1000 + i): [2, 1] for i in range(21)}
    monkeypatch.setattr(rv, "_fetch", fetch(good))
    rv.refresh(date(2026, 12, 8))
    assert json.loads(path.read_text()) == good
    asked.clear()
    rv.refresh(date(2026, 12, 8))                               # 剛抓過，幾小時內不再抓
    assert asked == []
    os.utime(path, (old, old))
    rv.refresh(date(2026, 12, 28))                              # 公布期過了就不再重抓
    assert asked == []
