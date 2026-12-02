"""
00403A ETF Holdings Daily Checker & Updater (主動統一升級50)

Data source: ezmoney.com.tw (fundCode=63YTW) — same flow as 00981A
Logic:
1. Download holdings XLSX from ezmoney.com.tw via Playwright
2. Verify the Minguo date in the file header matches today
3. If YES → save, compare with prev holdings, generate data_00403A.json
4. If NO  → exit (retry next scheduled run)
5. If today's file already exists → skip entirely
"""

import json
import os
import sys
import time
import logging
from datetime import date, datetime, timedelta, timezone

import urllib.request
import urllib.parse

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

import pandas as pd
from playwright.sync_api import sync_playwright
from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序
from asset_allocation import parse_asset_allocation, find_prev_alloc, attach_delta

# --------------- Config ---------------
ETF_CODE    = "00403A"
ETF_NAME    = "主動統一升級50"
MANAGER     = "張哲瑋"
FUND_URL    = "https://www.ezmoney.com.tw/ETF/Fund/Info?fundCode=63YTW"
HOLDINGS_DIR = "holdings"
DATA_FILE   = f"data_{ETF_CODE}.json"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00403A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)


# --- 共用核心（等價重構，見 etf_core.py 檔頭）---
from etf_core import (
    notification_text, FundConfig, build_data_json, get_price, fmt_zhang, today_tw,
    holdings_exist_for, load_prev_holdings, save_holdings, is_trading_day, prev_trading_day,
    next_trading_day,
)

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00403A", name="統一升級50", manager="張哲瑋",
                 ipo_date="2026-05-12", ipo_price=10.0, has_asset_alloc=True, notify_name="主動統一升級50")


# --------------- Helpers ---------------

def minguo_to_date(minguo_str):
    """Convert Minguo date string like '115/05/11' to datetime.date."""
    parts = minguo_str.strip().split("/")
    year  = int(parts[0]) + 1911
    month = int(parts[1])
    day   = int(parts[2])
    return datetime(year, month, day).date()


def download_xlsx():
    """Download holdings XLSX from ezmoney and return (tmp_path, file_date)."""
    tmp_path = os.path.join(HOLDINGS_DIR, f"_{ETF_CODE}_temp.xlsx")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(accept_downloads=True)
        page    = context.new_page()

        log.info(f"Navigating to {FUND_URL} ...")
        # ezmoney 背景請求不斷，networkidle 常在 30s 內無法觸發而逾時；
        # 改用 domcontentloaded（DOM 載好即可），後續已有明確等待/點擊。
        page.goto(FUND_URL, wait_until="domcontentloaded")
        time.sleep(3)

        # Click 基金投資組合 tab
        portfolio_link = page.locator("a:has-text('基金投資組合')")
        if portfolio_link.count() > 0:
            portfolio_link.first.click()
            log.info("Clicked 基金投資組合 tab")
            page.wait_for_timeout(5000)
        else:
            log.warning("基金投資組合 tab not found, trying anchor")
            page.goto(FUND_URL + "#asset", wait_until="domcontentloaded")
            page.wait_for_timeout(5000)

        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(2000)

        # Locate export button
        export_btn = page.locator("button:has-text('匯出XLSX')")
        if export_btn.count() == 0:
            export_btn = page.locator("button:has-text('匯出')")
        if export_btn.count() == 0:
            export_btn = page.locator("a:has-text('匯出XLSX')")

        if export_btn.count() == 0:
            browser.close()
            log.error("Cannot find export button!")
            return None, None

        with page.expect_download(timeout=30000) as dl_info:
            export_btn.first.click()
            log.info("Clicked export button, waiting for download...")

        dl = dl_info.value
        dl.save_as(tmp_path)
        log.info(f"Downloaded: {dl.suggested_filename}")
        browser.close()

    # Parse date from header cell (e.g. "資料日:115/05/11")
    df = pd.read_excel(tmp_path)
    header_col = df.columns[0]
    log.info(f"Excel header column: {header_col}")

    if ":" in header_col or "：" in header_col:
        date_part = header_col.replace("：", ":").split(":")[-1].strip()
    else:
        date_part = header_col.strip()

    try:
        file_date = minguo_to_date(date_part)
        log.info(f"Date in file: {file_date}")
    except Exception as e:
        log.error(f"Failed to parse date from '{date_part}': {e}")
        return tmp_path, None

    return tmp_path, file_date


def parse_holdings_from_xlsx(xlsx_path):
    """Parse holdings from ezmoney XLSX（版面容錯：從第 15 列掃描，只收數字代號+可解析股數）。"""
    import re
    df = pd.read_excel(xlsx_path)
    stock_data = []
    for idx in range(max(0, min(15, len(df))), len(df)):
        row = df.iloc[idx]
        code      = str(row.iloc[0]).strip() if pd.notna(row.iloc[0]) else ""
        name      = str(row.iloc[1]).strip() if pd.notna(row.iloc[1]) else ""
        shares_str = str(row.iloc[2]).strip() if pd.notna(row.iloc[2]) else "0"
        weight_str = str(row.iloc[3]).strip() if pd.notna(row.iloc[3]) else "0%"

        if re.fullmatch(r"\d{4,6}[A-Za-z]?", code):
            try:
                shares = int(float(shares_str.replace(",", "")))
                weight = float(weight_str.replace("%", "")) if "%" in weight_str else 0.0
                stock_data.append({"code": code, "name": name, "shares": shares, "weight": weight})
            except Exception:
                pass
    return stock_data


def parse_aum_from_xlsx(xlsx_path):
    """Parse AUM and units from ezmoney XLSX header rows (rows 0–14)."""
    try:
        df = pd.read_excel(xlsx_path)
        aum_ntd, units = 0, 0
        for i in range(min(15, len(df))):
            row   = df.iloc[i]
            cell0 = str(row.iloc[0]).strip() if pd.notna(row.iloc[0]) else ""
            cell1 = str(row.iloc[1]) if len(row) > 1 and pd.notna(row.iloc[1]) else ""
            if "淨資產" in cell0 and cell1:
                try:
                    aum_ntd = int(float(str(cell1).replace("NTD", "").replace(",", "").strip()))
                except Exception:
                    pass
            elif "流通在外單位數" in cell0 and cell1:
                try:
                    units = int(float(str(cell1).replace(",", "").strip()))
                except Exception:
                    pass
        log.info(f"AUM from XLSX: {aum_ntd:,} NTD ({aum_ntd/1e8:.2f}億), Units: {units:,}")
        return aum_ntd, units
    except Exception as e:
        log.warning(f"AUM parse from XLSX failed: {e}")
        return 0, 0


def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


# --------------- Main ---------------

def main():
    today     = datetime.now(timezone(timedelta(hours=8))).date()
    today_str = today.strftime("%Y-%m-%d")
    log.info(f"=== {ETF_CODE} Check & Update started. Today: {today_str} ===")

    # 1. Skip if today's holdings already exist
    if holdings_exist_for(CFG, today_str):
        log.info(f"Holdings for {today_str} already exist. Nothing to do.")
        return

    # 2. Download XLSX and verify date in header
    xlsx_path, file_date = download_xlsx()

    if xlsx_path is None:
        log.error("Download failed. Will retry next run.")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新\n📅 資料日期：{today_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    if file_date is None:
        log.error("Could not parse date from XLSX. Will retry next run.")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新\n📅 資料日期：{today_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    if file_date != today:
        log.info(f"File date ({file_date}) != today ({today}). Holdings not yet updated.")
        if os.path.exists(xlsx_path):
            os.remove(xlsx_path)
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新\n📅 資料日期：{today_str}\n🔄 將於 30 分鐘後再次檢查...")
        return

    # 3. Date matches — save and process
    log.info("File date matches today! Processing...")
    final_xlsx = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{today_str}.xlsx")
    os.replace(xlsx_path, final_xlsx)

    today_holdings = parse_holdings_from_xlsx(final_xlsx)
    log.info(f"Parsed {len(today_holdings)} stocks")
    aum_ntd, units = parse_aum_from_xlsx(final_xlsx)
    asset_alloc = parse_asset_allocation(final_xlsx)
    if asset_alloc:
        attach_delta(asset_alloc, find_prev_alloc(HOLDINGS_DIR, ETF_CODE, today_str))
        log.info(f"資產配置: 股票 {asset_alloc.get('stockPct')}% / 現金 {asset_alloc.get('cashPct')}% / 期貨 {asset_alloc.get('futuresNotionalPct')}% / Δ={asset_alloc.get('delta')}")

    json_path = os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{today_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(today_holdings, f, ensure_ascii=False, indent=2)

    prev_holdings = load_prev_holdings(CFG, today_str)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, today_str, aum_ntd=aum_ntd, units=units, asset_alloc=asset_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])

    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
