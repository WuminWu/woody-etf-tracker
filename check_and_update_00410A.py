"""
00410A ETF Holdings Daily Checker & Updater (主動永豐科技趨勢)

資料來源：永豐投信 ETF 網站「現金申購買回清單」頁（純 HTTP、伺服器端渲染 HTML，無需 Playwright）
  GET https://sitc.sinopac.com/SinopacEtfs/Etfs/SinglePcf/00410A
  - 頁面文字：「資料日期：YYYY/MM/DD」＝持股日（頁首的日期是下一個營業日的 PCF 日，不能當持股日）
  - 「基金資產」區塊：基金淨資產價值(元)、基金在外流通單位數 兩個 label 後面各接值（NT$ 2,012,380,857／207,860,000）
  - 持股表（PC 版）：<tr> 內 4 個 <td>＝證券代碼／證券名稱／股數／佔基金淨資產權重(%)；
    手機版是另一組 label/value 重複內容，只認 4 個 <td> 的列即可避開
  - 標題含「證劵代碼：00410A」（官網寫成「劵」），用來確認抓到的是這一檔

Logic: 見 t0_common.run_main（持股日須等於今天才寫入，不拿今天頂替）
"""

import html
import logging
import os
import re
import sys
import urllib.request

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --------------- Config ---------------
PAGE_URL = "https://sitc.sinopac.com/SinopacEtfs/Etfs/SinglePcf/00410A"
HOLDINGS_DIR = "holdings"
ETF_CODE = "00410A"

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from log_setup import crawler_log_handler   # logs/check_and_update_{代號}.log，超過 1MB 輪替
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        crawler_log_handler("00410A"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

if not os.path.exists(HOLDINGS_DIR):
    os.makedirs(HOLDINGS_DIR)

from etf_core import FundConfig
from t0_common import run_main

# --- 本基金設定：所有與其他基金不同之處都集中在這裡 ---
CFG = FundConfig(code="00410A", name="主動永豐科技趨勢", manager="周力行",
                 ipo_date="2026-08-03", ipo_price=10.0)


# --------------- Fetch & parse ---------------

def _lines(page):
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", page, flags=re.DOTALL)
    t = re.sub(r"<[^>]+>", "\n", html.unescape(t))
    return [l.strip() for l in t.split("\n") if l.strip()]


def _value_after(lines, label):
    """label 之後最近一行的數字（label 與值相鄰；值可能帶 NT$）。"""
    for i, l in enumerate(lines):
        if l == label or l.startswith(label):
            for nxt in lines[i + 1:i + 3]:
                m = re.fullmatch(r"(?:NT\$\s*)?([\d,]+(?:\.\d+)?)", nxt)
                if m:
                    return float(m.group(1).replace(",", ""))
    return 0.0


def parse_page(page):
    """回傳 (holdings, aum_ntd, units, data_date 'YYYY-MM-DD')。不是這一檔的頁面或抓不到日期 → 空持股。"""
    if not re.search(r"證[券劵]代碼：00410A", page):
        log.error("頁面不是 00410A 的申購買回清單")
        return [], 0, 0, ""
    m = re.search(r"資料日期：(\d{4})/(\d{2})/(\d{2})", page)
    if not m:
        return [], 0, 0, ""
    data_date = "-".join(m.groups())

    holdings = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.DOTALL):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.DOTALL)]
        if len(cells) == 4 and re.fullmatch(r"\d{4,6}[A-Z]?", cells[0]):
            try:
                holdings.append({
                    "code": cells[0],
                    "name": html.unescape(cells[1]),
                    "shares": int(cells[2].replace(",", "")),
                    "weight": float(cells[3].replace("%", "").replace(",", "")),
                })
            except ValueError:
                log.warning(f"Skip row: {cells}")

    lines = _lines(page)
    aum_ntd = int(_value_after(lines, "基金淨資產價值(元)"))
    units = int(_value_after(lines, "基金在外流通單位數"))
    return holdings, aum_ntd, units, data_date


def fetch_holdings():
    log.info(f"Fetching {PAGE_URL} ...")
    try:
        req = urllib.request.Request(PAGE_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=40) as r:
            page = r.read().decode("utf-8", errors="replace")
        holdings, aum, units, data_date = parse_page(page)
    except Exception as e:
        log.error(f"Fetch failed: {e}")
        return None, 0, 0, ""
    log.info(f"Got {len(holdings)} stocks, date={data_date}, AUM {aum:,} ({aum / 1e8:.2f}億), Units {units:,}")
    return holdings, aum, units, data_date


def main():
    run_main(CFG, fetch_holdings, log)


if __name__ == "__main__":
    main()
