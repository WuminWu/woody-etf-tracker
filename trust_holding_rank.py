#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
trust_holding_rank.py — 全市場「投信持股比例」排行（由高到低）＋大盤回檔驗證。
網頁「投信持股」分頁讀的 trust_holding.json 由這支產生。

    python trust_holding_rank.py                # 更新 JSON、印前 40、寫 CSV
    python trust_holding_rank.py --top 100 --min-cap 100
    python trust_holding_rank.py --daily        # 排程用：已是最新就結束，不印表、不寫 CSV
    python trust_holding_rank.py --rescan       # 強制全市場重抓

更新方式
  全市場逐檔抓一次約 10 分鐘，所以隔 7 天才重抓一次（校正）；其他日子用
  institutional/ 的投信買賣超往上累加（估計持股＝前日＋當日買賣超，實測 805 檔
  有 804 檔吻合），不再打券商網站。重抓超過時間預算（--budget 秒）就停，
  下一輪接著抓，期間沿用上一次完成的掃描。

欄位
  非被動%  = 投信持股% − 大型被動 ETF%（主動 ETF＋共同基金＋小型被動）。
             回檔時跌比較深的是這一塊；高股息被動部位反而抗跌。
  出清天數 = 投信持股 ÷ 近 20 日均量

資料
  投信持股張數 = MoneyDJ 系券商頁（zcl，永豐／元富）的「估計持股」。交易所不揭露投信持股，
                 這是券商估算值；估值明顯低於 ETF 實際持股者標 ⚠。
  發行股數     = 證交所 t187ap03_L／櫃買 mopsfin_t187ap03_O
  股價／量     = yfinance（還原權值）
快取在 price_cache/trust_hold/（不進 git）。
"""
import argparse
import csv
import glob
import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "price_cache", "trust_hold")
OUT_JSON = os.path.join(ROOT, "trust_holding.json")
UA = {"User-Agent": "Mozilla/5.0"}
# 同一套嘉實 DJ 頁面掛在多家券商，富邦 2026-12-30 整站回 410。前面的站掛了才換下一個。
# 網站要求人機驗證時整個停抓：不答題、也不換站繞過（concords.moneydj.com、djinfo.cathaysec 會要求，不列入）。
ZCL_HOSTS = ("stockchannelnew.sinotrade.com.tw", "newjust.masterlink.com.tw", "fubon-ebrokerdj.fbs.com.tw")
ZCL_PATH = "/z/zc/zcl/zcl.djhtm"
_zcl_current = 0
blocked_by = ""   # 要求人機驗證的站；一有值，這次執行就不再連
RESCAN_DAYS = 7
BUCKETS = [(15, 999, "≥15%"), (10, 15, "10~15%"), (5, 10, "5~10%"),
           (2, 5, "2~5%"), (0, 2, "<2%")]
COLS = ["code", "name", "mkt", "ratio", "nonPassive", "lots", "chg20", "active",
        "passive", "days", "cap", "sincePeak", "warn"]


# ── 資料來源 ────────────────────────────────────────────────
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
    global _zcl_current, blocked_by
    for i in range(3):
        if blocked_by:
            return None
        current = _zcl_current
        host = ZCL_HOSTS[current]
        try:
            r = requests.get(f"https://{host}{ZCL_PATH}", params={"a": code, "c": start, "d": end},
                             headers=UA, timeout=60)
            r.encoding = "cp950"
            if r.ok and "估計持股" in r.text:       # 查無資料的代號也有這幾個字
                return parse_rows(r.text)
            if any("安全驗證".encode(e) in r.content for e in ("utf-8", "cp950")):
                blocked_by = host
                return None
        except requests.RequestException:
            pass
        if _zcl_current == current:                  # 別的執行緒還沒換過才換
            _zcl_current = (current + 1) % len(ZCL_HOSTS)
        time.sleep(2 * (i + 1))
    return None


def institutional_days():
    """institutional/ 裡上市櫃投信買賣超都到齊的日子 → [(日期, {代號: 股數}, 更新時間)]。"""
    out = []
    for path in sorted(glob.glob(os.path.join(ROOT, "institutional", "20*.json")))[-40:]:
        with open(path, encoding="utf-8") as f:
            day = json.load(f)
        rows = (day.get("stocks") or {}).get("rows") or []
        if {r[2] for r in rows if r[5]} >= {0, 1}:
            out.append((day["date"], {r[0]: r[5] for r in rows if r[5]}, day.get("updated", "")))
    return out


def roll_forward(data, days):
    """用投信買賣超把估計持股往後累加（days 舊到新；只補各檔最後一列之後的日子）。"""
    out = {}
    for code, rows in data.items():
        rows = list(rows)
        for d, net, _ in days:
            if rows and d > rows[-1][0]:
                lots = net.get(code, 0) / 1000
                rows.append([d, lots, max(rows[-1][2] + lots, 0)])
        out[code] = rows
    return out


# ── 全市場掃描（快取）──────────────────────────────────────
def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    os.replace(tmp, path)


def scan_dirs():
    """快取裡的掃描資料夾（舊到新）→ [(日期, 路徑, 是否完成)]"""
    out = []
    for path in sorted(glob.glob(os.path.join(CACHE, "20??-??-??"))):
        done = os.path.exists(os.path.join(path, "_done.json"))
        out.append((os.path.basename(path), path, done))
    return out


def scan(folder, deadline):
    """抓 folder 裡還沒抓的股票。全部到齊（失敗 <=1%）→ 寫 _done.json 回 True。"""
    uni = _read(os.path.join(folder, "_uni.json"))
    if not uni:
        uni = universe()
        _write(os.path.join(folder, "_uni.json"), uni)
    today = date.today()
    start = (today - timedelta(days=364)).isoformat()
    todo = [c for c in uni if _read(os.path.join(folder, f"{c}.json")) is None]
    print(f"全市場 {len(uni)} 檔，還要抓 {len(todo)} 檔", file=sys.stderr, flush=True)
    skipped, failed = [], []

    def one(code):
        if blocked_by or (deadline and time.time() > deadline):
            skipped.append(code)
            return
        rows = fetch(code, start, today.isoformat())
        if rows is None:
            failed.append(code)
        else:
            _write(os.path.join(folder, f"{code}.json"), rows)
        time.sleep(0.5)

    # 2 緒、間隔 0.5 秒：掃太快會被要求人機驗證。排程一輪掃不完，下一輪接著抓
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(one, c) for c in todo]
        for i, fu in enumerate(as_completed(futs), 1):
            fu.result()
            if i % 200 == 0:
                print(f"  籌碼 {i}/{len(todo)}", file=sys.stderr, flush=True)
    if blocked_by:
        print(f"{blocked_by} 要求人機驗證，本次停止重抓，沿用上一次完成的掃描", file=sys.stderr)
    if skipped or len(failed) > len(uni) * 0.01:
        print(f"掃描未完成：超時略過 {len(skipped)}、失敗 {len(failed)}，下一輪接著抓", file=sys.stderr)
        return False
    _write(os.path.join(folder, "_done.json"), {"failed": failed})
    return True


def load_scan(folder):
    uni = _read(os.path.join(folder, "_uni.json"))
    data = {c: _read(os.path.join(folder, f"{c}.json")) for c in uni}
    return uni, {c: v for c, v in data.items() if v}


# ── ETF 持股 ────────────────────────────────────────────────
def etf_holdings(asof=None):
    """主動 ETF（data_*.json）與大型被動 ETF 持股股數。

    被動取 asof 當天或之前最近的存檔；沒有那麼早的就用最早一份。回傳 (主動, 被動, 存檔日)。
    """
    act, pas, snap_date = {}, {}, None
    for path in glob.glob(os.path.join(ROOT, "data_*.json")):
        with open(path, encoding="utf-8") as f:
            for h in json.load(f).get("holdings", []):
                c = str(h.get("code", ""))
                if re.fullmatch(r"\d{4}", c):
                    act[c] = act.get(c, 0) + (h.get("shares") or 0)
    snaps = sorted(glob.glob(os.path.join(ROOT, "passive_snapshots", "20*.json")))
    if snaps:
        name = lambda p: os.path.basename(p)[:10]
        past = [p for p in snaps if not asof or name(p) <= asof]
        path = past[-1] if past else snaps[0]
        snap_date = name(path)
        with open(path, encoding="utf-8") as f:
            for e in json.load(f)["etfs"].values():
                for h in e["holdings"]:
                    pas[h["code"]] = pas.get(h["code"], 0) + h["shares"]
    return act, pas, snap_date


# ── 股價 ────────────────────────────────────────────────────
def fill_missing(px, sym, start, stop, rounds=6, wait=5):
    """重抓最近 5 天沒有報價的股票。

    yfinance 大量下載時偶爾會漏掉幾十檔（回傳空欄，再抓一次就有）。照用的話它們會直接從排行消失：
    2026-12-24 漏了 57 檔，信驊、富世達等 24 檔不見。漏哪幾檔是隨機的，
    重抓也會再漏，所以抓到連續兩輪都沒有新的才停。停牌的股票怎麼抓都不會有，留空即可。
    """
    import yfinance as yf

    def missing():
        ok = px["Close"].reindex(columns=list(sym.values())).tail(5).notna().any()
        return [s for s, c in sym.items() if not ok[c]]

    todo = first = missing()
    idle = 0
    for _ in range(rounds):
        if not todo or idle == 2:
            break
        time.sleep(wait)
        df = yf.download(todo, start=start, end=stop, progress=False, auto_adjust=True, threads=4)
        df = df[["Close", "Volume"]].rename(columns=sym, level=1)
        got = set(df["Close"].columns[df["Close"].notna().any()])
        if got:
            keep, new = (~px.columns.get_level_values(1).isin(got), df.columns.get_level_values(1).isin(got))
            px = pd.concat([px.loc[:, keep], df.loc[:, new]], axis=1, sort=True)
        before, todo = len(todo), missing()
        idle = 0 if len(todo) < before else idle + 1
    if first:
        print(f"  股價漏抓 {len(first)} 檔，重抓後仍缺 {len(todo)} 檔" + (f"：{'、'.join(sym[s] for s in todo[:10])}" if todo else ""))
    return px, len(todo) < len(first)


def prices(uni, end, refresh=False):
    path = os.path.join(CACHE, f"px_{end}.pkl")
    sym = {c + (".TW" if u["market"] == "上市" else ".TWO"): c for c, u in uni.items()}
    start = (date.fromisoformat(end) - timedelta(days=520)).isoformat()
    stop = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    px = None
    if not refresh and os.path.exists(path):
        px = pd.read_pickle(path)
    if px is None:
        import yfinance as yf

        tickers = list(sym) + ["^TWII"]
        frames = []
        for i in range(0, len(tickers), 200):
            df = yf.download(tickers[i:i + 200], start=start, end=stop, progress=False,
                             auto_adjust=True, threads=True)
            frames.append(df[["Close", "Volume"]])
            print(f"  股價 {min(i + 200, len(tickers))}/{len(tickers)}",
                  file=sys.stderr, flush=True)
        px = pd.concat(frames, axis=1, sort=True).rename(columns=sym, level=1)
        covered = px["Close"].tail(5).notna().any().sum()
        if covered < len(uni) * 0.9 or pd.isna(px["Close"]["^TWII"].tail(5)).all():
            # yfinance 被限流時寧可失敗、保留上一版 JSON
            sys.exit(f"股價只抓到 {covered}/{len(uni)} 檔，放棄本次更新")
        for old in glob.glob(os.path.join(CACHE, "px_*.pkl")):
            os.remove(old)
        px.to_pickle(path)
    px, filled = fill_missing(px, sym, start, stop)      # 快取檔有缺的也會補
    if filled:
        px.to_pickle(path)
    px = px[px.index <= pd.Timestamp(end)]
    return px["Close"], px["Volume"]


# ── 分析 ────────────────────────────────────────────────────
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
    """
    ret_all = close.pct_change(fill_method=None)
    value20 = (close * vol).rolling(20, min_periods=10).mean()
    out = []
    for p, t, mdd in eps:
        _, pas, snap_date = etf_holdings(f"{p:%Y-%m-%d}")
        recs = []
        beta_win = ret_all[ret_all.index <= p].tail(100)
        m = beta_win["^TWII"]
        i = close.index.get_loc(p)
        if i < 60:
            continue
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
        if len(recs) < 100:
            continue
        df = pd.DataFrame(recs)
        ep = {"peak": f"{p:%Y-%m-%d}", "trough": f"{t:%Y-%m-%d}",
              "mdd": round(float(mdd) * 100, 1), "n": len(df), "passiveDate": snap_date}
        for col in ("total", "active"):
            ep[col] = []
            for lo, hi, label in BUCKETS:
                g = df[(df[col] >= lo) & (df[col] < hi)]
                if len(g):
                    ep[col].append([label, len(g), round(float(g.ret.median()), 1),
                                    round(float((g.ret < mdd * 100).mean()) * 100),
                                    round(float(g.beta.median()), 2),
                                    round(float(g.mom.median()), 1)])
        X = np.column_stack([np.ones(len(df)), df.active / 10, df.passive / 10,
                             df.beta, df["mom"], df.logcap])
        b = np.linalg.lstsq(X, df.ret.values, rcond=None)[0]
        resid = df.ret.values - X @ b
        xtx = np.linalg.pinv(X.T @ X)
        hc = xtx @ (X.T * resid ** 2) @ X @ xtx  # White robust SE
        tv = b / np.sqrt(np.diag(hc))
        ep["coef"] = {"active": [round(float(b[1]), 1), round(float(tv[1]), 1)],
                      "passive": [round(float(b[2]), 1), round(float(tv[2]), 1)]}
        out.append(ep)
    return out


def print_study(result):
    for ep in result:
        print(f"\n■ {ep['peak'][5:]}→{ep['trough'][5:]} 大盤 {ep['mdd']}%　"
              f"樣本 {ep['n']} 檔（日均值≥3千萬）")
        for col, title in [("total", "投信全部"), ("active", "扣掉大型被動 ETF")]:
            print(f"  [{title}] 起點比例 | 檔數 | 跌幅中位數 | 跌超過大盤 | beta中位 | 前60日漲幅")
            for label, n, med, worse, beta, mom in ep[col]:
                print(f"  {label:>8} | {n:4d} | {med:8.1f}% | {worse:7d}% | "
                      f"{beta:6.2f} | {mom:7.1f}%")
        (a, ta), (p, tp) = ep["coef"]["active"], ep["coef"]["passive"]
        print(f"  控制 beta/動能/市值後，每 +10pp：非被動 {a:+.1f}%（t={ta}）｜大型被動 {p:+.1f}%（t={tp}）")


def rank(uni, data, close, vol, peak_day):
    act, pas, snap_date = etf_holdings()
    rows = []
    for c, u in uni.items():
        hist = data.get(c)
        if not hist or round(hist[-1][2]) <= 0 or c not in close.columns:
            continue
        s = close[c].dropna()
        if s.empty:
            continue
        sh, lots = u["shares"], hist[-1][2]
        price = float(s.iloc[-1])
        adv = vol[c].dropna().tail(20).mean()
        prev = hist[-21][2] if len(hist) > 20 else hist[0][2]
        at_peak = close.at[peak_day, c]
        etf = act.get(c, 0) + pas.get(c, 0)
        rows.append({
            "code": c,
            "name": u["name"],
            "mkt": 0 if u["market"] == "上市" else 1,
            "ratio": round(lots * 1000 / sh * 100, 2),
            "nonPassive": round(max(lots * 1000 - pas.get(c, 0), 0) / sh * 100, 2),
            "lots": round(lots),
            "chg20": round((lots - prev) * 1000 / sh * 100, 2),
            "active": round(act.get(c, 0) / sh * 100, 2),
            "passive": round(pas.get(c, 0) / sh * 100, 2),
            "days": round(float(lots * 1000 / adv), 1) if adv > 0 else None,
            "cap": round(price * sh / 1e8),
            "sincePeak": round((price / float(at_peak) - 1) * 100, 1)
            if pd.notna(at_peak) else None,
            "warn": int(etf > lots * 1000 * 1.1),
        })
    rows.sort(key=lambda r: (-r["ratio"], r["code"]))
    return rows, snap_date


def write_json(payload):
    """內容沒變就不改寫（避免排程每輪都產生只有時間戳不同的 commit）。"""
    old = _read(OUT_JSON) or {}
    if {k: v for k, v in old.items() if k != "updated"} == payload:
        return False
    _write(OUT_JSON, {**payload, "updated": f"{datetime.now():%Y-%m-%d %H:%M}"})
    return True


def write_csv(rows, asof):
    path = os.path.join(ROOT, f"trust_holding_rank_{asof}.csv")
    head = {"code": "代號", "name": "名稱", "mkt": "市場", "ratio": "投信持股%",
            "nonPassive": "非被動%", "lots": "投信持股張", "chg20": "近20日增減pp",
            "active": "主動ETF%", "passive": "大型被動ETF%", "days": "出清天數",
            "cap": "市值億", "sincePeak": "大盤高點以來%", "warn": "估值警示"}
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["排名"] + [head[k] for k in COLS])
        for i, r in enumerate(rows, 1):
            shown = {**r, "mkt": "上櫃" if r["mkt"] else "上市",
                     "warn": "⚠低於ETF實持" if r["warn"] else ""}
            w.writerow([i] + [shown[k] for k in COLS])
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--min-cap", type=float, default=0, help="市值下限（億），只影響螢幕輸出")
    ap.add_argument("--daily", action="store_true", help="排程用")
    ap.add_argument("--rescan", action="store_true", help="強制全市場重抓")
    ap.add_argument("--budget", type=float, default=0, help="掃描時間預算（秒），0＝不限")
    a = ap.parse_args()
    started = time.time()

    days = institutional_days()
    if not days:
        sys.exit("institutional/ 沒有可用的投信買賣超")
    asof, _, inst_updated = days[-1]
    os.makedirs(CACHE, exist_ok=True)

    dirs = scan_dirs()
    done = [d for d in dirs if d[2]]
    due = (a.rescan or not done
           or (date.fromisoformat(asof) - date.fromisoformat(done[-1][0])).days >= RESCAN_DAYS)
    old = _read(OUT_JSON) or {}
    if a.daily and not due and (old.get("date"), old.get("instUpdated")) == (asof, inst_updated):
        print(f"{asof} 已是最新，略過")
        return

    if due:
        # 上一輪沒抓完（3 天內）就接著抓，否則開新資料夾
        pending = [d for d in dirs if not d[2]
                   and (date.fromisoformat(asof) - date.fromisoformat(d[0])).days <= 3]
        folder = pending[-1][1] if pending else os.path.join(CACHE, asof)
        if a.rescan and os.path.isdir(folder):
            shutil.rmtree(folder)
        os.makedirs(folder, exist_ok=True)
        if scan(folder, started + a.budget if a.budget else 0):
            for _, path, _ in scan_dirs():
                if path != folder:
                    shutil.rmtree(path, ignore_errors=True)
            done = [(os.path.basename(folder), folder, True)]
    if not done:
        print("首次全市場掃描還沒完成，下一輪接著抓")
        return

    scan_date, folder, _ = done[-1]
    uni, data = load_scan(folder)
    data = roll_forward(data, days)
    close, vol = prices(uni, asof)
    since = pd.Timestamp(date.fromisoformat(asof) - timedelta(days=364))
    eps = episodes(close["^TWII"], since)
    peak_day = eps[-1][0] if eps else close.index[-21]

    rows, snap_date = rank(uni, data, close, vol, peak_day)
    if len(rows) < 300:
        sys.exit(f"排行只有 {len(rows)} 檔，資料不完整，不覆蓋")
    result = study(uni, data, close, vol, eps)
    changed = write_json({
        "date": asof, "instUpdated": inst_updated, "scanDate": scan_date,
        "peakDate": f"{peak_day:%Y-%m-%d}", "passiveDate": snap_date,
        "cols": COLS, "rows": [[r[k] for k in COLS] for r in rows], "study": result,
    })
    print(f"trust_holding.json {'已更新' if changed else '沒有變動'}："
          f"{asof}，{len(rows)} 檔（全市場掃描 {scan_date}）")
    if a.daily:
        return

    shown = [r for r in rows if r["cap"] >= a.min_cap]
    print(f"\n投信持股比例排行 {asof}（大盤高點 {peak_day:%m/%d}）")
    print(pd.DataFrame(shown[:a.top]).drop(columns=["mkt", "warn"]).to_string(index=False))
    n = {t: sum(r["ratio"] >= t for r in rows) for t in (20, 15, 10, 5)}
    print(f"\n>=20%: {n[20]} 檔｜>=15%: {n[15]}｜>=10%: {n[10]}｜>=5%: {n[5]}"
          f"｜估值警示: {sum(r['warn'] for r in rows)}")
    print_study(result)
    print(f"\n完整清單 → {write_csv(rows, asof)}")


if __name__ == "__main__":
    main()
