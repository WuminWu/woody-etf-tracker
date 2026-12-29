# -*- coding: utf-8 -*-
"""trust_view.py（股票搜尋分頁的投信買賣狀況）：停損週判定、批次版拆解和單檔版一致、網頁讀得到欄位（不連網）。"""
import json
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import trust_flow as tf      # noqa: E402
import trust_view as tv      # noqa: E402
import sitca_funds as sf     # noqa: E402


def read(name):
    return open(os.path.join(ROOT, name), encoding="utf-8-sig").read()


def week(last5, price_now=80.0):
    """前 35 天在 100 元天天買超 200 張，最後 5 天用 last5。"""
    return [200] * 35 + last5, [100.0] * 35 + [price_now] * 5


def test_stop_loss_needs_every_condition():
    t, p = week([-2000, -2000, -2000, -2000, -2000])
    hit = tv.stop_loss(t, p, holding=90_000, passive=10_000)
    assert hit == {"sold": 10.0, "mid": round(80_000 * 0.28), "high": round(80_000 * 0.57)}
    assert tv.stop_loss(*week([-2000, 3000, -2000, 3000, -2000]), 90_000, 0) is None      # 最近 4 天只賣 2 天
    assert tv.stop_loss(*week([-100] * 5), 90_000, 0) is None                             # 週賣不到 5 億
    assert tv.stop_loss(*week([-2000] * 5, price_now=95.0), 90_000, 0) is None            # 賣價沒低 15%
    assert tv.stop_loss(t, p, holding=0, passive=0) is None                               # 沒有持股估計


def test_big_cap_small_sale_uses_lower_median():
    t, p = week([-2000] * 5)
    small = tv.stop_loss(t, p, 390_000, 0, cap=500)
    big = tv.stop_loss(t, p, 390_000, 0, cap=8000)
    assert small["sold"] == 2.5 and small["mid"] == round(390_000 * 0.13)
    assert big["mid"] == round(390_000 * tv.BIG_CAP_MID) and big["high"] == small["high"]


def test_batch_index_matches_single_stock():
    def snap(**etfs):
        return {e: {"meta": {"totalShares": 100}, "holdings": [{"code": c[1:], "shares": n, "price": 10} for c, n in m.items()]}
                for e, m in etfs.items()}

    snaps = [("2026-01-02", snap(A={"_1111": 1000, "_2222": 500}, B={"_2222": 700})),
             ("2026-01-05", snap(A={"_2222": 900}, B={"_2222": 700, "_1111": 300}))]
    index = tf.index_snaps(snaps)
    close = {"2026-01-02": 10, "2026-01-05": 12}
    for code in ("1111", "2222"):
        assert tf.active_from_index(code, index, close) == tf.active_history(code, snaps, close)
    daily, state = tf.active_from_index("1111", index, close)
    assert daily["2026-01-05"] == {"A": -1000, "B": 300}
    rows = {r[0]: r for r in tv.etf_rows(state, "2026-01-05", "2026-01-05")}
    assert rows["A"][1:4] == [1, 0, 1] and "清倉" in rows["A"][8]


def test_page_reads_only_fields_that_exist():
    """前端讀的 fl.x 都要是 trust_view 會寫的欄位。"""
    fmt_js = read(os.path.join("js", "core", "fmt.js"))
    search_js = read(os.path.join("js", "tabs", "search.js"))
    part = fmt_js[fmt_js.index("export const flStatusHtml"):] + "\n" + search_js[search_js.index("const renderFlow ="):search_js.index("export const showFlow")]
    written = set(re.findall(r'out\["(\w+)"\]', read("trust_view.py"))) | {"a", "pa"}
    assert set(re.findall(r"\bfl\.(\w+)", part)) <= written


def test_pages_add_up():
    """資料檔裡主動 ETF 每日值要和各期間明細的淨額對得上（四捨五入到張）。"""
    seen = 0
    for i in range(100):
        for code, s in json.loads(read(f"stock/{i:02d}.json"))["stocks"].items():
            fl = s.get("fl") or {}
            rows = (fl.get("etf") or {}).get("40") or []
            if not rows:
                continue
            seen += 1
            net = sum(r[2] - r[1] for r in rows)
            daily = sum(fl.get("a") or [])
            # 不到 0.5 張的 ETF 不列在明細、期間第一天才出現的 ETF 期初即持有，容許小差
            assert abs(net - daily) <= len(rows) + 30, (code, net, daily)
    assert seen > 100


def test_status_labels():
    flat = [0] * 40
    assert tv.status(flat, 0) == ["沒有持股", 0]
    assert tv.status(flat, 5000) == ["沒有明顯動作", 0]
    assert tv.status(flat[:-3] + [-100, -200, -300], 5000) == ["減碼中", -3]
    assert tv.status(flat[:-12] + [900] + [0] * 8 + [-100, -100, -100], 5000) == ["轉為減碼", -3]
    assert tv.status(flat[:-12] + [-900] + [0] * 10 + [400], 5000) == ["轉為加碼", 1]
    assert tv.status(flat[:-12] + [900] + [0] * 11, 5000) == ["加碼後停手", 0]
    assert tv.status(flat[:-1] + [20], 100_000) == ["沒有明顯動作", 1]            # 占持股太小不算有方向


def test_sitca_parsing_and_totals():
    row = ["安聯台灣科技基金(本基金之配息來源可能為本金)", "1", "國內上市", "6223", "旺矽", "6,000,000", "", "", "0", "9.29"]
    assert sf.parse_row(row) == ("安聯台灣科技基金", "6223", 6_000_000)
    assert sf.parse_row(["基金名稱", "名次", "標的種類"]) is None
    rows = [sf.parse_row(row), ("乙基金", "6223", 3_000_000), ("乙基金", "NVDA US", 9_000_000)]
    got = sf.summarize(rows, "2026-11-30", {"6223": 3000.0})
    assert got == {"6223": {"安聯台灣科技基金": 2.0, "乙基金": 1.0}}
    built = sf.build({"202610": ("2026-10-30", {"6223": {"乙基金": 4.0}}), "202611": ("2026-11-30", got)})
    assert built["stocks"]["6223"] == {"202610": [4, 1], "202611": [3, 2]}
    assert built["top"]["6223"] == [["安聯台灣科技基金", 2, None], ["乙基金", 1, 4]]
    assert built["moves"]["6223"] == [["乙基金", 4, 1], ["安聯台灣科技基金", None, 2]]
    info = tv.fund_info("6223", built)
    assert (info["m"], info["end"], info["lots"], info["n"]) == ("202611", "2026-11-30", 3, 2)
    assert info["hist"] == [["202610", 4, 1], ["202611", 3, 2]] and info["moves"] == built["moves"]["6223"]
    assert tv.fund_info("9999", built) is None


def test_scheduler_runs_and_commits_fund_data():
    daily = read("run_update.ps1")
    assert daily.index('"sitca_funds.py"') < daily.index('"screener.py"')
    assert "--with-stock-pages" in daily
    assert "git add sitca_funds.json" in daily


def test_streak_text_flags_opposite_direction():
    assert tv.streak_text("減碼中", -3) == "連 3 天賣"
    assert tv.streak_text("轉為加碼", -3) == "但近 3 天在賣"
    assert tv.streak_text("減碼後停手", 2) == "近 2 天小買"


def test_general_holding_takes_the_higher_estimate():
    assert tv.general_holding(23_000, 8_000, 12_000, -1_500) == (15_000, 15_000, 10_500)     # 券商口徑含前十大以外
    assert tv.general_holding(600_000, 640_000, 3_000, 500) == (3_500, None, 3_500)          # 權值股：總持股比 ETF 還少
    assert tv.general_holding(5_000, 1_600, 3_300, -3_800) == (3_400, 3_400, None)           # 月底後賣超超過前十大合計
    assert tv.general_holding(None, 0, None, 0) == (None, None, None)


def test_fund_dropped_out_of_top_ten_keeps_history():
    built = sf.build({"202610": ("2026-10-30", {"1111": {"甲": 500.0}}), "202611": ("2026-11-30", {})})
    assert built["moves"]["1111"] == [["甲", 500, None]]
    info = tv.fund_info("1111", built)
    assert info["lots"] == 0 and info["hist"] == [["202610", 500, 1], ["202611", 0, 0]]
