"""
check_and_update_index.py
--------------------------
每日更新 data_index.json：
  - twii_ytd：加權指數 (^TWII) YTD 績效（網頁 header 顯示）
  - relative：每檔 ETF 的「同期對照指數報酬」，網頁 YTD 排名用來算超額報酬。
    原本排名把今年才掛牌的基金（掛牌以來報酬）和全年度的基金放在一起比，旁邊又擺大盤全年漲幅，
    10/13 排名最後 8 名全是今年掛牌的，00412A 掛牌第一天就排倒數第 2。
    對照指數見 etfs.json 的 benchmarks；今年掛牌的從掛牌前一個交易日起算，其他從去年最後一個交易日起算；
    USD 計價的換算成台幣報酬。
"""

import json
import sys
from datetime import datetime, timedelta, timezone

import yfinance as yf

from etf_core import prior_year_close, today_tw
from etf_registry import etfs, benchmark_of, benchmark_symbols


def _series(symbol, start):
    """{日期字串: 收盤}；抓不到回 {}。"""
    try:
        h = yf.Ticker(symbol).history(start=start, timeout=15)
        h = h[h["Close"].notna()] if not h.empty else h
        return {d.strftime("%Y-%m-%d"): float(c) for d, c in zip(h.index, h["Close"])}
    except Exception as e:
        print(f"Error fetching {symbol}: {e}", file=sys.stderr)
        return {}


def _close_before(series, day, inclusive=False):
    """day 之前（inclusive 時含當天）最後一個收盤：(日期, 價)；沒有回 (None, None)。"""
    keys = [k for k in series if k < day or (inclusive and k == day)]
    if not keys:
        return None, None
    k = max(keys)
    return k, series[k]


def relative_returns(today):
    """{代號: {bench, benchName, basis, from, to, benchRet}}：每檔 ETF 同一段期間的對照指數報酬（%）。"""
    year = today.year
    start = f"{year - 1}-12-01"
    names = benchmark_symbols()
    cache, out = {}, {}
    for e in etfs():
        sym = benchmark_of(e)
        info = names.get(sym, {"name": sym, "ccy": "USD"})
        s = cache.setdefault(sym, _series(sym, start))
        if not s:
            continue
        ipo = (e.get("ipo") or {}).get("date")
        basis, cut = ("ipo", ipo) if ipo and int(ipo[:4]) == year else ("ytd", f"{year}-01-01")
        base_d, base = _close_before(s, cut)
        last_d = max(s)
        if not base or last_d <= base_d:
            continue
        ratio = s[last_d] / base
        if info.get("ccy") == "USD":
            fx = cache.setdefault("TWD=X", _series("TWD=X", start))
            fx_base = _close_before(fx, base_d, inclusive=True)[1]
            fx_last = _close_before(fx, last_d, inclusive=True)[1]
            if not fx_base or not fx_last:
                continue
            ratio *= fx_last / fx_base
        out[e["code"]] = {"bench": sym, "benchName": info["name"], "basis": basis,
                          "from": base_d, "to": last_d, "benchRet": round((ratio - 1) * 100, 2)}
    return out


def update_twii():
    twii_ytd = None
    try:
        hist_ytd = yf.Ticker("^TWII").history(period="ytd", timeout=15)
        hist_ytd = hist_ytd[hist_ytd["Close"].notna()] if not hist_ytd.empty else hist_ytd
        # 基準是去年最後一個交易日的收盤（原本用今年第一根，少算 1/2 當天 +1.33%）
        base, base_date = prior_year_close("^TWII", today_tw().year)
        if len(hist_ytd) >= 1 and base:
            last = float(hist_ytd["Close"].iloc[-1])
            twii_ytd = f"{((last - base) / base) * 100:.2f}"
            print(f"TWII YTD: {twii_ytd}% (base {base_date} {base:.2f})")
        else:
            print("Not enough historical data for ^TWII YTD")
    except Exception as e:
        print(f"Error fetching ^TWII: {e}", file=sys.stderr)

    try:
        prev = json.load(open("data_index.json", encoding="utf-8"))
    except Exception:
        prev = {}
    if twii_ytd is None:
        # 抓不到就沿用上一次的值，不要把網頁上的大盤績效洗成 0
        twii_ytd = prev.get("twii_ytd", "0.00")

    try:
        relative = relative_returns(today_tw())
    except Exception as e:
        print(f"Error computing relative returns: {e}", file=sys.stderr)
        relative = {}
    for code, v in prev.get("relative", {}).items():
        relative.setdefault(code, v)          # 這次抓不到的沿用上一次
    print(f"relative: {len(relative)} 檔")

    data = {
        "twii_ytd": twii_ytd,
        "relative": relative,
        "lastUpdate": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
    }

    with open("data_index.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("Saved data_index.json")


if __name__ == "__main__":
    update_twii()
