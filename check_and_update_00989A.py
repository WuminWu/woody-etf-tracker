"""
00989A ETF Holdings Daily Checker & Updater (主動摩根美國科技)

資料來源：摩根資產管理官網的產品資料 JSON（純 HTTP），抓取／解析共用 jpm.py
  （端點、欄位、日期規則寫在 jpm.py 檔頭；ISIN＝TW00000989A5）
  - 美國科技股（US 市場，約 60 檔，含 ANT、PANW、META…）；2025/10/14 上市；經理人蓋欣聖；季配息
  - 海外成分股 ETF：持股日是**前一個交易日**（T+1），etfs.json 的 t1 設 true；
    官網日期須等於「前一個交易日」才寫入，不拿今天頂替
  - 持股代號轉成「TICKER 市場」格式；市場碼與 Yahoo 代號規則見 market_utils
  - 只收股票；期貨／現金不納入持股清單（與 00406A 一致）

Logic: 見 t0_common.run_main(t1=True)
"""

import logging
import os
import sys

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
CUSIP = "TW00000989A5"   # 其實是 ISIN（TW + 00000989A + 檢查碼 5）
HOLDINGS_DIR = "holdings"
ETF_CODE = "00989A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00989A"),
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
CFG = FundConfig(code="00989A", name="主動摩根美國科技", manager="蓋欣聖",
                 ipo_date="2025-10-14", ipo_price=10.0)


# --------------- Fetch & parse ---------------

def fetch_holdings():
    log.info(f"Fetching {CUSIP} ...")
    fd = jpm.fetch_product(CUSIP)
    if fd is None:
        return None, 0, 0, ""
    holdings, aum, units, data_date = jpm.parse_overseas(fd, known_names(ETF_CODE))
    log.info(f"Got {len(holdings)} stocks, date={data_date}, AUM {aum:,} ({aum / 1e8:.2f}億), Units {units:,}")
    return holdings, aum, units, data_date


def main():
    run_main(CFG, fetch_holdings, log, t1=True)


if __name__ == "__main__":
    main()
