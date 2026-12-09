"""
00408A ETF Holdings Daily Checker & Updater (主動第一金優股息)

資料來源：第一金投信官網 WebAPI.aspx（純 HTTP，無需 Playwright），抓取／解析共用 fsitc.py
  官網基金頁 https://www.fsitc.com.tw/FundDetail.aspx?ID=183（第一金台股趨勢優股息主動式ETF）
  基金編號 183；不吃日期參數時回最新一天，持股日＝Get_hd 每列的 sdate

Logic: 見 t0_common.run_main（持股日須等於今天才寫入，不拿今天頂替）
"""

import logging
import os
import sys

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
FSITC_FUND_ID = "183"
HOLDINGS_DIR = "holdings"
ETF_CODE = "00408A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00408A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

import fsitc
from etf_core import FundConfig
from t0_common import run_main

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00408A", name="主動第一金優股息", manager="張正中",
                 ipo_date="2026-07-15", ipo_price=10.0)


def main():
    run_main(CFG, lambda: fsitc.fetch(FSITC_FUND_ID), log)


if __name__ == "__main__":
    main()
