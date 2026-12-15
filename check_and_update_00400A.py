"""
00400A ETF Holdings Daily Checker & Updater (國泰台股動能高息主動式ETF)

Logic (類型 J：cathaysite cwapi JSON API):
1. GET https://cwapi.cathaysite.com.tw/api/ETF/GetETFDetailStockList?FundCode=EA&SearchDate=YYYY/MM/DD
   - 回傳 [{stockCode, stockName(中文), volumn("440,000"), weights("8.54")}, ...]
   - 查無該日資料時 returnCode=4005 → 視為尚未更新
2. GET .../api/ETF/GetETFAssets?FundCode=EA&SearchDate=YYYY/MM/DD
   - preDate（資料日期）、fundNav（淨資產）、fundOutstandingShares（在外流通單位數）
   - 也吃 SearchDate → 可查歷史日（不帶則回最新一天）
   ※ 2026-12-11 起 Akamai 擋非瀏覽器請求（403），header 用 alloc_sources.CATHAY_HDR
3. 驗證 preDate == 今天才寫入
4. 比對前一日、抓股價、產生 data_00400A.json、寫入 Sheets、發 Telegram

注意：00400A 於 2026/4/9 掛牌（IPO 價 10 元），update_prices.py 的 IPO_BASELINE
已設定掛牌年以 IPO 價計算 YTD。配息為「月配」。
"""

import json
import os
import re
import sys
import logging
import urllib.request
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序

# --------------- Config ---------------
API_BASE = "https://cwapi.cathaysite.com.tw/api"
FUND_CODE = "EA"            # cwapi 內部代碼（網址 slug 是 EEA，API 用 EA）
HOLDINGS_DIR = "holdings"
DATA_FILE = "data_00400A.json"
ETF_CODE = "00400A"
MANAGER = "梁恩溢"
IPO_DATE = "2026-04-09"
IPO_PRICE = 10.0

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00400A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

# --- 共用核心（等價重構，見 etf_core.py 檔頭）---
from alloc_sources import get_alloc, CATHAY_HDR   # 🧩 各投信資產配置；CATHAY_HDR＝過 Akamai 的瀏覽器 header
from etf_core import (
    notification_text, FundConfig, build_data_json, get_price, fmt_zhang, today_tw,
    holdings_exist_for, load_prev_holdings, save_holdings, is_trading_day, prev_trading_day,
    next_trading_day,
)

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00400A", name="國泰動能高息", manager="梁恩溢",
                 ipo_date="2026-04-09", ipo_price=10.0, notify_name="國泰台股動能高息")


# --------------- Helpers ---------------

def api_get(path):
    req = urllib.request.Request(f"{API_BASE}/{path}", headers=CATHAY_HDR)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def fetch_holdings(search_date_str):
    """
    search_date_str: "YYYY/MM/DD"
    Returns [{code, name, shares, weight}, ...]；該日無資料回傳 []。
    """
    qs = urllib.parse.urlencode({"FundCode": FUND_CODE, "SearchDate": search_date_str})
    d = api_get(f"ETF/GetETFDetailStockList?{qs}")
    if d.get("returnCode") != "2000" or not isinstance(d.get("result"), list):
        log.info(f"StockList returnCode={d.get('returnCode')} ({d.get('returnMessage')})")
        return []
    holdings = []
    for it in d["result"]:
        code = (it.get("stockCode") or "").strip()
        if not re.fullmatch(r'\d{4,6}[A-Z]?', code):
            continue
        try:
            shares = int((it.get("volumn") or "0").replace(",", ""))
            weight = float(it.get("weights") or 0)
        except ValueError:
            continue
        holdings.append({"code": code, "name": (it.get("stockName") or code).strip(),
                         "shares": shares, "weight": weight})
    return holdings


def fetch_assets(search_date_str=None):
    """search_date_str: "YYYY/MM/DD"（None＝最新一天）。Returns (data_date_str 'YYYY-MM-DD', aum_ntd, units)。"""
    q = {"FundCode": FUND_CODE}
    if search_date_str:
        q["SearchDate"] = search_date_str
    d = api_get(f"ETF/GetETFAssets?{urllib.parse.urlencode(q)}")
    res = d.get("result") or {}
    pre_date = (res.get("preDate") or "").replace("/", "-")
    aum = int((res.get("fundNav") or "0").replace(",", "") or 0)
    units = int((res.get("fundOutstandingShares") or "0").replace(",", "") or 0)
    return pre_date, aum, units


def fetch_day(date_str):
    """補缺口用（backfill_gap.py）：date_str 'YYYY-MM-DD' → (holdings, aum_ntd, units)；
    來源查無該日或日期對不上回傳 ([], 0, 0)。"""
    sd = date_str.replace("-", "/")
    holdings = fetch_holdings(sd)
    assets_date, aum_ntd, units = fetch_assets(sd)
    if not holdings or assets_date != date_str:
        return [], 0, 0
    return holdings, aum_ntd, units


def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


# --------------- Main ---------------

def main():
    run_date = datetime.now(timezone(timedelta(hours=8))).date()
    data_date_str = run_date.strftime("%Y-%m-%d")
    search_date_str = run_date.strftime("%Y/%m/%d")

    log.info(f"=== 00400A Check & Update started ===")
    log.info(f"  Run date / Data date: {data_date_str}")

    if holdings_exist_for(CFG, data_date_str):
        log.info(f"Holdings for {data_date_str} already exist. Nothing to do.")
        return

    try:
        today_holdings = fetch_holdings(search_date_str)
        assets_date, aum_ntd, units = fetch_assets(search_date_str)
    except Exception as e:
        log.error(f"API fetch failed: {e}")
        send_telegram(f"⏳ 00400A 國泰台股動能高息 持股尚未更新\n📅 資料日期：{data_date_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    log.info(f"Parsed {len(today_holdings)} holdings, assets date: {assets_date}, "
             f"AUM: {aum_ntd:,} NTD, Units: {units:,}")

    # 日期驗證：以今天為 SearchDate 查詢，查無資料即尚未更新；
    # GetETFAssets 的 preDate 也需等於今天（雙重驗證，防排程跨日）
    if not today_holdings or assets_date != data_date_str:
        log.info(f"Not updated yet (holdings={len(today_holdings)}, assetsDate={assets_date}).")
        send_telegram(f"⏳ 00400A 國泰台股動能高息 持股尚未更新\n📅 資料日期：{data_date_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    json_path = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{data_date_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(today_holdings, f, ensure_ascii=False, indent=2)

    prev_holdings = load_prev_holdings(CFG, data_date_str)
    _alloc = get_alloc(CFG.code, data_date_str)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, data_date_str, aum_ntd=aum_ntd, units=units, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])

    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
