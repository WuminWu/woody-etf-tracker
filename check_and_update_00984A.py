"""
00984A ETF Holdings Daily Checker & Updater (主動安聯台灣高息)

Data source: Allianz official site - intercepts GetFundAssets API via Playwright
https://etf.allianzgi.com.tw/etf-info/E0001?tab=4
"""

import json
import logging
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from playwright.sync_api import sync_playwright
from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序

# --------------- Config ---------------
ETF_CODE = "00984A"
ETF_NAME = "主動安聯台灣高息"
MANAGER = "安聯投信"
PAGE_URL = "https://etf.allianzgi.com.tw/etf-info/E0001?tab=4"
API_KEYWORD = "GetFundAssets"
HOLDINGS_DIR = "holdings"
DATA_FILE = f"data_{ETF_CODE}.json"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

os.chdir(os.path.dirname(os.path.abspath(__file__)))


from tw_calendar import TW_MARKET_HOLIDAYS, last_trading_day   # 單一來源：台股休市日（tw_calendar.py）

# --- 共用核心（等價重構，見 etf_core.py 檔頭）---
from alloc_sources import get_alloc   # 🧩 各投信資產配置（現金／期貨／保證金…）
from etf_core import (
    notification_text, FundConfig, build_data_json, get_price, fmt_zhang, today_tw,
    holdings_exist_for, load_prev_holdings, save_holdings, is_trading_day, prev_trading_day,
    next_trading_day,
)

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00984A", name="主動安聯台灣高息", manager="安聯投信",
                 units_are_zhang=True, aum_yf_fallback=True, aum_carry_prev=False,
                 has_futures=True, notify_top_n=10)   # 持股含 TX 台指期，不可當個股統計


from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00984A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)


# --------------- Allianz API Fetcher ---------------

def fetch_fund_assets():
    """Navigate to Allianz ETF page and intercept GetFundAssets + GetFundDetail API responses."""
    captured = {}

    def handle_response(response):
        url = response.url
        if API_KEYWORD in url:
            try:
                captured["data"] = response.json()
                log.info(f"Captured holdings API: {url}")
            except Exception as e:
                log.warning(f"Failed to parse holdings response: {e}")
        elif "GetFundDetail" in url:
            try:
                body = response.json()
                manager = body.get("Entries", {}).get("CManager", "")
                if manager:
                    captured["manager"] = manager
                    log.info(f"Captured manager: {manager}")
            except Exception as e:
                log.warning(f"Failed to parse GetFundDetail response: {e}")

    log.info(f"Launching Playwright to fetch {PAGE_URL} ...")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            locale="zh-TW",
        )
        page = context.new_page()
        page.on("response", handle_response)
        try:
            # Navigate to tab=1 first to trigger GetFundDetail (manager info)
            page.goto(PAGE_URL.replace("tab=4", "tab=1"), wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(4000)
            # Then navigate to tab=4 for holdings
            page.goto(PAGE_URL, wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(8000)
        except Exception as e:
            log.warning(f"Page load issue (non-fatal): {e}")
        browser.close()

    return captured.get("data"), captured.get("manager")


def parse_fund_assets(raw_data):
    """
    Parse Allianz GetFundAssets response.
    Returns (holdings_list, aum_ntd, units_zhang, nav, pcf_date_str)
    """
    try:
        entries = raw_data["Entries"]["Data"]
        fa = entries["FundAsset"]
        tables = entries["Table"]
    except (KeyError, TypeError) as e:
        log.error(f"Unexpected API structure: {e}")
        return None, 0, 0, 0.0, ""

    # FundAsset fields
    try:
        aum_ntd = float(str(fa.get("Aum", "0")).replace(",", ""))
        units_raw = float(str(fa.get("Units", "0")).replace(",", ""))
        units_zhang = int(units_raw // 1000)
        nav = float(fa.get("Nav", 0))
        # Prefer NavDate (actual data date) over PCFDate (future creation/redemption basket date)
        pcf_date_str = str(fa.get("NavDate", fa.get("PCFDate", ""))).replace("/", "-")
        log.info(f"AUM: {aum_ntd:,.0f} NTD, Units: {units_zhang:,}張, NAV: {nav}, PCF Date: {pcf_date_str}")
    except Exception as e:
        log.warning(f"FundAsset parse error: {e}")
        aum_ntd, units_zhang, nav, pcf_date_str = 0, 0, 0.0, ""

    holdings = []

    # Table[1] = stocks: each row is [rank, code, name, shares, weight%]
    stock_rows = tables[1]["Rows"] if len(tables) > 1 else []
    for row in stock_rows:
        try:
            if len(row) < 5:
                continue
            code_raw = str(row[1]).strip()
            name = str(row[2]).strip()
            shares = int(float(str(row[3]).replace(",", "")))
            weight = float(str(row[4]).replace("%", "").replace(",", ""))
            # Extract numeric stock code (4-6 digits)
            m = re.match(r'^(\d{4,6})', code_raw)
            if not m or weight <= 0:
                continue
            code = m.group(1)
            holdings.append({
                "code": code, "name": name,
                "shares": shares, "weight": weight,
                "is_futures": False,
            })
        except Exception:
            continue

    # Table[2] = futures: each row is [rank, code, name, contracts, weight%, expiry]
    futures_rows = tables[2]["Rows"] if len(tables) > 2 else []
    for row in futures_rows:
        try:
            if len(row) < 5:
                continue
            code_raw = str(row[1]).strip()
            name = str(row[2]).strip()
            contracts = int(float(str(row[3]).replace(",", "")))
            weight = float(str(row[4]).replace("%", "").replace(",", ""))
            if weight <= 0:
                continue
            holdings.append({
                "code": code_raw, "name": name,
                "shares": contracts, "weight": weight,
                "is_futures": True,
            })
        except Exception:
            continue

    log.info(f"Parsed {len(holdings)} holdings ({len(stock_rows)} stocks, {len(futures_rows)} futures)")
    return holdings, aum_ntd, units_zhang, nav, pcf_date_str


# --------------- Helpers ---------------

def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


def main():
    log.info(f"=== {ETF_CODE} Check & Update started ===")

    # 最新交易日已經存過就不用開瀏覽器（每次固定等 12 秒以上，一天 7 輪）；
    # 更晚的日期下面本來就不收，所以連線也不會拿到新東西
    latest_str = last_trading_day(datetime.now(timezone(timedelta(hours=8))).date()).isoformat()
    if holdings_exist_for(CFG, latest_str):
        log.info(f"Holdings for {latest_str} already exist. Nothing to do（未連線來源）.")
        return

    raw_data, manager = fetch_fund_assets()
    if not raw_data:
        log.error("No data captured from Allianz API. Exiting.")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 無法取得持股資料\n🔄 請檢查 Playwright 抓取是否正常")
        return
    if manager:
        log.info(f"Manager from API: {manager}")

    today_holdings, aum_ntd, units_zhang, nav, data_date_str = parse_fund_assets(raw_data)

    if not today_holdings:
        log.error("No holdings parsed. Exiting.")
        return

    run_date = datetime.now(timezone(timedelta(hours=8))).date()

    # 日期缺漏／無法解析／未來日／非交易日 → 不寫入。舊版會硬改成前一交易日，
    # 等於把「不知道哪天」的持股存到別天，加減碼整份算錯（00412A 早已改成不寫入）
    bad = None
    if not data_date_str:
        bad = "API 沒有 NavDate"
    else:
        try:
            parsed_date = datetime.strptime(data_date_str, "%Y-%m-%d").date()
            if parsed_date > run_date or parsed_date.weekday() >= 5 or parsed_date in TW_MARKET_HOLIDAYS:
                bad = f"API 日期 {data_date_str} 為未來日或非交易日"
        except ValueError:
            bad = f"API 日期無法解析：{data_date_str!r}"
    if bad:
        log.warning(f"{bad}，本次不寫入")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新（{bad}）\n🔄 將於 30 分鐘後再次檢查...")
        return

    log.info(f"Data date: {data_date_str}")

    if holdings_exist_for(CFG, data_date_str):
        log.info(f"Holdings for {data_date_str} already exist. Nothing to do.")
        return

    json_path = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{data_date_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(today_holdings, f, ensure_ascii=False, indent=2)
    log.info(f"Saved holdings snapshot: {json_path}")

    prev_holdings = load_prev_holdings(CFG, data_date_str)
    _alloc = get_alloc(CFG.code, data_date_str, raw=raw_data)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, data_date_str,
                                  aum_ntd, units_zhang, manager=manager, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])

    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
