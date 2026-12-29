# -*- coding: utf-8 -*-
"""
sitca_digest.py — 公會基金月持股有新月份時發一則 Telegram：一般基金加碼／減碼最多的股票。

    python sitca_digest.py            # 排程用：最新月份還沒發過才發（排在 stock_pages.py 後面）
    python sitca_digest.py --preview  # 只印出最新月份的內容，不發、不記

排序用金額＝張數增減 × 該月底收盤（股價漲跌不算進增減）。只算基金「前十大持股」，掉出前十大不等於賣光。
「月底後」是月報公布前這段時間的「投信扣 ETF」買賣超（stock/ 的每日資料），公布時月報已經舊了兩週。
發過的月份記在 last_sitca_digest.txt（進 git，換機不重發）。
"""
import argparse
import os
import sys

from dotenv import load_dotenv

import etf_registry
import stock_splits as ss
from non_active_flow import jload, say
from notify import send_telegram

ROOT = os.path.dirname(os.path.abspath(__file__))
MARKER = os.path.join(ROOT, "last_sitca_digest.txt")
TOP = 10
SPAN = 40           # stock/ 的 fl.a／fl.pa 對齊 days 的最後幾天（trust_view.SPAN）


def changes(funds, quotes):
    """→ [(金額變動億, 代號, 名稱, 張數變動, 前月基金數, 本月基金數)]。quotes＝{代號: (名稱, 月底收盤)}。"""
    months = sorted(funds["ends"])
    latest, prev = months[-1], months[-2]
    end = funds["ends"][latest]
    out = []
    for code, by in funds["stocks"].items():
        now, before = by.get(latest, [0, 0]), by.get(prev, [0, 0])
        d = now[0] - before[0]
        if not d or code not in quotes:
            continue
        name, close = quotes[code]
        amount = d / ss.factor(code, end) * close * 1000 / 1e8       # 張數是最新股數基準，換回月底當時的股數乘當時收盤
        out.append((amount, code, name, d, before[1], now[1]))
    return out


def after_month_end(code, end):
    """月底之後的一般基金淨買賣（張）→ (張, 資料到哪天)；沒有資料回 (None, None)。"""
    path = os.path.join(ROOT, "stock", f"{code[-2:]}.json")
    pack = jload(path) if os.path.exists(path) else {}
    page = (pack.get("stocks") or {}).get(code)
    if not page:
        return None, None
    fl = page.get("fl") or {}
    zero = [0] * SPAN
    days = pack["days"][-SPAN:]
    total = sum((t or 0) - a - p for day, t, a, p in zip(days, page["t"][-SPAN:], fl.get("a", zero), fl.get("pa", zero)) if day > end)
    return total, pack["date"]


def message(funds, quotes, after=after_month_end):
    months = sorted(funds["ends"])
    latest, prev = months[-1], months[-2]
    end = funds["ends"][latest]
    rows = changes(funds, quotes)
    buys = sorted((r for r in rows if r[0] > 0), reverse=True)[:TOP]
    sells = sorted(r for r in rows if r[0] < 0)[:TOP]
    until = None

    def line(i, r):
        nonlocal until
        amount, code, name, d, n0, n1 = r
        since, day = after(code, end)
        until = until or day
        tail = "" if since is None else f"｜月底後 {since:+,}"
        return f"{i}. {code} {name} {amount:+.1f}億（{d:+,}張，{n0}→{n1}檔）{tail}"

    lines = [f"📊 一般基金持股月報 {latest[:4]}/{int(latest[4:])}（公會前十大，比 {int(prev[4:])} 月）", "", "🟥 加碼最多"]
    lines += [line(i, r) for i, r in enumerate(buys, 1)] or ["（沒有）"]
    lines += ["", "🟩 減碼最多"]
    lines += [line(i, r) for i, r in enumerate(sells, 1)] or ["（沒有）"]
    lines += ["", "只算基金前十大持股，掉出前十大不等於賣光。"]
    if until:
        lines.append(f"月底後＝{end[5:].replace('-', '/')} 之後到 {until[5:].replace('-', '/')} 的投信扣 ETF 買賣超（張）。")
    lines.append(etf_registry.site_link(tab="search"))
    return "\n".join(lines)


def quotes_on(day):
    st = jload(os.path.join(ROOT, "institutional", f"{day}.json"))["stocks"]
    i, n, c = (st["fields"].index(k) for k in ("code", "name", "close"))
    return {r[i]: (r[n], float(r[c])) for r in st["rows"] if r[c]}


def main(argv=None):
    ap = argparse.ArgumentParser(description="公會基金月持股摘要 → Telegram")
    ap.add_argument("--preview", action="store_true", help="只印出，不發、不記")
    a = ap.parse_args(argv)
    path = os.path.join(ROOT, "sitca_funds.json")
    funds = jload(path) if os.path.exists(path) else {}
    if len(funds.get("ends", {})) < 2:
        say("公會摘要：資料不足兩個月")
        return 0
    latest = max(funds["ends"])
    sent = ""
    if os.path.exists(MARKER):
        with open(MARKER, encoding="utf-8") as f:
            sent = f.read().strip()
    if latest <= sent and not a.preview:
        say(f"公會摘要：{latest} 已發過")
        return 0
    text = message(funds, quotes_on(funds["ends"][latest]))
    if a.preview:
        say(text)
        return 0
    load_dotenv(os.path.join(ROOT, ".env"))
    if not send_telegram(text):
        say("公會摘要：Telegram 沒發成功，下一輪重試")
        return 1
    with open(MARKER, "w", encoding="utf-8") as f:
        f.write(latest)
    say(f"公會摘要：{latest} 已發送")
    return 0


if __name__ == "__main__":
    sys.exit(main())
