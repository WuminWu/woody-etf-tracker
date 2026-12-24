#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
trust_holding_rank.py — 全市場「投信持股比例」排行（由高到低）＋大盤回檔驗證。

    python trust_holding_rank.py                # 抓最新、印前 40、寫 CSV
    python trust_holding_rank.py --top 100 --min-cap 100
    python trust_holding_rank.py --refresh      # 忽略快取重抓

欄位
  非被動%  = 投信持股% − 大型被動 ETF%（主動 ETF＋共同基金＋小型被動）。
             回檔時跌比較深的是這一塊；高股息被動部位反而抗跌。
  出清天數 = 投信持股 ÷ 近 20 日均量

資料
  投信持股張數 = MoneyDJ 系券商頁（富邦 zcl）的「估計持股」。交易所不揭露投信持股，
                 這是券商估算值；估值明顯低於 ETF 實際持股者標 ⚠。
  發行股數     = 證交所 t187ap03_L／櫃買 mopsfin_t187ap03_O
  股價／量     = yfinance（還原權值）
快取在 price_cache/trust_hold/<資料日>/（不進 git），全市場首次抓約 10 分鐘。
"""
import argparse
import csv
import glob
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "price_cache", "trust_hold")
UA = {"User-Agent": "Mozilla/5.0"}
ZCL = "https://fubon-ebrokerdj.fbs.com.tw/z/zc/zcl/zcl.djhtm"
BUCKETS = [(15, 999, ">=15%"), (10, 15, "10~15%"), (5, 10, "5~10%"),
           (2, 5, "2~5%"), (0, 2, "<2%")]


def universe():
    """上市＋上櫃普通股（4 碼）與發行股數。"""
    src = [
        ("https://openapi.twse.com.tw/v1/opendata/t187ap03_L", "上市",
         "公司代號", "公司簡稱", "已發行普通股數或TDR原股發行股數"),
        ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O", "上櫃",
         "SecuritiesCompanyCode", "CompanyAbbreviation", "IssueShares"),
    ]
    out = {}
    for url, mkt, kc, kn, ks in src:
        for r in requests.get(url, headers=UA, timeout=60).json():
            code = r[kc].strip()
            shares = int(str(r[ks]).replace(",", "").strip() or 0)
            if re.fullmatch(r"\d{4}", code) and shares > 0:
                out[code] = {"name": r[kn].strip(), "market": mkt, "shares": shares}
    return out


def _int(s):
    try:
        return int(s.replace(",", ""))
    except ValueError:
        return 0


def parse_rows(html):
    """→ [[日期, 投信買賣超張, 投信估計持股張], …]（舊到新）"""
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
        td = [re.sub(r"<[^>]+>|&nbsp;|\s", "", c)
              for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(td) >= 11 and re.fullmatch(r"\d{3}/\d\d/\d\d", td[0]):
            y, m, d = td[0].split("/")
            out.append([f"{int(y) + 1911}-{m}-{d}", _int(td[2]), _int(td[6])])
    return sorted(out)


def fetch(code, start, end):
    for i in range(3):
        try:
            r = requests.get(ZCL, params={"a": code, "c": start, "d": end},
                             headers=UA, timeout=60)
            r.encoding = "cp950"
            if r.ok and "估計持股" in r.text:
                return parse_rows(r.text)
        except requests.RequestException:
            pass
        time.sleep(2 * (i + 1))
    return None


def chips(uni, start, end, folder, refresh):
    def one(code):
        path = os.path.join(folder, f"{code}.json")
        if not refresh and os.path.exists(path):
            with open(path) as f:
                return code, json.load(f)
        rows = fetch(code, start, end)
        if rows is not None:
            with open(path, "w") as f:
                json.dump(rows, f)
        time.sleep(0.15)
        return code, rows

    out, failed = {}, []
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = [ex.submit(one, c) for c in uni]
        for i, fu in enumerate(as_completed(futs), 1):
            code, rows = fu.result()
            if rows is None:
                failed.append(code)
            else:
                out[code] = rows
            if i % 200 == 0:
                print(f"  籌碼 {i}/{len(uni)}", file=sys.stderr, flush=True)
    return out, failed


def etf_holdings():
    """主動 ETF（data_*.json）與大型被動 ETF（passive_snapshots）持股股數。"""
    act, pas = {}, {}
    for path in glob.glob(os.path.join(ROOT, "data_*.json")):
        with open(path, encoding="utf-8") as f:
            for h in json.load(f).get("holdings", []):
                c = str(h.get("code", ""))
                if re.fullmatch(r"\d{4}", c):
                    act[c] = act.get(c, 0) + (h.get("shares") or 0)
    snaps = sorted(glob.glob(os.path.join(ROOT, "passive_snapshots", "20*.json")))
    if snaps:
        with open(snaps[-1], encoding="utf-8") as f:
            for e in json.load(f)["etfs"].values():
                for h in e["holdings"]:
                    pas[h["code"]] = pas.get(h["code"], 0) + h["shares"]
    return act, pas


def prices(uni, end, folder, refresh):
    path = os.path.join(folder, "px.pkl")
    if not refresh and os.path.exists(path):
        px = pd.read_pickle(path)
    else:
        import yfinance as yf

        sym = {c + (".TW" if u["market"] == "上市" else ".TWO"): c for c, u in uni.items()}
        tickers = list(sym) + ["^TWII"]
        frames = []
        for i in range(0, len(tickers), 200):
            df = yf.download(tickers[i:i + 200], start="2025-08-01", progress=False,
                             auto_adjust=True, threads=True)
            frames.append(df[["Close", "Volume"]])
            print(f"  股價 {min(i + 200, len(tickers))}/{len(tickers)}",
                  file=sys.stderr, flush=True)
        px = pd.concat(frames, axis=1).sort_index()
        px = px.rename(columns=sym, level=1)
        px.to_pickle(path)
    px = px[px.index <= pd.Timestamp(end)]
    return px["Close"], px["Volume"]


def episodes(idx, since, depth=-0.10):
    """大盤自高點回落超過 depth 的波段 → [(高點日, 低點日, 跌幅)]"""
    out, peak, pday, low = [], 0.0, None, None
    for d, v in idx[idx.index >= since].dropna().items():
        if v > peak:
            if low and low[1] / peak - 1 <= depth:
                out.append((pday, low[0], low[1] / peak - 1))
            peak, pday, low = v, d, None
        elif low is None or v < low[1]:
            low = (d, v)
    if low and low[1] / peak - 1 <= depth:
        out.append((pday, low[0], low[1] / peak - 1))
    return out


def lots_at(rows, day):
    d = day.strftime("%Y-%m-%d")
    past = [r[2] for r in rows if r[0] <= d]
    return max(past[-1], 0) if past else None


def study(uni, data, close, vol, eps):
    """回檔起點當下的投信比例 → 波段跌幅（避免用現在比例回推的前視偏差）。

    投信比例再拆成「大型被動 ETF」與「其餘（主動 ETF＋共同基金＋小型被動）」。
    被動部位沒有長歷史，用目前持股近似。
    """
    _, pas = etf_holdings()
    ret_all = close.pct_change(fill_method=None)
    value20 = (close * vol).rolling(20, min_periods=10).mean()
    for p, t, mdd in eps:
        recs = []
        beta_win = ret_all[ret_all.index <= p].tail(100)
        m = beta_win["^TWII"]
        i = close.index.get_loc(p)
        for c, u in uni.items():
            if c not in close.columns or not data.get(c):
                continue
            p0, p1 = close.at[p, c], close.at[t, c]
            lots = lots_at(data[c], p)
            mom0 = close[c].iloc[i - 60]
            if lots is None or not all(pd.notna([p0, p1, mom0])):
                continue
            if not value20.at[p, c] >= 3e7:  # 日均成交值 3 千萬以下不納入
                continue
            x = beta_win[c]
            ok = x.notna() & m.notna()
            if ok.sum() < 60:
                continue
            ratio = lots * 1000 / u["shares"] * 100
            passive = min(pas.get(c, 0) / u["shares"] * 100, ratio)
            recs.append({
                "total": ratio,
                "active": ratio - passive,
                "passive": passive,
                "ret": (p1 / p0 - 1) * 100,
                "beta": np.cov(x[ok], m[ok])[0, 1] / m[ok].var(),
                "mom": (p0 / mom0 - 1) * 100,
                "logcap": np.log10(p0 * u["shares"] / 1e8),
            })
        df = pd.DataFrame(recs)
        print(f"\n■ {p:%m/%d}→{t:%m/%d} 大盤 {mdd * 100:.1f}%　樣本 {len(df)} 檔（日均值≥3千萬）")
        for col, title in [("total", "投信全部"), ("active", "扣掉大型被動 ETF")]:
            print(f"  [{title}] 起點比例 | 檔數 | 跌幅中位數 | 跌超過大盤 | beta中位 | 前60日漲幅")
            for lo, hi, label in BUCKETS:
                g = df[(df[col] >= lo) & (df[col] < hi)]
                if len(g):
                    print(f"  {label:>8} | {len(g):4d} | {g.ret.median():8.1f}% | "
                          f"{(g.ret < mdd * 100).mean() * 100:7.0f}% | "
                          f"{g.beta.median():6.2f} | {g.mom.median():7.1f}%")
        X = np.column_stack([np.ones(len(df)), df.active / 10, df.passive / 10,
                             df.beta, df["mom"], df.logcap])
        b = np.linalg.lstsq(X, df.ret.values, rcond=None)[0]
        resid = df.ret.values - X @ b
        xtx = np.linalg.pinv(X.T @ X)
        hc = xtx @ (X.T * resid ** 2) @ X @ xtx  # White robust SE
        tv = b / np.sqrt(np.diag(hc))
        print(f"  控制 beta/動能/市值後，每 +10pp：非被動 {b[1]:+.1f}%（t={tv[1]:.1f}）"
              f"｜大型被動 {b[2]:+.1f}%（t={tv[2]:.1f}）")


def rank(uni, data, close, vol, peak_day):
    act, pas = etf_holdings()
    rows = []
    for c, u in uni.items():
        hist = data.get(c)
        if not hist or hist[-1][2] <= 0 or c not in close.columns:
            continue
        s = close[c].dropna()
        if s.empty:
            continue
        sh, lots = u["shares"], hist[-1][2]
        price = s.iloc[-1]
        adv = vol[c].dropna().tail(20).mean()
        prev = hist[-21][2] if len(hist) > 20 else hist[0][2]
        at_peak = close.at[peak_day, c]
        etf = act.get(c, 0) + pas.get(c, 0)
        rows.append({
            "代號": c,
            "名稱": u["name"],
            "市場": u["market"],
            "投信持股%": round(lots * 1000 / sh * 100, 2),
            "非被動%": round(max(lots * 1000 - pas.get(c, 0), 0) / sh * 100, 2),
            "投信持股張": lots,
            "近20日增減pp": round((lots - prev) * 1000 / sh * 100, 2),
            "主動ETF%": round(act.get(c, 0) / sh * 100, 2),
            "大型被動ETF%": round(pas.get(c, 0) / sh * 100, 2),
            "出清天數": round(lots * 1000 / adv, 1) if adv else "",
            "市值億": round(price * sh / 1e8),
            "收盤(還原)": round(float(price), 2),
            "大盤高點以來%": round((price / at_peak - 1) * 100, 1)
            if pd.notna(at_peak) else "",
            "估值警示": "⚠低於ETF實持" if etf > lots * 1000 * 1.1 else "",
        })
    rows.sort(key=lambda r: -r["投信持股%"])
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--min-cap", type=float, default=0, help="市值下限（億），只影響螢幕輸出")
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()

    today = date.today()
    start = (today - timedelta(days=364)).isoformat()
    probe = fetch("2330", start, today.isoformat())
    if not probe:
        sys.exit("券商頁抓不到資料")
    asof = probe[-1][0]
    folder = os.path.join(CACHE, asof)
    os.makedirs(folder, exist_ok=True)

    uni = universe()
    print(f"資料日 {asof}，上市櫃 {len(uni)} 檔", file=sys.stderr, flush=True)
    data, failed = chips(uni, start, today.isoformat(), folder, a.refresh)
    close, vol = prices(uni, asof, folder, a.refresh)
    eps = episodes(close["^TWII"], pd.Timestamp("2026-01-01") if today.year == 2026
                   else pd.Timestamp(start))
    peak_day = eps[-1][0] if eps else close.index[-21]

    rows = rank(uni, data, close, vol, peak_day)
    out = os.path.join(ROOT, f"trust_holding_rank_{asof}.csv")
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["排名"] + list(rows[0]))
        w.writeheader()
        w.writerows({"排名": i, **r} for i, r in enumerate(rows, 1))

    shown = [r for r in rows if r["市值億"] >= a.min_cap]
    print(f"\n投信持股比例排行 {asof}（大盤高點 {peak_day:%m/%d}）")
    print(pd.DataFrame(shown[:a.top]).drop(columns=["市場", "收盤(還原)"]).to_string(index=False))
    n = {t: sum(r["投信持股%"] >= t for r in rows) for t in (20, 15, 10, 5)}
    print(f"\n>=20%: {n[20]} 檔｜>=15%: {n[15]}｜>=10%: {n[10]}｜>=5%: {n[5]}"
          f"｜估值警示: {sum(bool(r['估值警示']) for r in rows)}｜抓取失敗: {len(failed)} {failed[:10]}")

    study(uni, data, close, vol, eps)
    print(f"\n完整清單 → {out}")


if __name__ == "__main__":
    main()
