"""
00420A ETF Holdings Daily Checker & Updater (主動野村亞洲科技)

資料來源：野村投信 JSON API（純 HTTP，同 00980A／00985A／00999A 的類型 B）
  POST https://www.nomurafunds.com.tw/API/ETFAPI/api/Fund/GetFundAssets
  Payload：{"FundID": "00420A", "SearchDate": "YYYY-MM-DD"}
  - Entries.Data.Table[0]（TableTitle＝股票）：[代號, 名稱, 股數, 權重%]；
    **海外成分股用「代號 市場」格式**（6857 JP、009150 KS），台股無後綴 → 與專案慣用格式相同；
    唯一例外是陸股給 Bloomberg 的 C1／C2（688256 C1），用 market_utils.normalize_code 轉成 CH
  - Entries.Data.FundAsset：Aum（淨資產元）、Units（單位數）、NavDate（YYYY/MM/DD，斜線要轉連字號）
  - 持股含台、日、韓三地，海外成分股 ETF：**持股日是前一個交易日**（T+1），etfs.json 的 t1 設 true；
    以 SearchDate＝前一個交易日查詢，回傳的 NavDate 必須等於它才寫入（查今天會回空）

Logic: 見 t0_common.run_main(t1=True)
"""

import json
import logging
import os
import sys
import urllib.request

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
API_URL = "https://www.nomurafunds.com.tw/API/ETFAPI/api/Fund/GetFundAssets"
HOLDINGS_DIR = "holdings"
ETF_CODE = "00420A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00420A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

from etf_core import FundConfig, prev_trading_day, today_tw
from market_utils import normalize_code
from t0_common import run_main

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00420A", name="主動野村亞洲科技", manager="王柏強",
                 ipo_date="2026-11-19", ipo_price=10.0)


# --------------- Fetch & parse ---------------

def _int(s):
    return int(float(str(s).replace(",", "").strip() or 0))


def parse_response(res):
    """回傳 (holdings, aum_ntd, units, nav_date 'YYYY-MM-DD')；沒有股票表或日期 → 空持股。"""
    data = (res.get("Entries") or {}).get("Data") or {}
    fa = data.get("FundAsset") or {}
    nav_date = str(fa.get("NavDate", "")).strip().replace("/", "-")
    stock = next((t for t in data.get("Table") or [] if str(t.get("TableTitle", "")).strip() == "股票"), None)
    if not stock or not nav_date:
        return [], 0, 0, ""
    holdings = []
    for row in stock.get("Rows") or []:
        try:
            code, name, shares, weight = row[0], row[1], row[2], row[3]
            if _int(shares) <= 0:
                continue
            holdings.append({"code": normalize_code(code), "name": str(name).strip(),
                             "shares": _int(shares), "weight": float(str(weight).replace("%", ""))})
        except Exception:
            log.warning(f"Skip row: {row}")
    return holdings, _int(fa.get("Aum", 0)), _int(fa.get("Units", 0)), nav_date


def fetch_holdings():
    search_date = prev_trading_day(today_tw()).strftime("%Y-%m-%d")
    payload = json.dumps({"FundID": ETF_CODE, "SearchDate": search_date}).encode()
    req = urllib.request.Request(API_URL, data=payload,
                                 headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
    log.info(f"Fetching holdings for {search_date} ...")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read())
        holdings, aum, units, nav_date = parse_response(res)
    except Exception as e:
        log.error(f"Fetch failed: {e}")
        return None, 0, 0, ""
    log.info(f"Got {len(holdings)} stocks, NavDate={nav_date}, AUM {aum:,} ({aum / 1e8:.2f}億), Units {units:,}")
    return holdings, aum, units, nav_date


def main():
    run_main(CFG, fetch_holdings, log, t1=True)


if __name__ == "__main__":
    main()
