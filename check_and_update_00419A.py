"""
00419A ETF Holdings Daily Checker & Updater (主動施羅德AI台股)

資料來源：施羅德官網「ETF 專區」背後的 JSON API（純 HTTP，無需 Playwright）
  GET https://fev2-vite.schdr.eu-central-1.isgdigital.com/api/v1/getEtfPcfAndFundHoldings
      ?isin=TW00000419A3&externalId=SCHDR_F00002KHVY&location=tw&channel=etf&language=zh-tw
  - 官網頁面 https://www.schroders.com/zh-tw/tw/individual/fund-centre/etf/?...&externalId=SCHDR_F00002KHVY
    是 SPA，持股是前端打這支 API 渲染的；API 不吃日期參數，永遠回最新一天
  - 回傳欄位值含 HTML 實體與 <span>（&#26106; → 旺、<span class="monetary">2,000</span>），要先 unescape＋去標籤
  - fxPcfSubscriptionRedemptionSection：
      subscriptionRedemption.items[attribute=netAssets / totalOutstandingUnits]：規模（元）／已發行單位數，
        各帶 asOfDate（DD.MM.YYYY）＝持股日；heading 的「申購買回清單公告日」是**下一個**營業日，不能當持股日
      holdings.groups[title=股票].rows：[代號.TW/.TWO, 名稱, 股數, 總金額, 權重%]
  - 持股日＝netAssets 的 asOfDate；權重＝市值／當日淨資產（台積電 6,000 股×2120＝12.72M／251.7M＝5.05% 對得上 12/09 收盤）

Logic: 見 t0_common.run_main（持股日須等於今天才寫入，不拿今天頂替）
"""

import html
import json
import logging
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
API_URL = "https://fev2-vite.schdr.eu-central-1.isgdigital.com/api/v1/getEtfPcfAndFundHoldings"
API_PARAMS = {"isin": "TW00000419A3", "externalId": "SCHDR_F00002KHVY",
              "location": "tw", "channel": "etf", "language": "zh-tw"}
HOLDINGS_DIR = "holdings"
ETF_CODE = "00419A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00419A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

from etf_core import FundConfig
from t0_common import run_main

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00419A", name="主動施羅德AI台股", manager="游信凱",
                 ipo_date="2026-11-26", ipo_price=10.0)


# --------------- Fetch & parse ---------------

def _txt(s):
    """HTML 實體＋標籤 → 純文字。"""
    return re.sub(r"<[^>]+>", "", html.unescape(str(s or ""))).strip()


def _num(s):
    s = _txt(s).replace(",", "").replace("%", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else 0.0


def parse_response(res):
    """回傳 (holdings, aum_ntd, units, data_date 'YYYY-MM-DD')；解析不出持股日就回空持股。"""
    sec = res.get("fxPcfSubscriptionRedemptionSection") or {}

    items = {it.get("attribute"): it for it in (sec.get("subscriptionRedemption") or {}).get("items") or []}
    net = items.get("netAssets") or {}
    units_it = items.get("totalOutstandingUnits") or {}
    aum_ntd = int(_num(net.get("value")))
    units = int(_num(units_it.get("value")))
    try:
        data_date = datetime.strptime(_txt(net.get("asOfDate")), "%d.%m.%Y").strftime("%Y-%m-%d")
    except ValueError:
        return [], 0, 0, ""

    holdings = []
    for g in (sec.get("holdings") or {}).get("groups") or []:
        if _txt(g.get("title")) != "股票":
            continue
        for row in g.get("rows") or []:
            try:
                code = _txt(row[0]).split(".")[0]          # 6223.TWO → 6223
                if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
                    continue
                holdings.append({
                    "code": code,
                    "name": _txt(row[1]),
                    "shares": int(_num(row[2])),
                    "weight": _num(row[4]),
                })
            except Exception:
                log.warning(f"Skip row: {row}")
    return holdings, aum_ntd, units, data_date


def fetch_holdings():
    url = API_URL + "?" + urllib.parse.urlencode(API_PARAMS)
    log.info(f"Fetching {API_URL} ...")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read())
        holdings, aum, units, data_date = parse_response(res)
    except Exception as e:
        log.error(f"Fetch failed: {e}")
        return None, 0, 0, ""
    log.info(f"Got {len(holdings)} stocks, date={data_date}, AUM {aum:,} ({aum / 1e8:.2f}億), Units {units:,}")
    return holdings, aum, units, data_date


def main():
    run_main(CFG, fetch_holdings, log)


if __name__ == "__main__":
    main()
