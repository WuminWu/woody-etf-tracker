"""
00412A ETF Holdings Daily Checker & Updater (主動安聯亞洲半導體)

資料來源：安聯投信 ETF 專區（與 00993A 同一平台，基金代號 E0004）
  https://etf.allianzgi.com.tw/etf-info/E0004?tab=4
  抓取與解析在 allianz.py（00412A / 00402A 共用）：Playwright 攔截 XHR、表格依標題辨識
  （本基金 Table[2] 是附買回債券，不是持股）、陸股 C1/C2 轉成 CH、API 只回最新一天。

持股為台股＋日美韓陸股：台股無後綴，海外為「TICKER 市場」，股價經 etf_core 換算台幣。

資料日（重要）：rule="pcf" —— 持股日 ＝ PCFDate 的前一交易日 ＝ 公布當天，不是 NavDate。
  例：2026-10-14 開盤時頁面為 NavDate 10/12、PCFDate 10/14 → 這是 10/13 的持股；
  10/14 收盤後才會出現 10/14 的持股（使用者確認）。
  基金規模（Aum / Units）是 NavDate 那天的數字，所以申購贖回反映在規模上會晚一天。

歸入海外/混合組。2026/9/23 成立、2026/10/13 掛牌（IPO 價 10），不配息（累積型）。
"""

import logging
import os
import sys
from datetime import datetime

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from sheets_helper import append_holdings_to_sheets
from notify import send_telegram, send_update_notification   # 單一來源：節流＋429重試＋自動分段；持股更新通知排程時依規模排序
from allianz import fetch_fund_assets, parse_fund_assets, expected_date   # 安聯兩支共用

# --------------- Config ---------------
ETF_CODE = "00412A"
ETF_NAME = "主動安聯亞洲半導體"
FUND_NO = "E0004"
DATE_RULE = "pcf"   # 持股日＝PCFDate 前一交易日（見 allianz.py）
HOLDINGS_DIR = "holdings"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00412A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

# --- 共用核心（等價重構，見 etf_core.py 檔頭）---
from alloc_sources import get_alloc   # 🧩 各投信資產配置（現金／期貨／保證金…）
from etf_core import (
    notification_text, FundConfig, build_data_json, fmt_zhang, today_tw, holdings_exist_for,
    load_prev_holdings, save_holdings, is_trading_day,
)

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00412A", name="主動安聯亞洲半導體", manager="蕭惠中",
                 ipo_date="2026-10-13", ipo_price=10.0)


# --------------- Helpers ---------------

def build_notification(wrapper, first_day=False):
    """持股更新通知：格式全部基金共用（etf_core.notification_text），本基金的差異在 CFG。"""
    return notification_text(CFG, wrapper, first_day=first_day)


# --------------- Main ---------------

def main():
    run_date = today_tw()
    target_str = expected_date(run_date, DATE_RULE).strftime("%Y-%m-%d")
    log.info(f"=== {ETF_CODE} Check & Update started. Run {run_date}, expected data date {target_str} ===")
    pending_msg = f"⏳ {ETF_CODE} {ETF_NAME} 持股尚未更新\n📅 資料日期：{target_str}\n🔄 將於 30 分鐘後再次檢查..."

    # 預期的那天已經存過就不用開瀏覽器（每次固定等 12 秒以上，一天 7 輪）
    if holdings_exist_for(CFG, target_str):
        log.info(f"Holdings for {target_str} already exist. Nothing to do（未連線來源）.")
        return

    raw_data, manager = fetch_fund_assets(FUND_NO)
    if not raw_data:
        log.error("No data captured from Allianz API.")
        send_telegram(f"⏳ {ETF_CODE} {ETF_NAME} 無法取得持股資料\n🔄 請檢查 Playwright 抓取是否正常")
        return

    data_date_str, aum_ntd, units, today_holdings = parse_fund_assets(raw_data, DATE_RULE)
    try:
        data_date = datetime.strptime(data_date_str, "%Y-%m-%d").date()
    except ValueError:
        log.error(f"持股日無法判定（NavDate / PCFDate 皆無法解析）：{data_date_str!r}")
        send_telegram(pending_msg)
        return
    # 不像 00993A 把異常日期硬改成前一交易日：那會把別天的持股存成錯的日期
    if data_date > run_date or not is_trading_day(data_date):
        log.error(f"持股日 {data_date_str} 為未來日或非交易日，不寫入。")
        return

    if holdings_exist_for(CFG, data_date_str):
        if data_date_str < target_str:
            log.info(f"來源仍是 {data_date_str}（已存），{target_str} 尚未公布。")
            send_telegram(pending_msg)
        else:
            log.info(f"Holdings for {data_date_str} already exist. Nothing to do.")
        return

    if not today_holdings:
        log.error("解析不到任何持股，版面可能變動。")
        send_telegram(f"⚠️ {ETF_CODE} {ETF_NAME} 解析不到持股\n📅 資料日期：{data_date_str}\n🔧 安聯網站版面可能變動，請檢查爬蟲")
        return

    # 來源只留最新一天：即使比預期舊（例如前一晚漏跑），沒存過就先存，否則永久遺失
    if data_date_str != target_str:
        log.warning(f"資料日 {data_date_str} 與預期 {target_str} 不同，仍照實存檔。")

    save_holdings(CFG, data_date_str, today_holdings)
    prev_holdings = load_prev_holdings(CFG, data_date_str)
    _alloc = get_alloc(CFG.code, data_date_str, raw=raw_data)
    wrapper = build_data_json(CFG, today_holdings, prev_holdings, data_date_str,
                              aum_ntd=aum_ntd, units=units, manager=manager, asset_alloc=_alloc)
    append_holdings_to_sheets(ETF_CODE, wrapper["meta"]["dataDate"], wrapper["holdings"], meta=wrapper["meta"])
    send_update_notification(CFG.code, build_notification(wrapper), wrapper["meta"].get("totalMarketCap", 0))
    log.info("=== Done! ===")


if __name__ == "__main__":
    main()
