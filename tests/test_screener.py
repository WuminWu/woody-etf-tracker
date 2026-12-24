# -*- coding: utf-8 -*-
"""screener.py：條件位元、歷史成績、不偷看未來，以及網頁算的成績要和 Python 一致（不連網）。

用法（專案根目錄）：python -m pytest tests/test_screener.py
"""
import json
import os
import random
import re
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import screener as sc   # noqa: E402

DAYS = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]


def read(name):
    return open(os.path.join(ROOT, name), encoding="utf-8-sig").read()


def fake_rows(weeks=30, stocks=40, seed=7):
    """每週一列，含缺報酬的股票，以及還沒到期的最後幾週。"""
    rnd = random.Random(seed)
    rows = []
    for w in range(weeks):
        mask = [rnd.getrandbits(5) for _ in range(stocks)]
        ret = [[None if rnd.random() < .05 else rnd.randint(-200, 220) for _ in range(stocks)] for _ in range(3)]
        rows.append([f"2026-{w // 4 + 1:02d}-{w % 4 * 7 + 1:02d}", [rnd.randint(-50, 60) for _ in range(3)], mask, ret])
    rows[-1][3][2] = rows[-2][3][2] = None
    rows[-1][1][2] = None
    return rows


def test_score_by_hand():
    rows = [["2026-01-02", [0, 10, 0], [1, 1, 0, 0], [None, [100, 20, 0, 0], None]],
            ["2026-01-09", [0, 0, 0], [1, 0, 0, 3], [None, [None, 50, 10, 60], None]],
            ["2026-01-16", [0, 0, 0], [0, 0, 0, 0], [None, [1, 1, 1, 1], None]]]      # 沒有股票符合：不列入
    k, n, own, ex, mk, t, a, b = sc.score(rows, 1)
    assert (k, n) == (2, 2)                                        # 第二週符合 2 檔，其中一檔沒有報酬
    assert own == pytest.approx((6 + 6) / 2)
    assert (a, b) == (pytest.approx(3.0), pytest.approx(2.0)) and ex == pytest.approx(2.5)
    assert mk == pytest.approx((5 + 6) / 2)
    assert sc.score(rows, 1, first="2026-01-05")[0] == 1            # 條件還沒有資料的日期要排除
    assert sc.score(rows, 4)[0] == 0


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_page_score_matches_python():
    js = read("app.js")
    fn = re.search(r"    const scScore = .*?\n    };\n", js, re.S).group(0)
    rows = fake_rows()
    cases = [(bits, first, h) for bits in (1, 3, 8, 21) for first in ("", "2026-03-01") for h in (0, 1, 2)]
    code = f"{fn}\nconst d = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n" \
           "console.log(JSON.stringify(d.cases.map(([b, f, h]) => { const s = scScore(d.rows, b, f, h, [5, 20, 60][h]);" \
           " return [s.k, s.n, s.own, s.ex, s.mk, s.t, s.a, s.b]; })));"
    out = subprocess.run(["node", "-e", code], input=json.dumps({"rows": rows, "cases": cases}), capture_output=True,
                         text=True, encoding="utf-8", check=True).stdout
    for case, got in zip(cases, json.loads(out)):
        want = sc.score(rows, *case)
        assert got == pytest.approx([float(v) for v in want], abs=1e-9), case


def test_mask_leaves_unknown_days_at_zero():
    f = pd.DataFrame([[True, False]], index=["2026-12-24"], columns=["1101", "2330"])
    conds = {"bb": f, "liquid": ~f}
    i = [c[0] for c in sc.CONDS].index("liquid")
    assert list(sc.mask(conds, "2026-12-24", ["1101", "2330", "9999"])) == [1, 1 << i, 0]
    assert list(sc.mask(conds, "2026-12-23", ["1101", "2330"])) == [0, 0]


def test_weekly_disclosure_counts_only_after_it_is_published():
    """集保週五（12/18）結算、週六公布：12/18 當天還看不到，12/21 才能用。"""
    assert sc.asof(DAYS, ["2026-12-11", "2026-12-18"]) == [0, 0, 1, 1, 1, 1]


def test_rebase_handles_integer_frames():
    x = sc.Data.__new__(sc.Data)
    x.adj = {"6669": [("2026-12-22", 2.5)]}
    out = x.rebase(pd.DataFrame({"6669": [3, 3, 7], "2330": [1, 1, 1]}, index=["2026-12-18", "2026-12-21", "2026-12-22"]))
    assert out["6669"].tolist() == [7.5, 7.5, 7] and out["2330"].tolist() == [1, 1, 1]


def test_clean_drops_prelisting_and_fake_jumps():
    days = [str(d.date()) for d in pd.bdate_range("2026-11-02", periods=30)]
    c = pd.DataFrame({
        "1111": [100.0] * 20 + [5.0] * 10,                          # 1 拆 20 沒還原
        "2222": [10.0] * 5 + [30.0] * 25,                           # 第 6 天才掛牌，之前是興櫃
        "3333": [100.0] * 20 + [109.0] * 10,                        # 真的漲 9%
        "4444": [None] * 10 + [50.0, 80.0] + [90.0] * 18}, index=days)     # 新股前幾天沒有漲跌幅限制
    out, traded = sc.clean(c, {"1111": "2000-01-01", "2222": days[5], "3333": "2000-01-01", "4444": days[10]}, [])
    assert out["1111"].tolist() == [5.0] * 30 and traded["1111"].iloc[0] == 100          # 成交值用原本的股價
    assert out["2222"].isna().sum() == 5 and out["2222"].iloc[5] == 30
    assert out["3333"].tolist() == c["3333"].tolist() and out["4444"].iloc[10:].tolist() == c["4444"].iloc[10:].tolist()
    moved = sc.clean(c, {"2222": days[5]}, [(days[0], {"2222": ()})])[0]
    assert moved["2222"].notna().all()                              # 上櫃轉上市：轉上市之前就買得到，不能刪


def test_entry_is_the_next_trading_day():
    """週五選股、下週一收盤買進：週一當天的漲幅不能算進報酬。"""
    days = [str(d.date()) for d in pd.bdate_range("2026-11-02", periods=12)]
    px = pd.DataFrame({"2330": [100.0] * 5 + [150.0] + [165.0] * 6}, index=days)        # 週一跳漲 50%，之後 +10%
    x = sc.Data.__new__(sc.Data)
    x.close, x.twii, x.days, x.codes = px, px["2330"], days, ["2330"]
    x.liquid = pd.DataFrame(True, index=days, columns=["2330"])
    rows = sc.build_history(x, {})
    assert [r[0] for r in rows] == ["2026-11-06"]
    assert rows[0][3][0] == [100] and rows[0][3][1] is None and rows[0][1] == [100, None, None]


def test_committed_files_agree_with_the_code():
    d, h = json.loads(read("screener.json")), json.loads(read("screener_history.json"))
    ids = [c[0] for c in sc.CONDS]
    assert [c["id"] for c in d["conds"]] == h["conds"] == ids and len(ids) <= 30         # 前端用 32 位元運算
    assert d["cols"] == sc.ROW_COLS and len(d["rows"]) > 500
    assert h["horizons"] == list(sc.HORIZONS) and len(h["rows"]) > 40
    for day, index, mask, ret in h["rows"]:
        assert len(index) == len(ret) == len(sc.HORIZONS)
        assert all(r is None or len(r) == len(mask) for r in ret), day
    bits = {c: i for i, c in enumerate(ids)}
    for r in d["rows"]:                                                                  # 註銷、大額都要先「正在實施」
        r = dict(zip(d["cols"], r))
        on = r["mask"] >> bits["bb"] & 1
        assert bool(r["bb"]) == bool(on), r["code"]
        assert on or not (r["mask"] >> bits["bbCancel"] & 1 or r["mask"] >> bits["bbBig"] & 1)


def test_page_reads_only_columns_that_exist():
    js = read("app.js")
    part = js[js.index("const scRowEl"):js.index("const scRenderEach")]
    used = set(re.findall(r"\br\.(\w+)", part))
    assert used <= set(sc.ROW_COLS) | {"el", "bbLeft"}, used


def test_schedulers_run_and_commit_it():
    daily, late = read("run_update.ps1"), read("run_institutional.ps1")
    assert daily.index('"buyback.py"') < daily.index('"screener.py"')
    assert late.index("trust_holding_rank.py --daily") < late.index("screener.py 2>&1")   # 股價快取由投信持股排行更新
    for s in (daily, late):
        assert re.search(r"screener\.json.*screener_history\.json", s)
    assert np.all([f in read("build_site.py") for f in ("screener.json", "screener_history.json")])


def test_holiday_quotes_are_dropped(monkeypatch, tmp_path):
    """Yahoo 在 2026-10-23（颱風假休市）給了一列報價；留著會讓 20／60 日多算一天。"""
    days = pd.to_datetime(["2026-10-21", "2026-10-22", "2026-10-23", "2026-10-27"])
    codes = [str(c) for c in range(1101, 1702)]
    close = pd.DataFrame(50.0, index=days, columns=codes + ["^TWII"])
    pd.to_pickle(pd.concat({"Close": close, "Volume": close}, axis=1), tmp_path / "px_2026-10-27.pkl")
    monkeypatch.setattr(sc.th, "CACHE", str(tmp_path))
    monkeypatch.setattr(sc, "listed_since", dict)
    c, amount, twii = sc.load_prices([])
    assert list(c.index) == list(amount.index) == list(twii.index) == ["2026-10-21", "2026-10-22", "2026-10-27"]
