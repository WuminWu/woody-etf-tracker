"""
00407A ETF Holdings Daily Checker & Updater (主動凱基台灣)

資料來源：凱基投信「申購買回清單」Excel（純 HTTP，不需 Playwright、不需登入）
  https://www.kgifund.com.tw/Fund/DownLoadRedemptionExcel?fundID=J024&queryDate=MM/DD/YYYY 00:00:00
  - fundID J024 = 主動凱基台灣（00407A）
  - queryDate 是「清單生效日」（下一個交易日），內容為前一個交易日（T）收盤後的持股。
    實際資料日一律以檔內「(YYYY/MM/DD)每受益權單位淨資產價值」標籤為準，不自行推算
    （避免假日表不完整時推錯日期）。
  - 分頁「申購買回清單公告」：基金淨資產價值、已發行受益權單位總數
  - 分頁「股票」：股票代號 / 股票名稱 / 股數 / 權重(%)

台股組、當日揭露（與 00981A 等相同）。2026/6/24 掛牌（IPO 價 10），掛牌當年 YTD 以 IPO 價為基準。
"""

import io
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

import pandas as pd
from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序

# --------------- Config ---------------
FUND_ID = "J024"
API_URL = "https://www.kgifund.com.tw/Fund/DownLoadRedemptionExcel"
LIST_PAGE = "https://www.kgifund.com.tw/Fund/RedemptionList"
HOLDINGS_DIR = "holdings"
ETF_CODE = "00407A"
ETF_NAME = "主動凱基台灣"
DATA_FILE = f"data_{ETF_CODE}.json"
MANAGER = "趙偉志"
IPO_DATE = "2026-06-24"
IPO_PRICE = 10.0

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00407A"),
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
CFG = FundConfig(code="00407A", name="主動凱基台灣", manager="趙偉志",
                 ipo_date="2026-06-24", ipo_price=10.0)


# --------------- Helpers ---------------

def download_xlsx(query_date):
    """下載 queryDate 的申購買回清單；回傳 xlsx bytes，失敗或非 xlsx 回傳 None。"""
    q = urllib.parse.quote(query_date.strftime("%m/%d/%Y") + " 00:00:00")
    url = f"{API_URL}?fundID={FUND_ID}&queryDate={q}"
    log.info(f"Downloading {url}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": LIST_PAGE})
        raw = urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:
        log.error(f"Download failed: {e}")
        return None
    if raw[:2] != b"PK":
        log.warning(f"Response is not an xlsx ({len(raw)} bytes)")
        return None
    return raw


def parse_summary(raw):
    """分頁「申購買回清單公告」→ (資料日 YYYY-MM-DD, 淨資產 NTD, 已發行單位數)。"""
    df = pd.read_excel(io.BytesIO(raw), sheet_name="申購買回清單公告", header=None)
    nav_date, aum_ntd, units = None, 0, 0
    for _, row in df.iterrows():
        label = str(row.iloc[0]).strip() if pd.notna(row.iloc[0]) else ""
        value = str(row.iloc[1]).strip() if df.shape[1] > 1 and pd.notna(row.iloc[1]) else ""
        num = re.sub(r"[^\d.\-]", "", value)
        if "每受益權單位淨資產價值" in label:
            m = re.search(r"\((\d{4})/(\d{1,2})/(\d{1,2})\)", label)
            if m:
                nav_date = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        elif "基金淨資產價值" in label and num:
            aum_ntd = int(float(num))
        elif "已發行受益權單位總數" in label and num:
            units = int(float(num))
    log.info(f"資料日 {nav_date}；AUM {aum_ntd:,} NTD ({aum_ntd/1e8:.2f}億)；Units {units:,}")
    return nav_date, aum_ntd, units


def parse_holdings(raw):
    """分頁「股票」：股票代號 / 股票名稱 / 股數 / 權重(%)。以字串讀取保留代號前導零。"""
    df = pd.read_excel(io.BytesIO(raw), sheet_name="股票", header=0, dtype=str)
    holdings = []
    for _, row in df.iterrows():
        code = str(row.iloc[0]).strip() if pd.notna(row.iloc[0]) else ""
        if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
            continue
        try:
            shares = int(float(str(row.iloc[2]).replace(",", "").strip()))
            weight = float(str(row.iloc[3]).replace("%", "").strip())
        except (TypeError, ValueError):
            continue
        holdings.append({"code": code, "name": str(row.iloc[1]).strip(), "shares": shares, "weight": weight})
    return holdings


def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


# --------------- Main ---------------

def main():
    run_date = datetime.now(timezone(timedelta(hours=8))).date()
    query_date = next_trading_day(run_date)
    log.info(f"=== {ETF_CODE} Check & Update started. Run {run_date}, queryDate {query_date} ===")

    raw = download_xlsx(query_date)
    if raw is None:
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新\n📅 資料日期：{run_date}\n🔄 將於 30 分鐘後再次檢查...")
        return

    data_date_str, aum_ntd, units = parse_summary(raw)
    if not data_date_str:
        log.error("檔內找不到「(YYYY/MM/DD)每受益權單位淨資產價值」標籤，版面可能變動。")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新\n📅 資料日期：{run_date}\n🔄 將於 30 分鐘後再次檢查...")
        return
    if holdings_exist_for(CFG, data_date_str):
        log.info(f"Holdings for {data_date_str} already exist（今日清單可能尚未公布）. Nothing to do.")
        return

    today_holdings = parse_holdings(raw)
    if not today_holdings:
        log.error("「股票」分頁解析不到任何持股。")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新\n📅 資料日期：{data_date_str}\n🔄 將於 30 分鐘後再次檢查...")
        return
    log.info(f"Parsed {len(today_holdings)} stocks for {data_date_str}")

    with open(os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{data_date_str}.xlsx"), "wb") as f:
        f.write(raw)
    with open(os.path.join(HOLDINGS_DIR, f"{ETF_CODE}_holdings_{data_date_str}.json"), "w", encoding="utf-8") as f:
        json.dump(today_holdings, f, ensure_ascii=False, indent=2)

    prev_holdings = load_prev_holdings(CFG, data_date_str)
    _alloc = get_alloc(CFG.code, data_date_str, holdings=today_holdings)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, data_date_str, aum_ntd=aum_ntd, units=units, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])
    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
