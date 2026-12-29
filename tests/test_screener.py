# -*- coding: utf-8 -*-
"""screener.py：門檻級數、歷史成績、不偷看未來，以及網頁算的成績要和 Python 一致（不連網）。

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
    """每週一列，含缺報酬的股票，以及還沒到期的最後幾週。每個條件的級數隨機。"""
    rnd = random.Random(seed)
    rows = []
    for w in range(weeks):
        q = [sc.encode([rnd.randint(0, len(c.steps) or 1) for _ in range(stocks)]) for c in sc.CONDS]
        ret = [[None if rnd.random() < .05 else rnd.randint(-200, 220) for _ in range(stocks)] for _ in range(3)]
        rows.append([f"2026-{w // 4 + 1:02d}-{w % 4 * 7 + 1:02d}", [rnd.randint(-50, 60) for _ in range(3)], q, ret])
    rows[-1][3][2] = rows[-2][3][2] = None
    rows[-1][1][2] = None
    return rows


def cond(cid):
    return next((i, c) for i, c in enumerate(sc.CONDS) if c.id == cid)


def test_every_threshold_agrees_with_a_plain_comparison():
    """級數比大小，要和直接拿數值比門檻一樣，包括剛好等於門檻與沒有資料。"""
    for c in sc.CONDS:
        steps = c.steps or (1,)
        values = [0.0, *steps, *(v - 1e-6 for v in steps), *(v + 1e-6 for v in steps), 9999.0]
        q = sc.quantize(c, values + [float("nan")])
        assert list(sc.decode(sc.encode(q))) == list(q)
        assert '"' not in sc.encode(q) and "\\" not in sc.encode(q)          # 不能有 JSON 要跳脫的字元
        for j, t in enumerate(steps):
            want = [{"ge": v >= t, "le": v <= t, "lt": v < t}[c.dir] for v in values] + [False]
            assert [bool(sc.passes(c, k, j)) for k in q] == want, (c.id, t)


def test_conditions_are_well_formed():
    assert len({c.id for c in sc.CONDS}) == len(sc.CONDS)
    for c in sc.CONDS:
        assert c.dir in ("ge", "le", "lt") and list(c.steps) == sorted(set(c.steps)) and len(c.steps) <= 50
        assert (c.default in c.steps) if c.steps else c.default is None
    i, c = cond("tr5")
    assert sc.text(c, sc.level(c)) == "投信持股 ≥ 5%" and sc.text(c, sc.level(c, 12)) == "投信持股 ≥ 12%"


def test_score_by_hand():
    i, c = cond("etf")
    q = lambda *held: ["#" * len(held)] * i + [sc.encode(sc.quantize(c, held))] + ["#" * len(held)] * (len(sc.CONDS) - i - 1)   # noqa: E731
    rows = [["2026-01-02", [0, 10, 0], q(1, 3, 0, 0), [None, [100, 20, 0, 0], None]],
            ["2026-01-09", [0, 0, 0], q(1, 0, 0, 3), [None, [None, 50, 10, 60], None]],
            ["2026-01-16", [0, 0, 0], q(0, 0, 0, 0), [None, [1, 1, 1, 1], None]]]      # 沒有股票符合：不列入
    k, n, own, ex, mk, t, a, b = sc.score(rows, [(i, sc.level(c, 1))])
    assert (k, n) == (2, 2)                                        # 第二週符合 2 檔，其中一檔沒有報酬
    assert own == pytest.approx((6 + 6) / 2)
    assert (a, b) == (pytest.approx(3.0), pytest.approx(2.0)) and ex == pytest.approx(2.5)
    assert mk == pytest.approx((5 + 6) / 2)
    k, n, own, *_ = sc.score(rows, [(i, sc.level(c, 3))])           # 門檻調到 3 檔：每週剩一檔
    assert (k, n, own) == (2, 1, pytest.approx((2 + 6) / 2))
    assert sc.score(rows, [(i, 0)], first="2026-01-05")[0] == 1     # 條件還沒有資料的日期要排除
    assert sc.score(rows, [(i, sc.level(c, 10))])[0] == 0


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_page_score_matches_python():
    js = read(os.path.join("js", "tabs", "screen.js"))
    fn = re.search(r"const scScore = .*?\n};\n", js, re.S).group(0)
    rows = fake_rows()
    picks = [[("bb", 0)], [("tr5", 4), ("bb", 0)], [("high", 2)], [("notCrowded", 3), ("liquid", 1), ("calm", 5)]]        # 三種比法都要有
    cases = [([(cond(i)[0], j) for i, j in p], first, h) for p in picks for first in ("", "2026-03-01") for h in (0, 1, 2)]
    code = f"{fn}\nconst d = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n" \
           "console.log(JSON.stringify(d.cases.map(([p, f, h]) => { const s = scScore(d.rows, p.map(([i, j]) => [i, j, d.ge[i]]), f, h, [5, 20, 60][h]);" \
           " return [s.k, s.n, s.own, s.ex, s.mk, s.t, s.a, s.b]; })));"
    out = subprocess.run(["node", "-e", code], input=json.dumps({"rows": rows, "cases": cases, "ge": [c.dir == "ge" for c in sc.CONDS]}), capture_output=True,
                         text=True, encoding="utf-8", check=True).stdout
    for case, got in zip(cases, json.loads(out)):
        want = sc.score(rows, *case)
        assert got == pytest.approx([float(v) for v in want], abs=1e-9), case


def test_days_without_data_never_match():
    """那天沒有資料、或個股缺值，不管哪一級門檻都不能算符合。"""
    f = pd.DataFrame([[50.0, np.nan]], index=["2026-12-24"], columns=["1101", "2330"])
    q = [sc.decode(t) for t in sc.levels({c.id: f for c in sc.CONDS}, "2026-12-24", ["1101", "2330", "9999"])]
    none = [sc.decode(t) for t in sc.levels({c.id: f for c in sc.CONDS}, "2026-12-23", ["1101", "2330", "9999"])]
    for c, a, b in zip(sc.CONDS, q, none):
        for j in range(max(len(c.steps), 1)):
            assert not sc.passes(c, a[1:], j).any() and not sc.passes(c, b, j).any(), c.id


def test_streak_and_lag():
    f = pd.DataFrame({"2330": [1] * 22 + [-1, 5, 5]}, index=[f"d{i:02d}" for i in range(25)])
    assert sc.streak(f)["2330"].tolist() == [20, 21, 22, 0, 1, 2]        # 前 19 天還數不完，不列
    meta = {"from": "2026-08-20", "lag": 1, "steps": [10, 30]}
    assert sc.first_day(meta, 1) == "2026-09-19" and sc.first_day({"from": None}, 0) is None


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
    """週五選股、下週一收盤買進：週一當天的漲幅不能算進報酬；週一鎖漲停的買不到，不算。"""
    days = [str(d.date()) for d in pd.bdate_range("2026-11-02", periods=12)]
    px = pd.DataFrame({"2330": [100.0] * 5 + [105.0] + [115.5] * 6,                      # 週一漲 5%，之後 +10%
                       "2317": [100.0] * 5 + [110.0] + [150.0] * 6}, index=days)        # 週一漲停
    x = sc.Data.__new__(sc.Data)
    x.close, x.twii, x.days, x.codes = px, px["2330"], days, list(px)
    x.liquid = pd.DataFrame(True, index=days, columns=list(px))
    rows = sc.build_history(x, {})
    assert [r[0] for r in rows] == ["2026-11-06"]
    assert rows[0][3][0] == [100] and rows[0][3][1] is None and rows[0][1] == [100, None, None]


def test_committed_files_agree_with_the_code():
    d, h = json.loads(read("screener.json")), json.loads(read("screener_history.json"))
    assert d["ver"] == h["ver"] == sc.VER, "改了條件或門檻要重跑 python screener.py"
    assert [c["id"] for c in d["conds"]] == [c.id for c in sc.CONDS]
    assert d["cols"] == sc.ROW_COLS and len(d["rows"]) > 500
    assert h["horizons"] == list(sc.HORIZONS) and len(h["rows"]) > 40
    for day, index, q, ret in h["rows"]:
        assert len(index) == len(ret) == len(sc.HORIZONS) and len(q) == len(sc.CONDS)
        n = len(q[0])
        assert all(len(t) == n for t in q) and all(r is None or len(r) == n for r in ret), day
        assert all(sc.decode(t).max() <= max(len(c.steps), 1) for c, t in zip(sc.CONDS, q)), day
    at = {c.id: i for i, c in enumerate(sc.CONDS)}
    for r in (dict(zip(d["cols"], r)) for r in d["rows"]):                               # 級數和表上顯示的數字要一致
        q = sc.decode(r["q"])
        assert len(q) == len(sc.CONDS) and bool(q[at["bb"]]) == bool(r["bb"]), r["code"]
        assert q[at["bb"]] or not (q[at["bbCancel"]] or q[at["bbBig"]]), r["code"]
        etf = sc.CONDS[at["etf"]]
        assert all(bool(sc.passes(etf, q[at["etf"]], j)) == (r["etfs"] >= v) for j, v in enumerate(etf.steps)), r["code"]


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_page_reads_new_and_old_links():
    js = read(os.path.join("js", "tabs", "screen.js"))
    block = js[js.index("const scCond = id =>"):js.index("// 一句話判讀")] + js[js.index("const scParse = v =>"):js.index("export const scApplyRoute = v =>")]
    meta = json.loads(read("screener.json"))["conds"]
    links = {"bb.etf": "bb,etf", "bb.etf3": "bb,etf:3", "bb,etf:3": "bb,etf:3", "trUp:0.5": "trUp", "trUp:0.75,bb": "trUp:0.75,bb",
             "etf:1": "etf", "etf:99,bb": "bb", "xyz,<b>": "", "": ""}
    run = "let scSel = new Set(), scData = null; const scThr = {}; const scHist = null, dayMs = Date.parse;\n" + block + """
        const d = JSON.parse(require('fs').readFileSync(0, 'utf8')); scData = { conds: d.meta };
        console.log(JSON.stringify(d.links.map(v => { for (const c of d.meta) scThr[c.id] = c.def; scParse(v); return scToken(); })));"""
    out = subprocess.run(["node", "-e", run], input=json.dumps({"meta": meta, "links": list(links)}), capture_output=True, text=True, encoding="utf-8", check=True).stdout
    assert json.loads(out) == list(links.values())


def test_page_reads_only_columns_that_exist():
    js = read(os.path.join("js", "tabs", "screen.js"))
    part = js[js.index("const scRowEl"):js.index("const scRenderEach")]
    used = set(re.findall(r"\br\.(\w+)", part))
    assert used <= set(sc.ROW_COLS) | {"el", "bbLeft"}, used


def test_schedulers_run_and_commit_it():
    daily, late = read("run_update.ps1"), read("run_institutional.ps1")
    assert daily.index('"buyback.py"') < daily.index('"screener.py"')
    assert late.index("trust_holding_rank.py --daily") < late.index("screener.py --with-stock-pages")   # 股價快取由投信持股排行更新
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


def test_long_term_sets_use_real_thresholds():
    """網頁「長期驗證過的組合」：條件與門檻都要是選單裡有的，逐年數字要對得上年份。"""
    d = json.loads(read("screener_longtest.json"))
    assert len({s["id"] for s in d["sets"]}) == len(d["sets"])
    for s in d["sets"]:
        for part in s["sc"].split(","):
            cid, value = part.split(":")
            assert float(value) in cond(cid)[1].steps, part
        assert len(s["years"]) == len(d["years"]) and len(s["periods"]) == len(d["labels"]) and s["per"] in ("year", "trade")
        assert s["how"] and s["warn"]                                   # 每一組都要寫怎麼用、有什麼但書
    assert "screener_longtest.json" in read("build_site.py")
