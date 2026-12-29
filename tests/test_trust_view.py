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
    """app.js 讀的 fl.x 都要是 trust_view 會寫的欄位。"""
    js = read("app.js")
    part = js[js.index("const renderFlow"):js.index("document.getElementById('flow-period')")]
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
