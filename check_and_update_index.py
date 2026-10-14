"""
check_and_update_index.py
--------------------------
每日更新 data_index.json：
  加權指數 (^TWII) YTD 績效（網頁 header 顯示）
"""

import json
import sys
from datetime import datetime, timedelta, timezone

import yfinance as yf

from etf_core import prior_year_close, today_tw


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

    if twii_ytd is None:
        # 抓不到就沿用上一次的值，不要把網頁上的大盤績效洗成 0
        try:
            twii_ytd = json.load(open("data_index.json", encoding="utf-8")).get("twii_ytd", "0.00")
        except Exception:
            twii_ytd = "0.00"

    data = {
        "twii_ytd": twii_ytd,
        "lastUpdate": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
    }

    with open("data_index.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("Saved data_index.json")


if __name__ == "__main__":
    update_twii()
