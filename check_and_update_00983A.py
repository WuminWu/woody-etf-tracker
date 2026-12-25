"""
00983A ETF Holdings Daily Checker & Updater (主動中信ARK創新)

資料來源：中信投信官方 API（與 00406A / 00995A 同一組：AuthToken → ETFHoldingWeight）
  https://www.ctbcinvestments.com.tw/API/etf/ETFHoldingWeight   FID＝E0034（CNO 00586267）
  - 全美股（約 40 檔，ARK 顛覆式創新主題）；2025/06/18 上市；經理人：唐祖蔭、王建武
  - 持股代號本來就是「TICKER 市場」（SPCX US、TSLA US…），不必轉換
  - 海外成分股 ETF：持股日是**前一個交易日**（T+1），etfs.json 的 t1 設 true；
    API 回的 NAV_DT 須等於「前一個交易日」才寫入，不拿今天頂替
  - 只收 STOCK 區段；現金／應收付不納入持股清單（與其他基金一致）
  - 中信 API 約 20:30 後會直接斷線（503／RemoteDisconnected）：今天的持股檔存在就不連線，
    暫時性錯誤重試 3 次（5s、15s）

Logic: 見 t0_common.run_main(t1=True)
"""

import http.client
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
ETF_CODE = "00983A"
CTBC_FID = "E0034"
CTBC_BASE = "https://www.ctbcinvestments.com.tw/API"
CTBC_REFERER = "https://www.ctbcinvestments.com/"
HOLDINGS_DIR = "holdings"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00983A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

from etf_core import FundConfig, holdings_exist_for, prev_trading_day, today_tw
from market_utils import normalize_code
from t0_common import run_main, known_names

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00983A", name="主動中信ARK創新", manager="唐祖蔭、王建武",
                 ipo_date="2025-06-18", ipo_price=10.0)

# 中信官網偶爾直接斷線或逾時：暫時性錯誤等幾秒重試；4xx 不重試，避免藏住真正的錯誤
_RETRY_WAITS = (5, 15)


def _is_transient(e):
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500 or e.code == 429
    return isinstance(e, (urllib.error.URLError, http.client.HTTPException,
                          ConnectionError, TimeoutError))


def _post(url, body):
    data = json.dumps(body).encode()
    for attempt in range(len(_RETRY_WAITS) + 1):
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json", "Referer": CTBC_REFERER},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except Exception as e:
            if attempt >= len(_RETRY_WAITS) or not _is_transient(e):
                raise
            wait = _RETRY_WAITS[attempt]
            log.warning(f"CTBC 請求失敗（{type(e).__name__}: {e}），{wait}s 後重試 "
                        f"({attempt + 1}/{len(_RETRY_WAITS)})")
            time.sleep(wait)


def _num(s):
    return float(str(s).replace(",", "") or 0)


def parse(data, names):
    """ETFHoldingWeight 的 Data → (holdings, aum_ntd, units_shares, data_date)。"""
    fa = data["FundAssets"][0]
    data_date = str(fa.get("NAV_DT", ""))[:10]
    aum = int(_num(fa.get("基金淨資產", 0)))
    units = int(_num(fa.get("基金在外流通單位數", 0)))   # 單位數＝股（不是張）

    holdings = []
    sec = next((x for x in data.get("FundAssetsDetail", []) if x.get("Code") == "STOCK"), None)
    for it in (sec or {}).get("Data", []):
        code = normalize_code(it.get("code_", ""))   # 中信陸股用 C1／C2（同公司 E0020），統一成 CH
        try:
            shares = int(_num(it.get("qty_")))
            weight = float(it.get("weights_"))
        except (TypeError, ValueError):
            continue
        if not code or weight <= 0 or shares <= 0:
            continue
        name = str(it.get("name_", "")).strip()
        if not re.search(r"[\u4e00-\u9fff]", name):   # 中信給的是中文名，保留；非中文才換成他檔的慣用名
            name = names.get(code, name)
        holdings.append({"code": code, "name": name,
                         "shares": shares, "weight": weight})
    log.info(f"AUM {aum:,} NTD, units {units:,}, date {data_date}, {len(holdings)} stocks")
    return holdings, aum, units, data_date


def fetch_holdings():
    token = _post(f"{CTBC_BASE}/home/AuthToken?token=www.ctbcinvestments.com",
                  {"token": "www.ctbcinvestments.com"})["Data"]["token"]
    q = urllib.parse.quote(token, safe="")
    d = today_tw().strftime("%Y/%m/%d")
    resp = _post(f"{CTBC_BASE}/etf/ETFHoldingWeight?token={q}",
                 {"token": token, "FID": CTBC_FID, "StartDate": d})
    if resp.get("ResultCode") != 0:
        log.error(f"API error: {resp.get('ResultMsg')}")
        return [], 0, 0, ""
    CFG.alloc_raw = resp["Data"]      # 資產配置用同一份（t0_common 會傳給 get_alloc）
    return parse(resp["Data"], known_names(ETF_CODE))


def main():
    # 預期持股日（前一交易日）的檔已存在就不連中信：約 20:30 後 API 會斷線，
    # 18:00 那輪抓到後，晚上剩下的幾輪不必再打 API（也就不會因斷線發異常通知）。
    expected = prev_trading_day(today_tw()).strftime("%Y-%m-%d")
    if "--save-only" not in sys.argv and holdings_exist_for(CFG, expected):
        log.info(f"Holdings for {expected} already exist. Nothing to do（未連線中信）.")
        return
    run_main(CFG, fetch_holdings, log, t1=True)


if __name__ == "__main__":
    main()
