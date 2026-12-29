# -*- coding: utf-8 -*-
"""stock_pages.py（個股頁資料）、buyback.etf_changes（ETF 增減含整檔賣光），以及日報文字裡的代號辨識（不連網）。

用法（專案根目錄）：python -m pytest tests/test_stock_pages.py
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import buyback as bb   # noqa: E402
import stock_pages as sp   # noqa: E402


def read(name):
    return open(os.path.join(ROOT, name), encoding="utf-8-sig").read()


@pytest.fixture(scope="module")
def pages():
    out, shared = {}, None
    for i in range(100):
        d = json.loads(read(f"stock/{i:02d}.json"))
        assert all(c[-2:] == f"{i:02d}" for c in d["stocks"]), i          # 網頁用末兩碼找檔案
        out.update(d["stocks"])
        shared = {k: v for k, v in d.items() if k != "stocks"} if shared is None else shared
        assert {k: v for k, v in d.items() if k != "stocks"} == shared     # 100 包要是同一天
    return out, shared


def test_lots_keeps_unknown_apart_from_zero():
    assert (sp.lots(None), sp.lots(float("nan")), sp.lots(0), sp.lots(-1499), sp.lots(2600)) == (None, None, 0, -1, 3)


def test_etf_changes_include_full_exits(tmp_path, monkeypatch):
    """快照只列還持有的。整檔賣光那天要算成減碼；2026-12-25 以前漏了 1,593 筆。"""
    monkeypatch.setattr(bb, "ROOT", str(tmp_path))
    monkeypatch.setattr(bb.ss, "SPLITS", {"6669": [("2026-12-03", 2.0)]})
    os.makedirs(tmp_path / "snapshots")
    h = lambda **m: [{"code": c[1:], "shares": s, "diffShares": d} for c, (s, d) in m.items()]   # noqa: E731
    snaps = {"2026-12-01": {"A": h(_1301=(5000, 5000), _2330=(1000, 0), _6669=(300, 0))},
             "2026-12-02": {"A": h(_2330=(1500, 500), _6669=(300, 0)), "B": h(_1301=(700, 700))},      # A 賣光 1301
             "2026-12-03": {"A": [], "B": h(_1301=(700, 0))},                                         # 抓到空的：不能當成全部賣光
             "2026-12-04": {"A": h(_2330=(1500, 0), _1301=(200, 200)), "B": h(_1301=(600, -100))}}
    for d, m in snaps.items():
        (tmp_path / "snapshots" / f"{d}.json").write_text(json.dumps({e: {"holdings": x} for e, x in m.items()}), encoding="utf-8")
    got = {(e, d): diff for e, d, _, diff in bb.etf_changes()}
    assert got[("A", "2026-12-01")] is None and got[("B", "2026-12-02")] is None          # 第一份是建倉基準
    assert got[("A", "2026-12-02")] == {"2330": 500, "1301": -5000}
    assert ("A", "2026-12-03") not in got
    assert got[("A", "2026-12-04")] == {"1301": 200, "6669": -600}                        # 12/3 一拆二，賣掉的是 600 股
    assert got[("B", "2026-12-04")] == {"1301": -100}


def test_pages_are_consistent(pages):
    stocks, shared = pages
    n, weeks = len(shared["days"]), len(shared["weeks"])
    assert len(stocks) > 1500 and n == sp.DAYS and shared["days"] == sorted(shared["days"])
    assert json.loads(read("stock/index.json")) == {c: stocks[c]["n"] for c in sorted(stocks)}
    for c, s in stocks.items():
        assert all(len(s[k]) == n for k in "pftde"), c
        assert len(s.get("w", [])) in (0, weeks), c
        # 各檔 ETF 的 20 日增減加起來，要等於走勢圖那一列（四捨五入到張，每檔最多差半張）
        etf = s.get("etf", [])
        assert abs(sum(e[3] for e in etf) - sum(v or 0 for v in s["e"][-20:])) <= len(etf) / 2 + 11, c


def test_pages_agree_with_the_screener(pages):
    stocks, shared = pages
    d = json.loads(read("screener.json"))
    if d["date"] != shared["date"]:
        pytest.skip("兩個檔案不是同一天產生的")
    assert [c for c, _ in shared["conds"]] == [c["id"] for c in d["conds"]]
    assert ["etf", "主動 ETF 持有 ≥ 1 檔"] in shared["conds"]
    for r in (dict(zip(d["cols"], r)) for r in d["rows"]):
        s = stocks[r["code"]]
        assert s["mask"] == sp.screener.default_mask(r["q"]), r["code"]
        assert sum(e[1] > 0 or e[2] > 0 for e in s.get("etf", [])) == r["etfs"], r["code"]


def test_page_reads_only_fields_that_exist(pages):
    js = read(os.path.join("js", "modals", "stock-modal.js"))
    part = js[js.index("const renderStockTop"):js.index("export const openStock")]
    used = set(re.findall(r"\bs\.(\w+)", part))
    assert used <= {k for s in pages[0].values() for k in s}, used


@pytest.mark.skipif(not shutil.which("node"), reason="沒有 node")
def test_codes_in_digest_text_become_links():
    js = read(os.path.join("js", "core", "fmt.js"))
    code = (
        "const hasWatch = () => false;\n"
        + re.search(r"export (const stockBtn = .*?;\n)", js, re.S).group(1)
        + re.search(r"export (const linkStocks = .*?\(\?:\\s\|\$\)\)/gmu.*?;\n)", js, re.S).group(1)
    )
    lines = {
        "1. 鴻海精密工業 2317（00406A 加碼）淨 +9.0億，1/1 家提高權重": ["2317"],
        "🟥多 緯穎 6669　+9.0億 █": ["6669"],
        "  • 2301 光寶科　+2.37億（+1,100張，0.05% → 0.15%）": ["2301"],
        "5. 愛普* 6531（00981A 加碼）": ["6531"],
        "2. SHIFT INC 3697 JP（00988A 加碼）淨 +1.3億": [],               # 海外代號
        "📅 資料日期：2026/12/24（四）　比較基準：12/23": [],
        "合計 1234 張、市值 5678 億": [],
    }
    run = "const esc = s => s;\n" + code + "const t = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n" \
          "console.log(JSON.stringify(t.map(x => [...linkStocks(x).matchAll(/data-stock=\"(\\d+)\"/g)].map(m => m[1]))));"
    out = subprocess.run(["node", "-e", run], input=json.dumps(list(lines)), capture_output=True, text=True, encoding="utf-8", check=True).stdout
    assert json.loads(out) == list(lines.values())


def test_every_tab_uses_the_same_link():
    """新的清單要用 stockBtn 顯示代號，點了才會開個股頁。"""
    js = "\n".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(ROOT, "js", "**", "*.js"), recursive=True))
    assert js and not re.findall(r'class="(?:stock-id|inst-code)">\$\{(?:instEsc\()?(?:r|row|holding)\.code', js)


def test_schedulers_run_and_commit_it():
    daily, late = read("run_update.ps1"), read("run_institutional.ps1")
    assert '"screener.py"' in daily and "--with-stock-pages" in daily
    assert daily.index('"bigholder_export.py"') < daily.index('"screener.py"')
    assert daily.index('"chip_export.py"') < daily.index('"screener.py"')
    assert late.index("screener.py --with-stock-pages") < late.index("screener_alert.py 2>&1")
    assert "git add stock/" in daily and '"stock/"' in late
    assert len(glob.glob(os.path.join(ROOT, "stock", "*.json"))) == 101
