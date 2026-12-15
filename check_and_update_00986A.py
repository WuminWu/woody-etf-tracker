"""
00986A ETF Holdings Daily Checker & Updater (主動台新龍頭成長)

資料來源：台新投信官網 ETF 頁面（純靜態 HTML），抓取／解析共用 tsit.py（mixed=True）
  https://www.tsit.com.tw/ETF/Home/ETFSeriesDetail/00986A
  - 全球股票：台股（"2330 TT"）＋美股／歐股（Bloomberg 代號 "GOOGL US"、"SU FP"、"IFX GY"），約 32 檔；2025/08/27 上市
  - 持股日＝頁面「YYYY/M/D每基數實際申購總價金」的日期；這檔含海外成分股，日期是**前一個交易日**（T+1），
    etfs.json 的 t1 設 true；官網日期須等於前一個交易日才寫入，不拿今天頂替
  - 規模／單位數取頁面「基金淨資產價值」與「已發行受益權單位總數」（單位數＝股，不是張）
  - 持股名稱：官網名稱是中文就保留；英文名才換成他檔已有的慣用名（known_names）
  - 頁面另有期貨（0%）與現金，不納入持股清單（與其他基金一致）

Logic: 見 t0_common.run_main(t1=True)
"""

import logging
import os
import re
import sys

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
HOLDINGS_DIR = "holdings"
ETF_CODE = "00986A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00986A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

import tsit
from etf_core import FundConfig
from t0_common import run_main, known_names

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00986A", name="主動台新龍頭成長", manager="蘇聖峰",
                 ipo_date="2025-08-27", ipo_price=10.0)


def fetch_holdings():
    html = tsit.fetch_page(ETF_CODE)
    if not html:
        return None, 0, 0, ""
    holdings = tsit.parse_holdings(html, mixed=True)
    aum, units = tsit.parse_aum(html)
    data_date = tsit.parse_holdings_date(html) or ""
    names = known_names(ETF_CODE)
    for h in holdings:
        if not re.search(r"[\u4e00-\u9fff]", h["name"]):   # 官網名稱已是中文就保留，英文才換成他檔的慣用名
            h["name"] = names.get(h["code"], h["name"])
    return holdings, aum, units, data_date


def main():
    run_main(CFG, fetch_holdings, log, t1=True)


if __name__ == "__main__":
    main()
