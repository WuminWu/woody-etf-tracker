"""
00401A ETF Holdings Daily Checker & Updater (主動摩根台灣鑫收)

資料來源：摩根資產管理官網的產品資料 JSON（純 HTTP，無需 Playwright）
  GET https://am.jpmorgan.com/FundsMarketingHandler/product-data
      ?cusip=TW00000401A1&country=tw&role=twetf&language=zh&userLoggedIn=false
  - 官網 #/portfolio、#/pcf 分頁就是讀這支；cusip 是證券的 ISIN（TW00000401A1），不是代號
  - 不吃日期參數，永遠回最新一天
  - fundData.stringValueWrapper.holdingLatestDate：持股日（YYYY-MM-DD）
  - fundData.holdings.pcfEquityHoldings.data：股票持股
      securityTicker（代號）、securityDescription（公司**全名**）、shares、marketValuePercent（佔淨資產 %）
  - fundData.shareClass.netGrossAssetClass／grossAssetClassEffectiveDate：淨資產（元）與其日期；
    sharesOutstanding：已發行單位數（股）。淨資產日期對不上持股日就不用（規模給 0，build_data_json 沿用前一日）
  - 同一份 JSON 還有 pcfFutureHoldings（台指期）、pcfOptionsHoldings（掩護性買權，賣出的臺指選擇權）、
    pcfCashHoldings；與 00406A 一致，持股清單只放股票，期貨／選擇權不納入個股統計
  - 股名：官網給全名（台灣積體電路製造），其他投信是簡稱（台積電）→ 以其他 ETF 已有的簡稱統一，查不到才用官網名

Logic: 見 t0_common.run_main（持股日須等於今天才寫入，不拿今天頂替）
"""

import json
import logging
import os
import re
import sys
import time
import urllib.request

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
API_URL = ("https://am.jpmorgan.com/FundsMarketingHandler/product-data"
           "?cusip=TW00000401A1&country=tw&role=twetf&language=zh&userLoggedIn=false")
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

from etf_core import FundConfig
from t0_common import run_main, known_names

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00401A", name="主動摩根台灣鑫收", manager="沈馨",
                 ipo_date="2026-04-10", ipo_price=10.0)


# --------------- Fetch & parse ---------------

def parse_response(res, names=None):
    """回傳 (holdings, aum_ntd, units, data_date 'YYYY-MM-DD')。names：代號→簡稱，用來統一股名。"""
    names = names or {}
    fd = res.get("fundData") or {}
    data_date = str((fd.get("stringValueWrapper") or {}).get("holdingLatestDate") or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data_date):
        return [], 0, 0, ""

    holdings = []
    for row in ((fd.get("holdings") or {}).get("pcfEquityHoldings") or {}).get("data") or []:
        try:
            code = str(row.get("securityTicker") or "").strip()
            shares = int(row.get("shares") or 0)
            weight = float(row.get("marketValuePercent") or 0)
            if not re.fullmatch(r"\d{4,6}[A-Z]?", code) or shares <= 0:
                continue
            holdings.append({
                "code": code,
                "name": names.get(code) or str(row.get("securityDescription") or "").strip(),
                "shares": shares,
                "weight": round(weight, 2),
            })
        except Exception:
            log.warning(f"Skip row: {row}")

    sc = fd.get("shareClass") or {}
    aum_ntd, units = 0, 0
    if str(sc.get("grossAssetClassEffectiveDate") or "") == data_date:
        aum_ntd = int(float(sc.get("netGrossAssetClass") or 0))
        units = int(float(sc.get("sharesOutstanding") or 0))
    else:
        log.warning(f"淨資產日期 {sc.get('grossAssetClassEffectiveDate')!r} 與持股日 {data_date} 不同，規模先給 0")
    return holdings, aum_ntd, units, data_date


def fetch_holdings():
    log.info(f"Fetching {API_URL} ...")
    last = None
    for wait in (0, 5, 15):          # 摩根偶爾回 5xx／斷線：最多 3 次
        time.sleep(wait)
        try:
            req = urllib.request.Request(API_URL, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                res = json.loads(r.read())
            holdings, aum, units, data_date = parse_response(res, known_names(ETF_CODE))
            log.info(f"Got {len(holdings)} stocks, date={data_date}, AUM {aum:,} ({aum / 1e8:.2f}億), Units {units:,}")
            return holdings, aum, units, data_date
        except Exception as e:
            last = e
            log.warning(f"Fetch attempt failed: {e}")
    log.error(f"Fetch failed: {last}")
    return None, 0, 0, ""


def main():
    run_main(CFG, fetch_holdings, log)


if __name__ == "__main__":
    main()
