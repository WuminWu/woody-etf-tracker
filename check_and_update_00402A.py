"""
00402A ETF Holdings Daily Checker & Updater (主動安聯美國科技)

資料來源：安聯投信 ETF 專區（與 00993A / 00412A 同一平台，基金代號 E0003）
  https://etf.allianzgi.com.tw/etf-info/E0003?tab=4
  抓取與解析在 allianz.py（00412A / 00402A 共用）：Playwright 攔截 XHR、表格依標題辨識、
  API 只回最新一天（錯過的那天補不回來）。

持股為美股（約 50 檔，代號「TICKER US」，含 TSM / ASML / BABA 等 ADR，無台股），
股價經 etf_core 換算台幣，diffAmount 才能跨幣別加總。

資料日（重要，與 00412A 不同）：rule="nav" —— 持股日 ＝ 頁面「資料日期」(NavDate)，T+1。
  安聯 T 日收盤後公布清單時，美股 T 日還沒開盤，股數是美股 T-1 收盤後的部位，
  與淨值日相同；也與 00988A 等海外 ETF「資料比台股晚一個交易日」一致。
  例：2026-10-14 頁面為 NavDate 10/12、PCFDate 10/14 → 這是 10/12（美股 10/12 收盤後）的持股；
  10/14 傍晚才會出現 10/13 的持股。
  排程時（台灣傍晚）yfinance 的美股最新收盤正好是 T-1，與持股日一致。

歸入海外/混合組。2026/5/29 成立、2026/6/9 掛牌（上市 .TW，IPO 價 10），年配息（除息月份待公告）。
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
ETF_CODE = "00402A"
ETF_NAME = "主動安聯美國科技"
FUND_NO = "E0003"
DATE_RULE = "nav"   # 持股日＝NavDate，T+1（見 allianz.py）
HOLDINGS_DIR = "holdings"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00402A"),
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
CFG = FundConfig(code="00402A", name="主動安聯美國科技", manager="洪華珍",
                 ipo_date="2026-06-09", ipo_price=10.0)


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
