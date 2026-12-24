# -*- coding: utf-8 -*-
"""
buyback_study.py — 庫藏股當選股條件有沒有用：公告後、期滿後的超額報酬 → buyback.json 的 study。

    python buyback_study.py                # 用快取的股價重算，更新網頁「庫藏股」分頁的檢驗表
    python buyback_study.py --refresh      # 先重抓 2015 年以來的股價（yfinance 約 1,870 檔，約 4 分鐘）

研究用，不在排程；想更新結果時手動跑。

做法
  進場  決議日之後第一個交易日「收盤」（公告多在決議日收盤後；隔日漲幅另外列，因為很難買到）。
  超額  減去同一天「前 60 日漲跌、成交值都相近」的股票平均。直接減大盤會把「跌深反彈」算成庫藏股的功勞。
  t 值  以月份分群。庫藏股會集中在大跌時公告，同月的案件不是獨立樣本。
  條件  只用公告當下就知道的東西：例如用「預定」佔股本，不用事後的「實際」佔股本。
限制
  公開資訊觀測站與 yfinance 都沒有已下市的公司，結果會偏樂觀。未扣交易成本（來回約 0.585%）。
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

import buyback as bb

ROOT = os.path.dirname(os.path.abspath(__file__))
PX = os.path.join(ROOT, "price_cache", "buyback", "px.pkl")
START = "2015-01-01"
MIN_VALUE = 1e7          # 近 20 日平均成交值門檻（元）
HORIZONS = (5, 20, 60)


def refresh_prices(rows):
    """→ {'c': 還原收盤, 'v': 成交量}，欄＝代號。對照組要全市場，不能只抓做過庫藏股的。"""
    import yfinance as yf
    inst = sorted(os.listdir(os.path.join(ROOT, "institutional")))
    last = [f for f in inst if f.startswith("20")][-1]
    mkt = {p["code"]: p["mkt"] for p in rows}
    for r in bb._jload(os.path.join("institutional", last))["stocks"]["rows"]:
        if len(r[0]) == 4 and r[0].isdigit() and r[0][0] != "0":
            mkt[r[0]] = r[2]
    tick = sorted(c + (".TWO" if m else ".TW") for c, m in mkt.items())
    c, v = [], []
    for i in range(0, len(tick), 250):
        d = yf.download(tick[i:i + 250], start=START, auto_adjust=True, progress=False, threads=12)
        c.append(d["Close"].astype("float32"))
        v.append(d["Volume"].astype("float32"))
        print(f"  股價 {min(i + 250, len(tick))}/{len(tick)}", flush=True)
    os.makedirs(os.path.dirname(PX), exist_ok=True)
    pd.to_pickle({"c": pd.concat(c, axis=1, sort=True), "v": pd.concat(v, axis=1, sort=True)}, PX)


class Market:
    def __init__(self, px):
        c, v = px["c"].copy(), px["v"].copy()
        c.columns = [x.split(".")[0] for x in c.columns]
        v.columns = [x.split(".")[0] for x in v.columns]
        c, v = c.loc[:, ~c.columns.duplicated()], v.loc[:, ~v.columns.duplicated()]
        c = c[c.notna().sum(axis=1) > 500]                       # 去掉補班等只有零星報價的日子
        v = v.reindex(c.index)
        c = c.ffill(limit=5)
        value = (c * v).rolling(20, min_periods=10).mean()
        rank = lambda d: d.where(value > MIN_VALUE).rank(axis=1, pct=True).values   # noqa: E731
        self.days = c.index
        self.col = {x: k for k, x in enumerate(c.columns)}
        self.px, self.liquid = c.values, (value > MIN_VALUE).values
        self.mom, self.size = rank(c / c.shift(60) - 1), rank(value)
        self.pre20 = (c / c.shift(20) - 1).values

    def after(self, day):
        """day 之後第一個交易日的位置。"""
        return int(self.days.searchsorted(pd.Timestamp(day), side="right"))

    def excess(self, k, i, j, ref):
        """第 k 檔從 i 收盤抱到 j 收盤，減去對照組平均；特徵用 ref 那天（要早於 i 或等於 i）。"""
        if j >= len(self.days) or ref < 0:
            return np.nan
        ret = self.px[j] / self.px[i] - 1
        peer = (self.liquid[ref] & ~np.isnan(ret) & (abs(self.mom[ref] - self.mom[ref, k]) < .1)
                & (abs(self.size[ref] - self.size[ref, k]) < .15))
        peer[k] = False
        if peer.sum() < 10 or np.isnan(ret[k]):
            return np.nan
        return (ret[k] - np.clip(ret[peer], -1, 3).mean()) * 100


def events(rows, m):
    out = []
    for p in rows:
        k = m.col.get(p["code"])
        if k is None or p["board"] < "2015-03-01":
            continue
        i = m.after(p["board"])
        if i >= len(m.days) or i < 61 or not m.liquid[i - 1, k]:
            continue
        n, rate = bb.track_record(rows, p["code"], p["board"])
        # 預定佔股本：用結案時公布的實際佔比還原發行股數（發行股數在公告當下就是已知的）
        plan = p["pctCap"] * p["shares"] / p["bought"] if p["done"] and p["bought"] and p["pctCap"] else np.nan
        e = {"month": p["board"][:7], "purpose": p["purpose"], "plan": plan, "histN": n,
             "rate": np.nan if rate is None else rate, "pre20": m.pre20[i - 1, k], "size": m.size[i - 1, k],
             "gap": m.excess(k, i - 1, i, i - 1)}
        for h in HORIZONS:
            e[f"x{h}"] = m.excess(k, i, i + h, i - 1)
        j = m.after(p["end"]) - 1                                # 期滿日（或之前最後一個交易日）收盤
        for h in HORIZONS:
            e[f"e{h}"] = m.excess(k, j, j + h, j) if j > i and m.liquid[j, k] else np.nan
        out.append(e)
    return pd.DataFrame(out)


def mean_t(df, col):
    """[平均, 月份分群 t, 樣本數]。"""
    d = df[["month", col]].dropna()
    if len(d) < 30:
        return [None, None, len(d)]
    mean = d[col].mean()
    g = d.groupby("month")[col].agg(["sum", "count"])
    se = np.sqrt(((g["sum"] - mean * g["count"]) ** 2).sum()) / len(d)
    return [round(float(mean), 2), round(float(mean / se), 1), len(d)]


GROUPS = [
    ("全部", lambda e: e.month > ""),
    ("目的：註銷", lambda e: e.purpose == 3),
    ("目的：轉讓員工", lambda e: e.purpose == 1),
    ("預定買回 ≥ 股本 2%", lambda e: e.plan >= 2),
    ("過去平均執行率 ≥ 80%", lambda e: e.rate >= 80),
    ("公告前 20 日跌逾 15%", lambda e: e.pre20 < -.15),
    ("成交值前 1/3 的股票", lambda e: e["size"] > .67),
]


def study(rows, m):
    e = events(rows, m)
    table = [[name, int(f(e).sum())] + [mean_t(e[f(e)], c)[:2] for c in ("gap", "x5", "x20", "x60")] for name, f in GROUPS]
    after = [None] + [mean_t(e, f"e{h}")[:2] for h in HORIZONS]
    return {"from": e.month.min(), "to": str(m.days[-1].date()), "rows": table,
            "expiry": ["買回期滿後", int(e.e5.notna().sum())] + after}


def main(argv=None):
    ap = argparse.ArgumentParser(description="庫藏股選股條件檢驗")
    ap.add_argument("--refresh", action="store_true", help="重抓股價")
    a = ap.parse_args(argv)
    rows = bb.load_history()
    if a.refresh or not os.path.exists(PX):
        refresh_prices(rows)
    s = study(rows, Market(pd.read_pickle(PX)))
    print(f"{s['from']}～{s['to']}　超額報酬 %（t 值）　隔日／5 日／20 日／60 日")
    for name, n, *cells in s["rows"] + [s["expiry"]]:
        print(f"  {name:<14}{n:>5}　" + "　".join("—" if not c or c[0] is None else f"{c[0]:+.2f} ({c[1]:+.1f})" for c in cells))
    web = bb._jload("buyback.json", {})
    web["study"] = s
    bb._write(bb.OUT, json.dumps(web, ensure_ascii=False, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    sys.exit(main())
