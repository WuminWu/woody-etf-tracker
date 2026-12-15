"""
00404A ETF Holdings Daily Checker & Updater (主動聯博動能50)

資料來源：聯博官網公開 JSON（純 HTTP），抓取／解析共用 ab.py
  （端點、欄位、日期規則都寫在 ab.py 檔頭；ISIN＝TW00000404A5）
  - 台股 50 檔；2026/06/09 上市；季配息（除息日約 3/6/9/12 月 16 日）
  - 2026-06-18 曾因來源停更而移除（舊版獨立腳本在 git a16d942）；2026-12-15 發現同一套 API 恢復，
    改用共用 ab.py + t0_common 復原，舊的 6/11、6/12 持股檔與 data 不復原（中間斷了半年，基準日重建）
  - 台股成分股 ETF：持股日＝當天（T0），etfs.json 的 t1 為 false；
    官網日期須等於今天才寫入，不拿今天頂替（聯博常是當天最晚公布持股者，之前的「尚未更新」屬正常）

Logic: 見 t0_common.run_main()
"""

import logging
import os
import sys

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
ISIN = "TW00000404A5"
HOLDINGS_DIR = "holdings"
ETF_CODE = "00404A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00404A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

import ab
from etf_core import FundConfig
from t0_common import run_main, known_names

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00404A", name="主動聯博動能50", manager="聯博投信",
                 ipo_date="2026-06-09", ipo_price=10.0)


def fetch_holdings():
    log.info(f"Fetching {ISIN} ...")
    return ab.fetch(ISIN, known_names(ETF_CODE))


def main():
    run_main(CFG, fetch_holdings, log)


if __name__ == "__main__":
    main()
