"""
00406A ETF Holdings Daily Checker & Updater (主動中信台灣收益成長)

Data source: CTBC Investments official API
https://www.ctbcinvestments.com.tw/Etf/00682450/Combination
API: https://www.ctbcinvestments.com.tw/API/etf/ETFHoldingWeight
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
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序

# --------------- Config ---------------
ETF_CODE = "00406A"
ETF_NAME = "主動中信台灣收益成長"
MANAGER = "中信投信"
CTBC_FID = "E0038"
CTBC_CNO = "00682450"
CTBC_BASE = "https://www.ctbcinvestments.com.tw/API"
CTBC_REFERER = "https://www.ctbcinvestments.com/"
HOLDINGS_DIR = "holdings"
DATA_FILE = f"data_{ETF_CODE}.json"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00406A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)


# --------------- CTBC API ---------------

# 中信官網偶爾會直接斷線（RemoteDisconnected）或逾時；這類暫時性錯誤等幾秒重試，
# 4xx（請求本身有問題）不重試，避免把真正的錯誤藏起來。
_RETRY_WAITS = (5, 15)   # 第 1、2 次失敗後各等幾秒；共最多 3 次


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
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except Exception as e:
            if attempt >= len(_RETRY_WAITS) or not _is_transient(e):
                raise
            wait = _RETRY_WAITS[attempt]
            log.warning(f"CTBC 請求失敗（{type(e).__name__}: {e}），{wait}s 後重試 "
                        f"({attempt + 1}/{len(_RETRY_WAITS)})：{url.split('?')[0]}")
            time.sleep(wait)


def get_ctbc_token():
    resp = _post(
        f"{CTBC_BASE}/home/AuthToken?token=www.ctbcinvestments.com",
        {"token": "www.ctbcinvestments.com"}
    )
    token = resp["Data"]["token"]
    log.info(f"CTBC token acquired: {token[:30]}...")
    return token


def fetch_manager(token):
    """Fetch fund manager name from CTBC ETFDetail API."""
    try:
        encoded_token = urllib.parse.quote(token, safe="")
        resp = _post(
            f"{CTBC_BASE}/etf/ETFDetail?token={encoded_token}",
            {"token": token, "CNO": CTBC_CNO}
        )
        details = resp.get("Data", {}).get("FundDetail", [])
        if details:
            manager = details[0].get("Manager", "")
            if manager:
                log.info(f"Manager from API: {manager}")
                return manager
    except Exception as e:
        log.warning(f"Failed to fetch manager: {e}")
    return None


def fetch_holdings_for_date(token, date_str):
    """Fetch holdings data for a given date (format: YYYY/MM/DD)."""
    encoded_token = urllib.parse.quote(token, safe="")
    resp = _post(
        f"{CTBC_BASE}/etf/ETFHoldingWeight?token={encoded_token}",
        {"token": token, "FID": CTBC_FID, "StartDate": date_str}
    )
    if resp.get("ResultCode") != 0:
        log.error(f"API error for {date_str}: {resp.get('ResultMsg')}")
        return None
    return resp["Data"]


def parse_holdings_data(data):
    """
    Parse CTBC ETFHoldingWeight response.
    Returns (holdings_list, aum_ntd, units_zhang, nav, data_date_str)
    """
    fa = data["FundAssets"][0]

    # NAV_DT is reliable for date
    nav_dt = fa.get("NAV_DT", "")[:10]  # "2026-04-21"
    data_date_str = nav_dt if nav_dt else ""

    # AUM and units: find numeric string values by descending size
    # The two largest numbers are AUM (billions) and units (hundred millions)
    aum_ntd, units_raw = 0, 0
    numeric_vals = []
    for v in fa.values():
        if isinstance(v, str) and re.match(r'^\d{1,3}(,\d{3})+$', v):
            numeric_vals.append(int(v.replace(",", "")))
    numeric_vals.sort(reverse=True)
    if len(numeric_vals) >= 1:
        aum_ntd = numeric_vals[0]
    if len(numeric_vals) >= 2:
        units_raw = numeric_vals[1]
    units_zhang = units_raw // 1000

    # NAV: find the decimal float value
    nav = 0.0
    for v in fa.values():
        if isinstance(v, str) and re.match(r'^\d+\.\d+$', v):
            try:
                nav = float(v)
                break
            except Exception:
                pass

    log.info(f"AUM: {aum_ntd:,} NTD ({aum_ntd/1e8:.2f}億), Units: {units_zhang:,}張, NAV: {nav}, Date: {data_date_str}")

    # Parse stock holdings from FundAssetsDetail where Code == "STOCK"
    holdings = []
    fad = data.get("FundAssetsDetail", [])
    stock_section = next((x for x in fad if x.get("Code") == "STOCK"), None)
    if stock_section:
        for item in stock_section.get("Data", []):
            code = str(item.get("code_", "")).strip()
            name = str(item.get("name_", "")).strip()
            qty_str = str(item.get("qty_", "0")).replace(",", "")
            weight_str = str(item.get("weights_", "0"))
            try:
                shares = int(float(qty_str))
                weight = float(weight_str)
            except Exception:
                continue
            if not re.match(r'^\d{4,6}$', code) or weight <= 0:
                continue
            holdings.append({"code": code, "name": name, "shares": shares, "weight": weight})

    log.info(f"Parsed {len(holdings)} stock holdings")
    return holdings, aum_ntd, units_zhang, nav, data_date_str


# --- 共用核心（等價重構，見 etf_core.py 檔頭）---
from alloc_sources import get_alloc   # 🧩 各投信資產配置（現金／期貨／保證金…）
from etf_core import (
    notification_text, FundConfig, build_data_json, get_price, fmt_zhang, today_tw,
    holdings_exist_for, load_prev_holdings, save_holdings, is_trading_day, prev_trading_day,
    next_trading_day,
)

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00406A", name="主動中信台灣收益成長", manager="中信投信",
                 units_are_zhang=True, aum_yf_fallback=True, aum_carry_prev=False,
                 ipo_date="2026-06-11", ipo_price=10.0, notify_top_n=10)


# --------------- Helpers ---------------

def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


def main():
    log.info(f"=== {ETF_CODE} Check & Update started ===")

    # 今天的持股已經存過就不連中信：中信 API 自 2026-11-05 起約 20:30 之後會直接斷線，
    # 18:00 那輪抓到後，晚上剩下的幾輪不必再打 API（也就不會因斷線發異常通知）。
    # 只在「今天」的檔已存在時跳過；資料日落後（API 還在給前一日）時照常去抓。
    today_iso = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    if holdings_exist_for(CFG, today_iso):
        log.info(f"Holdings for {today_iso} already exist. Nothing to do（未連線中信）.")
        return

    token = get_ctbc_token()
    manager = fetch_manager(token)

    # Fetch today's data
    today_tw = datetime.now(timezone(timedelta(hours=8)))
    today_date_str = today_tw.strftime("%Y/%m/%d")
    log.info(f"Fetching data for {today_date_str}...")

    raw_data = fetch_holdings_for_date(token, today_date_str)
    if not raw_data:
        log.error("Failed to fetch today's data. Exiting.")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 無法取得持股資料")
        return

    today_holdings, aum_ntd, units_zhang, nav, data_date_str = parse_holdings_data(raw_data)
    if not today_holdings:
        log.error("No holdings parsed. Exiting.")
        return

    if not data_date_str:
        # 不可拿今天頂替：API 沒回日期時無法確認這是哪天的持股，存錯日期會讓加減碼整份算錯
        log.warning("API 回應沒有 NavDate，無法確認持股日，本次不寫入")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新（API 未回傳資料日期）\n🔄 將於 30 分鐘後再次檢查...")
        return

    log.info(f"Data date from API: {data_date_str}")

    if holdings_exist_for(CFG, data_date_str):
        log.info(f"Holdings for {data_date_str} already exist. Nothing to do.")
        return

    # Bootstrap: if no previous holdings file exists, fetch previous trading day from CTBC
    prev_date = prev_trading_day(datetime.strptime(data_date_str, "%Y-%m-%d").date())
    prev_date_str = prev_date.strftime("%Y-%m-%d")
    if not holdings_exist_for(CFG, prev_date_str):
        log.info(f"No previous holdings found. Bootstrapping {prev_date_str} from CTBC...")
        prev_api_date = prev_date.strftime("%Y/%m/%d")
        prev_raw = fetch_holdings_for_date(token, prev_api_date)
        if prev_raw:
            prev_h_list, _, _, _, _ = parse_holdings_data(prev_raw)
            if prev_h_list:
                prev_json_path = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{prev_date_str}.json")
                with open(prev_json_path, "w", encoding="utf-8") as f:
                    json.dump(prev_h_list, f, ensure_ascii=False, indent=2)
                log.info(f"Bootstrapped previous holdings: {prev_json_path}")

    # Save today's snapshot
    json_path = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{data_date_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(today_holdings, f, ensure_ascii=False, indent=2)
    log.info(f"Saved holdings snapshot: {json_path}")

    prev_holdings = load_prev_holdings(CFG, data_date_str)
    _alloc = get_alloc(CFG.code, data_date_str, raw=raw_data)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, data_date_str, aum_ntd, units_zhang, manager=manager, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])

    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
