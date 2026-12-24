# -*- coding: utf-8 -*-
"""
stock_splits.py — 個股分割／大額配股對照表。

分析期間跨到這些日子時，之前的股數要乘倍數、股價要除倍數，否則成本、買賣張數、
報酬率和 β 全部是錯的（緯穎沒還原時，主動 ETF 估成本高估約一倍，被誤判成停損）。

新的一筆怎麼發現：trust_flow.py／foreign_flow.py 遇到超過漲跌停、表裡又沒有的跳價會印 ⚠。
確認方式：股價變 1/k 的同一天，各 ETF 持股同步變 k 倍。
"""

SPLITS = {                           # 代號: [(第一個新股價的交易日, 股數倍數)]
    "5904": [("2026-08-10", 10)],    # 寶雅 720 → 79.2
    "6669": [("2026-09-02", 3)],     # 緯穎 7800 → 2610
}


def factor(code, d):
    """d 日的股數換成分割後基準要乘的倍數（股價則除以它）。"""
    f = 1
    for day, k in SPLITS.get(code, ()):
        if d < day:
            f *= k
    return f


def adjust_rows(code, rows):
    """institutional 單一個股 {日: row} → 換算成分割後基準（回傳新 dict）。"""
    out = {}
    for d, r in rows.items():
        f = factor(code, d)
        out[d] = r if f == 1 else dict(r, close=float(r["close"] or 0) / f, foreign=r["foreign"] * f,
                                       trust=r["trust"] * f, dealer=r["dealer"] * f)
    return out


def unexplained(rows):
    """超過漲跌停的日子 → [(日, 前收, 收盤)]。rows 要先過 adjust_rows，剩下的就是表裡沒有的。"""
    out, prev = [], None
    for d in sorted(rows):
        c = float(rows[d]["close"] or 0)
        if not c:
            continue
        if prev and not 0.895 <= c / prev <= 1.105:
            out.append((d, prev, c))
        prev = c
    return out


def notes(code, rows, start, end):
    """報告用的提醒：start~end（rows 已還原）用到的分割換算，以及沒登記的跳價。"""
    out = [f"※ {day} 股數×{k}（分割／大額配股）：之前的股數、股價已換算成之後的基準"
           for day, k in SPLITS.get(code, ()) if start < day]
    out += [f"⚠ {d} 收盤 {a:g} → {b:g} 超過漲跌停：可能是分割／除權／減資未登記（stock_splits.py），數字可能失真"
            for d, a, b in unexplained(rows) if start <= d <= end]
    return out
