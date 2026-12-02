"""
00413A ETF Holdings Daily Checker & Updater (主動玉山關鍵科技)

資料來源：玉山投信 ETF 專區 API（純 HTTP，無需 Playwright）
  POST https://www.esunam.com/ETFAPI/GetFundAssets   body {"FundID": "54"}
  - FundID 是玉山內部基金編號（54），不是證券代號（傳 "00413A" 回「查無資料」）；
    由 POST /ETFAPI/GetETFOverview 查得（StcokNo=00413A → FundNo=54）
  - **API 不吃日期參數，永遠回最新一天**（傳 SearchDate 也被忽略）→ 資料日期一律以
    回傳的 FundAsset.NavDate 為準，不是交易日、晚於今天、或缺漏就不寫入
  - Entries.Data.FundAsset：Aum（淨資產元）、Units（流通單位數）、Nav、NavDate（YYYY/MM/DD）
  - Entries.Data.Table：第一張是資產配置（股票／期貨／現金），TableTitle="股票" 那張才是持股
    （欄位：股票代號、股票名稱、股數、權重(%)）

Logic:
1. 抓最新持股，驗證 NavDate
2. 該日 holdings 已存在 → 結束；否則存檔、與前一份比較
3. 產生 data_00413A.json、寫試算表、發 Telegram
"""

import json
import os
import sys
import logging
import urllib.request
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序

# --------------- Config ---------------
API_URL = "https://www.esunam.com/ETFAPI/GetFundAssets"
ESUN_FUND_ID = "54"   # 玉山內部編號（GetETFOverview：StcokNo 00413A → FundNo 54）
HOLDINGS_DIR = "holdings"
ETF_CODE = "00413A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00413A"),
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
CFG = FundConfig(code="00413A", name="主動玉山關鍵科技", manager="郭明玉")


# --------------- Helpers ---------------

def _num(s):
    return str(s).replace(",", "").replace("%", "").strip()


def fetch_holdings():
    """回傳 (holdings, aum_ntd, units, nav_date YYYY-MM-DD)；失敗回 (None, 0, 0, "")。"""
    payload = json.dumps({"FundID": ESUN_FUND_ID}).encode()
    req = urllib.request.Request(
        API_URL, data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    )
    log.info(f"Fetching {API_URL} (FundID={ESUN_FUND_ID}) ...")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            result = json.loads(r.read())
        data = (result.get("Entries") or {}).get("Data") or {}
        fa = data.get("FundAsset") or {}
        nav_date = str(fa.get("NavDate", "")).strip().replace("/", "-")
        aum_ntd = int(float(_num(fa.get("Aum", "0")) or 0))
        units = int(float(_num(fa.get("Units", "0")) or 0))

        holdings = []
        for table in data.get("Table") or []:
            if str(table.get("TableTitle", "")).strip() != "股票":
                continue
            for row in table.get("Rows") or []:
                try:
                    holdings.append({
                        "code": str(row[0]).strip(),
                        "name": str(row[1]).strip(),
                        "shares": int(float(_num(row[2]))),
                        "weight": float(_num(row[3])),
                    })
                except Exception:
                    log.warning(f"Skip row: {row}")
        log.info(f"Got {len(holdings)} stocks, NavDate={nav_date}, "
                 f"AUM {aum_ntd:,} NTD ({aum_ntd/1e8:.2f}億), Units {units:,}")
        return holdings, aum_ntd, units, nav_date
    except Exception as e:
        log.error(f"Fetch failed: {e}")
        return None, 0, 0, ""


def valid_nav_date(nav_date, run_date):
    """NavDate 必須是 YYYY-MM-DD、交易日、且不晚於今天；否則不可寫入（不拿今天頂替）。"""
    try:
        d = datetime.strptime(nav_date, "%Y-%m-%d").date()
    except Exception:
        return False
    return d <= run_date and is_trading_day(d)


def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


def main():
    run_date = datetime.now(timezone(timedelta(hours=8))).date()
    run_date_str = run_date.strftime("%Y-%m-%d")
    expected_str = prev_trading_day(run_date).strftime("%Y-%m-%d")

    log.info(f"=== 00413A Check & Update started ===")
    log.info(f"  Run date:  {run_date_str}")

    holdings, aum_ntd, units, nav_date = fetch_holdings()
    if not holdings or not valid_nav_date(nav_date, run_date):
        log.warning(f"玉山 API 無有效資料（NavDate={nav_date!r}，{len(holdings or [])} 檔），不寫入")
        if not holdings_exist_for(CFG, expected_str):
            send_telegram(f"⏳ 00413A 主動玉山關鍵科技 持股尚未更新\n📅 資料日期：{expected_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    if holdings_exist_for(CFG, nav_date):
        # API 只給最新一天：已存過＝今天的還沒出來（或已處理），前一交易日有就不吵
        log.info(f"Holdings for {nav_date} already exist. Nothing to do.")
        if nav_date < expected_str:
            send_telegram(f"⏳ 00413A 主動玉山關鍵科技 持股尚未更新\n📅 資料日期：{expected_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    save_holdings(CFG, nav_date, holdings)
    prev_holdings = load_prev_holdings(CFG, nav_date)
    _alloc = get_alloc(CFG.code, nav_date)
    wrapper = build_data_json(CFG, holdings, prev_holdings, nav_date, aum_ntd=aum_ntd, units=units, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])

    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
