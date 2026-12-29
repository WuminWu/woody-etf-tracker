# -*- coding: utf-8 -*-
"""
sitca_funds.py — 一般共同基金（不含 ETF）每月持有每檔台股多少 → sitca_funds.json。

一般基金不公布每日持股，官方能拿到的是投信投顧公會「基金每月持股前十大」（IN2629，次月第 10 個營業日左右公布）。
按基金類型查一次就拿到該類所有基金的前十大，合起來就是每檔股票「被哪些基金列進前十大、共幾張」。
沒列進前十大的部位看不到，所以是**下限**；月底之後的變化由 trust_view.py 用「投信扣 ETF」的買賣超接上。

    python sitca_funds.py              # 排程用：有新月份才抓（平常只查一次月份清單）
    python sitca_funds.py --stock 6223 # 印某檔歷月張數、主要持有基金與上月變動
    python sitca_funds.py --refresh    # 重抓最新兩個月

張數＝持股金額 ÷ 月底收盤（institutional/），換算配股／分割。抓不到或筆數異常就保留舊檔。
"""
import argparse
import html
import json
import os
import re
import sys
from html.parser import HTMLParser

import requests

import stock_splits as ss
from non_active_flow import jload, say

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "sitca_funds.json")
URL = "https://www.sitca.org.tw/ROC/Industry/IN2629.aspx"
FORM = "ctl00$ContentPlaceHolder1$"
# 會買台股、又不是 ETF 的類型：國內／跨國股票型、平衡型、指數型、多重資產
CLASSES = ("AA1", "AA2", "AB1", "AB2", "AI1", "AJ1", "AJ2")
KEEP = 12           # 保留幾個月
TOP = 5             # 最新月份每檔股票列幾檔主要持有基金
MOVES = 6           # 最新月份每檔股票列幾檔「比前月變動最多」的基金
MIN_FUNDS = 150     # 一個月抓到的基金少於這個數＝網站改版或回傳不完整，不採用


# ---------------- 公會網頁（ASP.NET viewstate） ----------------
def hidden(text):
    out = {}
    for tag in re.findall(r'<input[^>]*type="hidden"[^>]*>', text):
        n, v = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
        if n:
            out[n.group(1)] = html.unescape(v.group(1)) if v else ""
    return out


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.tr, self.td = [], None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr":
            self.tr = []
        elif tag in ("td", "th") and self.tr is not None:
            self.td = ["", int(a.get("rowspan") or 1), int(a.get("colspan") or 1)]

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.td is not None:
            self.tr.append((" ".join(self.td[0].split()), self.td[1], self.td[2]))
            self.td = None
        elif tag == "tr" and self.tr:
            self.rows.append(self.tr)
            self.tr = None

    def handle_data(self, data):
        if self.td is not None:
            self.td[0] += data


def table_rows(text):
    """展開 rowspan／colspan 後的資料列。"""
    p = Tables()
    p.feed(text)
    span, out = {}, []
    for tds in p.rows:
        cells, col, k = [], 0, 0
        while k < len(tds) or col in span:
            if col in span:
                val, left = span[col]
                cells.append(val)
                if left <= 1:
                    del span[col]
                else:
                    span[col] = (val, left - 1)
                col += 1
                continue
            val, rs, cs = tds[k]
            k += 1
            for _ in range(cs):
                cells.append(val)
                if rs > 1:
                    span[col] = (val, rs - 1)
                col += 1
        out.append(cells)
    return out


def parse_row(r):
    """資料列 → (基金, 代號, 金額)；不是持股列回 None。用金額欄的位置往回找代號。"""
    i = next((i for i, c in enumerate(r) if i >= 3 and re.fullmatch(r"\d{1,3}(,\d{3})+", c)), None)
    if i is None:
        return None
    fund = re.split(r"[(（]", r[0])[0].strip()          # 去掉「(本基金之配息來源…)」
    return fund, r[i - 2], int(r[i].replace(",", ""))


def month_list(session):
    text = session.get(URL, timeout=60).text
    sel = re.search(r"<select[^>]*ddlQ_YM[^>]*>(.*?)</select>", text, re.S).group(1)
    return sorted(re.findall(r'value="(\d{6})"', sel)), text


def fetch_month(session, ym):
    """該月所有類型的持股列 [(基金, 代號, 金額)]。"""
    out = []
    for cls in CLASSES:
        _, text = month_list(session)
        sel = {FORM + "ddlQ_YM": ym, FORM + "rdo1": "rbClass", FORM + "ddlQ_Class": cls}
        # 換年月是 AutoPostBack：要先送一次，否則舊月份會靜默退回「公司」模式
        r = session.post(URL, data={**hidden(text), **sel, "__EVENTTARGET": FORM + "ddlQ_YM"}, timeout=120)
        r = session.post(URL, data={**hidden(r.text), **sel, "__EVENTTARGET": "", FORM + "BtnQuery": "查詢"}, timeout=120)
        r.raise_for_status()
        out += [x for row in table_rows(r.text) if (x := parse_row(row))]
    return out


# ---------------- 換算與彙整 ----------------
def month_close(ym):
    """(月底交易日, {代號: 收盤})；institutional/ 沒有那個月回 None。"""
    folder = os.path.join(ROOT, "institutional")
    files = sorted(n for n in os.listdir(folder) if n.startswith(f"{ym[:4]}-{ym[4:]}-") and n.endswith(".json"))
    if not files:
        return None
    st = jload(os.path.join(folder, files[-1]))["stocks"]
    i, c = st["fields"].index("code"), st["fields"].index("close")
    return files[-1][:-5], {r[i]: float(r[c]) for r in st["rows"] if r[c]}


def summarize(rows, day, closes):
    """[(基金, 代號, 金額)] → {代號: {基金: 張}}（只收台股普通股，張數換成最新股數基準）。"""
    out = {}
    for fund, code, amount in rows:
        px = closes.get(code)
        if not px or not re.fullmatch(r"\d{4}", code):
            continue
        funds = out.setdefault(code, {})
        funds[fund] = funds.get(fund, 0) + amount / px / 1000 * ss.factor(code, day)
    return out


def fund_moves(now, before):
    """兩個月的 {基金: 張} → 變動最多的 [[基金, 前月或 None, 本月或 None]]。None＝那個月沒列進前十大（不等於沒持有）。"""
    diff = {f: now.get(f, 0) - before.get(f, 0) for f in {*now, *before}}
    return [[f, round(before[f]) if f in before else None, round(now[f]) if f in now else None]
            for f in sorted(diff, key=lambda f: (-abs(diff[f]), f))[:MOVES] if round(diff[f])]


def build(by_month):
    """{月: (月底日, {代號: {基金: 張}})} → 存檔格式。"""
    months = sorted(by_month)
    stocks, top = {}, {}
    for ym in months:
        for code, funds in by_month[ym][1].items():
            stocks.setdefault(code, {})[ym] = [round(sum(funds.values())), len(funds)]
    latest, prev = months[-1], by_month[months[-2]][1] if len(months) > 1 else {}
    for code, funds in by_month[latest][1].items():
        before = prev.get(code, {})
        top[code] = [[f, round(n), round(before[f]) if f in before else None]
                     for f, n in sorted(funds.items(), key=lambda kv: -kv[1])[:TOP]]
    now = by_month[latest][1]
    moves = {code: m for code in {*now, *prev} if (m := fund_moves(now.get(code, {}), prev.get(code, {})))} if prev else {}
    return {"ends": {ym: by_month[ym][0] for ym in months}, "stocks": stocks, "top": top, "moves": moves}


def main(argv=None):
    ap = argparse.ArgumentParser(description="公會基金月持股前十大 → sitca_funds.json")
    ap.add_argument("--months", type=int, default=KEEP, help="第一次建檔往回抓幾個月")
    ap.add_argument("--stock", help="只印某檔（不連網）")
    ap.add_argument("--refresh", action="store_true", help="重抓最新兩個月")
    a = ap.parse_args(argv)
    old = jload(OUT) if os.path.exists(OUT) else None
    if a.stock:
        for ym, (lots, n) in ((old or {}).get("stocks", {}).get(a.stock) or {}).items():
            say(f"{ym}　{lots:,} 張　{n} 檔基金")
        for fund, lots, before in (old or {}).get("top", {}).get(a.stock, []):
            say(f"  {fund}　{lots:,}（前月 {'—' if before is None else format(before, ',')}）")
        say("最新月份比前月變動最多：")
        for fund, before, now in (old or {}).get("moves", {}).get(a.stock, []):
            say(f"  {fund}　{'未進前十大' if before is None else format(before, ',')} → {'掉出前十大' if now is None else format(now, ',')}")
        return 0

    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0"
    have = set((old or {}).get("ends", {}))
    if a.refresh and have:
        have.discard(max(have))
    avail, _ = month_list(session)
    want = [ym for ym in avail[-a.months:] if ym not in have and month_close(ym)]
    if not want:
        say(f"公會基金持股：沒有新月份（已有到 {max(have) if have else '—'}）")
        return 0

    # 已存的月份只留彙總張數；主要持有基金要和前一個月比，所以把前一個月也重抓
    latest = max(want + list(have))
    if latest in want:
        before = [ym for ym in avail if ym < latest]
        if before and before[-1] not in want and month_close(before[-1]):
            want.append(before[-1])
    got, counts = {}, dict((old or {}).get("funds", {}))
    for ym in sorted(want):
        rows = fetch_month(session, ym)
        funds = {f for f, _, _ in rows}
        need = max([MIN_FUNDS] + [round(n * .9) for m, n in sorted(counts.items()) if m < ym][-1:])   # 剛公布時可能還沒傳齊
        if len(funds) < need:
            say(f"公會 {ym} 只抓到 {len(funds)} 檔基金（應有 {need} 以上），不採用")
            continue
        day, closes = month_close(ym)
        got[ym], counts[ym] = (day, summarize(rows, day, closes)), len(funds)
        say(f"公會 {ym}：{len(funds)} 檔基金、{len(got[ym][1])} 檔股票")
    if not got:
        return 1
    new = build(got)
    if old:
        ends = {**old["ends"], **new["ends"]}
        keep = sorted(ends)[-KEEP:]
        stocks = {}
        for src in (old["stocks"], new["stocks"]):
            for code, m in src.items():
                stocks.setdefault(code, {}).update(m)
        new = {"ends": {k: ends[k] for k in keep},
               "stocks": {c: {k: m[k] for k in keep if k in m} for c, m in stocks.items() if any(k in m for k in keep)},
               **{k: new[k] if max(got) == keep[-1] else old.get(k, {}) for k in ("top", "moves")}}
    new["funds"] = {ym: n for ym, n in counts.items() if ym in new["ends"]}
    body = json.dumps(new, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(body + "\n")
    os.replace(tmp, OUT)
    say(f"sitca_funds.json：{len(new['ends'])} 個月、{len(new['stocks'])} 檔股票、{os.path.getsize(OUT) / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
