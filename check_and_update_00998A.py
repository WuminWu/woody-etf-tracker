"""
00998A ETF Holdings Daily Checker & Updater (主動復華金融股息)

資料來源：復華投信 API（純 HTTP，與 00409A／00991A／00418A 同一支，內部代號 ETF24）
  https://www.fhtrust.com.tw/api/assetsExcel/ETF24/{YYYYMMDD}
  - 全球金融股約 45 檔（美、日、英、歐元區、希臘…），另有一檔美國特別股（MS/PK PERP）與
    放在檔尾「ETF代號」區的基金（REM US）；版面同 00409A，解析規則相同
  - API 可指定日期，檔內有「日期:」列，須等於要抓的那一天才寫入
  - 海外成分股 ETF：持股日是**前一個交易日**（T+1），etfs.json 的 t1 設 true
2026/3/31 成立、2026/4/15 **上櫃**掛牌（發行價 15 元，不是 10 元）；季配（評價日 2／5／8／11 月底）；
經理人 張正宇（核心）、余文耀（協管）；RR4。

Logic: 見 t0_common.run_main(t1=True)
"""

import io
import logging
import os
import re
import sys
import urllib.request

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

import pandas as pd

# --------------- Config ---------------
ETF_CODE = "00998A"
API_BASE = "https://www.fhtrust.com.tw/api/assetsExcel/ETF24"
HOLDINGS_DIR = "holdings"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler(ETF_CODE),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

from etf_core import FundConfig, holdings_exist_for, prev_trading_day, today_tw
from market_utils import normalize_code
from t0_common import run_main

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00998A", name="主動復華金融股息", manager="張正宇、余文耀",
                 yf_suffix=".TWO")   # 上櫃掛牌；掛牌日與發行價取自 etfs.json


# --------------- Helpers ---------------

def _num(v):
    return float(re.sub(r"[,%\s]", "", str(v)))


def parse_xlsx(raw):
    """回傳 (檔內資料日 YYYY-MM-DD 或 "", 淨資產 NTD, 在外流通單位數, holdings[])。"""
    df = pd.read_excel(io.BytesIO(raw), header=None, dtype=str)
    col0 = ["" if pd.isna(v) else str(v).strip() for v in df.iloc[:, 0]]

    data_date, aum, units, header = "", 0, 0, None
    for i, cell in enumerate(col0):
        nxt = col0[i + 1] if i + 1 < len(col0) else ""
        m = re.match(r"日期[:：]\s*(\d{4})/(\d{1,2})/(\d{1,2})", cell)
        if m:
            data_date = "{}-{:0>2}-{:0>2}".format(*m.groups())
        elif cell == "基金資產淨值":
            aum = int(_num(nxt))
        elif "流通單位數" in cell:
            units = int(_num(nxt))
        elif cell == "證券代號":
            header = i
            break

    holdings = []
    if header is not None:
        for _, row in df.iloc[header + 1:].iterrows():
            code = "" if pd.isna(row.iloc[0]) else str(row.iloc[0]).strip()
            try:                        # 空白列、檔尾「ETF代號 | ETF名稱…」小表頭：數字欄轉不動就略過
                shares, weight = int(_num(row.iloc[2])), _num(row.iloc[4])
            except (TypeError, ValueError):
                continue
            if re.match(r"[0-9A-Za-z]", code) and shares == shares and weight == weight:
                holdings.append({"code": normalize_code(code), "name": str(row.iloc[1]).strip(),
                                 "shares": shares, "weight": weight})
    return data_date, aum, units, holdings


def download(day):
    """該日 xlsx 的位元組；還沒公布（回一小段非 xlsx 內容）或失敗回 None。"""
    try:
        req = urllib.request.Request(f"{API_BASE}/{day:%Y%m%d}", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
    except Exception as e:
        log.error(f"{day} 下載失敗：{type(e).__name__}: {e}")
        return None
    if raw[:2] != b"PK":
        log.info(f"{day} 尚未公布（回應 {len(raw)} bytes，非 xlsx）")
        return None
    return raw


def fetch():
    """t0_common 的介面。先抓預期持股日；還沒公布就看前一天有沒有漏存（來源晚公布時補上那一天）。"""
    want = prev_trading_day(today_tw())
    for day in (want, prev_trading_day(want)):
        ds = day.strftime("%Y-%m-%d")
        if "--save-only" not in sys.argv and holdings_exist_for(CFG, ds):
            continue
        raw = download(day)
        if raw is None:
            continue
        data_date, aum, units, holdings = parse_xlsx(raw)
        log.info(f"檔內資料日 {data_date}；規模 {aum / 1e8:.2f} 億；單位數 {units:,}；持股 {len(holdings)} 檔")
        if data_date == ds and holdings:
            return holdings, aum, units, data_date
        log.warning(f"檔內日期 {data_date!r} 與要抓的 {ds} 不符或沒有持股，不採用")
    return [], 0, 0, ""


if __name__ == "__main__":
    run_main(CFG, fetch, log, t1=True)
