# -*- coding: utf-8 -*-
"""
buyback.py — 庫藏股（上市櫃公司買回自己股份）：歷史資料庫＋網頁「庫藏股」分頁的資料。

    python buyback.py                      # 更新（查今年＋去年），有變才改寫
    python buyback.py --backfill           # 從 2000 年整批重抓（54 次查詢，約 1 分鐘）
    python buyback.py 2474                 # 印某檔的庫藏股歷史
    python buyback.py --asof 2026-06-30    # 印那一天「已公告、還在買回期間」的清單（回測、選股用）

給其他程式用：
    import buyback
    buyback.active_on("2026-06-30")        # → {代號: [案件, …]}，只含那天已經公告的，沒有偷看未來

資料來源：公開資訊觀測站「庫藏股統計彙總表」t35sc09（用董事會決議日查，2000-08 起）；
執行中的進度取自「買回達一定標準資料」t35sb01：公司買滿股本 2% 或 3 億元才需要申報，
所以多數執行中的案件查不到進度，這是制度如此，不是漏抓。

輸出
  buyback_history.json  全部案件（一案一列；網頁查歷史時才載入）。只增不刪：官方清單會拿掉已下市的
                        公司，這裡留著，之後回測才不會只剩活下來的。
  buyback.json          正在實施的案件＋現價、現有主動 ETF 持股等，網頁開分頁時載入。

一案的唯一鍵＝代號＋董事會決議日＋目的（同一天可以有兩案、目的不同；5,883 筆實測無重複）。
"""
import argparse
import glob
import json
import os
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import requests

import stock_splits as ss
from sync_corp_actions import roc_date

ROOT = os.path.dirname(os.path.abspath(__file__))
HISTORY = os.path.join(ROOT, "buyback_history.json")
OUT = os.path.join(ROOT, "buyback.json")
URL = "https://mopsov.twse.com.tw/mops/web/"
UA = {"User-Agent": "Mozilla/5.0"}
FIRST_YEAR = 2000
DELAY = 0.5           # 每條連線兩次查詢之間
WORKERS = 3
PURPOSE = {1: "轉讓員工", 2: "股權轉換", 3: "註銷"}

# 資料庫一列的欄位；最後 5 欄執行完畢才有值（執行中＝null）
COLS = ["code", "name", "mkt", "board", "purpose", "shares", "lo", "hi", "start", "end",
        "done", "bought", "used", "amount", "avg", "pctCap"]
#  mkt 0 上市 1 上櫃；shares/bought/used 單位股（used＝已註銷或轉讓）；amount 元；pctCap＝買回佔已發行 %


# ── 抓取與解析 ──────────────────────────────────────────────
def _num(s, cast=float):
    s = s.replace(",", "")
    return cast(float(s)) if s else None


def _cells(tr):
    return [re.sub(r"<[^>]+>|&nbsp;|\s+", "", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]


def parse_programs(html, mkt):
    """彙總表 HTML → 案件清單（dict，鍵同 COLS）。"""
    out = []
    for tr in re.findall(r"<tr.*?</tr>", html, re.S | re.I):
        c = _cells(tr)
        if len(c) != 20 or not re.fullmatch(r"\d{2,3}/\d\d/\d\d", c[3]):
            continue
        lo, hi = sorted((_num(c[7]), _num(c[8])))        # 早年有幾筆上下限填反
        done = c[11] == "Y"
        out.append(dict(zip(COLS, [
            c[1], c[2], mkt, roc_date(c[3]), int(c[4]), _num(c[6], int), lo, hi,
            roc_date(c[9]), roc_date(c[10]), int(done),
            _num(c[13], int) if done else None, _num(c[14], int) if done else None,
            _num(c[16], int) if done else None, _num(c[17]) if done else None,
            _num(c[18]) if done else None])))
    return out


def parse_progress(html, start, end):
    """「買回達一定標準」明細 → 這一案最新的 {date, bought, amount, pctCap}；沒申報過回 None。

    這頁列的是公司歷來所有案件，用「達標買回日落在買回期間內」挑出這一案。
    """
    rows = []
    for tr in re.findall(r"<tr.*?</tr>", html, re.S | re.I):
        c = _cells(tr)
        if len(c) >= 9 and re.fullmatch(r"\d{2,3}/\d\d/\d\d", c[3]) and start <= roc_date(c[3]) <= end:
            rows.append((roc_date(c[3]), _num(c[7], int) or 0, _num(c[5], int) or 0, _num(c[8].rstrip("%"))))
    if not rows:
        return None
    rows.sort()
    return {"date": rows[-1][0], "bought": max(r[1] for r in rows),
            "amount": sum(r[2] for r in rows), "pctCap": rows[-1][3]}


def _post(path, data, ok):
    err = None
    for k in range(2):                               # 一天會跑 10 輪，這輪抓不到就等下一輪
        try:
            r = requests.post(URL + path, data=data, headers=UA, timeout=20)
            r.encoding = "utf-8"
            if r.ok and ok(r.text):
                return r.text
            err = f"HTTP {r.status_code}，內容不是預期的頁面"
        except requests.RequestException as e:
            err = type(e).__name__
        time.sleep(3 * (k + 1))
    raise RuntimeError(f"{path} 查詢失敗：{err}")


def fetch_year(year, mkt):
    y = year - 1911
    html = _post("ajax_t35sc09", {
        "encodeURIComponent": 1, "step": 1, "firstin": 1, "off": 1, "RD": 1,
        "TYPEK": "otc" if mkt else "sii", "d1": f"{y}0101", "d2": f"{y}1231",
    }, lambda t: "彙總統計表" in t or "查無" in t)
    time.sleep(DELAY)
    return parse_programs(html, mkt)


def fetch_progress(p):
    html = _post("ajax_t35sb01", {
        "colorchg": 1, "step": 2, "firstin": "true",
        "TYPEK": "otc" if p["mkt"] else "sii", "co_id": p["code"],
    }, lambda t: "達一定標準" in t)
    time.sleep(DELAY)
    return parse_progress(html, p["start"], p["end"])


# ── 歷史資料庫 ──────────────────────────────────────────────
def key(p):
    return p["code"], p["board"], p["purpose"]


def load_history(path=None):
    try:
        with open(path or HISTORY, encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return []
    return [dict(zip(d["cols"], r)) for r in d["rows"]]


def merge(old, fresh, years):
    """把 years 這幾年重抓的結果併進資料庫。

    官方清單消失的案件：同一家公司、同一個起始日有新的案件頂上（公司更正了決議日或目的）→ 換掉；
    其他（公司下市櫃）→ 留著。重抓的筆數明顯變少時視為頁面異常，直接報錯、不動資料庫。
    """
    in_range = [p for p in old if int(p["board"][:4]) in years]
    if len(fresh) < 0.9 * len(in_range):
        raise RuntimeError(f"官方回傳 {len(fresh)} 筆，資料庫同期有 {len(in_range)} 筆，少太多，不更新")
    db = {key(p): p for p in old}
    new = {key(p): p for p in fresh}
    replaced = {(p["code"], p["start"]) for k, p in new.items() if k not in db}
    for p in in_range:
        if key(p) not in new and (p["code"], p["start"]) in replaced:
            del db[key(p)]
    db.update(new)
    return sorted(db.values(), key=lambda p: (p["board"], p["code"], p["purpose"]))


def _write(path, text):
    """內容沒變就不寫，避免排程每輪都產生 commit。"""
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except FileNotFoundError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)
    return True


def dump_history(rows):
    body = ",\n".join(json.dumps([p[c] for c in COLS], ensure_ascii=False, separators=(",", ":")) for p in rows)
    return '{"cols":' + json.dumps(COLS) + ',"rows":[\n' + body + "\n]}\n"


# ── 查詢 ────────────────────────────────────────────────────
def is_active(p, day):
    """那天還在買回期間、而且沒有提前結案。

    done 是「現在」的狀態：回頭看過去的日子時不能用它，否則等於偷看未來，所以只在 day 是最新一天時才參考。
    """
    return p["board"] <= day <= p["end"]


def active_on(day, rows=None):
    """{代號: [案件, …]}：day 當天已經決議公告、買回期間還沒結束的案件（回測用，不參考事後結果）。

    決議日當天通常是收盤後才公告，回測請從下一個交易日起算。
    """
    out = defaultdict(list)
    for p in rows if rows is not None else load_history():
        if is_active(p, day):
            out[p["code"]].append(p)
    return dict(out)


def track_record(rows, code, before=None):
    """這家公司以前說到做到的程度：(已結案次數, 平均執行率%)；執行率＝實際買回 ÷ 預定。

    before（回測用）：只算那天以前就期滿的案件。提前買滿的案件查不到結案日，寧可少算，不偷看未來。
    """
    r = [min(p["bought"] / p["shares"], 1) * 100 for p in rows
         if p["code"] == code and p["done"] and p["shares"] and (before is None or p["end"] < before)]
    return len(r), round(sum(r) / len(r)) if r else None


# ── 網頁資料：正在實施的案件 ────────────────────────────────
def _jload(path, default=None):
    try:
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def issued_shares():
    """{代號: 發行股數}，一週抓一次（證交所／櫃買 OpenAPI），抓不到就沿用上一份。"""
    path = os.path.join(ROOT, "price_cache", "issued_shares.json")
    old = _jload(path, {})
    if old and old["date"] > (date.today() - timedelta(days=7)).isoformat():
        return old["shares"]
    try:
        from trust_holding_rank import universe
        shares = {c: v["shares"] for c, v in universe().items()}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _write(path, json.dumps({"date": date.today().isoformat(), "shares": shares}))
        return shares
    except Exception as e:
        print(f"  發行股數抓取失敗（{type(e).__name__}），沿用上一份")
        return (old or {}).get("shares", {})


def closes(codes, since):
    """{日期: {代號: 收盤}}，讀 institutional/（全市場官方收盤，不連網）。"""
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "institutional", "20*.json"))):
        d = os.path.basename(path)[:10]
        if d < since:
            continue
        rows = ((_jload(path) or {}).get("stocks") or {}).get("rows") or []
        day = {r[0]: r[3] for r in rows if r[0] in codes and r[3]}
        if day:
            out[d] = day
    return out


def etf_changes():
    """逐份走過 snapshots/ → (ETF, 日期, 持有的代號集合, {代號: 增減股數} 或 None)。

    None＝這檔 ETF 的第一份，是建倉基準、不算加碼。
    快照只列還持有的股票，當天整檔賣光的不在裡面，要拿前一份來比才看得到：
    2026-12-25 以前沒補這段，台塑被兩檔 ETF 賣光 1,609 張，顯示的增減卻是 0。
    """
    prev = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "snapshots", "20*.json"))):
        d = os.path.basename(path)[:10]
        for etf, e in (_jload(path) or {}).items():
            now = {h["code"]: h["shares"] for h in e.get("holdings") or [] if (h.get("shares") or 0) > 0}
            if not now:
                continue
            diff = None
            if etf in prev:
                d0, had = prev[etf]
                diff = {h["code"]: h["diffShares"] for h in e["holdings"] if h.get("diffShares")}
                diff.update({c: -ss.rebase(c, n, d0, d) for c, n in had.items() if c not in now})
            prev[etf] = d, now
            yield etf, d, set(now), diff


def etf_view(codes, days=20):
    """{代號: [幾檔主動 ETF 持有, 近 20 個交易日合計增減股數]}。"""
    hold, net = defaultdict(set), defaultdict(int)
    for path in glob.glob(os.path.join(ROOT, "data_00*A.json")):
        d = _jload(path) or {}
        for h in d.get("holdings") or []:
            # 權重 0.00% 的是賣剩的零頭（例：00991A 的可成 1 張），不算持有
            if h.get("code") in codes and (h.get("shares") or 0) > 0 and (h.get("todayWeight") or 0) > 0:
                hold[h["code"]].add(os.path.basename(path)[5:-5])
    recent = {os.path.basename(f)[:10] for f in sorted(glob.glob(os.path.join(ROOT, "snapshots", "20*.json")))[-days:]}
    for _, d, _, diff in etf_changes():
        if diff and d in recent:
            for c, n in diff.items():
                if c in codes:
                    net[c] += n
    return {c: [len(hold[c]), int(net[c])] for c in codes}


ACTIVE_COLS = ["code", "name", "mkt", "purpose", "board", "start", "end", "shares", "pctPlan", "lo", "hi",
               "close", "since", "cost", "etfs", "etfNet", "trustChg", "histN", "histRate", "progress"]
#  pctPlan 預定買回佔股本 %；since 決議日收盤以來漲跌 %；cost 以現價買滿要多少錢（億）；
#  etfNet 主動 ETF 近 20 日增減（張）；trustChg 投信持股比例近 20 日增減（百分點）；
#  histN/histRate 過去結案次數與平均執行率 %；progress {date, bought, amount, pctCap} 或 null


def build_active(rows, today, progress):
    active = [p for p in rows if not p["done"] and is_active(p, today)]
    codes = {p["code"] for p in active}
    issued, etf = issued_shares(), etf_view(codes)
    px = closes(codes, (date.fromisoformat(min([p["board"] for p in active] or [today])) - timedelta(days=14)).isoformat())
    days = sorted(px)
    trust = {r[0]: r[6] for r in (_jload("trust_holding.json") or {}).get("rows") or []}
    out = []
    for p in active:
        c = p["code"]
        last = next((d for d in reversed(days) if c in px[d]), None)
        base = next((d for d in reversed(days) if d <= p["board"] and c in px[d]), None)
        close = px[last][c] if last else None
        since = None
        if base and last > base:
            since = round((close * ss.ratio(c, base, last) / px[base][c] - 1) * 100, 1)
        n, rate = track_record(rows, c)
        out.append([c, p["name"], p["mkt"], p["purpose"], p["board"], p["start"], p["end"], p["shares"],
                    round(p["shares"] / issued[c] * 100, 2) if issued.get(c) else None, p["lo"], p["hi"],
                    close, since, round(p["shares"] * close / 1e8, 2) if close else None,
                    etf[c][0], round(etf[c][1] / 1000), trust.get(c), n, rate,
                    progress.get("|".join(map(str, key(p))))])
    return {"priceDate": days[-1] if days else None, "cols": ACTIVE_COLS, "rows": out}


def needs_progress(p, issued, close):
    """買滿也到不了申報門檻（股本 2% 或 3 億元）的案件不必查進度。股價沒資料時用區間上限估。"""
    cap = issued.get(p["code"])
    return bool(cap and p["shares"] >= 0.02 * cap) or p["shares"] * (close * 1.2 if close else p["hi"]) >= 3e8


def update_progress(rows, today, old):
    """執行中大案的進度，一天查一次；同一家公司同時有兩案時分不出是哪一案，不標。"""
    prev = old.get("progressRaw") or {}
    if old.get("progressDate") == today:
        return prev, today
    active = [p for p in rows if not p["done"] and is_active(p, today) and p["start"] <= today]
    n = defaultdict(int)
    for p in active:
        n[p["code"]] += 1
    issued = issued_shares()
    px = closes(set(n), (date.fromisoformat(today) - timedelta(days=14)).isoformat())
    last = {c: v for d in sorted(px) for c, v in px[d].items()}
    todo = [p for p in active if n[p["code"]] == 1 and needs_progress(p, issued, last.get(p["code"]))]
    failed = []

    def one(p):
        k = "|".join(map(str, key(p)))
        if len(failed) >= 3:                         # 網站在擋，剩下的先不查，沿用上次的結果
            return k, prev.get(k)
        try:
            return k, fetch_progress(p)
        except RuntimeError as e:
            failed.append(str(e))
            return k, prev.get(k)

    with ThreadPoolExecutor(WORKERS) as ex:
        out = {k: v for k, v in ex.map(one, todo) if v}
    print(f"  進度：查 {len(todo)} 案，{len(out)} 案已達申報門檻" + (f"；{len(failed)} 案查詢失敗，下一輪再試" if failed else ""))
    return out, old.get("progressDate") if failed else today


# ── 主流程 ──────────────────────────────────────────────────
def update(years, today):
    old = load_history()
    if not old and len(years) < 5:
        raise RuntimeError("沒有 buyback_history.json，請先跑 python buyback.py --backfill")
    with ThreadPoolExecutor(WORKERS) as ex:
        parts = ex.map(lambda a: fetch_year(*a), [(y, mkt) for y in years for mkt in (0, 1)])
        fresh = [p for part in parts for p in part]
    rows = merge(old, fresh, set(years))
    changed = _write(HISTORY, dump_history(rows))
    web = _jload(OUT, {}) or {}
    progress, pdate = update_progress(rows, today, web)
    out = {"date": today, "total": len(rows), **build_active(rows, today, progress),
           "study": web.get("study"), "progressDate": pdate, "progressRaw": progress}
    web_changed = _write(OUT, json.dumps(out, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    print(f"庫藏股：資料庫 {len(rows)} 案（{'有' if changed else '無'}變動），"
          f"正在實施 {len(out['rows'])} 案，網頁資料{'已更新' if web_changed else '無變動'}")
    return rows


def show_stock(code):
    rows = [p for p in load_history() if p["code"] == code]
    if not rows:
        print(f"{code} 沒有庫藏股紀錄")
        return
    n, rate = track_record(rows, code)
    print(f"{code} {rows[-1]['name']}：{len(rows)} 案" + (f"，已結案 {n} 案、平均執行率 {rate}%" if n else ""))
    for p in reversed(rows):
        res = (f"買回 {p['bought'] / 1000:,.0f} 張（{p['bought'] / p['shares'] * 100:.0f}%）均價 {p['avg'] or 0:.2f}，佔股本 {p['pctCap']}%"
               if p["done"] else "執行中或尚未申報結果")
        print(f"  {p['board']} {PURPOSE.get(p['purpose'], '?')}　{p['start']}～{p['end']}　"
              f"預定 {p['shares'] / 1000:,.0f} 張 @ {p['lo']:g}～{p['hi']:g}　{res}")


def show_asof(day):
    act = active_on(day)
    print(f"{day} 正在實施庫藏股：{len(act)} 檔")
    for c in sorted(act):
        for p in act[c]:
            print(f"  {c} {p['name']}　{PURPOSE.get(p['purpose'], '?')}　{p['board']} 決議，"
                  f"{p['shares'] / 1000:,.0f} 張 @ {p['lo']:g}～{p['hi']:g}，到 {p['end']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="庫藏股資料庫")
    ap.add_argument("code", nargs="?", help="印某檔的歷史")
    ap.add_argument("--asof", help="印某天正在實施的清單（YYYY-MM-DD）")
    ap.add_argument("--backfill", action="store_true", help=f"從 {FIRST_YEAR} 年整批重抓")
    a = ap.parse_args(argv)
    if a.code:
        return show_stock(a.code)
    if a.asof:
        return show_asof(a.asof)
    now = datetime.now()
    years = list(range(FIRST_YEAR, now.year + 1)) if a.backfill else [now.year - 1, now.year]
    try:
        update(years, now.date().isoformat())
    except RuntimeError as e:
        print(f"庫藏股更新失敗，保留上一份資料：{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
