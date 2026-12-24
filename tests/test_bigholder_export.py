# -*- coding: utf-8 -*-
"""bigholder_export.py：分類、合計、每股換算、公告日，以及「讀不到來源不能動現有檔案」（不連網）。

申報內容取自真實公告（6870 騰雲、6214 精誠、1410 南染、2371 大同）。
用法（專案根目錄）：python -m pytest tests/test_bigholder_export.py
"""
import json
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import bigholder_export as bx   # noqa: E402


def holder(name, shares, pct, prev=None, prev_pct=None):
    return {"name": name, "shares": shares, "pct": pct, "prev_shares": prev, "prev_pct": prev_pct}


def filing(holders, code="6870", posted="115/12/18", date1="20261218", skey="1", **kw):
    f = {"filer": code, "filer_name": "騰雲", "posted": posted, "subject": "辦理變動公告", "date1": date1, "skey": skey,
         "market": "otc", "target": code, "target_name": "騰雲科技服務股份有限公司", "issued": 29664815,
         "holders": holders, "date_from": "2026-12-04", "date": "2026-12-16", "method": None, "purpose": "投資",
         "plan": "無", "funds": None, "control": False, "who_text": ""}
    return {**f, **kw}


def build(*filings, names=None, closes=None):
    db = {"listed_until": "20261224", "filings": {str(i): f for i, f in enumerate(filings)}}
    d = bx.build(db, names or {}, closes or {})
    return [dict(zip(d["cols"], r)) for r in d["rows"]]


def test_matches_telegram_message():
    """Telegram：1,483,567 → 1,811,567（+328,000） 6.1% 資金 8.07 億（≈每股 445.5 元） 交易 12/4～12/16｜公告 12/18"""
    r, = build(filing([holder("劉興漢", 1811567, 6.1, 1483567, 5.0)], funds=807000000),
               closes={"2026-12-15": {"6870": 470.0}, "2026-12-17": {"6870": 1.0}})
    assert (r["kind"], r["shares"], r["diff"], r["pct"], r["prevPct"]) == ("up", 1811567, 328000, 6.1, 5.0)
    assert (r["funds"], r["unit"]) == (807000000, 445.5)
    assert (r["from"], r["to"], r["date"]) == ("2026-12-04", "2026-12-16", "2026-12-18")
    assert r["who"] == [["劉興漢", 1811567, 6.1, 328000]]


def test_date_is_the_posting_date():
    """date1 是事實發生日，常比公告早一天。"""
    r, = build(filing([holder("甲", 1000, 5.0)], posted="115/09/10", date1="20260909"))
    assert r["date"] == "2026-09-10" and r["src"] == "6870|20260909|1"


def test_newest_first_even_within_a_day():
    """華固 2548：12/24 同一天公告兩則，先 5.62% 再 6.78%。"""
    a = filing([holder("群益", 18850000, 5.62)], posted="115/12/24", date1="20261223")
    b = filing([holder("群益", 22780000, 6.78, 18850000, 5.62)], posted="115/12/24", date1="20261224")
    old = filing([holder("群益", 1, 5.0)], posted="115/12/01", date1="20261201")
    assert [r["pct"] for r in build(b, old, a)] == [6.78, 5.62, 5.0]


def test_missing_previous_shares_is_not_always_first_time():
    kind = lambda f, seen=(): bx.classify(f, f["holders"], set(seen))[0]
    assert kind(filing([holder("甲", 1000, 5.0)])) == "new"
    assert kind(filing([holder("甲", 17726000, 6.51, 0, None)])) == "new"                 # 前次「0股（初次取得不適用）」
    assert kind(filing([holder("何鈞", 4623898, 7.457, None, 8.93)])) == "down"           # 只寫前次比例
    again = filing([holder("甲", 1000, 7.0)], who_text="本次公告時持股總額:1,000股")
    assert kind(again, [("6870", "甲")]) == "na"                                           # 申報過，這次漏寫前一次
    fixed = filing([holder("甲", 1000, 7.0)], who_text="前一次公告持股總額:初次取得不適用")
    assert kind(fixed, [("6870", "甲")]) == "new"                                          # 更正初次申報


def test_joint_holders_are_summed():
    r, = build(filing([holder("甲", 3000, 3.0, 2000, 2.0), holder("乙", 2500, 2.5)]))
    assert (r["kind"], r["shares"], r["diff"], r["pct"]) == ("up", 5500, 3500, 5.5)
    assert r["who"][1] == ["乙", 2500, 2.5, None]


def test_unparsed_or_impossible_numbers_show_no_figures():
    r, = build(filing([]))
    assert (r["kind"], r["shares"], r["pct"], r["who"]) == ("raw", None, None, [])
    r, = build(filing([holder("甲", 100, 60.0), holder("合計", 100, 60.0)]))               # 加起來超過 100%
    assert (r["kind"], r["pct"], r["who"][0]) == ("raw", None, ["甲", None, None, None])


def test_exit():
    r, = build(filing([holder("甲", 0, 0.0, 5000, 5.1)]))
    assert (r["kind"], r["diff"], r["prevPct"]) == ("exit", -5000, 5.1)


def test_unit_price_only_when_plausible():
    assert bx.unit_price(807000000, 1811567, 470) == 445.5
    assert bx.unit_price(27039834, 7150000, 34) is None      # 只填這一次的金額，除以總持股只剩 3.8 元
    assert bx.unit_price(807000000, 1811567, None) is None   # 沒有當時的收盤價可比


def test_control_shows_the_field_that_triggered():
    assert bx.control_text(filing([], control=True, plan="無", purpose="參與經營")) == "目的：參與經營"
    assert bx.control_text(filing([], control=True, plan="自行或支持他人競選董事")) == "自行或支持他人競選董事"
    assert bx.control_text(filing([])) is None


def test_same_day_duplicates_collapse():
    a = filing([holder("甲", 1000, 5.0)], skey="1")
    assert [r["src"] for r in build(a, {**a, "skey": "2"})] == ["6870|20261218|2"]
    assert len(build(filing([], skey="1"), filing([], skey="2"))) == 2                    # 解析不出來的不能當成重複


def test_missing_or_broken_source_keeps_the_file(tmp_path, monkeypatch):
    out, src = tmp_path / "bigholder.json", tmp_path / "src.json"
    out.write_text("原本的內容", encoding="utf-8")
    monkeypatch.setattr(bx, "OUT", str(out))
    monkeypatch.setattr(bx, "SOURCE", str(src))
    assert bx.main([]) == 0
    src.write_text('{"filings": {}}', encoding="utf-8")
    assert bx.main([]) == 0
    monkeypatch.setattr(bx, "market_info", lambda codes: ({}, {}))
    monkeypatch.setattr(bx.buyback, "_jload", lambda p, default=None: {"rows": [0] * 100})
    src.write_text(json.dumps({"filings": {"a": filing([holder("甲", 1, 5.0)])}}), encoding="utf-8")
    assert bx.main([]) == 1                                                                # 筆數突然大減
    assert out.read_text(encoding="utf-8") == "原本的內容"


def test_published_file_has_no_private_data():
    """repo 與網站是公開的：不能有追蹤名單或申報書全文（可能夾帶證號、地址）。"""
    d = json.load(open(os.path.join(ROOT, "bigholder.json"), encoding="utf-8"))
    assert d["cols"] == bx.COLS and len(d["rows"]) > 6000
    who = [w[0] for r in d["rows"] for w in r[bx.COLS.index("who")]]
    assert not [w for w in who if re.search(r"[A-Z][12]\d{8}|地址|身分證", w)]


def test_both_schedules_commit_the_output():
    """排程寫得出來卻沒 git add，工作目錄會一直是髒的，下一輪 git pull --rebase 就失敗。"""
    day = open(os.path.join(ROOT, "run_update.ps1"), encoding="utf-8-sig").read()
    late = open(os.path.join(ROOT, "run_institutional.ps1"), encoding="utf-8-sig").read()
    assert day.index('"institutional.py"') < day.index('"bigholder_export.py"') and "git add bigholder.json" in day
    assert late.index("bigholder_export.py 2>&1") < late.index("$paths = ") and re.search(r'\$paths = .*"bigholder\.json"', late)
