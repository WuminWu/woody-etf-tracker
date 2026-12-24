# -*- coding: utf-8 -*-
"""
stock_splits.py — 配股／分割／面額變更／減資的股數換算。

跨過這些日子比兩天的持股時，舊股數要先換成新基準，否則會被當成大買大賣
（緯穎 9/2 配股後，網頁顯示 00981A「加碼 112 億」、估成本高估約一倍，實際一股都沒買）。

倍數表 stock_splits.json 由 sync_corp_actions.py 每天從官方公告同步（排程在爬蟲之前跑），
不用手動維護；官方漏掉的可以直接加進 json，同步不會刪掉。
分析腳本遇到超過漲跌停、表裡又沒有的跳價會印 ⚠。
"""
import json
import math
import os
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(ROOT, "stock_splits.json")
LAG_DAYS = 7          # 海外持股最晚幾天內才換成新股數（實測 1 個交易日，跨週末／假日抓寬）


def load(path=TABLE):
    """{代號: [(第一個新股數基準的日期, 股數倍數)]}；沒有檔案回空表。"""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return {}
    return {c: [(d, r) for d, r in v] for c, v in doc.get("actions", {}).items()}


SPLITS = load()


def factor(code, d):
    """d 日的股數換成最新基準要乘的倍數（股價則除以它）。"""
    f = 1
    for day, k in SPLITS.get(code, ()):
        if d < day:
            f *= k
    return f


def ratio(code, d0, d1):
    """d0 的股數要乘多少才是 d1 的基準；期間沒有公司行為＝1。"""
    a, b = factor(code, d0), factor(code, d1)
    return 1 if a == b else a / b


def applied_ratio(code, d0, d1, prev=None, now=None):
    """d0 的股數要乘多少，才和 d1 那天「持股資料」同一個基準。

    台股：公告日一到各家持股就是新股數 → 照日期（含當天有買賣的）。
    海外（代號像 '285A JP'）：有的投信晚一天才換（00997A、00412A 實測）→ 看實際股數像哪一邊；
    照日期硬換會先造出假減碼、隔天再一次假加碼。
    """
    r = ratio(code, d0, d1)
    if " " not in code or not prev or not now or prev < 0 or now < 0:
        return r
    off = lambda k: abs(math.log(now / prev / k))
    if r != 1:                                   # 公告日落在兩份資料之間
        return r if off(r) < off(1) else 1
    start = (date.fromisoformat(d0) - timedelta(days=LAG_DAYS)).isoformat()
    late = ratio(code, start, d0)                # 公告日在更早、到 d1 才反映：要幾乎剛好才算
    return late if late != 1 and off(late) < 0.005 else 1


def is_dust(code, delta, shares):
    """換算零頭：倍數是四捨五入過的（緯穎 2.9828），幾股到幾百股的差不是交易。"""
    return code in SPLITS and abs(delta) < max(2, min(1000, abs(shares) * 5e-5))


def rebase(code, shares, d0, d1, now=None):
    """d0 的股數換成 d1 的基準（畸零股捨去）。now＝d1 的實際股數：只差零頭就當沒動。"""
    r = applied_ratio(code, d0, d1, shares, now)
    if r == 1:
        return shares
    adj = int(shares * r + 1e-6)
    if now is not None and is_dust(code, now - adj, adj):
        return now
    return adj


def rebase_holdings(prev, prev_date, date, today):
    """前一份持股清單換成 date 的基準。沒有公司行為的列原樣沿用。"""
    if not prev_date or not SPLITS:
        return prev
    now = {str(h.get("code")): h.get("shares") for h in today}
    out = []
    for h in prev:
        code, sh = str(h.get("code")), h.get("shares") or 0
        adj = rebase(code, sh, prev_date, date, now.get(code)) if code in SPLITS else sh
        out.append(h if adj == sh else dict(h, shares=adj))
    return out


def adjust_rows(code, rows):
    """institutional 單一個股 {日: row} → 換算成最新基準（回傳新 dict）。"""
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
    """報告用的提醒：start~end（rows 已還原）用到的換算，以及沒登記的跳價。"""
    out = [f"※ {day} 股數×{k:g}（配股／分割／減資）：之前的股數、股價已換算成之後的基準"
           for day, k in SPLITS.get(code, ()) if start < day <= end]
    out += [f"⚠ {d} 收盤 {a:g} → {b:g} 超過漲跌停：可能有公司行為沒登記（stock_splits.json），數字可能失真"
            for d, a, b in unexplained(rows) if start <= d <= end]
    return out
