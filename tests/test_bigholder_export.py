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
    """Telegram：1,483,567 → 1,811,567（+328,000） 6.1% 資金累計 8.07 億（這次 +1.80 億，≈每股 548.8 元） 交易 12/4～12/16｜公告 12/18

    以前用 8.07 億 ÷ 全部持股顯示 445.5 元，但那段期間最低 531 元。"""
    first = filing([holder("劉興漢", 1483567, 5.0)], funds=627000000, posted="115/12/01", date1="20261201",
                   date_from="2026-08-11", date="2026-11-27")
    again = filing([holder("劉興漢", 1811567, 6.1, 1483567, 5.0)], funds=807000000)
    closes = {"2026-11-20": {"6870": 394.0}, "2026-12-03": {"6870": 1.0}, "2026-12-07": {"6870": 652.0},
              "2026-12-16": {"6870": 531.0}, "2026-12-17": {"6870": 1.0}}                    # 期間外的不算
    r, old = build(again, first, closes=closes)
    assert (old["kind"], old["unit"], old["add"]) == ("new", 422.6, None)
    assert (r["kind"], r["shares"], r["diff"], r["pct"], r["prevPct"]) == ("up", 1811567, 328000, 6.1, 5.0)
    assert (r["funds"], r["unit"], r["add"]) == (807000000, 548.8, 180000000)
    assert (r["from"], r["to"], r["date"]) == ("2026-12-04", "2026-12-16", "2026-12-18")
    assert r["who"] == [["劉興漢", 1811567, 6.1, 328000]]
    assert build(again, closes=closes)[0]["unit"] is None                                      # 找不到前次申報就不能相減
    other = {**first, "holders": [holder("別人", 1483567, 5.0)]}
    assert build(again, other, closes=closes)[0]["unit"] is None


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


def test_purchase_price_must_fit_the_trading_period():
    assert bx.purchase(19686700, 375000, None, [55.1, 56.1]) == (52.5, None)                   # 7806 鄭偉芳：只填這次的金額
    assert bx.purchase(490000000, 2300000, 490000000, [25.85, 32.7]) == (None, None)           # 5457 蔡鎮隆：兩則寫一樣的 4.9 億
    assert bx.purchase(807000000, 328000, 627000000, []) == (None, None)                       # 沒有當期的收盤價可比
    assert bx.purchase(807000000, None, 627000000, [600.0]) == (None, None)                    # 減持、漏寫前次


def test_only_purchases_get_a_price():
    closes = {"2026-12-10": {"6870": 100.0}}
    unit = lambda h, **kw: build(filing([h], funds=100000000, **kw), closes=closes)[0]["unit"]
    assert unit(holder("甲", 3000000, 9.0, 2000000, 6.0)) == 100.0
    assert unit(holder("甲", 1000000, 5.0, 2000000, 6.0)) is None                               # 減持
    assert unit(holder("甲", 1000000, 7.0, None, 6.0)) is None                                  # 只寫前次比例，不知道買了幾股
    assert unit(holder("甲", 3000000, 9.0, 2000000, 6.0), date_from="1999-01-01", date="1999-01-01") is None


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
    monkeypatch.setattr(bx.buyback, "_jload", lambda p, default=None: {"rows": [["x"] * len(bx.COLS)] * 100})
    src.write_text(json.dumps({"filings": {"a": filing([holder("甲", 1, 5.0)])}}), encoding="utf-8")
    assert bx.main([]) == 1                                                                # 筆數突然大減
    assert out.read_text(encoding="utf-8") == "原本的內容"


def test_published_file_has_no_private_data():
    """repo 與網站是公開的：不能有追蹤名單或申報書全文（可能夾帶證號、地址）。"""
    d = json.load(open(os.path.join(ROOT, "bigholder.json"), encoding="utf-8"))
    assert d["cols"] == bx.COLS and len(d["rows"]) > 6000
    who = [w[0] for r in d["rows"] for w in r[bx.COLS.index("who")]]
    assert not [w for w in who if re.search(r"[A-Z][12]\d{8}|地址|身[分份]證|護照", w)]
    kinds = [r[bx.COLS.index("kind")] for r in d["rows"]]
    assert kinds.count("raw") < len(kinds) * 0.02


def test_both_schedules_commit_the_output():
    """排程寫得出來卻沒 git add，工作目錄會一直是髒的，下一輪 git pull --rebase 就失敗。"""
    day = open(os.path.join(ROOT, "run_update.ps1"), encoding="utf-8-sig").read()
    late = open(os.path.join(ROOT, "run_institutional.ps1"), encoding="utf-8-sig").read()
    assert day.index('"institutional.py"') < day.index('"bigholder_export.py"') and "git add bigholder.json" in day
    assert late.index("bigholder_export.py 2>&1") < late.index("$paths = ") and re.search(r'\$paths = .*"bigholder\.json"', late)


# ── 第二套解析與合計 ────────────────────────────────────────
class FakeSecond:
    """頂替「大股東申報交易」的 acquire.py（CI 上沒有那個專案），回傳指定的解析結果。"""

    def __init__(self, before, after, first=False, acquirer=""):
        self.result = dict(pct_before=before, pct_after=after, first_time=first, acquirer=acquirer)

    class Announcement:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    def reparse(self, a):
        a.__dict__.update(self.result)


def rescue(text, second, issued=100_000_000, texts=None, **kw):
    f = filing([], who_text=text, issued=issued, **kw)
    found, omitted = bx.rescue(f, second, texts or {})
    return (found[0] if found else None), omitted


def test_rescue_takes_numbers_that_add_up():
    text = "1.前一次公告持股總額:6,957,501股,占公司已發行股份總額百分\n比:6.18%。\n2.本次公告時持股總額:5,656,501股,占公司已發行股份總額百分\n比:5.02%。"
    h, omitted = rescue(text, FakeSecond(6.18, 5.02, acquirer="東安投資股份有限公司"), 112536565)      # 5438 東友
    assert h == {"name": "東安投資股份有限公司", "shares": 5656501, "pct": 5.02, "prev_shares": 6957501, "prev_pct": 6.18}
    assert not omitted


def test_rescue_rejects_numbers_that_do_not():
    """3551 世禾：把「本次新增」「截至…累計」也加進去會變成 20.16%，正確是 12.17%。"""
    text = ("益發股份有限公司\n2.本次公告時持股總額:500,000股,占百分比:0.88%。\n本次新增取得1,129,000股,占百分比:1.99%。\n"
            "截至114/04/17累計取得股數6,911,000股,占公司已發行股份總額百分比:12.17%。")
    h, _ = rescue(text, FakeSecond(None, 20.16), 56774890)
    assert h["name"].startswith("益發") and h["shares"] is None and h["pct"] is None                    # 只留名字


def test_letter_o_typed_as_zero():
    """2385 群光：「38,545,ooo股…5.o7%」。"""
    seen = {}

    class Spy(FakeSecond):
        def reparse(self, a):
            seen["text"] = a.holder_text
            super().reparse(a)
    h, _ = rescue("SILCHESTER\n2.本次公告時持股總額:38,545,ooo股,占百分\n比:5.o7%。", Spy(None, 5.07, True), 760053172)
    assert "38,545,000股" in seen["text"] and "5.07%" in seen["text"]
    assert (h["shares"], h["pct"]) == (38545000, 5.07)


def test_declared_percentage_without_issued_shares():
    """8039 台虹：沒寫股本，但全文只有一個本次比例。"""
    text = "元太科技工業股份有限公司、元瀚材料股份有限公司\n2.本次公告時持股總額:9,000,000股、6,359,000股,占公司已發行股份總額百分比:6.474%。"
    h, _ = rescue(text, FakeSecond(None, 6.474), None)
    assert (h["name"], h["shares"], h["pct"]) == ("元太科技工業股份有限公司、元瀚材料股份有限公司", None, 6.474)


def test_holder_names_never_carry_id_numbers():
    name = lambda text, **kw: rescue(text, FakeSecond(None, None, acquirer=kw.pop("acquirer", "")), **kw)[0]
    assert name("沈瑋 身份證字號:A123456789\n1.前一次公告持股總額")["name"] == "沈瑋"
    assert name("取得人:JP摩根證券有限公司 FINI編號:F51900084 統一編號:12345678\n1.前一次")["name"] == "JP摩根證券有限公司"
    assert name("1.取得人資料:祚榮投資(股)公司\n(1)前一次公告時持股總額")["name"] == "祚榮投資(股)公司"
    assert name("不適用。", acquirer="楊竣翔")["name"] == "楊竣翔"                                       # 名字只寫在主旨
    assert name("不適用。", target="2515", filer="1314", filer_name="中石化", subject="依證交法公告")["name"] == "中石化"
    assert name("不適用。") is None


def test_text_missing_at_the_source_comes_from_the_other_project():
    t = {("6870", "2026-12-18"): "可耀股份有限公司\n2.本次公告時持股總額:7,853,000股,占百分比:8.14%。"}
    assert rescue("", FakeSecond(None, 8.14), 96437650, t)[0]["shares"] == 7853000
    assert rescue("", FakeSecond(None, None), 96437650)[0] is None


def test_total_row_is_not_another_holder():
    """3008 大立光：來源把「合計」也當成取得人，5.02＋4.90＋9.92 變成 19.84%。"""
    text = ("(1)陳世卿及配偶蔣翠英\n(2)前一次公告持股總額:不適用\n(3)本次公告時持股總額、占百分比:\n陳世卿:6,696,831股;5.02%\n"
            "蔣翠英:6,533,569股; 4.90%\n合   計:13,230,400股;9.92%")
    r, = build(filing([holder("陳世卿", 6696831, 5.02), holder("蔣翠英", 6533569, 4.9), holder("合   計", 13230400, 9.92)],
                      issued=133468000, who_text=text))
    assert (r["kind"], r["shares"], r["pct"]) == ("new", 13230400, 9.92)
    assert [w[0] for w in r["who"]] == ["陳世卿", "蔣翠英"]


def test_total_listed_before_the_details():
    """5432 新門：沒寫「合計」，但第一個股數剛好等於後面三家相加；來源把合計掛在三門名下。"""
    text = ("本次公告時持股總額:12,086,533股,占公司已發行股份總額百分比:58.423%。1.摩迪:3,075,740股,佔14.867%。"
            "2.所羅門:5,462,676股,佔26.405%。3.三門:3,548,117股,佔17.151%。")
    r, = build(filing([holder("三門", 12086533, 58.423), holder("摩迪", 3075740, 14.867), holder("所羅門", 5462676, 26.405)],
                      issued=20688000, who_text=text))
    assert (r["shares"], r["pct"]) == (12086533, 58.423)
    assert r["who"][0] == ["三門", None, None, None]


def test_total_verified_by_the_source_is_used():
    """來源 2026-12-24 起自己存合計；沒把握的前次是 null，這裡不能當成初次申報。"""
    f = filing([holder("甲 A123456789", 3000, 3.0)], who_text="前一次公告持股總額:2,000,000股…本次…")
    r, = build({**f, "total": {"shares": 9000, "pct": 9.0, "prev_shares": 8000, "prev_pct": 8.0}})
    assert (r["kind"], r["shares"], r["diff"], r["pct"], r["prevPct"]) == ("up", 9000, 1000, 9.0, 8.0)
    assert r["who"] == [["甲", 3000, 3.0, None]]                                                        # 證號再擋一次
    r, = build({**f, "total": {"shares": 9000, "pct": 9.0, "prev_shares": None, "prev_pct": None}})
    assert (r["kind"], r["prevPct"]) == ("na", None)


def test_change_amount_is_not_a_total():
    """2371 大同：「合計減少19,271,300股(0.83%」是增減，不是持股。"""
    text = "本次申報持股總額:139,177,850股,占6.26%合計減少19,271,300股(0.83%)"
    assert bx.stated_total(text, bx.NOW, 2321839753) is None


def test_below_threshold_total_means_missing_holders():
    f = filing([holder("甲", 440000, 0.44)], issued=100_000_000, who_text="甲…")
    db = {"listed_until": "20261224", "filings": {"a": f}}
    fix = lambda f: ([holder("甲 等", 5290000, 5.29)], False)
    assert bx.build(db, {}, {}, fix)["rows"][0][bx.COLS.index("pct")] == 5.29
    sold = {**f, "holders": [holder("甲", 440000, 0.44, 6000000, 6.0)]}                                  # 賣到門檻以下：合理
    low = lambda f: ([holder("甲", 440000, 0.44)], False)
    assert bx.build({**db, "filings": {"a": sold}}, {}, {}, low)["rows"][0][bx.COLS.index("pct")] == 0.44


def test_second_parser_failure_keeps_what_was_filled(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bx, "SECOND", str(tmp_path))                                                     # 沒有 acquire.py
    assert bx.load_second() is None
    src, out = tmp_path / "src.json", tmp_path / "bigholder.json"
    f = filing([], who_text="看不懂")
    src.write_text(json.dumps({"listed_until": "20261224", "filings": {"a": f}}), encoding="utf-8")
    filled = ["2026-12-18", "6870", "騰雲", 1, "new", 1, None, 5.5, None, None, None, None, None, None, None, [["甲", 1, 5.5, None]],
              None, 0, "6870|20261218|1"]
    monkeypatch.setattr(bx, "SOURCE", str(src))
    monkeypatch.setattr(bx, "OUT", str(out))
    monkeypatch.setattr(bx, "market_info", lambda codes: ({}, {}))
    monkeypatch.setattr(bx.buyback, "_jload", lambda p, default=None: {"rows": [filled]})
    assert bx.main([]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["rows"] == [filled]
