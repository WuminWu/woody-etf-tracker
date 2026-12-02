"""
00980A ETF Holdings Daily Checker & Updater (野村智慧優選)

Logic:
1. Call POST /API/ETFAPI/api/Fund/GetFundAssets with SearchDate=prev_trading_day
2. Parse holdings JSON directly (no Excel/Playwright needed)
3. Compare with previous day's holdings
4. Fetch stock prices via yfinance
5. Generate data_00980A.json
6. Push to GitHub
7. Send Telegram notification
"""

import json
import os
import sys
import logging
import urllib.request
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序

# --------------- Config ---------------
API_URL = "https://www.nomurafunds.com.tw/API/ETFAPI/api/Fund/GetFundAssets"
HOLDINGS_DIR = "holdings"
DATA_FILE = "data_00980A.json"
ETF_CODE = "00980A"
MANAGER = "游景德"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00980A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)


# --- 共用核心（等價重構，見 etf_core.py 檔頭）---
from alloc_sources import get_alloc   # 🧩 各投信資產配置（現金／期貨／保證金…）
from etf_core import (
    notification_text, FundConfig, build_data_json, get_price, fmt_zhang, today_tw,
    holdings_exist_for, load_prev_holdings, save_holdings, is_trading_day, prev_trading_day,
    next_trading_day,
)

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00980A", name="野村智慧優選", manager="游景德")


# --------------- Helpers ---------------

def fetch_holdings(date_str):
    """Fetch holdings from Nomura API. date_str: YYYY-MM-DD"""
    payload = json.dumps({"FundID": ETF_CODE, "SearchDate": date_str}).encode()
    req = urllib.request.Request(
        API_URL, data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    )
    log.info(f"Fetching holdings for {date_str} ...")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            result = json.loads(r.read())
        table = result["Entries"]["Data"]["Table"][0]
        nav_date = table.get("NavDate", "").replace("/", "-")
        rows = table["Rows"]
        log.info(f"Got {len(rows)} stocks, NavDate={nav_date}")
        holdings = []
        for row in rows:
            code, name, shares_str, weight_str = row[0], row[1], row[2], row[3]
            try:
                holdings.append({
                    "code": str(code).strip(),
                    "name": str(name).strip(),
                    "shares": int(str(shares_str).replace(",", "")),
                    "weight": float(str(weight_str).replace("%", "")),
                })
            except Exception:
                pass
        # Also extract AUM from FundAsset
        aum_ntd, units = 0, 0
        try:
            fa = result["Entries"]["Data"]["FundAsset"]
            aum_ntd = int(str(fa.get("Aum", "0")).replace(",", ""))
            units = int(str(fa.get("Units", "0")).replace(",", ""))
            log.info(f"AUM: {aum_ntd:,} NTD ({aum_ntd/1e8:.2f}億), Units: {units:,}")
        except Exception as e:
            log.warning(f"FundAsset parse failed: {e}")
        return holdings, aum_ntd, units, nav_date
    except Exception as e:
        log.error(f"Fetch failed: {e}")
        return None, 0, 0, ""


def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


def main():
    run_date = datetime.now(timezone(timedelta(hours=8))).date()
    run_date_str = run_date.strftime("%Y-%m-%d")
    data_date = prev_trading_day(run_date)
    data_date_str = data_date.strftime("%Y-%m-%d")

    log.info(f"=== 00980A Check & Update started ===")
    log.info(f"  Run date:  {run_date_str}")
    log.info(f"  Prev date: {data_date_str}")

    # Nomura API returns NavDate = actual data date.
    # Query today first; the API may already have today's holdings.
    # Use NavDate from response as the authoritative data date.
    today_holdings, aum_ntd, units, nav_date = fetch_holdings(run_date_str)
    actual_date_str = nav_date if nav_date else run_date_str

    if not today_holdings or not nav_date:
        # API not yet updated for today; fall back to yesterday
        log.warning("Today's Nomura API data not available. Falling back to previous trading day.")
        if holdings_exist_for(CFG, data_date_str):
            log.info(f"Holdings for {data_date_str} already exist. Nothing to do.")
            return
        today_holdings, aum_ntd, units, nav_date = fetch_holdings(data_date_str)
        actual_date_str = data_date_str
        if not today_holdings:
            log.error("No holdings fetched. Will retry next hour.")
            send_telegram(f"⏳ 00980A 野村智慧優選 持股尚未更新\n📅 資料日期：{data_date_str}\n🔄 將於 30 分鐘後再次檢查...")
            return
    else:
        log.info(f"NavDate from API: {actual_date_str}")
        if holdings_exist_for(CFG, actual_date_str):
            log.info(f"Holdings for {actual_date_str} already exist. Nothing to do.")
            return

    json_path = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{actual_date_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(today_holdings, f, ensure_ascii=False, indent=2)

    prev_holdings = load_prev_holdings(CFG, actual_date_str)
    _alloc = get_alloc(CFG.code, actual_date_str)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, actual_date_str, aum_ntd=aum_ntd, units=units, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])

    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
