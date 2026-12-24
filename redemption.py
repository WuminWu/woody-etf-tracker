"""
redemption.py
-------------
「ETF 在賣股，是被贖回逼的嗎？」— 全市場日報（daily_digest）與單檔日報（etf_reports）共用；
週報（weekly_digest）另用這裡的近兩個月淨贖回排行。

做法：同一段期間比「股票淨賣出（賣 − 買）」和「淨贖回金額」（單位數減少 × 淨值）。
只有真的從股票抽出來的錢能拿去付贖回款，所以贖回最多只能解釋 min(賣 − 買, 淨贖回)；
賣超裡超出的部分是經理人自己的決定。邊賣邊買（換股）不會被算成贖回。

  * 這是上限：贖回款若用手上現金付掉（00981A 12/07 單位 -1.3%、持股一張沒動），
    實際因贖回而賣的更少。
  * 另看近 WINDOW 個交易日累計，因為申贖與賣股可能差一兩天。
"""

import glob
import json
import os
from datetime import date, timedelta
from functools import lru_cache

import stock_splits
from market_utils import is_stock_code

WINDOW = 5              # 近幾個交易日（含當日）
MAX_SPAN_DAYS = 16      # 視窗基準日離當日超過幾個日曆天就不算（中間缺太多資料）
LIKELY = 0.7            # 贖回可解釋 ≥ 7 成 → 可能是贖回
PARTLY = 0.3
DIGEST_MIN_SELL = 5e8   # 全市場日報只列單日賣超 ≥ 5 億的 ETF
DIGEST_TOP = 5
RANK_MONTHS = 2         # 週報贖回排行看近幾個月
RANK_MIN_PCT = 1.0      # 單位數淨減少 ≥ 幾 % 才上榜
RANK_TOP = 10
STALE_DAYS = 10         # 最新資料比報告日舊這麼多天的 ETF 不排（爬蟲沒更新）


def redeem_amount(prev_units, units, mcap_yi):
    """期間淨贖回金額（元，正數）；申購或缺資料 → 0。units 單位是張、mcap_yi 是期末規模（億）。"""
    if not (prev_units and units and mcap_yi) or units >= prev_units:
        return 0.0
    return (prev_units - units) / units * mcap_yi * 1e8


def explained(sell, buy, redeem):
    """賣股金額中最多有多少可由贖回解釋（元）。sell、buy 都是正數。"""
    return max(0.0, min(redeem, sell - buy))


def share(sell, buy, redeem):
    """同上，換成占賣股金額的比例（0～1）。"""
    return explained(sell, buy, redeem) / sell if sell > 0 else 0.0


def verdict(s):
    return "可能是贖回" if s >= LIKELY else "部分可能是贖回" if s >= PARTLY else "經理人主動"


def snapshot_dates():
    return sorted(os.path.basename(f)[:10] for f in glob.glob("snapshots/????-??-??.json"))


@lru_cache(maxsize=16)
def read_snapshot(day):
    try:
        with open(f"snapshots/{day}.json", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _traded(prev_holdings, cur_holdings, prices, d0=None, d1=None):
    """兩期持股之間的 (賣出, 買進) 金額（元）。出清的股票快照裡會消失，用同日其他 ETF 的收盤價估。"""
    before = {h["code"]: h for h in prev_holdings}
    after = {h["code"]: h for h in cur_holdings}
    sell = buy = 0.0
    for code in before.keys() | after.keys():
        h0, h1 = before.get(code) or {}, after.get(code) or {}
        if h0.get("isFutures") or h1.get("isFutures") or not is_stock_code(code):
            continue
        was, price0 = h0.get("shares") or 0, h0.get("price") or 0
        if d0 and code in stock_splits.SPLITS:                # 配股／分割不是買賣
            price0 /= stock_splits.ratio(code, d0, d1)
            was = stock_splits.rebase(code, was, d0, d1, h1.get("shares") or None)
        diff = (h1.get("shares") or 0) - was
        value = diff * (h1.get("price") or prices.get(code) or price0)
        if value < 0:
            sell -= value
        else:
            buy += value
    return sell, buy


def recent(etf, day, sell_today, buy_today, units, mcap_yi, dates=None, read=None):
    """近 WINDOW 個交易日（含 day）的 (賣股金額, 買股金額, 淨贖回金額)；歷史不足回 None。
    day 之前取 WINDOW 份有這檔的快照：最舊那份當單位數基準，其餘逐日比出賣股金額，再加當日。"""
    dates = snapshot_dates() if dates is None else dates
    read = read or read_snapshot
    blocks = []     # 新 → 舊
    for d in reversed(dates):
        if d >= day:
            continue
        snap = read(d)
        if etf in snap:
            blocks.append((d, snap))
            if len(blocks) == WINDOW:
                break
    if len(blocks) < WINDOW:
        return None
    if (date.fromisoformat(day) - date.fromisoformat(blocks[-1][0])).days > MAX_SPAN_DAYS:
        return None
    blocks.reverse()
    sell, buy = sell_today, buy_today
    for (d0, before), (d1, after) in zip(blocks, blocks[1:]):
        prices = {h["code"]: h["price"] for blk in after.values()
                  for h in blk.get("holdings", []) if (h.get("price") or 0) > 0}
        s, b = _traded(before[etf].get("holdings", []), after[etf].get("holdings", []), prices, d0, d1)
        sell, buy = sell + s, buy + b
    base_units = blocks[0][1][etf].get("meta", {}).get("totalShares")
    return sell, buy, redeem_amount(base_units, units, mcap_yi)


def etf_line(sell, buy, redeem, window=None):
    """單檔日報的一行。"""
    s = share(sell, buy, redeem)
    text = f"🔎 贖回最多能解釋今日賣超的 {s:.0%} → {verdict(s)}"
    if window:
        s5 = share(*window)
        text += f"；近{WINDOW}日賣超 {window[0] / 1e8:.1f}億，贖回最多 {s5:.0%} → {verdict(s5)}"
    return text


def digest_lines(rows, dates=None, read=None):
    """全市場日報的區塊。rows: [(etf, 資料日, 當日賣超元, 當日買超元, 當日淨贖回元, 單位張數, 規模億)]。"""
    big = sorted((r for r in rows if r[2] >= DIGEST_MIN_SELL), key=lambda r: (-r[2], r[0]))[:DIGEST_TOP]
    if not big:
        return []
    lines = ["🔎 大賣的 ETF 是被贖回逼的嗎？（贖回 %＝最多能解釋幾成賣超）"]
    for etf, day, sell, buy, redeem, units, mcap in big:
        s = share(sell, buy, redeem)
        text = f"- {etf} 今日賣 {sell / 1e8:.1f}億（贖回 {s:.0%}）"
        window = recent(etf, day, sell, buy, units, mcap, dates, read) if day else None
        if window:
            s = share(*window)      # 有累計值就以累計下結論（較不受申贖與賣股的時間差影響）
            text += f"｜近{WINDOW}日 {window[0] / 1e8:.1f}億（贖回 {s:.0%}）"
        lines.append(f"{text}→ {verdict(s)}")
    return lines


def _months_before(day, months):
    y, m = day.year, day.month - months
    if m <= 0:
        y, m = y - 1, m + 12
    return date(y, m, min(day.day, 28))


def ranking(as_of, codes, dates=None, read=None):
    """截至 as_of、近 RANK_MONTHS 個月單位數淨減少的 ETF，比例由高到低。
    回傳 [(etf, 變動%（負）, 淨贖回金額元, 起算日, 是否未滿期間, 目前規模億)]。
    起算日＝目標日（含）以前最後一份快照；沒有就用最早那份並標未滿期間。
    金額逐日用當天淨值算（單位數增減 × 淨值），中間的申購會抵銷。"""
    dates = snapshot_dates() if dates is None else dates
    read = read or read_snapshot
    end = date.fromisoformat(as_of)
    target = _months_before(end, RANK_MONTHS)
    floor, target = (target - timedelta(days=16)).isoformat(), target.isoformat()
    series = {c: [] for c in codes}
    for d in dates:
        if not floor <= d <= as_of:
            continue
        snap = read(d)
        for c in codes:
            meta = (snap.get(c) or {}).get("meta") or {}
            if meta.get("totalShares"):
                series[c].append((d, meta["totalShares"], meta.get("totalMarketCap") or 0))
    out = []
    for c, rows in series.items():
        if not rows or (end - date.fromisoformat(rows[-1][0])).days > STALE_DAYS:
            continue
        before = [i for i, r in enumerate(rows) if r[0] <= target]
        rows = rows[before[-1] if before else 0:]
        pct = (rows[-1][1] / rows[0][1] - 1) * 100
        if pct > -RANK_MIN_PCT:
            continue
        amount = sum((a[1] - b[1]) / b[1] * b[2] * 1e8 for a, b in zip(rows, rows[1:]))
        out.append((c, pct, amount, rows[0][0], not before, rows[-1][2]))
    return sorted(out, key=lambda r: (r[1], r[0]))


def ranking_lines(rows, names):
    """週報區塊。"""
    if not rows:
        return []
    lines = [f"🏃 近 {RANK_MONTHS} 個月淨贖回排行（全部追蹤的主動 ETF；單位數減少 ≥{RANK_MIN_PCT:.0f}%）"]
    for i, (etf, pct, amount, since, short, mcap) in enumerate(rows[:RANK_TOP], 1):
        tail = f"，{since[5:].replace('-', '/')} 起＊" if short else ""
        lines.append(f"{i}. {etf} {names.get(etf, '')} {pct:.1f}%"
                     f"（贖回約 {amount / 1e8:.1f}億／規模 {mcap:,.1f}億{tail}）")
    if any(r[4] for r in rows[:RANK_TOP]):
        lines.append(f"＊資料不滿 {RANK_MONTHS} 個月，從標示日起算，不能和其他檔直接比")
    return lines
