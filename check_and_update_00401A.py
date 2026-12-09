"""
00401A ETF Holdings Daily Checker & Updater (主動摩根台灣鑫收)

資料來源：摩根資產管理官網的產品資料 JSON（純 HTTP），抓取／解析共用 jpm.py
  （端點、欄位、日期規則、股名統一方式都寫在 jpm.py 檔頭；cusip＝TW00000401A1）
  持股清單只放股票，期貨／掩護性買權不納入（與 00406A 一致）

Logic: 見 t0_common.run_main（持股日須等於今天才寫入，不拿今天頂替）
"""

import logging
import os
import sys

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
CUSIP = "TW00000401A1"   # 其實是 ISIN
HOLDINGS_DIR = "holdings"
ETF_CODE = "00401A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00401A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

import jpm
from etf_core import FundConfig
from t0_common import run_main, known_names

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00401A", name="主動摩根台灣鑫收", manager="沈馨",
                 ipo_date="2026-04-10", ipo_price=10.0)


# --------------- Fetch & parse ---------------

def fetch_holdings():
    """抓取／解析共用 jpm.py（欄位說明與日期規則見該檔檔頭）。"""
    log.info(f"Fetching {CUSIP} ...")
    fd = jpm.fetch_product(CUSIP)
    if fd is None:
        return None, 0, 0, ""
    holdings, aum, units, data_date = jpm.parse_tw(fd, known_names(ETF_CODE))
    log.info(f"Got {len(holdings)} stocks, date={data_date}, AUM {aum:,} ({aum / 1e8:.2f}億), Units {units:,}")
    return holdings, aum, units, data_date


def main():
    run_main(CFG, fetch_holdings, log)


if __name__ == "__main__":
    main()
