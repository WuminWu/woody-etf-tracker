# -*- coding: utf-8 -*-
"""buyback.py 的解析、合併與「不偷看未來」（不連網）。

用法（專案根目錄）：python -m pytest tests/test_buyback.py
"""
import json
import os
import re
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import buyback as bb   # noqa: E402


def tr(*cells):
    return "<tr>" + "".join(f"<td align='right'>&nbsp;{c}</td>" for c in cells) + "</tr>"


DONE = tr(1, 6655, "科定", "115/09/03", 3, "670,456,301", "400,000", "79.80", "175.58", "115/09/04", "115/11/02",
          "Y", "<input type='button' value='查詢'/>", "200,000", "", "50.00", "25,580,212", "127.90", "0.25", "視股價變化買回")
RUNNING = tr(6, 2528, "皇普", "115/11/03", 1, "2,987,466,690", "5,000,000", "27.85", "11.90", "115/11/04", "116/01/02",
             "N", "", "", "", "", "", "", "", "")


def prog(code="2474", board="2026-03-11", purpose=3, end="2026-05-11", done=1, shares=1000, bought=800, start=None):
    p = dict.fromkeys(bb.COLS)
    p.update(code=code, name="X", mkt=0, board=board, purpose=purpose, shares=shares, lo=1, hi=2,
             start=start or board, end=end, done=done)
    if done:
        p.update(bought=bought, amount=1, avg=1.0, pctCap=1.0)
    return p


def test_parse_programs():
    done, running = bb.parse_programs("<table><tr><th>序號</th></tr>" + DONE + RUNNING + "</table>", 0)
    assert (done["code"], done["board"], done["purpose"], done["shares"]) == ("6655", "2026-09-03", 3, 400000)
    assert (done["bought"], done["used"], done["amount"], done["avg"], done["pctCap"]) == (200000, None, 25580212, 127.9, 0.25)
    assert (running["done"], running["bought"], running["avg"]) == (0, None, None)      # 執行中的不能變成 0
    assert (running["lo"], running["hi"]) == (11.9, 27.85)                              # 上下限填反要換回來
    assert running["end"] == "2027-01-02"


def test_progress_only_counts_this_program():
    row = lambda n, day, lots, amt, cum: tr(n, "115/11/24", 2, day, lots, amt, "1", cum, "0.8%", "")   # noqa: E731
    html = row(1, "115/06/10", "9,000", "90", "9,000") + row(2, "115/11/20", "400", "4", "400") + row(3, "115/11/23", "500", "5", "900")
    got = bb.parse_progress(html, "2026-11-01", "2026-12-31")
    assert got == {"date": "2026-11-23", "bought": 900, "amount": 9, "pctCap": 0.8}      # 6 月那筆是上一案
    assert bb.parse_progress(html, "2026-12-01", "2026-12-31") is None


def test_merge_keeps_delisted_and_replaces_corrected():
    old = [prog(str(1000 + i)) for i in range(20)] + [prog("9999"), prog("1101", board="2026-03-10", start="2026-03-12")]
    fresh = [prog(str(1000 + i)) for i in range(20)] + [prog("1101", board="2026-03-11", start="2026-03-12")]
    out = {bb.key(p) for p in bb.merge(old, fresh, {2026})}
    assert ("9999", "2026-03-11", 3) in out                       # 官方清單拿掉（下市）→ 留著
    assert ("1101", "2026-03-11", 3) in out and ("1101", "2026-03-10", 3) not in out     # 更正決議日 → 換掉
    with pytest.raises(RuntimeError):
        bb.merge(old, fresh[:10], {2026})                         # 頁面異常、只回一半：不能動資料庫


def test_active_on_does_not_use_the_outcome():
    p = prog(board="2026-03-11", end="2026-05-11", done=1)        # 現在看已經結案
    assert "2474" in bb.active_on("2026-04-01", [p])              # 但 4/1 當時還在買
    assert bb.active_on("2026-03-10", [p]) == {} and bb.active_on("2026-05-12", [p]) == {}


def test_track_record_ignores_later_programs():
    rows = [prog(board="2025-01-01", end="2025-03-01", bought=500), prog(board="2026-01-01", end="2026-03-01", bought=1000)]
    assert bb.track_record(rows, "2474", "2025-12-31") == (1, 50)
    assert bb.track_record(rows, "2474") == (2, 75)
    assert bb.track_record(rows, "2330") == (0, None)


def test_write_only_when_changed(tmp_path):
    f = str(tmp_path / "x.json")
    assert bb._write(f, "a") and not bb._write(f, "a") and bb._write(f, "b")


def test_history_round_trip_and_committed_files(tmp_path):
    f = tmp_path / "h.json"
    rows = [prog(), prog("2330", done=0)]
    f.write_text(bb.dump_history(rows), encoding="utf-8")
    assert bb.load_history(str(f)) == rows
    db = bb.load_history()
    assert len(db) > 5800 and len({bb.key(p) for p in db}) == len(db)
    web = json.load(open(bb.OUT, encoding="utf-8"))
    assert web["cols"] == bb.ACTIVE_COLS and web["rows"] and web["study"]


def test_page_reads_only_columns_that_exist():
    js = open(os.path.join(ROOT, "js", "tabs", "buyback.js"), encoding="utf-8").read()
    part = js[js.index("const bbRowEl"):js.index("const bbRender = ")]
    used = set(re.findall(r"\br\.(\w+)", part))
    assert used <= set(bb.ACTIVE_COLS) | {"pos", "left", "wait", "bought"}, used      # 後四個是前端算的


def test_schedulers_run_and_commit_it():
    read = lambda f: open(os.path.join(ROOT, f), encoding="utf-8-sig").read()   # noqa: E731
    daily, late = read("run_update.ps1"), read("run_institutional.ps1")
    assert daily.index('"institutional.py"') < daily.index('"buyback.py"')      # 現價讀當天的三大法人檔
    assert late.index("institutional.py 2>&1") < late.index("buyback.py 2>&1") < late.index("git add $paths")
    for s in (daily, late):
        assert re.search(r"buyback\.json.*buyback_history\.json", s)            # 寫出的檔都要提交，否則下一輪 pull 會失敗
