"""
00416A ETF Holdings Daily Checker & Updater (主動台新臺灣中小)

Logic:
1. Fetch static HTML from https://www.tsit.com.tw/ETF/Home/ETFSeriesDetail/00416A
2. Parse holdings table: 股票代號, 名稱, 股數, 持股權重
   (stock codes have " TT" suffix — stripped on parse)
   Holdings date = 頁面「YYYY/M/D每基數實際申購總價金」的日期（申購買回清單日 PUB_DATE 是 T+1，
   清單內容是 T 日收盤後部位）；不是今天 → 官網尚未更新，不寫入（同站的 00987A 直接用今天，無此防護）
3. Compare with previous day's holdings
4. Fetch stock prices via yfinance
5. Generate data_00416A.json
6. Push to GitHub
7. Send Telegram notification
"""

import json
import os
import sys
import logging
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from sheets_helper import append_holdings_to_sheets
import tsit   # 台新官網抓取／解析／持股日驗證（00987A、00416A 共用）
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序

# --------------- Config ---------------
HOLDINGS_DIR = "holdings"
DATA_FILE = "data_00416A.json"
ETF_CODE = "00416A"
MANAGER = "沈建宏"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00416A"),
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
CFG = FundConfig(code="00416A", name="主動台新臺灣中小", manager="沈建宏",
                 aum_derive_check=True,   # 同站 00987A 來源張數偶爾錯，與 規模/淨值 反推值互相校驗
                 yf_suffix=".TW")   # 掛牌日/發行價取自 etfs.json


def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


def main():
    run_date = datetime.now(timezone(timedelta(hours=8))).date()
    # 收盤後官網換成「T+1 申購買回清單」＝今天收盤後的持股；預期持股日就是今天（tsit.fetch 會驗證）
    data_date_str = run_date.strftime("%Y-%m-%d")

    log.info(f"=== 00416A Check & Update started ===")
    log.info(f"  Run date / Data date: {data_date_str}")

    if holdings_exist_for(CFG, data_date_str):
        log.info(f"Holdings for {data_date_str} already exist. Nothing to do.")
        return

    today_holdings, aum_ntd, units = tsit.fetch(ETF_CODE, data_date_str)
    if not today_holdings:
        log.error("No holdings fetched. Will retry next hour.")
        send_telegram(f"⏳ 00416A 主動台新臺灣中小 持股尚未更新\n📅 資料日期：{data_date_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    json_path = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{data_date_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(today_holdings, f, ensure_ascii=False, indent=2)

    prev_holdings = load_prev_holdings(CFG, data_date_str)
    _alloc = get_alloc(CFG.code, data_date_str)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, data_date_str, aum_ntd=aum_ntd, units=units, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])

    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
