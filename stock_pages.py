# -*- coding: utf-8 -*-
"""
stock_pages.py — 網頁「個股頁」的資料：一檔股票的主動 ETF、法人、大戶、庫藏股、大股東申報。

    python stock_pages.py            # 重產 stock/00.json ～ 99.json，沒變的檔不改寫
    python stock_pages.py 2383       # 印某檔的資料，核對用

全市場約 2,000 檔。一檔一個檔案的話每天要改兩千個檔，所以依代號末兩碼分成 100 包，
網頁點開一檔只下載一包（約 20 檔、壓縮後 30 KB 左右）。

全部由現成資料整理，算法和選股頁共用 screener.Data（配股換算、海外型 ETF 晚一天公布等都一致）。
買賣超、持股的單位是張；股價是官方收盤（只換算分割與配股，沒有還原現金股利），才能和庫藏股的買回價區間對照。
"""
import json
import os
import re
import sys
import warnings

import numpy as np

import buyback as bb
import etf_registry
import screener
import stock_splits as ss
import trust_view

ROOT = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(ROOT, "stock")
FP_FILE = os.path.join(screener.CACHE, "stock_pages_fp.json")
DAYS = 120                       # 走勢圖的交易日數（約半年）
KEEP = 12                        # 申報類最多留幾筆
BB_COLS = ["board", "purpose", "start", "end", "shares", "lo", "hi", "done", "bought", "avg", "pctCap"]


def lots(v):
    """股 → 張。NaN（那天沒有資料）→ None，和「沒有買賣」分開。"""
    return None if v is None or not np.isfinite(v) else int(round(float(v) / 1000))


def price_table(x, days):
    """{代號: [收盤…]}。官方收盤缺的日子（停牌、快取沒有）用還原價的漲跌幅補不了就留空。"""
    inst = dict(screener.load_inst())
    table = {}
    for i, d in enumerate(days):
        # 不呼叫 tw_prices.closes_for：新電腦沒有快取時會一口氣連線上百次；少的只是當天沒有法人買賣的股票
        day = {**(bb._jload(os.path.join("price_cache", f"{d}.json")) or {}), **{k: v[0] for k, v in (inst.get(d) or {}).items() if v[0]}}
        if d == x.last:
            day = {**screener.official(d, inst.get(d) or {}), **day}      # 最新一天一定要齊，只查這一天
        for c, v in day.items():
            if c in x.shares.index and v:
                table.setdefault(c, [None] * len(days))[i] = round(v / ss.ratio(c, d, days[-1]), 2)
    return table


def etf_table(x):
    """{代號: [[ETF, 張, 權重%, 近 20 日增減張, 估計成本]…]}；近 20 日內賣光的也列（0 張）。"""
    since = x.days[-20]
    cost = bb._jload("cost_basis.json") or {}
    out, net = {}, {}
    for etf, d, c, n in x.etf_moves:
        if d >= since and c in x.shares.index:
            net[c, etf] = net.get((c, etf), 0) + n * ss.ratio(c, d, x.last)
    for e in etf_registry.load():
        etf = e["code"]
        held = set()
        for h in (bb._jload(f"data_{etf}.json") or {}).get("holdings") or []:
            c = h["code"]
            if c in x.shares.index and (h.get("shares") or 0) > 0 and (h.get("todayWeight") or 0) > 0:
                held.add(c)
                k = (cost.get(etf) or {}).get(c) or {}
                out.setdefault(c, []).append([etf, lots(h["shares"]), round(h["todayWeight"], 2), lots(net.get((c, etf), 0)),
                                              round(k["avgCost"], 2) if k.get("avgCost") else None])
        for (c, o), v in net.items():
            if o == etf and c not in held and v < 0:
                out.setdefault(c, []).append([etf, 0, 0, lots(v), None])
    for rows in out.values():
        rows.sort(key=lambda r: (-r[1], r[3]))
    return out


def chips_table(x):
    """(週日期, {代號: [[千張以上%, 400 張以上%, 股東人數]…]})"""
    d = x.chips_raw
    if not d:
        return [], {}
    big, mid, n = (d["wk"].index(k) for k in ("p1000", "p400", "holders"))
    weeks = [f"{w[:4]}-{w[4:6]}-{w[6:]}" for w in d["dates"]]
    return weeks, {s["c"]: [[round(w[big], 2), round(w[mid], 2), w[n]] if w else None for w in s["w"]] for s in d["stocks"]}


def insider_table(x):
    """{代號: [[申報日, 身分, 姓名, 方式, 張, 是不是賣出]…]}"""
    out = {}
    for r in sorted((x.insider_raw or {}).get("rows") or [], key=lambda r: r["d"], reverse=True):
        rows = out.setdefault(r["c"], [])
        if len(rows) < KEEP:
            how = "、".join(re.sub(r"\(.*?\)", "", m[0]) for m in r["meth"])
            rows.append([r["d"], r["who"], r["p"], how, lots(r["sh"]), int(bool(r.get("sale")))])
    return out


def bigholder_table():
    """{代號: [[公告日, 類別, 持股%, 前次%, 張, 主要申報人]…]}"""
    d = bb._jload("bigholder.json") or {"cols": [], "rows": []}
    out = {}
    for r in (dict(zip(d["cols"], v)) for v in d["rows"]):
        rows = out.setdefault(r["code"], [])
        if len(rows) < KEEP:
            who = r.get("who") or []
            name = (who[0][0] + (f" 等 {len(who)} 人" if len(who) > 1 else "")) if who else ""
            rows.append([r["date"], r["kind"], r["pct"], r["prevPct"], lots(r["shares"]) if r["shares"] else None, name])
    return out


def mainforce_table():
    """(資料日, {代號: {"p":[p1,p5,p10,p20], "l":[l5,l20], "u":[up20,d20], "fl":自由流通張, "r":{期間:名次}, "t":[標籤]}})"""
    mkt = bb._jload(os.path.join(ROOT, "price_cache", "chip_market.json")) or {}
    chip = bb._jload(os.path.join(ROOT, "chip.json")) or {}
    chip_date = mkt.get("date") or chip.get("date")
    out = {}
    for code, vals in (mkt.get("stocks") or {}).items():
        if not isinstance(vals, list) or len(vals) < 9:
            continue
        out[str(code)] = {
            "p": vals[0:4],
            "l": vals[4:6],
            "u": vals[6:8],
            "fl": vals[8],
        }
    cols = chip.get("cols") or []
    idx = {k: i for i, k in enumerate(cols)}
    if "code" in idx:
        for period, block in (chip.get("rank") or {}).items():
            for rank, row in enumerate(block.get("rows") or [], 1):
                c = str(row[idx["code"]])
                item = out.setdefault(c, {})
                item.setdefault("r", {})[str(period)] = rank
                if "p" not in item:
                    # 沒有全市場快取時，仍保留榜單上的核心數據
                    item.setdefault("br", {})[str(period)] = [
                        row[idx["pct"]], row[idx["lots"]], row[idx["up"]], row[idx["days"]]
                    ]
                    if "float" in idx and row[idx["float"]] is not None:
                        item["fl"] = row[idx["float"]]
        dg = chip.get("digest") or {}
        for row in dg.get("new") or []:
            c = str(row[idx["code"]])
            item = out.setdefault(c, {})
            if "new" not in item.setdefault("t", []):
                item["t"].append("new")
        for row in dg.get("all") or []:
            c = str(row.get("code") or "")
            if c:
                item = out.setdefault(c, {})
                if "all" not in item.setdefault("t", []):
                    item["t"].append("all")
        for row in dg.get("quiet") or []:
            c = str(row.get("code") or "")
            if c:
                item = out.setdefault(c, {})
                if "quiet" not in item.setdefault("t", []):
                    item["t"].append("quiet")
    return chip_date, out


def build(x, feats):
    """→ {代號: 個股資料}, 共用欄位"""
    days = x.days[-DAYS:]
    prices, etfs, (weeks, chips) = price_table(x, days), etf_table(x), chips_table(x)
    insider, big = insider_table(x), bigholder_table()
    chip_date, mf = mainforce_table()
    programs = {}
    for p in reversed(bb.load_history()):
        programs.setdefault(p["code"], []).append([lots(p[k]) if k in ("shares", "bought") and p[k] is not None else p[k] for k in BB_COLS])
    progress = {}
    b = bb._jload("buyback.json") or {"cols": [], "rows": []}
    for r in (dict(zip(b["cols"], v)) for v in b["rows"]):
        if r["progress"]:
            progress[r["code"]] = [r["progress"]["date"], lots(r["progress"]["bought"])]
    masks = {c: screener.default_mask("".join(q)) for c, q in zip(x.codes, zip(*screener.levels(feats, x.last, x.codes)))}   # 用預設門檻
    series = {k: df.reindex(days) for k, df in {**x.flows, "e": x.etf_daily}.items()}
    out = {}
    for c in x.codes:
        if c not in prices:
            continue
        s = {"n": x.uni[c]["name"], "m": int(x.uni[c]["market"] != "上市"), "sh": int(x.shares[c]), "p": prices[c]}
        for k, df in series.items():
            s[k] = [lots(v) for v in df[c].to_numpy()]
        tp = x.trust_pct.loc[x.last, c]
        s["tp"] = round(float(tp), 2) if np.isfinite(tp) else None
        s["mask"] = masks[c] if x.liquid.loc[x.last, c] else None      # 成交太少的不在選股表裡
        for k, v in (("etf", etfs), ("w", chips), ("bb", programs), ("prog", progress), ("ins", insider), ("bh", big), ("mf", mf)):
            if v.get(c):
                s[k] = v[c]
        out[c] = s
    trust_view.attach(out, days)                                      # 股票搜尋分頁的「投信買賣狀況」
    shared = {"date": x.last, "days": days, "weeks": weeks, "conds": [[c.id, screener.text(c, screener.level(c))] for c in screener.CONDS]}
    if chip_date:
        shared["chipDate"] = chip_date
    return out, shared


def write(stocks, shared):
    os.makedirs(FOLDER, exist_ok=True)
    changed = 0
    for i in range(100):
        part = {c: s for c, s in stocks.items() if c[-2:] == f"{i:02d}"}
        body = ",\n".join(f'"{c}":' + json.dumps(s, ensure_ascii=False, separators=(",", ":"), allow_nan=False) for c, s in sorted(part.items()))
        head = json.dumps(shared, ensure_ascii=False, separators=(",", ":"))[:-1]
        changed += bb._write(os.path.join(FOLDER, f"{i:02d}.json"), f'{head},"stocks":{{\n{body}\n}}}}\n')
    names = json.dumps({c: s["n"] for c, s in sorted(stocks.items())}, ensure_ascii=False, separators=(",", ":"))
    bb._write(os.path.join(FOLDER, "index.json"), names)                  # 股票搜尋用：沒有主動 ETF 持有的也找得到
    return changed


def _page_fingerprint():
    """個股頁額外依賴的檔案指紋（含 screener 本身的上游指紋）。"""
    import glob
    extra = [
        os.path.join(ROOT, "bigholder.json"),
        os.path.join(ROOT, "buyback.json"),
        os.path.join(ROOT, "sitca_funds.json"),
        os.path.join(ROOT, "cost_basis.json"),
        os.path.join(ROOT, "passive_rebalances.json"),
        os.path.join(ROOT, "chip.json"),
        os.path.join(ROOT, "price_cache", "chip_market.json"),
    ] + sorted(glob.glob(os.path.join(ROOT, "data_00*A.json")))
    passive = sorted(glob.glob(os.path.join(ROOT, "passive_snapshots", "20*.json")))[-2:]
    return screener.input_fingerprint(extra + passive)


def run_with(x, feats, if_changed=False, single_code=None):
    """以既有的 (x, feats) 直接產出個股頁（供 screener.py --with-stock-pages 同行程共用，免寫大檔 pickle）。"""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    page_fp = _page_fingerprint()
    if if_changed and not single_code and os.path.exists(os.path.join(FOLDER, "index.json")) and os.path.exists(os.path.join(FOLDER, "99.json")):
        if (bb._jload(FP_FILE) or {}).get("fp") == page_fp:
            print("個股頁：上游資料無變動，略過重算")
            return 0
    stocks, shared = build(x, feats)
    if single_code:
        print(json.dumps(stocks.get(single_code), ensure_ascii=False, indent=1) if single_code in stocks else f"沒有 {single_code}")
        return 0
    if len(stocks) < 1500:
        print(f"個股頁只有 {len(stocks)} 檔，資料不完整，不更新")
        return 1
    changed = write(stocks, shared)
    os.makedirs(screener.CACHE, exist_ok=True)
    bb._write(FP_FILE, json.dumps({"fp": page_fp, "date": shared["date"]}))
    print(f"個股頁：{shared['date']}，{len(stocks)} 檔，{changed} 包有變動")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if_changed = ("--if-changed" in argv) or os.environ.get("ETF_IF_CHANGED") == "1"
    if if_changed:
        argv = [a for a in argv if a != "--if-changed"]
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    page_fp = _page_fingerprint()
    if if_changed and not argv and os.path.exists(os.path.join(FOLDER, "index.json")) and os.path.exists(os.path.join(FOLDER, "99.json")):
        if (bb._jload(FP_FILE) or {}).get("fp") == page_fp:
            print("個股頁：上游資料無變動，略過重算")
            return 0
    try:
        x = screener.Data()
        feats = screener.features(x)
    except (RuntimeError, IndexError, FileNotFoundError) as e:
        print(f"個股頁資料更新失敗，保留上一份：{type(e).__name__} {e}")
        return 1
    return run_with(x, feats, if_changed=False, single_code=argv[0] if argv else None)


if __name__ == "__main__":
    sys.exit(main())
