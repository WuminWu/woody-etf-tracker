"""
Only updates etfPrice + ytd in data_*.json meta fields.
Holdings data is left unchanged.
Also refreshes data_index.json (TWII YTD).
"""
import etf_registry
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yfinance as yf

from etf_core import prior_year_close

# 新發行 ETF 的 YTD 應以 IPO 掛牌價為基準（yfinance 在上市初期回傳的「年內第一筆」
# 不見得是 IPO 價，會造成 YTD 失真）。掛牌當年沿用此設定，跨年後自然失效。
IPO_BASELINE = etf_registry.ipo_baseline()   # code: (ipo_date YYYY-MM-DD, ipo_price)，來自 etfs.json


def get_ipo_baseline(code):
    """若 code 屬於 IPO 當年，回傳 (date, price)；否則 None。"""
    if code not in IPO_BASELINE:
        return None
    ipo_date, ipo_price = IPO_BASELINE[code]
    ipo_year = int(ipo_date.split("-")[0])
    now_year = datetime.now(timezone(timedelta(hours=8))).year
    return (ipo_date, ipo_price) if now_year == ipo_year else None


ETFS = [(c, f"data_{c}.json") for c in etf_registry.codes()]


def ytd_history(ticker_symbol):
    """今年以來日線（去掉未收盤的 NaN 列）。掛牌頭幾天 Yahoo 只接受 1d/5d，ytd 會是空表 → 退回 5d。"""
    for period in ("ytd", "5d"):
        hist = yf.Ticker(ticker_symbol).history(period=period, timeout=10)
        hist = hist[hist["Close"].notna()] if not hist.empty else hist
        if not hist.empty:
            return hist
    return hist


def fetch_ytd_price(ticker_symbol, code=None):
    try:
        hist = ytd_history(ticker_symbol)
        # 掛牌首日只有一筆：IPO 當年有發行價可當 YTD 基準，一筆就夠
        if len(hist) >= 2 or (len(hist) == 1 and code and get_ipo_baseline(code)):
            last = hist["Close"].iloc[-1]
            # yfinance 偶爾（尤其 GitHub runner 被限流）回傳 NaN close；
            # 絕不可寫入 NaN（非法 JSON 會讓整個網頁掛掉）→ 直接放棄本檔更新。
            if last is None or (isinstance(last, float) and math.isnan(last)):
                print(f"  Warning: {ticker_symbol} 收盤價為 NaN，跳過（保留原值）", file=sys.stderr)
                return None, None
            price = round(float(last), 2)

            # 若是 IPO 當年的新 ETF，以 IPO 掛牌價當 baseline
            baseline = get_ipo_baseline(code) if code else None
            if baseline:
                _, ipo_price = baseline
                ytd = f"{((float(last) - ipo_price) / ipo_price) * 100:.2f}"
            else:
                # 基準是去年最後一個交易日的收盤；去年還沒掛牌才退回今年第一根
                first, _ = prior_year_close(ticker_symbol, datetime.now(timezone(timedelta(hours=8))).year)
                first = first or hist["Close"].iloc[0]
                ytd = f"{((float(last) - float(first)) / float(first)) * 100:.2f}"
            return ytd, price
    except Exception as e:
        print(f"  Warning: {ticker_symbol} fetch failed: {e}", file=sys.stderr)
    return None, None


def update_etf_prices():
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    updated = []

    for code, data_file in ETFS:
        path = Path(data_file)
        if not path.exists():
            print(f"  Skip {data_file} (not found)")
            continue

        ticker = f"{code}.TW"
        ytd, price = fetch_ytd_price(ticker, code=code)
        if ytd is None:
            # 上櫃（TPEx）掛牌的 ETF 在 yfinance 為 .TWO（例如 00411A）
            ticker = f"{code}.TWO"
            ytd, price = fetch_ytd_price(ticker, code=code)
        if ytd is None:
            print(f"  {code}: no data, skipping")
            continue

        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        data["meta"]["ytd"] = ytd
        data["meta"]["etfPrice"] = price
        data["meta"]["priceDate"] = now_str[:10]  # YYYY-MM-DD only
        # Update priceChange & prevPrice based on ytd history
        try:
            hist = ytd_history(ticker)
            if len(hist) >= 2:
                prev_p = round(float(hist["Close"].iloc[-2]), 2)
                data["meta"]["prevPrice"] = prev_p
                data["meta"]["priceChange"] = round((price - prev_p) / prev_p * 100, 2)
        except Exception:
            pass
        # Recalculate totalMarketCap from existing totalShares × new price
        # (totalShares is only authoritative from official XLSX — do NOT overwrite it here)
        total_shares_zhang = data["meta"].get("totalShares") or 0
        if total_shares_zhang and price:
            data["meta"]["totalMarketCap"] = round(price * total_shares_zhang * 1000 / 1e8, 2)

        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

        print(f"  {code}: price={price}, ytd={ytd}%")
        updated.append(code)

    # Update TWII index
    twii_ytd, _ = fetch_ytd_price("^TWII")
    if twii_ytd is not None:
        index_data = {"twii_ytd": twii_ytd, "lastUpdate": now_str}
        with open("data_index.json", "w", encoding="utf-8") as f:
            json.dump(index_data, f, ensure_ascii=False, indent=2)
        print(f"  TWII: ytd={twii_ytd}%")

    print(f"Done. Updated: {updated}")


if __name__ == "__main__":
    update_etf_prices()
