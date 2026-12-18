# -*- coding: utf-8 -*-
"""passive_rebalance.py：官方公告解析（新舊兩種版面）與持股偵測、對帳。不連網。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import passive_rebalance as pr

# 2026-12-16 版：日期無空白、括號全形、折行會把代號折斷（「300\n5 神基」）
NEW_FMT = """「臺灣指數公司特選高股息低波動股價指數」成分股審核結果
2026年12月16日
臺灣指數公司公布「臺灣指數公司特選高股息低波動股價指數」成分股定期
審核結果。成分股納入和刪除之變動將自2026年12月16日(星期三)交易結束
後生效(亦即自2026年12月17日(星期四)起生效)。並於指數定期審核生效日
(含)起設有 8 個交易日的指數調整過渡期，將定期審核異動之權重分配在
8 個交易日內調整。
成分股納入（3）:
2609 陽明、300
5 神基、6669 緯穎
成分股刪除（2）:
1402 遠東新、2376 技嘉
*註：成分股納入、刪除名單係定審後成分股新名單與定審資料日(20261130)
成分股名單對照之結果。
如欲取得指數授權，請洽詢：TIPClient@taiwanindex.com.tw
"""

# 2026-07-01 舊版：日期與指數名稱有多餘空白、括號半形、「* 註」
OLD_FMT = """「臺灣指數公司特選臺灣上市上櫃優選股利高填息 30 指數」成分股
審核結果
2026年7月 1日
成分股納入和刪除之變動將自 2026年7月 1日(星期三)
交易結束後生效(亦即自 2026年7月2日(星期四)起生效)。
成分股納入(2)：
2377 微星、2542 興富發
成分股刪除(2)：
1102 亞泥、2327 國巨*
* 註：成分股納入、刪除名單係定審後成分股新名單與定審資料日(20260612)
成分股名單對照之結果。
"""


def test_tip_new_format():
    ev = pr.parse_tip_notice(NEW_FMT)
    assert ev["index"] == "臺灣指數公司特選高股息低波動股價指數"
    assert ev["afterClose"] == "2026-12-16" and ev["effective"] == "2026-12-17" and ev["refDate"] == "2026-11-30"
    assert [x["code"] for x in ev["inclusions"]] == ["2609", "3005", "6669"]      # 被折斷的代號要接回來
    assert ev["inclusions"][1]["name"] == "神基"
    assert [x["name"] for x in ev["exclusions"]] == ["遠東新", "技嘉"]
    assert ev["transitionDays"] == 8


def test_tip_old_format():
    ev = pr.parse_tip_notice(OLD_FMT)
    assert ev["index"] == "臺灣指數公司特選臺灣上市上櫃優選股利高填息30指數"        # 空白被去掉才比得到關鍵字
    assert ev["effective"] == "2026-07-02" and ev["afterClose"] == "2026-07-01"
    assert [x["code"] for x in ev["inclusions"]] == ["2377", "2542"]
    assert [x["name"] for x in ev["exclusions"]] == ["亞泥", "國巨*"]
    assert ev["transitionDays"] == 0


def test_tip_index_keywords_match_both_spacings():
    ev = pr.parse_tip_notice(OLD_FMT)
    hit = [e for zh, _, e in pr.TIP_INDEXES if zh.replace(" ", "") in ev["index"]]
    assert hit == [["00918"]]


def test_transition_dates_skip_holidays():
    d = pr._transition_dates("2026-12-17", 8)
    assert d[0] == "2026-12-17" and len(d) == 8 and "2026-12-19" not in d and d == sorted(d)


FTSE_A = """富時羅素公布下列有關臺灣50指數、臺灣高股息指數審核結果。相關成分股納入及刪除之變動將自2026年12月18日（星期五）交易結束後生效（亦即自2026年12月21日（星期一）起生效）。
臺灣高股息指數自指數審核生效日起之連續五個交易日為指數定期審核過渡期，此期間每檔股票之權重採用過渡期間權重，過渡期間生效日為2026年12月21日、22日、23日、24日和28日。
富時羅素依據2026年11月23日資料審核結果如下，彙總說明如附表：
臺灣50指數
成分股納入：台塑(1301)。
成分股刪除：京元電子(2449)。
候補名單：世芯-KY(3661)、彰銀(2801)。
臺灣高股息指數
成分股納入：祥碩(5269)、台塑化(6505)。
成分股刪除：日月光投控(3711)、正新(2105)。
"""

FTSE_B = """相關成分股納入及刪除之變動將自2026年3月20日（星期五）交易結束後生效（亦即自2026年3月23日（星期一）起生效）。
一、臺灣50指數
(一)成分股納入：金像電(2368)、鴻勁(7769)。
(二)成分股刪除：貿聯-KY(3665)、材料*-KY(4763) 、瑞昱(2379)。
(三)候補名單：華城(1519)。
五、臺灣高股息指數
(一)成分股納入：無。
(二)成分股刪除：裕融(9941)。
"""


def test_ftse_layout_a():
    p = pr.parse_ftse_news(FTSE_A)
    assert p["afterClose"] == "2026-12-18" and p["effective"] == "2026-12-21" and p["refDate"] == "2026-11-23"
    assert p["transition"] == ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28"]
    assert [x["code"] for x in p["indexes"]["臺灣50指數"]["inclusions"]] == ["1301"]
    assert [x["code"] for x in p["indexes"]["臺灣高股息指數"]["exclusions"]] == ["3711", "2105"]
    assert [x["name"] for x in p["indexes"]["臺灣50指數"]["waitlist"]] == ["世芯-KY", "彰銀"]


def test_ftse_layout_b_numbered():
    p = pr.parse_ftse_news(FTSE_B)
    t50 = p["indexes"]["臺灣50指數"]
    assert [x["code"] for x in t50["inclusions"]] == ["2368", "7769"]
    assert [x["code"] for x in t50["exclusions"]] == ["3665", "4763", "2379"]      # 「(4763) 、」前面有空白也要切得開
    assert p["indexes"]["臺灣高股息指數"]["inclusions"] == []                          # 「無」
    assert [x["code"] for x in p["indexes"]["臺灣高股息指數"]["exclusions"]] == ["9941"]


def _etf(holdings, units=1_000_000):
    return {"units": units, "holdings": [{"code": c, "name": f"股{c}", "shares": s} for c, s in holdings.items()]}


def test_detect_swap_and_ignore_creation():
    base = {str(2300 + i): 1_000_000 for i in range(10)}
    swapped = dict(base)
    del swapped["2300"]
    swapped["2999"] = 800_000
    ev = pr.detect_pair("X", _etf(base), _etf(swapped))
    assert ev["kind"] == "換股" and [a["code"] for a in ev["added"]] == ["2999"] and [r["code"] for r in ev["removed"]] == ["2300"]
    # 單位 +1%、全部持股 +1% ＝ 申購買回的縮放，不算換股
    scaled = {c: int(s * 1.01) for c, s in base.items()}
    assert pr.detect_pair("X", _etf(base), _etf(scaled, 1_010_000)) is None
    # 沒有進出、但多數個股股數大幅變動（過渡期權重調整）→ 調倉
    drift = {c: (s * 1.2 if i < 6 else s) for i, (c, s) in enumerate(base.items())}
    assert pr.detect_pair("X", _etf(base), _etf(drift))["kind"] == "調倉"


def test_reconcile_links_detection_to_notice():
    off = {"id": "tip-1", "etfs": ["00927"], "effective": "2026-12-17", "published": "2026-12-16",
           "inclusions": [{"code": "2344", "name": "華邦電"}], "exclusions": [{"code": "3661", "name": "世芯-KY"}], "seen": []}
    det = {"date": "2026-12-17", "etf": "00927", "kind": "換股", "added": [{"code": "2344"}], "removed": [{"code": "3661"}]}
    other = {"date": "2026-12-17", "etf": "00878", "kind": "換股", "added": [{"code": "2344"}], "removed": []}
    far = {"date": "2027-01-30", "etf": "00927", "kind": "換股", "added": [{"code": "2344"}], "removed": []}
    doc = {"official": [off], "detected": [det, other, far]}
    pr.reconcile(doc)
    assert det["official"] == "tip-1" and other["official"] is None and far["official"] is None
    assert off["seen"] == [{"date": "2026-12-17", "etf": "00927", "added": ["2344"], "removed": ["3661"]}]


def test_parse_schedule_matches_tracked_indexes():
    text = """2027 年 1 月指數定期審核日程表
更新日期：2026/12/01
臺灣指數公司特選臺灣上市上櫃 IC 設計報酬指數 2027/01/19 2027/01/20
臺灣指數公司特選臺灣上市上櫃科技優息指數 2026/12/28 2026/12/29
註1 如於成分股定期審核月份至定審結果生效日期間遇非預期因素
"""
    rows = pr.parse_schedule(text)
    assert rows[1] == ("臺灣指數公司特選臺灣上市上櫃科技優息指數", "2026-12-28", "2026-12-29")
    assert len(rows) == 2
    assert [e for zh, _, e in pr.TIP_INDEXES if zh.replace(" ", "") in rows[1][0]] == [["00929"]]
    assert not [e for zh, _, e in pr.TIP_INDEXES if zh.replace(" ", "") in rows[0][0]]


def test_third_friday_and_ftse_estimate():
    from datetime import date
    assert pr.third_friday(2026, 12) == date(2026, 12, 18)
    assert pr.ftse_estimates(date(2026, 12, 18))[0] == "2027-03-19"      # 當天已經公告，下一個才是「推算」
    assert pr.ftse_estimates(date(2026, 12, 1))[0] == "2026-12-18"
